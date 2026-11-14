"""Deterministic adaptive pacing and Edge-TTS service unit tests."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import shutil
import uuid
import os
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch, AsyncMock
from contextlib import ExitStack

import aiohttp
from edge_tts.exceptions import NoAudioReceived
from app.services import tts as service
from app.core.config import get_edge_tts_concurrency, get_edge_tts_request_interval_seconds

from app.services.tts import (
    TTSError,
    adaptive_rate_percent,
    measured_audio_duration_ms,
    synthesize_segment,
)
from app.services.audio_normalization import AudioNormalizationResult
from app.services.audio_normalization import measured_audio_duration_ms as measure_audio_file
from app.services.audio_normalization import read_normalization_metadata
from test_audio_normalization import make_mp3


def _fake_normalizer(source: Path, destination: Path) -> AudioNormalizationResult:
    shutil.copy2(source, destination)
    return AudioNormalizationResult(1_742, 1_742, 0, False, "Fixture has no trailing silence.")


def _copy_fake_normalizer(duration_ms: int):
    def normalize(source: Path, destination: Path) -> AudioNormalizationResult:
        shutil.copy2(source, destination)
        return AudioNormalizationResult(duration_ms, duration_ms, 0, False, "Fixture has no trailing silence.")
    return normalize


class AdaptivePacingTests(unittest.TestCase):
    def test_thresholds_are_strict_and_checked_descending(self) -> None:
        self.assertEqual(adaptive_rate_percent("一 二 三 四 五 六 七", Decimal("2")), 6)  # 3.5
        self.assertEqual(adaptive_rate_percent("一 二 三 四 五 六 七", Decimal("1.65")), 20)
        self.assertEqual(adaptive_rate_percent("一 二 三 四 五 六 七 八", Decimal("2")), 12)  # 4.0
        self.assertEqual(adaptive_rate_percent("一 二 三 四 五 六", Decimal("2")), 6)  # 3.0
        self.assertEqual(adaptive_rate_percent("一 二 三 四 五", Decimal("2")), 0)  # 2.5
        self.assertEqual(adaptive_rate_percent("一 二 一 二 一 二 一 二 四", Decimal("2")), 20)  # 4.5 cap

    def test_exact_thresholds_do_not_increase_rate(self) -> None:
        self.assertEqual(adaptive_rate_percent(" ".join("a" for _ in range(21)), Decimal("5")), 12)
        self.assertEqual(adaptive_rate_percent("a b c d e f g", Decimal("2")), 6)
        self.assertEqual(adaptive_rate_percent(" ".join("a" for _ in range(14)), Decimal("5")), 0)

    def test_unicode_whitespace_tokens_and_invalid_input(self) -> None:
        self.assertEqual(adaptive_rate_percent("  Xin  chào, thế giới!  ", Decimal("0.9")), 20)
        for duration in (0, -1, float("nan"), float("inf")):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                adaptive_rate_percent("Xin chào", duration)
        with self.assertRaises(ValueError):
            adaptive_rate_percent(" \n ", 1)


class EdgeTtsServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Pacing itself is covered with a virtual monotonic clock below.
        gate = patch("app.services.tts._wait_for_request_slot", new_callable=AsyncMock)
        gate.start()
        self.addCleanup(gate.stop)

    async def test_synthesized_audio_is_normalized_and_raw_media_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            fixture = root / "provider-output.mp3"
            destination = root / "segment.mp3"
            make_mp3(fixture, [("speech", 0.3), ("silence", 1.0)])
            original = fixture.read_bytes()

            class Communicate:
                def __init__(self, text: str, voice: str, **kwargs) -> None:
                    self.text, self.voice, self.rate = text, voice, kwargs["rate"]

                async def save(self, target: str) -> None:
                    shutil.copy2(fixture, target)

            duration_ms = await synthesize_segment(
                "Xin chào", destination, voice="vi-VN-HoaiMyNeural", rate_percent=20,
                semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
            )
            raw_path = root / "segment.original.mp3"
            metadata = read_normalization_metadata(destination)
            self.assertEqual(raw_path.read_bytes(), original)
            self.assertLess(duration_ms, measure_audio_file(raw_path))
            self.assertEqual(measure_audio_file(destination), duration_ms)
            self.assertEqual(metadata["original_duration_ms"], measure_audio_file(raw_path))
            self.assertEqual(metadata["final_duration_ms"], duration_ms)
            self.assertEqual(metadata["rate_percent"], 20)
            self.assertEqual(len(str(metadata["translation_fingerprint"])), 64)

    async def test_transient_failure_retries_once_then_succeeds_without_changing_text(self) -> None:
        attempts = 0
        sleeps: list[float] = []
        settings: list[tuple[str, str, str]] = []
        original_text = "Xin chào, Việt Nam!"

        class Communicate:
            def __init__(self, text: str, voice: str, **kwargs) -> None:
                self.text = text
                self.voice = voice
                self.kwargs = kwargs
                settings.append((text, voice, kwargs["rate"]))

            async def save(self, destination: str) -> None:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise aiohttp.ClientConnectionError("transient")
                Path(destination).write_bytes(b"mocked-audio")

        async def no_sleep(delay: float) -> None:
            sleeps.append(delay)

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "app.services.tts.measured_audio_duration_ms", return_value=1742
        ), patch("app.services.tts.normalize_audio_file", side_effect=_fake_normalizer):
            destination = Path(temp_dir) / "segment.mp3"
            duration = await synthesize_segment(
                original_text,
                destination,
                voice="vi-VN-HoaiMyNeural",
                rate_percent=12,
                semaphore=asyncio.Semaphore(1),
                communicate_factory=Communicate,
                retry_sleep=no_sleep,
            )
            self.assertEqual(duration, 1742)
            self.assertEqual(attempts, 2)
            self.assertEqual(sleeps, [3.0])
            self.assertEqual(settings, [
                (original_text, "vi-VN-HoaiMyNeural", "+12%"),
                (original_text, "vi-VN-HoaiMyNeural", "+12%"),
            ])
            self.assertTrue(destination.is_file())

    async def test_no_audio_received_retries_and_can_succeed(self) -> None:
        attempts = 0
        request_attempts: list[int] = []
        sleeps: list[float] = []

        class Communicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def save(self, destination: str) -> None:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise NoAudioReceived("no provider audio")
                Path(destination).write_bytes(b"mocked-audio")

        async def no_sleep(delay: float) -> None:
            sleeps.append(delay)

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "app.services.tts.measured_audio_duration_ms", return_value=900
        ), patch("app.services.tts.normalize_audio_file", side_effect=_copy_fake_normalizer(900)):
            duration = await synthesize_segment(
                "Xin chào", Path(temp_dir) / "segment.mp3", voice="vi-VN-HoaiMyNeural",
                rate_percent=22, semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
                retry_sleep=no_sleep, segment_id=uuid.UUID(int=1), artifact_id=uuid.UUID(int=2),
                attempt_callback=request_attempts.append,
            )

        self.assertEqual(duration, 900)
        self.assertEqual(attempts, 2)
        self.assertEqual(request_attempts, [1, 2])
        self.assertEqual(sleeps, [3.0])

    async def test_repeated_no_audio_received_stops_at_four_requests(self) -> None:
        attempts = 0
        request_attempts: list[int] = []
        sleeps: list[float] = []

        class Communicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def save(self, _destination: str) -> None:
                nonlocal attempts
                attempts += 1
                raise NoAudioReceived("no provider audio")

        async def no_sleep(delay: float) -> None:
            sleeps.append(delay)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(TTSError):
                await synthesize_segment(
                    "Xin chào", Path(temp_dir) / "segment.mp3", voice="vi-VN-HoaiMyNeural",
                    rate_percent=35, semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
                    retry_sleep=no_sleep, segment_id=uuid.UUID(int=3), artifact_id=uuid.UUID(int=4),
                    attempt_callback=request_attempts.append,
                )

        self.assertEqual(attempts, 4)
        self.assertEqual(request_attempts, [1, 2, 3, 4])
        self.assertEqual(sleeps, [3.0, 6.0, 12.0])

    async def test_permanent_failure_is_not_retried(self) -> None:
        for provider_error in (
            ValueError("invalid voice configuration"),
            aiohttp.InvalidURL("invalid provider configuration"),
            PermissionError("filesystem failure"),
            aiohttp.ClientResponseError(request_info=None, history=(), status=403),
        ):
            attempts = 0

            class Communicate:
                def __init__(self, *_args, **_kwargs) -> None:
                    pass

                async def save(self, _destination: str) -> None:
                    nonlocal attempts
                    attempts += 1
                    raise provider_error

            with self.subTest(error=type(provider_error).__name__), tempfile.TemporaryDirectory() as temp_dir:
                with self.assertRaises(TTSError):
                    await synthesize_segment(
                        "Xin chào", Path(temp_dir) / "bad.mp3", voice="vi-VN-HoaiMyNeural",
                        rate_percent=0, semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
                    )
            self.assertEqual(attempts, 1)

    async def test_media_failures_do_not_repeat_synthesis(self):
        for phase, error in (("normalize_audio_file", TimeoutError("local media timeout")),
                             ("normalize_audio_file", PermissionError("local write failure")),
                             ("measured_audio_duration_ms", TTSError("invalid audio"))):
            calls = []
            class Fake:
                def __init__(self, *args, **kwargs):
                    pass
                async def save(self, path):
                    calls.append(path)
                    Path(path).write_bytes(b"audio")
            with self.subTest(phase=phase, error=type(error).__name__), tempfile.TemporaryDirectory() as directory, \
                 patch.object(service, "measured_audio_duration_ms", return_value=900), \
                 patch.object(service, phase, side_effect=error):
                destination = Path(directory) / "test.mp3"
                with self.assertRaises(TTSError):
                    await synthesize_segment("unchanged text", destination, voice="vi-VN-HoaiMyNeural",
                        rate_percent=20, semaphore=asyncio.Semaphore(1), communicate_factory=Fake)
                self.assertEqual(len(calls), 1)
                self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_timeout_cancels_and_drains_each_save_before_retry(self):
        active = attempts = cancelled = 0
        class Fake:
            def __init__(self, *args, **kwargs):
                pass
            async def save(self, path):
                nonlocal active, attempts, cancelled
                attempts += 1
                active += 1
                try:
                    await asyncio.Future()
                finally:
                    active -= 1
                    cancelled += 1
        async def no_sleep(_):
            self.assertEqual(active, 0)
        with tempfile.TemporaryDirectory() as directory, patch.object(service, "SYNTHESIS_TIMEOUT_SECONDS", 0.001):
            with self.assertRaises(TTSError):
                await synthesize_segment("test", Path(directory) / "test.mp3", voice="vi-VN-HoaiMyNeural",
                    rate_percent=0, semaphore=asyncio.Semaphore(1), communicate_factory=Fake, retry_sleep=no_sleep)
        self.assertEqual((attempts, cancelled, active), (4, 4, 0))

    async def test_cancellation_releases_semaphore_and_drains_provider(self):
        entered = asyncio.Event()
        exited = []
        class Fake:
            def __init__(self, *args, **kwargs):
                pass
            async def save(self, path):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    exited.append(True)
        semaphore = asyncio.Semaphore(1)
        with tempfile.TemporaryDirectory() as directory:
            task = asyncio.create_task(synthesize_segment("test", Path(directory) / "test.mp3",
                voice="vi-VN-HoaiMyNeural", rate_percent=0, semaphore=semaphore, communicate_factory=Fake))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            async with asyncio.timeout(0.1):
                await semaphore.acquire()
            semaphore.release()
        self.assertEqual(exited, [True])
        self.assertTrue(task.done())

    async def test_failed_attempt_logs_only_safe_exception_metadata(self) -> None:
        class Communicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def save(self, _destination: str) -> None:
                raise ValueError("API_KEY=private-provider-detail")

        with tempfile.TemporaryDirectory() as temp_dir, self.assertLogs(
            "autodub.tts", level="WARNING"
        ) as captured:
            with self.assertRaises(TTSError):
                await synthesize_segment(
                    "Xin chào", Path(temp_dir) / "bad.mp3", voice="vi-VN-HoaiMyNeural",
                    rate_percent=0, semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
                    segment_id=uuid.UUID(int=5), artifact_id=uuid.UUID(int=6),
                )

        output = "\n".join(captured.output)
        self.assertIn("segment_id=00000000-0000-0000-0000-000000000005", output)
        self.assertIn("artifact_id=00000000-0000-0000-0000-000000000006", output)
        self.assertIn("rate_percent=0", output)
        self.assertIn("attempt=1/4", output)
        self.assertIn("exception_class=ValueError", output)
        self.assertIn("http_status=None", output)
        self.assertNotIn("private-provider-detail", output)
        self.assertNotIn("API_KEY", output)

    async def test_repeated_transient_failure_stops_at_retry_limit(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        class Communicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def save(self, _destination: str) -> None:
                nonlocal attempts
                attempts += 1
                raise aiohttp.ClientConnectionError("transient")

        async def no_sleep(delay: float) -> None:
            sleeps.append(delay)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(TTSError):
                await synthesize_segment(
                    "Xin chào", Path(temp_dir) / "retry.mp3", voice="vi-VN-HoaiMyNeural",
                    rate_percent=0, semaphore=asyncio.Semaphore(1), communicate_factory=Communicate,
                    retry_sleep=no_sleep,
                )
        self.assertEqual(attempts, 4)
        self.assertEqual(sleeps, [3.0, 6.0, 12.0])

    async def test_concurrency_is_bounded_by_semaphore(self) -> None:
        active = 0
        maximum = 0

        class Communicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def save(self, destination: str) -> None:
                nonlocal active, maximum
                active += 1
                maximum = max(maximum, active)
                await asyncio.sleep(0.01)
                Path(destination).write_bytes(b"mocked-audio")
                active -= 1

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "app.services.tts.measured_audio_duration_ms", return_value=900
        ), patch("app.services.tts.normalize_audio_file", side_effect=_copy_fake_normalizer(900)):
            semaphore = asyncio.Semaphore(2)
            await asyncio.gather(*(
                synthesize_segment(
                    f"Xin chào {index}", Path(temp_dir) / f"{index}.mp3",
                    voice="vi-VN-HoaiMyNeural", rate_percent=0,
                    semaphore=semaphore, communicate_factory=Communicate,
                )
                for index in range(6)
            ))
        self.assertEqual(maximum, 2)

    def test_ffprobe_rejects_missing_and_invalid_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing.mp3"
            with self.assertRaises(TTSError):
                measured_audio_duration_ms(missing)
            empty = Path(temp_dir) / "empty.mp3"
            empty.touch()
            with self.assertRaises(TTSError):
                measured_audio_duration_ms(empty)

    def test_ffprobe_parses_real_duration_and_rejects_zero(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as temp_dir:
            media = Path(temp_dir) / "ok.mp3"
            media.write_bytes(b"placeholder")
            successful = subprocess.CompletedProcess(
                args=[], returncode=0,
                stdout='{"format":{"duration":"1.2346"},"streams":[{"codec_type":"audio"}]}',
                stderr="",
            )
            with patch("app.services.audio_normalization.subprocess.run", return_value=successful):
                self.assertEqual(measured_audio_duration_ms(media), 1235)
            zero = subprocess.CompletedProcess(args=[], returncode=0, stdout='{"format":{"duration":"0"}}', stderr="")
            with patch("app.services.audio_normalization.subprocess.run", return_value=zero), self.assertRaises(TTSError):
                measured_audio_duration_ms(media)


class RequestPacingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 100.0
        self.delays = []
        self.real_sleep = asyncio.sleep
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(service, "_last_request_start", None))
        stack.enter_context(patch.object(service, "monotonic", side_effect=lambda: self.now))
        stack.enter_context(patch.object(service, "get_edge_tts_request_interval_seconds", return_value=1.5))
        stack.enter_context(patch.object(service.asyncio, "sleep", side_effect=self.sleep))

    async def sleep(self, delay):
        self.assertFalse(service._request_start_lock.locked())
        self.delays.append(delay)
        self.now += delay
        await self.real_sleep(0)

    async def test_first_request_immediate_then_minimum_interval(self):
        await service._wait_for_request_slot()
        self.assertEqual(self.delays, [])
        self.assertEqual(self.now, 100)
        await service._wait_for_request_slot()
        await service._wait_for_request_slot()
        self.assertEqual(self.delays, [1.5, 1.5])
        self.assertEqual(self.now, 103)

    async def test_parallel_requests_are_paced_even_with_concurrency_five(self):
        starts = []
        active = peak = 0
        class Fake:
            def __init__(self, *args, **kwargs):
                pass
            async def save(_, path):
                nonlocal active, peak
                starts.append(self.now)
                active += 1
                peak = max(active, peak)
                await self.real_sleep(0)
                Path(path).write_bytes(b"audio")
                active -= 1
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(service, "measured_audio_duration_ms", return_value=900), \
             patch.object(service, "normalize_audio_file", side_effect=_copy_fake_normalizer(900)):
            semaphore = asyncio.Semaphore(5)
            await asyncio.gather(*(synthesize_segment("test", Path(directory) / f"{i}.mp3",
                voice="vi-VN-HoaiMyNeural", rate_percent=20, semaphore=semaphore,
                communicate_factory=Fake) for i in range(12)))
        self.assertEqual(len(starts), 12)
        self.assertTrue(all(b - a >= 1.5 for a, b in zip(starts, starts[1:])), starts)
        self.assertLessEqual(peak, 5)
        self.assertEqual(active, 0)

    async def test_retry_also_uses_gate_and_exact_backoff(self):
        starts, delays, instances = [], [], []
        class Fake:
            def __init__(self, *args, **kwargs):
                instances.append(self)
            async def save(_, path):
                starts.append(self.now)
                Path(path).write_bytes(b"partial")
                raise NoAudioReceived("temporary")
        async def backoff(delay):
            # Deliberately do not advance the clock: prove retries cannot bypass the gate.
            delays.append(delay)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TTSError):
                await synthesize_segment("test", Path(directory) / "test.mp3", voice="vi-VN-HoaiMyNeural",
                    rate_percent=20, semaphore=asyncio.Semaphore(1), communicate_factory=Fake, retry_sleep=backoff)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(starts, [100, 101.5, 103, 104.5])
        self.assertEqual(delays, [3, 6, 12])
        self.assertEqual(len({id(item) for item in instances}), 4)

    async def test_late_waking_waiters_recheck_actual_start_time(self):
        starts = []
        async def delayed_sleep(delay):
            self.assertFalse(service._request_start_lock.locked())
            self.now += delay + 10
            await self.real_sleep(0)
        async def request():
            await service._wait_for_request_slot()
            starts.append(self.now)
        with patch.object(service.asyncio, "sleep", side_effect=delayed_sleep):
            await asyncio.gather(*(request() for _ in range(5)))
        self.assertTrue(all(b - a >= 1.5 for a, b in zip(starts, starts[1:])), starts)

    async def test_cancelled_waiter_does_not_hold_lock_or_reserve_future_slot(self):
        service._last_request_start = self.now
        entered = asyncio.Event()
        async def block(delay):
            self.assertFalse(service._request_start_lock.locked())
            entered.set()
            await asyncio.Future()
        with patch.object(service.asyncio, "sleep", side_effect=block):
            task = asyncio.create_task(service._wait_for_request_slot())
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.now += 1.5
        await service._wait_for_request_slot()
        self.assertFalse(service._request_start_lock.locked())


class TtsConfigurationTests(unittest.TestCase):
    def test_default_concurrency_one_and_environment_override(self):
        with patch("app.core.config.load_local_environment"), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_edge_tts_concurrency(), 1)
            self.assertEqual(get_edge_tts_request_interval_seconds(), 1.5)
            os.environ["EDGE_TTS_CONCURRENCY"] = "5"
            os.environ["EDGE_TTS_REQUEST_INTERVAL_SECONDS"] = "2"
            self.assertEqual(get_edge_tts_concurrency(), 5)
            self.assertEqual(get_edge_tts_request_interval_seconds(), 2)
            for value in ("0", "1", "nan", "inf", "invalid"):
                os.environ["EDGE_TTS_REQUEST_INTERVAL_SECONDS"] = value
                with self.assertRaises(RuntimeError):
                    get_edge_tts_request_interval_seconds()

    def test_gate_is_shared_across_worker_event_loops(self):
        clock = [100.0]
        async def sleep(delay):
            clock[0] += delay
        with patch.object(service, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(service, "_last_request_start", None), \
             patch.object(service, "get_edge_tts_request_interval_seconds", return_value=1.5), \
             patch.object(service.asyncio, "sleep", side_effect=sleep):
            asyncio.run(service._wait_for_request_slot())
            self.assertEqual(clock[0], 100)
            asyncio.run(service._wait_for_request_slot())
            self.assertEqual(clock[0], 101.5)


if __name__ == "__main__":
    unittest.main()
