"""Private stdin/stdout worker. Run using the separately installed VieNeu Python."""
import importlib.metadata
import json
import os
from pathlib import Path
import queue
import sys
import threading
import wave


SDK_VERSION = "3.8.7"
DEFAULT_VOICE = "Hải Đăng"
MODEL_REVISION = "b5daee790bf7f94da74232259b4d8388dd2b80a7"
TOKENIZER_REVISION = "6aa02b01e445cc585582cf0ba480bc3ea6c8dd68"
MODEL_FILES = (
    "config.json", "speaker_encoder.onnx", "denoiser.onnx", "update/config.json",
    "update/model.safetensors", "update/tokenizer.json", "update/tokenizer_config.json",
    "update/special_tokens_map.json",
)
TOKENIZER_FILES = (
    "config.json", "model-00001-of-00001.safetensors", "model.safetensors.index.json",
    "configuration_moss_audio_tokenizer.py", "modeling_moss_audio_tokenizer.py",
)


class WorkerError(Exception):
    pass


def resources(cache):
    hub = cache / "hub"
    model = hub / "models--pnnbao-ump--VieNeu-TTS-v3-Turbo" / "snapshots" / MODEL_REVISION
    tokenizer = hub / "models--OpenMOSS-Team--MOSS-Audio-Tokenizer-Nano" / "snapshots" / TOKENIZER_REVISION
    for folder, files in ((model, MODEL_FILES), (tokenizer, TOKENIZER_FILES)):
        if any(not (folder / name).is_file() or not (folder / name).stat().st_size for name in files):
            raise WorkerError("tts_model_files_missing")
    return model, tokenizer


def inspect(cache):
    import hashlib

    model, tokenizer = resources(cache)
    try:
        sdk_version = importlib.metadata.version("vieneu")
        if sdk_version != SDK_VERSION:
            raise WorkerError("tts_sdk_version_unsupported")
        import torch
        from vieneu.v3turbo import V3TurboVieNeuTTS
    except ImportError as exc:
        raise WorkerError("tts_dependency_missing") from exc
    except importlib.metadata.PackageNotFoundError as exc:
        raise WorkerError("tts_dependency_missing") from exc
    if not torch.cuda.is_available():
        raise WorkerError("tts_cuda_unavailable")
    try:
        torch.empty(1, device="cuda")
    except RuntimeError as exc:
        raise WorkerError("tts_cuda_unavailable") from exc
    catalog = V3TurboVieNeuTTS.__new__(V3TurboVieNeuTTS)
    catalog.default_style = "tu_nhien"
    catalog._preset_voices = {}
    catalog._voice_aliases = {}
    catalog._default_voice = None
    catalog._load_v3_voices()
    catalog._load_repo_voices(str(model))
    presets = catalog.list_preset_voices()
    if DEFAULT_VOICE not in {voice for _, voice in presets}:
        raise WorkerError("tts_voice_catalog_invalid")
    voice_file = Path(sys.modules[V3TurboVieNeuTTS.__module__].__file__).parent / "assets/voices_v3_turbo.json"
    digest = hashlib.sha256(voice_file.read_bytes())
    override = model / "voices_v3_turbo.json"
    if override.is_file():
        digest.update(override.read_bytes())
    return {
        "ready": True, "model": "v3 Turbo", "device": "cuda", "cuda": True, "sample_rate": 48000,
        "voices": [{"id": voice, "label": label} for label, voice in presets],
        "default_voice": DEFAULT_VOICE,
        "identity": {
            "sdk": sdk_version, "torch": torch.__version__, "cuda": torch.version.cuda,
            "gpu": torch.cuda.get_device_name(), "model_revision": MODEL_REVISION,
            "tokenizer_revision": TOKENIZER_REVISION, "preset_sha256": digest.hexdigest(),
        },
    }, model, tokenizer


