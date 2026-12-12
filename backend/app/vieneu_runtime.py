"""AutoDub's stdlib-only client for the separately installed VieNeu SDK."""
from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
import threading
import time
from typing import Callable, TypedDict
import uuid

from app.vieneu_worker import WorkerError, resources


class TTSError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class InputUnit(TypedDict):
    id: str
    text: str


def batch_outputs(value: dict, units: list[InputUnit]) -> list[dict]:
    outputs = value.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != len(units):
        raise TTSError("tts_batch_mapping_invalid")
    for output, unit in zip(outputs, units, strict=True):
        if (not isinstance(output, dict) or output.get("id") != unit["id"]
                or set(output) not in ({"id"}, {"id", "error"})
                or output.get("error", "tts_waveform_invalid") != "tts_waveform_invalid"):
            raise TTSError("tts_batch_mapping_invalid")
    return outputs


class VieNeuRuntime:
    def __init__(self, scratch: Path, cancelled: Callable[[], bool]):
        self.scratch = scratch
        self.cancelled = cancelled
        self.process = None
        self.owned_job = None
        self.reader = None
        self.responses = SimpleQueue()
        self.inference_calls = 0
        self.peak_torch_bytes = 0
        self.phase = None

    def start(self, mode: str) -> dict:
        if self.cancelled():
            raise TTSError("job_cancelled")
        python = os.environ.get("AUTODUB_VIENEU_PYTHON")
        cache = os.environ.get("AUTODUB_VIENEU_CACHE")
        if not python or not Path(python).is_absolute() or not Path(python).is_file():
            raise TTSError("tts_python_unavailable")
        if not cache or not Path(cache).is_absolute() or not Path(cache).is_dir():
            raise TTSError("tts_model_cache_unavailable")
        try:
            resources(Path(cache))
        except (OSError, WorkerError) as exc:
            raise TTSError("tts_model_files_missing") from exc
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env.update(HF_HOME=cache, HF_HUB_CACHE=str(Path(cache) / "hub"),
                   HF_MODULES_CACHE=str(self.scratch / "modules"), HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        if os.name == "nt":
            from app.windows_job import OwnedWindowsJob

            name = "Local\\AutoDub-VieNeu-" + uuid.uuid4().hex
            try:
                self.owned_job = OwnedWindowsJob(name)
            except OSError as exc:
                raise TTSError("tts_runtime_ownership_failed") from exc
            env["AUTODUB_VIENEU_JOB"] = name
        try:
            self.process = subprocess.Popen(
                [python, str(Path(__file__).with_name("vieneu_worker.py")), mode],
                cwd=self.scratch, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise TTSError("tts_python_start_failed") from exc
        self.reader = threading.Thread(target=self._read_responses, daemon=True)
        self.reader.start()
        return self._receive(120 if mode == "probe" else 240)

    def _read_responses(self):
        try:
            for line in self.process.stdout:
                if line.startswith(b"AUTODUB1 "):
                    self.responses.put(json.loads(line.removeprefix(b"AUTODUB1 ")))
        except (OSError, ValueError):
            pass
        finally:
            self.responses.put(None)

    def _receive(self, timeout: int) -> dict:
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if self.cancelled():
                raise TTSError("job_cancelled")
            try:
                value = self.responses.get(timeout=0.1)
            except Empty:
                continue
            if not isinstance(value, dict):
                raise TTSError("tts_runtime_exited")
            if "error" in value:
                raise TTSError(value["error"])
            if "phase" in value:
                self.phase = value["phase"]
                continue
            return value
        raise TTSError("tts_runtime_timeout")

    def synthesize(self, texts: list[str], voice: str, batch_size: int) -> list[Path | TTSError]:
        units: list[InputUnit] = [{"id": uuid.uuid4().hex, "text": text} for text in texts]
        request = {"units": units, "voice": voice, "batch_size": batch_size}
        try:
            self.process.stdin.write(json.dumps(request, ensure_ascii=True).encode("ascii") + b"\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise TTSError("tts_runtime_exited") from exc
        self.inference_calls += 1
        response = self._receive(300)
        outputs = batch_outputs(response, units)
        peak = response.get("peak_torch_bytes")
        if type(peak) is int and peak > self.peak_torch_bytes:
            self.peak_torch_bytes = peak
        return [TTSError(item["error"]) if "error" in item else self.scratch / (item["id"] + ".wav")
                for item in outputs]

    def close(self):
        if self.owned_job is not None:
            self.owned_job.close()
        if self.process is None:
            return
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join()
        self.process.stdout.close()
