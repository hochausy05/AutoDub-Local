"""Entry point executed only by the explicitly configured Bandit Python environment."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

from bandit_chunking import select_contributing_chunks


def sha256(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def error_result(path: Path, code: str) -> int:
    path.write_text(json.dumps({"status": "FAILED", "error_code": code}, separators=(",", ":")), encoding="utf-8")
    return 2


def run(request_path: Path) -> int:
    request = json.loads(request_path.read_text(encoding="utf-8"))
    result_path = Path(request["result_manifest"]).resolve()
    output_root = Path(request["output_root"]).resolve()
    torch_module = None
    try:
        repo = Path(request["model_repo"]).resolve()
        checkpoint = Path(request["checkpoint_path"]).resolve()
        source = Path(request["input_wav"]).resolve()
        if not repo.is_dir() or not checkpoint.is_file():
            return error_result(result_path, "SEPARATION_MODEL_MISSING")
        if any(importlib.util.find_spec(name) is None for name in ("torch", "torchaudio", "numpy", "soundfile", "yaml")):
            return error_result(result_path, "SEPARATION_RUNTIME_UNAVAILABLE")
        source_hash, _ = sha256(source)
        if source_hash != request["source_sha256"]:
            return error_result(result_path, "SEPARATION_SOURCE_CHANGED")

        import numpy as np
        import soundfile as sf
        import torch
        torch_module = torch
        import yaml

        if not torch.cuda.is_available():
            return error_result(result_path, "SEPARATION_RUNTIME_UNAVAILABLE")
        torch.compile = lambda module, *args, **kwargs: module  # upstream already requests eager mode on these wrappers
        sys.path.insert(0, str(repo))
        from src.models.bandit.bandit import Bandit
        from src.system.inference_handler import StandardTensorChunkedInferenceHandler

        samples, sample_rate = sf.read(source, dtype="float32", always_2d=True)
        if sample_rate != request["sample_rate"] or sample_rate != 48_000 or samples.shape[1] not in (1, 2):
            return error_result(result_path, "STEM_ALIGNMENT_INVALID")
        if not np.isfinite(samples).all() or samples.shape[0] <= 0:
            return error_result(result_path, "STEM_INVALID")
        config = yaml.safe_load((repo / "configs/models/bandit-mus64.yaml").read_text(encoding="utf-8"))
        model_started = time.perf_counter()
        model = Bandit(fs=sample_rate, stems=["speech", "music", "sfx"], **config["kwargs"])
        model_build_seconds = time.perf_counter() - model_started
        checkpoint_data = torch.load(checkpoint, map_location="cpu", weights_only=False)
        state = checkpoint_data.get("state_dict") if isinstance(checkpoint_data, dict) else None
        if not isinstance(state, dict):
            return error_result(result_path, "SEPARATION_CHECKPOINT_INVALID")
        if any(key.startswith("model.") for key in state):
            state = {key[6:]: value for key, value in state.items() if key.startswith("model.")}
        expected = model.state_dict()
        if set(state) != set(expected):
            return error_result(result_path, "SEPARATION_CHECKPOINT_INVALID")
        try:
            model.load_state_dict(state, strict=True)
        except (RuntimeError, ValueError, TypeError):
            return error_result(result_path, "SEPARATION_CHECKPOINT_INVALID")
        model.eval().to("cuda")
        model_load_seconds = time.perf_counter() - model_started

        chunk_seconds = int(request["chunk_seconds"])
        hop_seconds = int(request["hop_seconds"])
        batch_size = int(request["inference_batch_size"])
        if chunk_seconds != 8 or hop_seconds not in (1, 2, 4) or batch_size not in (1, 2, 4):
            return error_result(result_path, "SEPARATION_CONFIG_INVALID")
        handler = StandardTensorChunkedInferenceHandler(float(chunk_seconds), float(hop_seconds), batch_size,
                                                        sample_rate, pad_mode="reflect")
        source_tensor = torch.from_numpy(samples.T.copy())[None, :, :]
        unfolded, n_samples, padded_samples = handler._pad_and_unfold(source_tensor)
        chunk_count = unfolded.shape[1]
        selection = select_contributing_chunks(
            total_chunks=chunk_count,
            samples=n_samples,
            chunk_samples=handler.chunk_size_samples,
            hop_samples=handler.hop_size_samples,
            front_pad_samples=handler.front_pad_samples,
        )
        inference_indices = selection.inference_indices
        estimates = {name: [] for name in model.stems}
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        inference_started = time.perf_counter()
        with torch.inference_mode():
            for channel in range(source_tensor.shape[1]):
                per_stem = {name: [None] * chunk_count for name in model.stems}
                for group_start in range(0, len(inference_indices), batch_size):
                    group = inference_indices[group_start:group_start + batch_size]
                    chunks = torch.stack([unfolded[channel, index, :] for index in group]).unsqueeze(1).to("cuda")
                    result = model({"mixture": {"audio": chunks}})
                    for name in model.stems:
                        batch_output = result["estimates"][name]["audio"].reshape(
                            len(group), 1, handler.chunk_size_samples).cpu()
                        for local_index, chunk_index in enumerate(group):
                            per_stem[name][chunk_index] = batch_output[local_index:local_index + 1]
                    del result, chunks
                for name in model.stems:
                    zero_chunk = torch.zeros((1, 1, handler.chunk_size_samples), dtype=torch.float32)
                    per_stem[name] = [chunk if chunk is not None else zero_chunk for chunk in per_stem[name]]
                for name in model.stems:
                    estimates[name].append(handler._cat_and_fold(per_stem[name], n_samples, padded_samples)[0, 0].numpy())
        torch.cuda.synchronize()
        inference_seconds = time.perf_counter() - inference_started
        separated = {name: np.stack(channels, axis=1) if len(channels) > 1 else channels[0]
                     for name, channels in estimates.items()}
        background = separated["music"] + separated["sfx"]
        output_names = {"dialogue": separated["speech"], "music": separated["music"],
                        "effects": separated["sfx"], "background": background}
        output_manifest = {}
        output_root.mkdir(parents=True, exist_ok=True)
        for name, audio in output_names.items():
            if audio.shape[0] != n_samples or not np.isfinite(audio).all():
                return error_result(result_path, "STEM_ALIGNMENT_INVALID")
            path = output_root / f"{name}.wav"
            sf.write(path, audio, sample_rate, subtype="PCM_16", format="WAV")
            digest, size = sha256(path)
            verify, sr = sf.read(path, dtype="float32", always_2d=True)
            if sr != sample_rate or verify.shape != (n_samples, samples.shape[1]) or not np.isfinite(verify).all():
                return error_result(result_path, "STEM_INVALID")
            output_manifest[name] = {"path": str(path), "sha256": digest, "file_size": size,
                                     "sample_rate": sr, "sample_count": n_samples,
                                     "channel_count": verify.shape[1], "silent": bool(not np.any(verify))}
        value = {"status": "READY", "source_sha256": source_hash,
                 "audio_stream_identity": request["audio_stream_identity"],
                 "model_commit": request["model_commit"], "checkpoint_sha256": request["checkpoint_sha256"],
                 "runtime_identity": request["runtime_identity"],
                 "torch": torch.__version__, "torchaudio": __import__("torchaudio").__version__,
                 "cuda_runtime": torch.version.cuda, "gpu": torch.cuda.get_device_name(0),
                 "state_key_count": len(expected), "strict_state_dict_load": True,
                 "sample_rate": sample_rate, "sample_count": n_samples,
                 "channel_count": samples.shape[1], "model_build_seconds": model_build_seconds,
                 "model_load_seconds": model_load_seconds,
                 "inference_seconds": inference_seconds, "chunks_per_channel": len(inference_indices),
                 "total_window_count": chunk_count,
                 "omitted_noncontributing_chunks_per_channel": len(selection.omitted_indices),
                 "model_calls_per_channel": math.ceil(len(inference_indices) / batch_size),
                 "inference_batch_size": batch_size,
                 "peak_cuda_allocated_bytes": torch.cuda.max_memory_allocated(),
                 "peak_cuda_reserved_bytes": torch.cuda.max_memory_reserved(),
                 "outputs": output_manifest}
        result_path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        return 0
    except BaseException as exc:
        if torch_module is not None and isinstance(exc, torch_module.cuda.OutOfMemoryError):
            return error_result(result_path, "SEPARATION_CUDA_OOM")
        return error_result(result_path, "SEPARATION_FAILED")


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    return run(Path(sys.argv[1]))


if __name__ == "__main__":
    raise SystemExit(main())