def infer(engine, request):
    import numpy as np
    import torch

    entries = request["units"]
    size = request["batch_size"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16 or type(size) is not int or not 1 <= size <= 16:
        raise WorkerError("tts_ipc_invalid")
    ids = [entry["id"] for entry in entries]
    if len(set(ids)) != len(ids) or any(not isinstance(i, str) or not i.isascii() or len(i) != 32 or
                                       any(c not in "0123456789abcdef" for c in i) for i in ids):
        raise WorkerError("tts_ipc_invalid")
    texts = [entry["text"] for entry in entries]
    if any(not isinstance(t, str) or not t.strip() for t in texts):
        raise WorkerError("tts_ipc_invalid")
    voice = request["voice"]
    if engine.resolve_voice_name(voice) != voice:
        raise WorkerError("tts_voice_unavailable")
    try:
        audio = engine.infer_batch(texts, voice=voice, batch_size=size)
    except torch.cuda.OutOfMemoryError:
        audio = None
    if audio is None:
        import gc
        gc.collect()
        torch.cuda.empty_cache()
        raise WorkerError("tts_cuda_oom")
    if not isinstance(audio, list) or len(audio) != len(ids):
        raise WorkerError("tts_batch_mapping_invalid")
    results = []
    for item_id, waveform in zip(ids, audio, strict=True):
        if not isinstance(waveform, np.ndarray) or waveform.ndim != 1 or not waveform.size or not np.isfinite(waveform).all():
            results.append({"id": item_id, "error": "tts_waveform_invalid"})
            continue
        pcm = np.rint(np.clip(waveform, -1, 32767 / 32768) * 32768).astype("<i2")
        with wave.open(item_id + ".wav", "wb") as output:
            output.setparams((1, 2, engine.sample_rate, 0, "NONE", "not compressed"))
            output.writeframes(pcm.tobytes())
        results.append({"id": item_id})
    return {"outputs": results, "peak_torch_bytes": torch.cuda.max_memory_reserved()}


def main():
    # Keep SDK diagnostics (including text) away from the IPC stream and backend logs.
    protocol = sys.stdout.buffer
    sys.stdout = sys.stderr

    def send(value):
        protocol.write(b"AUTODUB1 " + json.dumps(value, ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n")
        protocol.flush()

    def block_network(event, _args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            raise RuntimeError("offline")

    sys.addaudithook(block_network)
    commands = queue.SimpleQueue()

    def read_commands():
        for line in sys.stdin.buffer:
            commands.put(line)
        # The owning backend has gone away, including during inference.
        os._exit(0)

    try:
        if os.name == "nt":
            from windows_job import join_owned_job

            try:
                join_owned_job(os.environ["AUTODUB_VIENEU_JOB"])
            except (KeyError, OSError) as exc:
                raise WorkerError("tts_runtime_ownership_failed") from exc
        send({"phase": "checking_resources"})
        status, model, tokenizer = inspect(Path(os.environ["HF_HOME"]))
        if sys.argv[1] == "probe":
            send(status)
            return
        # The two local snapshots are pinned above. The MOSS snapshot ships its own model class.
        os.environ["VIENEU_TRUST_REMOTE_CODE"] = "1"
        send({"phase": "loading_model"})
        from vieneu import Vieneu
        engine = Vieneu(mode="v3turbo", backbone_repo=str(model), moss_tokenizer=str(tokenizer),
                        device="cuda", backend="pytorch", max_batch_size=16)
        if engine.sample_rate != 48000 or engine.engine.device.type != "cuda":
            raise WorkerError("tts_engine_contract_invalid")
        infer_chunks = engine._infer_chunks

        def verify_chunks(chunks, *args, **kwargs):
            waves = infer_chunks(chunks, *args, **kwargs)
            if len(waves) != len(chunks) or any(wave is None or not wave.size for wave in waves):
                raise WorkerError("tts_batch_mapping_invalid")
            return waves

        engine._infer_chunks = verify_chunks
        threading.Thread(target=read_commands, daemon=True).start()
        send(status)
        while True:
            try:
                send(infer(engine, json.loads(commands.get())))
            except WorkerError as exc:
                send({"error": str(exc)})
            except Exception:
                send({"error": "tts_inference_failed"})
    except WorkerError as exc:
        send({"error": str(exc)})
    except ImportError:
        send({"error": "tts_dependency_missing"})
    except Exception:
        send({"error": "tts_runtime_start_failed"})


if __name__ == "__main__":
    main()
