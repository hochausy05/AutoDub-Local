"""Typed Bandit subprocess contract, identity fingerprint and safe output checks."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import wave

import numpy as np

from app.render_errors import RenderError
from app.render_audio import sha256_file, verify_stem


@dataclass(frozen=True)
class BanditRuntimeConfig:
    python_executable: Path
    model_repo: Path
    model_commit: str
    checkpoint_path: Path
    checkpoint_sha256: str
    worker_script: Path
    runtime_identity: str
    chunk_seconds: int = 8
    hop_seconds: int = 1
    inference_batch_size: int = 1
    sample_rate: int = 48_000
    processor_version: str = "bandit-contributing-windows-batched-overlap-add-v2"


@dataclass(frozen=True)
class SeparationRequest:
    source_audio_path: Path
    source_sha256: str
    audio_stream_identity: str
    sample_rate: int
    sample_count: int
    channel_count: int
    output_root: Path


@dataclass(frozen=True)
class StemArtifact:
    stem: str
    path: Path
    sha256: str
    file_size: int
    sample_rate: int
    sample_count: int
    channel_count: int
    silent: bool


@dataclass(frozen=True)
class SeparationResult:
    cache_fingerprint: str
    source_sha256: str
    audio_stream_identity: str
    model_commit: str
    checkpoint_sha256: str
    runtime_identity: str
    model_load_seconds: float
    inference_seconds: float
    peak_cuda_allocated_bytes: int
    peak_cuda_reserved_bytes: int
    cache_hit: bool
    stems: tuple[StemArtifact, ...]
    output_root: Path


class SeparationError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def separation_fingerprint(request: SeparationRequest, config: BanditRuntimeConfig,
                           runtime_identity: str | None = None) -> str:
    payload = {
        "schema": 1, "source_sha256": request.source_sha256,
        "audio_stream_identity": request.audio_stream_identity,
        "model_commit": config.model_commit, "checkpoint_sha256": config.checkpoint_sha256,
        "runtime_identity": runtime_identity or config.runtime_identity,
        "processor_version": config.processor_version,
        "chunk_seconds": config.chunk_seconds, "hop_seconds": config.hop_seconds,
        "inference_batch_size": config.inference_batch_size, "sample_rate": request.sample_rate,
        "channel_count": request.channel_count, "output_format": "pcm_s16le_48000_source_channels",
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_source(request: SeparationRequest) -> None:
    actual, _ = sha256_file(request.source_audio_path)
    if actual != request.source_sha256:
        raise SeparationError("separation_source_changed")
    try:
        with wave.open(str(request.source_audio_path), "rb") as source:
            if (source.getnchannels() != request.channel_count or source.getframerate() != request.sample_rate
                    or source.getnframes() != request.sample_count or source.getsampwidth() != 2
                    or source.getcomptype() != "NONE" or request.sample_rate != 48_000
                    or request.channel_count not in (1, 2)):
                raise SeparationError("separation_input_invalid")
    except (wave.Error, OSError) as exc:
        raise SeparationError("separation_input_invalid") from exc


def _kill_process_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=10)
    else:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


class BanditSubprocessAdapter:
    """Owns one offline inference child and serializes it with shared GPU workers."""

    def __init__(self, config: BanditRuntimeConfig, *, gpu_lock=None, timeout_seconds: float = 1800):
        self.config = config
        self.gpu_lock = gpu_lock or threading.Lock()
        self.timeout_seconds = timeout_seconds

    def run(self, request: SeparationRequest, *, cancelled=lambda: False) -> SeparationResult:
        config = self.config
        if not config.python_executable.is_file() or not config.worker_script.is_file():
            raise SeparationError("separation_runtime_unavailable")
        if not config.model_repo.is_dir() or not config.checkpoint_path.is_file():
            raise SeparationError("separation_model_missing")
        checkpoint_hash, _ = sha256_file(config.checkpoint_path)
        if checkpoint_hash != config.checkpoint_sha256:
            raise SeparationError("separation_checkpoint_invalid")
        _validate_source(request)
        key = separation_fingerprint(request, config)
        if not self.gpu_lock.acquire(blocking=False):
            raise SeparationError("separation_gpu_busy")
        output_root = None
        created_output = False
        try:
            if cancelled():
                raise SeparationError("job_cancelled")
            request.output_root.mkdir(parents=True, exist_ok=True)
            output_root = request.output_root / key
            if output_root.exists():
                return self._load_cached(request, output_root, key)
            output_root.mkdir()
            created_output = True
            manifest_path = output_root / "separation-result.json"
            request_path = output_root / "worker-request.json"
            request_data = {
                "model_repo": str(config.model_repo.resolve()),
                "checkpoint_path": str(config.checkpoint_path.resolve()),
                "checkpoint_sha256": config.checkpoint_sha256,
                "model_commit": config.model_commit,
                "runtime_identity": config.runtime_identity,
                "input_wav": str(request.source_audio_path.resolve()),
                "source_sha256": request.source_sha256,
                "audio_stream_identity": request.audio_stream_identity,
                "sample_rate": request.sample_rate, "sample_count": request.sample_count,
                "channel_count": request.channel_count, "output_root": str(output_root.resolve()),
                "result_manifest": str(manifest_path.resolve()),
                "chunk_seconds": config.chunk_seconds, "hop_seconds": config.hop_seconds,
                "inference_batch_size": config.inference_batch_size,
            }
            request_path.write_text(json.dumps(request_data, sort_keys=True), encoding="utf-8")
            child_env = os.environ.copy()
            child_env.update({"PYTHONNOUSERSITE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
            process = subprocess.Popen([str(config.python_executable), str(config.worker_script), str(request_path)],
                                       cwd=str(config.model_repo), env=child_env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=creationflags, shell=False)
            deadline = time.monotonic() + self.timeout_seconds
            while process.poll() is None:
                if cancelled():
                    _kill_process_tree(process)
                    raise SeparationError("job_cancelled")
                if time.monotonic() >= deadline:
                    _kill_process_tree(process)
                    raise SeparationError("separation_timeout")
                time.sleep(0.05)
            if not manifest_path.is_file():
                raise SeparationError("separation_failed")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if process.returncode != 0 or manifest.get("status") != "READY":
                raise SeparationError(str(manifest.get("error_code") or "separation_failed").lower())
            expected = {"dialogue", "music", "effects", "background"}
            if set(manifest.get("outputs", {})) != expected:
                raise SeparationError("separation_stem_invalid")
            stems = []
            for name in sorted(expected):
                info = manifest["outputs"][name]
                path = Path(info["path"]).resolve()
                if path.parent != output_root.resolve():
                    raise SeparationError("separation_output_path_invalid")
                verified = verify_stem(path, info["sha256"], request.sample_count, request.channel_count)
                if (info.get("file_size") != verified["file_size"] or info.get("sample_rate") != request.sample_rate
                        or info.get("sample_count") != request.sample_count or info.get("channel_count") != request.channel_count):
                    raise SeparationError("separation_stem_invalid")
                stems.append(StemArtifact(name, path, verified["sha256"], verified["file_size"],
                                          request.sample_rate, request.sample_count, request.channel_count,
                                          verified["silent"]))
            request_path.unlink(missing_ok=True)
            if (manifest.get("source_sha256") != request.source_sha256
                    or manifest.get("audio_stream_identity") != request.audio_stream_identity
                    or manifest.get("model_commit") != config.model_commit
                    or manifest.get("checkpoint_sha256") != config.checkpoint_sha256
                    or manifest.get("runtime_identity") != config.runtime_identity):
                raise SeparationError("separation_result_identity_invalid")
            return SeparationResult(key, request.source_sha256, request.audio_stream_identity,
                                    config.model_commit, config.checkpoint_sha256, config.runtime_identity,
                                    float(manifest["model_load_seconds"]), float(manifest["inference_seconds"]),
                                    int(manifest["peak_cuda_allocated_bytes"]), int(manifest["peak_cuda_reserved_bytes"]),
                                    False, tuple(stems), output_root)
        except SeparationError:
            if output_root and created_output:
                shutil.rmtree(output_root, ignore_errors=True)
            raise
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            if output_root and created_output:
                shutil.rmtree(output_root, ignore_errors=True)
            raise SeparationError("separation_failed") from exc
        finally:
            self.gpu_lock.release()

    def _load_cached(self, request: SeparationRequest, output_root: Path, key: str) -> SeparationResult:
        manifest_path = output_root / "separation-result.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("status") != "READY" or manifest.get("source_sha256") != request.source_sha256
                    or manifest.get("audio_stream_identity") != request.audio_stream_identity
                    or manifest.get("model_commit") != self.config.model_commit
                    or manifest.get("checkpoint_sha256") != self.config.checkpoint_sha256
                    or manifest.get("runtime_identity") != self.config.runtime_identity):
                raise SeparationError("separation_cache_corrupt")
            expected = {"dialogue", "music", "effects", "background"}
            if set(manifest.get("outputs", {})) != expected:
                raise SeparationError("separation_cache_corrupt")
            stems = []
            for name in sorted(expected):
                info = manifest["outputs"][name]
                path = Path(info["path"]).resolve()
                if path.parent != output_root.resolve():
                    raise SeparationError("separation_cache_corrupt")
                verified = verify_stem(path, info["sha256"], request.sample_count, request.channel_count)
                if verified["file_size"] != info["file_size"]:
                    raise SeparationError("separation_cache_corrupt")
                stems.append(StemArtifact(name, path, verified["sha256"], verified["file_size"],
                                          request.sample_rate, request.sample_count, request.channel_count,
                                          verified["silent"]))
            return SeparationResult(key, request.source_sha256, request.audio_stream_identity,
                                    self.config.model_commit, self.config.checkpoint_sha256,
                                    self.config.runtime_identity, float(manifest["model_load_seconds"]),
                                    float(manifest["inference_seconds"]), int(manifest["peak_cuda_allocated_bytes"]),
                                    int(manifest["peak_cuda_reserved_bytes"]), True, tuple(stems), output_root)
        except SeparationError:
            raise
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise SeparationError("separation_cache_corrupt") from exc
