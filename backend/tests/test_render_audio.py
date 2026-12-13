from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

import numpy as np

from app.render_audio import (AudioMixProfile, adaptive_original_gain_envelope,
                              apply_adaptive_original_ducking, map_source_intervals_to_samples,
                              mix_ducked_original_and_narration, read_pcm_wav, retime_background_wav,
                              run_audio_process, sha256_file, verify_stem)
from app.render_errors import RenderError
from app.sync_domain import CanonicalTimeMap, TimeMapInterval


def write_pcm(path: Path, samples: np.ndarray) -> None:
    audio = np.asarray(samples, dtype=np.float32)
    if audio.ndim == 1:
        audio = audio[:, None]
    values = np.rint(np.clip(audio, -1, 32767 / 32768) * 32768).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setparams((audio.shape[1], 2, 48_000, audio.shape[0], "NONE", "not compressed"))
        output.writeframes(values.tobytes())


def test_map() -> CanonicalTimeMap:
    return CanonicalTimeMap(2_000_000, 2_200_000, (
        TimeMapInterval("tm-a", 0, 1_000_000, 0, 1_000_000, "UNCHANGED"),
        TimeMapInterval("tm-b", 1_000_000, 2_000_000, 1_000_000, 2_200_000, "RETIMED", "unit-1"),
    ))


class RenderAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = shutil.which("ffmpeg")
        if not cls.ffmpeg:
            raise unittest.SkipTest("Windows FFmpeg is required for original-audio retime/mix integration")

    def test_source_gain_levels_original_only_speech_and_active_narration(self):
        profile = AudioMixProfile()
        samples = 48_000 * 4
        idle = adaptive_original_gain_envelope(samples, (), (), profile)
        self.assertTrue(np.all(idle == np.float32(0.15)))

        speech = adaptive_original_gain_envelope(samples, ((48_000, 96_000),), (), profile)
        self.assertAlmostEqual(float(speech[72_000]), 0.05, places=6)
        self.assertGreater(float(speech[48_000 - 2_400]), 0.05)
        self.assertAlmostEqual(float(speech[96_000 + 7_200]), 0.10, places=4)
        self.assertGreater(float(speech[96_000 + 14_399]), 0.1499)

        dubbed = adaptive_original_gain_envelope(samples, ((48_000, 144_000),),
                                                 ((72_000, 120_000),), profile)
        self.assertAlmostEqual(float(dubbed[90_000]), 0.03, places=6)
        self.assertAlmostEqual(float(dubbed[132_000]), 0.05, places=5,
                               msg="source speech must remain ducked after narration ends")

    def test_source_speech_longer_than_narration_stays_at_speech_gain(self):
        gain = adaptive_original_gain_envelope(48_000 * 5, ((48_000, 192_000),),
                                               ((72_000, 120_000),))
        self.assertAlmostEqual(float(gain[132_000]), 0.05, places=6)
        self.assertAlmostEqual(float(gain[180_000]), 0.05, places=6)
        self.assertGreater(float(gain[192_000 + 7_200]), 0.05)

    def test_adjacent_units_merge_and_gain_transitions_are_smooth(self):
        profile = AudioMixProfile()
        narration = ((48_000, 96_000), (100_000, 144_000), (144_000, 192_000))
        gain = adaptive_original_gain_envelope(48_000 * 5, (), narration, profile)
        # Two adjacent Units and the short 83 ms gap remain one duck region.
        self.assertAlmostEqual(float(gain[98_000]), 0.03, places=6)
        self.assertLess(float(np.max(np.abs(np.diff(gain)))), 0.000026)
        self.assertGreater(float(gain[48_000 - 800]), float(gain[48_000]))
        self.assertLess(float(gain[192_000]), float(gain[192_000 + 1]))

    def test_time_map_maps_source_speech_boundaries_across_retime(self):
        mapped = map_source_intervals_to_samples(test_map(), ((900_000, 1_100_000),))
        self.assertEqual(mapped, ((43_200, 53_760),))
        with self.assertRaisesRegex(RenderError, "audio_speech_interval_invalid"):
            map_source_intervals_to_samples(test_map(), ((1_900_000, 2_100_000),))

    def test_stereo_source_ducking_preserves_samples_and_gain_provenance(self):
        with tempfile.TemporaryDirectory(prefix="render-original-duck-") as temporary:
            root = Path(temporary)
            total = 2_200_000 * 48_000 // 1_000_000
            t = np.arange(total, dtype=np.float32) / 48_000
            original = np.column_stack((0.6 * np.sin(2 * np.pi * 220 * t),
                                        0.4 * np.sin(2 * np.pi * 330 * t)))
            source, ducked = root / "source.wav", root / "ducked.wav"
            write_pcm(source, original)
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            result = apply_adaptive_original_ducking(
                source, ducked, source_speech_intervals_us=((0, 1_000_000),),
                narration_intervals_samples=((48_000, 96_000),), time_map=test_map(),
                sync_plan_sha256="a" * 64, source_audio_sha256=source_hash,
                retimed_audio_sha256=source_hash)
            measured, rate, channels = read_pcm_wav(ducked)
            self.assertEqual((rate, channels, len(measured)), (48_000, 2, total))
            self.assertEqual(result.source_audio_sha256, source_hash)
            self.assertEqual(result.sync_plan_sha256, "a" * 64)
            self.assertEqual(len(result.gain_envelope_sha256), 64)
            self.assertLess(float(np.max(np.abs(measured[:43_200]))), 0.08)
            self.assertLess(float(np.max(np.abs(measured[50_000:52_000]))), 0.02)

    def test_no_audio_mix_uses_only_exact_narration_samples(self):
        with tempfile.TemporaryDirectory(prefix="render-no-source-audio-") as temporary:
            root = Path(temporary)
            narration = root / "narration.wav"
            output = root / "mix.wav"
            marker = np.zeros(96_000, dtype=np.float32)
            marker[12_345:92_345] = 0.4
            write_pcm(narration, marker)
            result = mix_ducked_original_and_narration(
                None, narration, output, sync_plan_sha256="b" * 64, ffmpeg_executable=self.ffmpeg)
            mixed, rate, channels = read_pcm_wav(output)
            self.assertEqual((rate, channels, len(mixed)), (48_000, 1, 96_000))
            self.assertIsNone(result.source_audio_sha256)
            self.assertTrue(np.all(mixed[:12_345] == 0))
            self.assertGreater(float(np.max(np.abs(mixed[12_345:92_345]))), 0.2)
            self.assertEqual(result.clipped_sample_count, 0)
            self.assertLessEqual(result.true_peak_dbfs, -0.8)

    def test_identity_time_map_preserves_stereo_and_absolute_sample_count(self):
        with tempfile.TemporaryDirectory(prefix="render-audio-identity-") as temporary:
            root = Path(temporary)
            samples = np.column_stack((np.linspace(-0.25, 0.25, 96_000), np.linspace(0.25, -0.25, 96_000)))
            source, output = root / "source.wav", root / "retimed.wav"
            write_pcm(source, samples)
            identity = CanonicalTimeMap(2_000_000, 2_000_000, (
                TimeMapInterval("tm-0", 0, 2_000_000, 0, 2_000_000, "UNCHANGED"),))
            result = retime_background_wav(source, output, identity, ffmpeg_executable=self.ffmpeg)
            audio, rate, channels = read_pcm_wav(output)
            self.assertEqual((rate, channels, audio.shape[0]), (48_000, 2, 96_000))
            np.testing.assert_array_equal(audio, read_pcm_wav(source)[0])
            self.assertEqual(result["output_sample_count"], 96_000)
            self.assertEqual(result["intervals"][0]["boundary_correction_samples"], 0)

    def test_retime_intervals_nonzero_start_and_no_cumulative_drift(self):
        with tempfile.TemporaryDirectory(prefix="render-audio-retime-") as temporary:
            root = Path(temporary)
            t = np.arange(48_000 * 3 // 2) / 48_000
            source_audio = np.column_stack((0.2 * np.sin(2 * np.pi * 220 * t),
                                            0.2 * np.sin(2 * np.pi * 330 * t)))
            source, output = root / "source-short.wav", root / "output.wav"
            write_pcm(source, source_audio)
            timeline = CanonicalTimeMap(3_000_000, 3_750_000, (
                TimeMapInterval("tm-0", 0, 1_000_000, 0, 1_000_000, "UNCHANGED"),
                TimeMapInterval("tm-1", 1_000_000, 2_000_000, 1_000_000, 2_250_000, "RETIMED", "unit-a"),
                TimeMapInterval("tm-2", 2_000_000, 3_000_000, 2_250_000, 3_750_000, "RETIMED", "unit-b"),
            ))
            result = retime_background_wav(source, output, timeline, source_start_sample=12_000,
                                           ffmpeg_executable=self.ffmpeg)
            audio, rate, channels = read_pcm_wav(output)
            self.assertEqual((rate, channels, audio.shape[0]), (48_000, 2, 180_000))
            self.assertEqual(result["output_sample_count"], 180_000)
            self.assertEqual(len(result["intervals"]), 3)
            self.assertTrue(all(item["target_sample_count"] > 0 for item in result["intervals"]))
            self.assertLessEqual(max(abs(item["boundary_correction_samples"])
                                     for item in result["intervals"]), 1024)
            self.assertEqual(len(result["crossfades"]), 2)
            self.assertTrue(np.all(audio[:12_000] == 0))
            self.assertTrue(np.isfinite(audio).all())

    def test_negative_source_stream_start_trims_audio_before_video_origin(self):
        with tempfile.TemporaryDirectory(prefix="render-negative-stream-start-") as temporary:
            root = Path(temporary)
            source, output = root / "source.wav", root / "timeline.wav"
            source_samples = np.concatenate((np.full(24_000, 0.1), np.full(24_000, 0.4)))
            write_pcm(source, source_samples)
            identity = CanonicalTimeMap(1_000_000, 1_000_000, (
                TimeMapInterval("tm-0", 0, 1_000_000, 0, 1_000_000, "UNCHANGED"),))
            result = retime_background_wav(source, output, identity, source_start_sample=-24_000,
                                           ffmpeg_executable=self.ffmpeg)
            audio, _, _ = read_pcm_wav(output)
            self.assertEqual(len(audio), 48_000)
            self.assertAlmostEqual(float(np.mean(audio[:100])), 0.4, delta=0.001)
            self.assertEqual(result["output_sample_count"], 48_000)

    def test_clipping_loudness_and_narration_marker_mix(self):
        with tempfile.TemporaryDirectory(prefix="render-audio-mix-") as temporary:
            root = Path(temporary)
            n = 48_000 * 2
            t = np.arange(n) / 48_000
            source = np.column_stack((0.7 * np.sin(2 * np.pi * 220 * t),
                                      0.6 * np.sin(2 * np.pi * 330 * t))).astype(np.float32)
            narration = np.zeros(n, dtype=np.float32)
            narration[24_000:72_000] = 0.9 * np.sin(2 * np.pi * 180 * t[:48_000])
            src_path, narr_path = root / "source.wav", root / "narration.wav"
            duck_path, output = root / "ducked.wav", root / "mix.wav"
            write_pcm(src_path, source)
            write_pcm(narr_path, narration)
            digest = hashlib.sha256(src_path.read_bytes()).hexdigest()
            verified_source = apply_adaptive_original_ducking(
                src_path, duck_path, source_speech_intervals_us=((0, 2_000_000),),
                narration_intervals_samples=((24_000, 72_000),), time_map=CanonicalTimeMap(
                    2_000_000, 2_000_000, (TimeMapInterval("tm", 0, 2_000_000, 0, 2_000_000, "UNCHANGED"),)),
                sync_plan_sha256="c" * 64, source_audio_sha256=digest, retimed_audio_sha256=digest)
            result = mix_ducked_original_and_narration(
                verified_source, narr_path, output, sync_plan_sha256="c" * 64,
                ffmpeg_executable=self.ffmpeg)
            mixed, rate, channels = read_pcm_wav(output)
            self.assertEqual((rate, channels, mixed.shape[0]), (48_000, 2, n))
            self.assertEqual(len(result.sha256), 64)
            self.assertEqual(result.sync_plan_sha256, "c" * 64)
            self.assertEqual(result.profile_fingerprint, AudioMixProfile().fingerprint)
            self.assertTrue(np.isfinite(mixed).all())
            self.assertEqual(result.clipped_sample_count, 0)
            self.assertLessEqual(result.true_peak_dbfs, -0.8)
            self.assertAlmostEqual(result.integrated_loudness_lufs, -16.0, delta=1.0)

    def test_audio_process_cancellation_terminates_child(self):
        checks = 0

        def cancel_after_launch() -> bool:
            nonlocal checks
            checks += 1
            return checks >= 3

        with self.assertRaisesRegex(RenderError, "job_cancelled"):
            run_audio_process([sys.executable, "-c", "import time; time.sleep(30)"],
                              timeout_seconds=60, cancelled=cancel_after_launch)


if __name__ == "__main__":
    unittest.main()
