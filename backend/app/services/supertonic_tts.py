"""Local Supertonic 3 inference adapter for the existing TTS worker."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import (
    SUPERTONIC_MODEL_NAME,
    SUPERTONIC_MODEL_REVISION,
    get_supertonic_model_directory,
)


logger = logging.getLogger("autodub.supertonic")
_VOICE_ID_RE = re.compile(
    r"^supertonic-3@([0-9a-f]{40}):(F[1-5]|M[1-5])$"
)
_VALID_RATES = {0, 6, 12, 14, 20, 22, 25, 35}
_REQUIRED_FILES = (
    "onnx/duration_predictor.onnx",
    "onnx/text_encoder.onnx",
    "onnx/vector_estimator.onnx",
    "onnx/vocoder.onnx",
    "onnx/tts.json",
    "onnx/unicode_indexer.json",
    "voice_styles/F1.json",
)
_synthesis_lock = threading.Lock()


class SupertonicRuntimeError(RuntimeError):
    """Safe local inference failure without private paths or SDK payloads."""


@dataclass
class _LoadedModel:
    engine: Any
    voice_styles: dict[str, Any] = field(default_factory=dict)


def parse_supertonic_voice_identity(identity: str) -> tuple[str, str] | None:
    match = _VOICE_ID_RE.fullmatch(identity)
    if not match:
        return None
    return match.group(1), match.group(2)


def supertonic_speed_for_rate(rate_percent: int) -> float:
    """Map AutoDub's bounded faster-rate percentage to SDK speed multiplier."""
    if isinstance(rate_percent, bool) or rate_percent not in _VALID_RATES:
        raise ValueError("Speaking rate is not supported by the current TTS pipeline.")
    return round(1.0 + rate_percent / 100.0, 2)


def _model_files_are_present(model_dir: Path) -> bool:
    return all((model_dir / relative).is_file() for relative in _REQUIRED_FILES)


@lru_cache(maxsize=1)
def _load_model(model_directory: str) -> _LoadedModel:
    model_dir = Path(model_directory)
    if not _model_files_are_present(model_dir):
        raise SupertonicRuntimeError(
            "Supertonic 3 model files are missing from the configured local cache."
        )
    try:
        model_manifest = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
        if model_manifest.get("model_name") != "Supertonic 3":
            raise SupertonicRuntimeError("The local model cache is not Supertonic 3.")
        from supertonic import TTS

        # The SDK's built-in revision points to the retired Supertone namespace.
        # Always load our verified archive snapshot locally and disable downloads.
        engine = TTS(
            model=SUPERTONIC_MODEL_NAME,
            model_dir=model_dir,
            auto_download=False,
        )
        sessions = [
            value for value in vars(engine.model).values()
            if callable(getattr(value, "get_providers", None))
        ]
        if not sessions or any(value.get_providers() != ["CPUExecutionProvider"] for value in sessions):
            raise SupertonicRuntimeError("Supertonic 3 did not initialize with CPU inference.")
    except SupertonicRuntimeError:
        raise
    except Exception as error:
        logger.error("Supertonic model initialization failed (exception_class=%s).", type(error).__name__)
        raise SupertonicRuntimeError("Supertonic 3 could not initialize from its local model cache.") from None
    logger.info(
        "Loaded local Supertonic model (model=%s, revision=%s, provider=CPUExecutionProvider).",
        SUPERTONIC_MODEL_NAME,
        SUPERTONIC_MODEL_REVISION,
    )
    return _LoadedModel(engine)


def synthesize_supertonic_wav(
    text: str,
    destination: Path,
    *,
    voice_identity: str,
    rate_percent: int,
) -> None:
    """Generate one Vietnamese WAV on CPU, reusing one serialized model instance."""
    if not isinstance(text, str) or not text.strip():
        raise SupertonicRuntimeError("Vietnamese translation must not be empty.")
    parsed = parse_supertonic_voice_identity(voice_identity)
    if parsed is None or parsed[0] != SUPERTONIC_MODEL_REVISION:
        raise SupertonicRuntimeError("The Project TTS voice does not match the configured Supertonic model.")
    _ = supertonic_speed_for_rate(rate_percent)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _synthesis_lock:
            loaded = _load_model(str(get_supertonic_model_directory()))
            speaker = parsed[1]
            style = loaded.voice_styles.get(speaker)
            if style is None:
                style = loaded.engine.get_voice_style(speaker)
                loaded.voice_styles[speaker] = style
            audio, _duration = loaded.engine.synthesize(
                text,
                voice_style=style,
                total_steps=8,
                speed=supertonic_speed_for_rate(rate_percent),
                max_chunk_length=300,
                silence_duration=0.3,
                lang="vi",
                verbose=False,
            )
            import numpy as np

            if audio is None or not getattr(audio, "size", 0) or not np.isfinite(audio).all():
                raise SupertonicRuntimeError("Supertonic 3 returned invalid audio data.")
            loaded.engine.save_audio(audio, str(destination))
        if not destination.is_file() or destination.stat().st_size <= 44:
            raise SupertonicRuntimeError("Supertonic 3 produced an empty WAV file.")
    except SupertonicRuntimeError:
        destination.unlink(missing_ok=True)
        raise
    except Exception as error:
        destination.unlink(missing_ok=True)
        logger.error("Supertonic synthesis failed (exception_class=%s).", type(error).__name__)
        raise SupertonicRuntimeError("Supertonic 3 failed to synthesize this Segment.") from None
