"""Supertonic provider selection, provenance, and existing TTS-pipeline tests."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import config
from app.services.supertonic_tts import (
    parse_supertonic_voice_identity,
    supertonic_speed_for_rate,
    synthesize_supertonic_wav,
)
from app.services.tts import synthesize_segment, translation_fingerprint
from app.services.tts_artifacts import resolve_project_tts_voice


MODEL_REVISION = config.SUPERTONIC_MODEL_REVISION
SUPER_F1 = f"supertonic-3@{MODEL_REVISION}:F1"


class SupertonicIdentityTests(unittest.TestCase):
    def test_provider_voice_identity_is_revision_and_speaker_specific(self) -> None:
        self.assertEqual(parse_supertonic_voice_identity(SUPER_F1), (MODEL_REVISION, "F1"))
        self.assertIsNone(parse_supertonic_voice_identity("vi-VN-HoaiMyNeural"))
        self.assertEqual(parse_supertonic_voice_identity(f"supertonic-3@{'0' * 40}:F1"), ("0" * 40, "F1"))
        self.assertIsNone(parse_supertonic_voice_identity(f"supertonic-3@{MODEL_REVISION}:F6"))
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(RuntimeError, "does not match"):
            synthesize_supertonic_wav(
                "Xin chào", Path(temporary) / "voice.wav",
                voice_identity=f"supertonic-3@{'0' * 40}:F1", rate_percent=0,
            )

    def test_rate_percent_maps_to_explicit_supertonic_speed_multiplier(self) -> None:
        self.assertEqual(supertonic_speed_for_rate(0), 1.0)
        self.assertEqual(supertonic_speed_for_rate(20), 1.2)
        self.assertEqual(supertonic_speed_for_rate(35), 1.35)
        for unsupported in (-1, 1, 36, True):
            with self.subTest(rate=unsupported), self.assertRaises(ValueError):
                supertonic_speed_for_rate(unsupported)

    def test_fingerprint_distinguishes_provider_voice_model_revision_and_project_revision(self) -> None:
        edge = translation_fingerprint("Xin chào", "vi-VN-HoaiMyNeural", 0)
        supertonic = translation_fingerprint("Xin chào", SUPER_F1, 0, 3)
        other_speaker = translation_fingerprint(
            "Xin chào", f"supertonic-3@{MODEL_REVISION}:F2", 0, 3
        )
        other_revision = translation_fingerprint("Xin chào", SUPER_F1, 0, 4)
        faster = translation_fingerprint("Xin chào", SUPER_F1, 20, 3)
        self.assertEqual(len(supertonic), 64)
        self.assertEqual(len(edge), 64)
        self.assertEqual(len({edge, supertonic, other_speaker, other_revision, faster}), 5)

    def test_null_project_voice_uses_selected_provider_default(self) -> None:
        class ProjectFixture:
            selected_voice = None

        with patch("app.services.tts_artifacts.get_default_tts_voice_identity", return_value=SUPER_F1):
            self.assertEqual(resolve_project_tts_voice(ProjectFixture()), SUPER_F1)
        with patch("app.services.tts_artifacts.get_default_tts_voice_identity", return_value="vi-VN-HoaiMyNeural"):
            self.assertEqual(resolve_project_tts_voice(ProjectFixture()), "vi-VN-HoaiMyNeural")

    def test_supertonic_is_default_and_edge_requires_explicit_configuration(self) -> None:
        with patch("app.core.config.load_local_environment"), patch.dict(
            os.environ,
            {"TTS_PROVIDER": "supertonic", "SUPERTONIC_VOICE": "F1"},
        ):
            self.assertEqual(config.get_default_tts_voice_identity(), SUPER_F1)
        with patch("app.core.config.load_local_environment"), patch.dict(
            os.environ,
            {"TTS_PROVIDER": "edge", "EDGE_TTS_VOICE": "vi-VN-HoaiMyNeural"},
        ):
            self.assertEqual(config.get_default_tts_voice_identity(), "vi-VN-HoaiMyNeural")


class SupertonicPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_supertonic_uses_local_wav_then_existing_normalize_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "segment.mp3"
            async def call() -> int:
                return await synthesize_segment(
                    "Xin chào thế giới.", destination,
                    voice=SUPER_F1,
                    rate_percent=20,
                    semaphore=asyncio.Semaphore(1),
                )

            def fake_normalize(source: Path, target: Path):
                self.assertEqual(source.name, "segment.original.wav")
                source.write_bytes(b"generated wav fixture")
                target.write_bytes(b"normalized mp3 fixture")
                from app.services.audio_normalization import AudioNormalizationResult

                return AudioNormalizationResult(900, 850, 50, True, None)

            def fake_synthesis(text: str, target: Path, **kwargs) -> None:
                self.assertEqual(text, "Xin chào thế giới.")
                self.assertEqual(kwargs["voice_identity"], SUPER_F1)
                self.assertEqual(kwargs["rate_percent"], 20)
                target.write_bytes(b"wav fixture")

            with patch("app.services.tts.synthesize_supertonic_wav", side_effect=fake_synthesis) as generate, \
                    patch("app.services.tts.normalize_audio_file", side_effect=fake_normalize), \
                    patch("app.services.tts.measured_audio_duration_ms", side_effect=[900, 850]), \
                    patch("app.services.tts.write_normalization_metadata") as write_metadata, \
                    patch("app.services.tts.edge_tts.Communicate", side_effect=AssertionError("Edge must not be selected")):
                result = await call()

            self.assertEqual(result, 850)
            generate.assert_called_once()
            metadata = write_metadata.call_args.args[1]
            self.assertEqual(metadata["provider"], "supertonic")
            self.assertEqual(metadata["model"], "supertonic-3")
            self.assertEqual(metadata["model_revision"], MODEL_REVISION)
            self.assertEqual(metadata["voice_name"], "F1")
            self.assertEqual(metadata["speed"], 1.2)
            self.assertEqual(metadata["language"], "vi")
            self.assertEqual(metadata["final_duration_ms"], 850)
            self.assertEqual(metadata["translation_fingerprint"],
                             translation_fingerprint("Xin chào thế giới.", SUPER_F1, 20))


if __name__ == "__main__":
    unittest.main()
