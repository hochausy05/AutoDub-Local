from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
import wave
from unittest.mock import patch

from app.separation import (BanditRuntimeConfig, BanditSubprocessAdapter, SeparationError,
                            SeparationRequest, separation_fingerprint)


def make_audio(path: Path, sample_count: int = 48_000) -> str:
    values = bytearray()
    for index in range(sample_count):
        sample = int(4500 * __import__("math").sin(2 * __import__("math").pi * 220 * index / 48_000))
        values.extend(sample.to_bytes(2, "little", signed=True))
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 48_000, sample_count, "NONE", "not compressed"))
        output.writeframes(values)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SeparationContractTests(unittest.TestCase):
    def test_separation_fingerprint_uses_source_audio_and_runtime_not_sync_plan(self):
        with tempfile.TemporaryDirectory(prefix="separation-fingerprint-") as temporary:
            source = Path(temporary) / "source.wav"
            digest = make_audio(source)
            request = SeparationRequest(source, digest, "audio-stream:eng:1", 48_000, 48_000, 1, Path(temporary))
            config = BanditRuntimeConfig(Path("python.exe"), Path("model"), "commit", Path("checkpoint"),
                                         "a" * 64, Path("worker.py"), "python3.11.9|torch2.0.0+cu118|cuda11.8")
            first = separation_fingerprint(request, config)
            self.assertEqual(first, separation_fingerprint(request, config))
            changed_source = SeparationRequest(source, "b" * 64, request.audio_stream_identity,
                                               48_000, 48_000, 1, Path(temporary))
            changed_stream = SeparationRequest(source, digest, "audio-stream:eng:2", 48_000, 48_000, 1,
                                               Path(temporary))
            self.assertNotEqual(first, separation_fingerprint(changed_source, config))
            self.assertNotEqual(first, separation_fingerprint(changed_stream, config))
            self.assertNotEqual(first, separation_fingerprint(request, __import__("dataclasses").replace(
                config, processor_version="chunk-policy-v2")))

    def test_missing_runtime_model_checkpoint_and_changed_source_have_stable_errors(self):
        with tempfile.TemporaryDirectory(prefix="separation-errors-") as temporary:
            root = Path(temporary)
            source = root / "source.wav"
            digest = make_audio(source)
            request = SeparationRequest(source, digest, "audio-stream-0", 48_000, 48_000, 1,
                                        root / "cache")
            missing = BanditRuntimeConfig(root / "missing-python.exe", root / "missing-model", "commit",
                                          root / "missing-checkpoint", "a" * 64, root / "missing-worker.py",
                                          "runtime")
            with self.assertRaisesRegex(SeparationError, "separation_runtime_unavailable"):
                BanditSubprocessAdapter(missing).run(request)

            python, worker, repo = root / "python.exe", root / "worker.py", root / "model"
            python.touch(); worker.touch(); repo.mkdir()
            no_checkpoint = __import__("dataclasses").replace(
                missing, python_executable=python, worker_script=worker, model_repo=repo)
            with self.assertRaisesRegex(SeparationError, "separation_model_missing"):
                BanditSubprocessAdapter(no_checkpoint).run(request)

            checkpoint = root / "checkpoint.ckpt"
            checkpoint.write_bytes(b"synthetic checkpoint identity")
            wrong_hash = __import__("dataclasses").replace(
                no_checkpoint, checkpoint_path=checkpoint, checkpoint_sha256="b" * 64)
            with self.assertRaisesRegex(SeparationError, "separation_checkpoint_invalid"):
                BanditSubprocessAdapter(wrong_hash).run(request)

            valid_identity = __import__("dataclasses").replace(
                wrong_hash, checkpoint_sha256=hashlib.sha256(checkpoint.read_bytes()).hexdigest())
            source.write_bytes(source.read_bytes() + b"changed")
            with self.assertRaisesRegex(SeparationError, "separation_source_changed"):
                BanditSubprocessAdapter(valid_identity).run(request)


@unittest.skipUnless(os.environ.get("AUTODUB_BANDIT_REAL_TESTS") == "1",
                     "set AUTODUB_BANDIT_REAL_TESTS=1 and provide the separate D: qualification runtime")
class BanditWindowsRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = Path(os.environ["AUTODUB_BANDIT_REPO"])
        cls.python = Path(os.environ["AUTODUB_BANDIT_PYTHON"])
        cls.checkpoint = Path(os.environ["AUTODUB_BANDIT_CHECKPOINT"])
        cls.worker = Path(__file__).resolve().parents[1] / "app" / "bandit_worker.py"
        if not all(path.exists() for path in (cls.repo, cls.python, cls.checkpoint, cls.worker)):
            raise unittest.SkipTest("separate Bandit qualification runtime or Mandarin checkpoint is unavailable")
        cls.checkpoint_sha = hashlib.sha256(cls.checkpoint.read_bytes()).hexdigest()
        cls.runtime_identity = "python3.11.9|torch2.0.0+cu118|torchaudio2.0.1+cu118|cuda11.8"

    def _request(self, root: Path):
        source = root / "synthetic-source.wav"
        digest = make_audio(source)
        request = SeparationRequest(source, digest, "fixture-audio-stream-0", 48_000, 48_000, 1,
                                    root / "separation-cache")
        config = BanditRuntimeConfig(self.python, self.repo, "d5563d9031e95fdaa3e5a73d5020b9a0df61adb6",
                                     self.checkpoint, self.checkpoint_sha, self.worker,
                                     self.runtime_identity, 8, 1, 1)
        return request, config

    def test_real_worker_inference_artifact_verification_and_cache_replay(self):
        with tempfile.TemporaryDirectory(prefix="bandit-adapter-runtime-") as temporary:
            request, config = self._request(Path(temporary))
            adapter = BanditSubprocessAdapter(config, timeout_seconds=180)
            first = adapter.run(request)
            self.assertFalse(first.cache_hit)
            self.assertEqual({item.stem for item in first.stems}, {"dialogue", "music", "effects", "background"})
            self.assertTrue(all(item.path.is_file() and len(item.sha256) == 64 for item in first.stems))
            self.assertTrue(all(item.sample_rate == 48_000 and item.sample_count == 48_000
                                and item.channel_count == 1 for item in first.stems))
            second = adapter.run(request)
            self.assertTrue(second.cache_hit)
            self.assertEqual(first.cache_fingerprint, second.cache_fingerprint)
            self.assertEqual([(item.stem, item.sha256) for item in first.stems],
                             [(item.stem, item.sha256) for item in second.stems])

    def test_real_worker_process_tree_cancel_and_partial_output_cleanup(self):
        with tempfile.TemporaryDirectory(prefix="bandit-adapter-cancel-") as temporary:
            request, config = self._request(Path(temporary))
            adapter = BanditSubprocessAdapter(config, timeout_seconds=90)
            launched = []
            real_popen = __import__("subprocess").Popen

            def capture(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                command = args[0] if args else kwargs.get("args")
                if command and Path(str(command[0])).resolve() == config.python_executable.resolve():
                    launched.append(process)
                return process

            started = time.monotonic()
            with patch("app.separation.subprocess.Popen", side_effect=capture):
                with self.assertRaisesRegex(SeparationError, "job_cancelled"):
                    adapter.run(request, cancelled=lambda: bool(launched) and time.monotonic() - started > 4.0)
            self.assertEqual(len(launched), 1)
            self.assertIsNotNone(launched[0].poll(), "child process tree must be stopped on cancellation")
            self.assertFalse(list(request.output_root.glob("*/separation-result.json")))


if __name__ == "__main__":
    unittest.main()
