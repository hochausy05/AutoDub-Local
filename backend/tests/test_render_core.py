from __future__ import annotations

import hashlib
from dataclasses import replace
from importlib import import_module
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
import wave
from unittest.mock import patch

import av
import numpy as np

from app.render_core import (RenderEngine, RenderError, RenderInputValidator, RenderOptions, RenderPlan, RenderUnit,
                             _NVENC_SMOKE_CACHE, _measure_encoded_audio, assemble_narration_wav, prefix_render_plan, probe_media)
from app.render_audio import (AudioMixProfile, apply_adaptive_original_ducking,
                              mix_ducked_original_and_narration)
from app.sync import SyncError
from app.sync_domain import CanonicalTimeMap, TimeMapInterval
from app.render_subtitles import SubtitleMaskInterval, SubtitleRegionEvent, SubtitleRegionPlan


def _write_tone(path: Path, samples: int, frequency: int = 660) -> None:
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 48_000, samples, "NONE", "not compressed"))
        data = bytearray()
        for index in range(samples):
            value = int(4000 * __import__("math").sin(2 * __import__("math").pi * frequency * index / 48_000))
            data += value.to_bytes(2, "little", signed=True)
            if len(data) >= 96_000:
                output.writeframesraw(data)
                data.clear()
        if data:
            output.writeframesraw(data)


def _assert_encoded_narration_marker(test: unittest.TestCase, path: Path, expected_start_sample: int) -> int:
    chunks = []
    with av.open(str(path)) as container:
        audio = next(stream for stream in container.streams if stream.type == "audio")
        test.assertEqual(audio.rate, 48_000)
        for frame in container.decode(audio):
            chunks.append(frame.to_ndarray()[0].astype(np.float32, copy=False))
    decoded = np.concatenate(chunks)
    width, step = 960, 480  # 20 ms windows, advanced every 10 ms.
    baseline = float(np.sqrt(np.mean(np.square(decoded[4_800:5_760]))))
    detected = None
    for start in range(5_760, min(len(decoded) - width, 28_800), step):
        level = float(np.sqrt(np.mean(np.square(decoded[start:start + width]))))
        if level > baseline * 1.25:
            detected = start
            break
    test.assertIsNotNone(detected, "AAC output must retain the synthetic narration onset marker")
    test.assertLessEqual(abs(detected - expected_start_sample), 1_024,
                         "encoded narration onset must stay within one AAC frame of absolute sample placement")
    return detected


def _assert_encoded_markers(test: unittest.TestCase, path: Path, expected_starts: tuple[int, ...]) -> list[int]:
    chunks = []
    with av.open(str(path)) as container:
        audio = next(stream for stream in container.streams if stream.type == "audio")
        test.assertEqual(audio.rate, 48_000)
        for frame in container.decode(audio):
            chunks.append(frame.to_ndarray()[0].astype(np.float32, copy=False))
    decoded = np.concatenate(chunks)
    width, step = 960, 240
    detected = []
    for expected in expected_starts:
        onset = None
        for start in range(max(0, expected - 1_440), min(len(decoded) - width, expected + 1_441), step):
            level = float(np.sqrt(np.mean(np.square(decoded[start:start + width]))))
            if level >= 0.015:
                onset = start
                break
        test.assertIsNotNone(onset, f"AAC output must retain marker near sample {expected}")
        test.assertLessEqual(abs(onset - expected), 1_024)
        detected.append(onset)
    return detected


def _mix_with_verified_original(plan: RenderPlan, source_path: Path, narration_path: Path,
                                output_path: Path, ffmpeg: str):
    profile = AudioMixProfile(profile_id=plan.profile_id)
    digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
    original = apply_adaptive_original_ducking(
        source_path, output_path.parent / f"ducked-{output_path.name}",
        source_speech_intervals_us=plan.source_speech_intervals_us,
        narration_intervals_samples=tuple((unit.output_start_sample, unit.output_end_sample)
                                          for unit in plan.units),
        time_map=plan.time_map, sync_plan_sha256=plan.sync_plan_sha256,
        source_audio_sha256=digest, retimed_audio_sha256=digest, profile=profile)
    return mix_ducked_original_and_narration(original, narration_path, output_path,
                                             sync_plan_sha256=plan.sync_plan_sha256,
                                             profile=profile, ffmpeg_executable=ffmpeg)


class RenderCoreSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = shutil.which("ffmpeg")
        cls.ffprobe = shutil.which("ffprobe")
        if not cls.ffmpeg or not cls.ffprobe:
            raise unittest.SkipTest("FFmpeg/FFprobe are required for real render integration")

    def _source(self, root: Path, name: str, width: int, height: int, *, vfr: bool) -> Path:
        path = root / name
        args = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                f"testsrc2=size={width}x{height}:rate=12:duration=2"]
        if vfr:
            args += ["-vf", "select='not(mod(n,3))'", "-fps_mode", "vfr"]
        args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", "-y", str(path)]
        subprocess.run(args, check=True, timeout=30)
        return path

    def _source_with_stereo_audio(self, root: Path, name: str, width: int, height: int) -> Path:
        path = root / name
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={width}x{height}:rate=12:duration=2", "-f", "lavfi", "-i",
                        "aevalsrc=0.2*sin(2*PI*220*t)|0.2*sin(2*PI*330*t):s=48000:d=2:c=stereo",
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", "-y", str(path)], check=True, timeout=30)
        return path

    def _source_with_leadin_and_rotation(self, root: Path) -> Path:
        path = root / "lead-in-rotated-素材.mp4"
        base = root / "lead-in-base.mp4"
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:duration=2.4", "-itsoffset", "0.4",
                        "-f", "lavfi", "-i", "testsrc2=size=108x192:rate=12:duration=2",
                        "-map", "0:a:0", "-map", "1:v:0", "-c:a", "aac", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-t", "2.4", "-y", str(base)],
                       check=True, timeout=30)
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-display_rotation:v:0", "90",
                        "-i", str(base), "-c", "copy", "-y", str(path)], check=True, timeout=30)
        return path

    def _plan(self, source: Path, root: Path) -> RenderPlan:
        metadata = probe_media(source, self.ffprobe)
        source_duration = metadata["video_presentation_start_us"] + metadata["video_presentation_duration_us"]
        first_end = source_duration // 2
        second_source = source_duration - first_end
        second_output = second_source * 6 // 5
        output_duration = first_end + second_output
        time_map = CanonicalTimeMap(source_duration, output_duration, (
            TimeMapInterval("tm-000000", 0, first_end, 0, first_end, "UNCHANGED"),
            TimeMapInterval("tm-000001", first_end, source_duration, first_end, output_duration, "RETIMED", "unit-retimed"),
        ))
        count = 4_800
        audio = root / f"unit-{uuid.uuid4().hex}.wav"
        _write_tone(audio, count)
        audio_hash = hashlib.sha256(audio.read_bytes()).hexdigest()
        start_sample = 12_000
        unit = RenderUnit("unit-retimed", audio, audio_hash, 48_000, count,
                          start_sample, start_sample + count)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        return RenderPlan("project-fixture", "plan-fixture", "a" * 64, 1, 1, source, source_hash,
                          source.stat().st_size, 1, metadata["timeline_origin_us"], time_map, (unit,),
                          "translation-fixture", 1, "tts-manifest-fixture", "b" * 64)

    def test_nvenc_capability_cache_expires_and_reports_safe_fallback_reason(self):
        _NVENC_SMOKE_CACHE.clear()
        now = [100.0]
        result = subprocess.CompletedProcess(args=["ffmpeg"], returncode=0, stdout=b"", stderr=b"")
        engine = RenderEngine(ffmpeg_executable="ffmpeg-cache-fixture")
        try:
            with patch("app.render_core.time.monotonic", side_effect=lambda: now[0]), \
                 patch("app.render_core.subprocess.run", return_value=result) as probe:
                self.assertEqual(engine._nvenc_smoke(), (True, "nvenc_smoke_pass"))
                self.assertEqual(engine._nvenc_smoke(), (True, "nvenc_smoke_pass"))
                self.assertEqual(probe.call_count, 1)
                self.assertIn("testsrc2=duration=0.25:size=320x240:rate=24", probe.call_args.args[0])
                now[0] += 61
                self.assertEqual(engine._nvenc_smoke(), (True, "nvenc_smoke_pass"))
                self.assertEqual(probe.call_count, 2)
            with patch.object(engine, "_nvenc_smoke", return_value=(False, "No capable devices found")):
                self.assertEqual(engine._select_encoder(), "libx264")
                self.assertEqual(engine.encoder_selection_reason, "fallback_libx264:nvenc_device_unavailable")
        finally:
            _NVENC_SMOKE_CACHE.clear()

    def test_real_ffmpeg_portrait_landscape_vfr_time_map_render(self):
        with tempfile.TemporaryDirectory(prefix="render-core-fixtures-") as temporary:
            root = Path(temporary)
            profiles = (("portrait.mp4", 108, 192, False),
                        ("landscape.mp4", 192, 108, False),
                        ("vfr-portrait.mp4", 108, 192, True))
            observed = []
            for name, width, height, vfr in profiles:
                source = self._source(root, name, width, height, vfr=vfr)
                plan = self._plan(source, root)
                exact_wav = root / f"assembled-{name}.wav"
                sample_count = assemble_narration_wav(plan, exact_wav, chunk_frames=997)
                with wave.open(str(exact_wav), "rb") as assembled:
                    self.assertEqual(assembled.getnframes(), plan.output_sample_count)
                    self.assertEqual(assembled.readframes(plan.units[0].output_start_sample),
                                     b"\0" * plan.units[0].output_start_sample * 2)
                    assembled.setpos(plan.units[0].output_start_sample)
                    with wave.open(str(plan.units[0].audio_path), "rb") as selected:
                        expected_pcm = selected.readframes(plan.units[0].sample_count)
                    self.assertEqual(assembled.readframes(plan.units[0].sample_count), expected_pcm)
                background = root / f"background-{name}.wav"
                _write_tone(background, plan.output_sample_count, 220)
                evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render(
                    plan, root, background_wav=background)
                detected_onset = _assert_encoded_narration_marker(self, evidence.output_path,
                                                                   plan.units[0].output_start_sample)
                self.assertTrue(evidence.output_path.is_file())
                self.assertEqual(evidence.source_frame_count, evidence.output_frame_count)
                self.assertEqual((evidence.output_width, evidence.output_height), (width, height))
                self.assertLessEqual(evidence.max_frame_pts_error_us, evidence.frame_tolerance_us)
                self.assertEqual(evidence.planned_duration_us, plan.time_map.output_duration_us)
                self.assertEqual(len(evidence.sha256), 64)
                observed.append({"fixture": name, "vfr": vfr, "source_frames": evidence.source_frame_count,
                                 "output_frames": evidence.output_frame_count, "source_duration_us": evidence.source_duration_us,
                                 "planned_duration_us": evidence.planned_duration_us,
                                 "actual_duration_us": evidence.output_duration_us,
                                 "audio_presentation_samples": evidence.output_audio_sample_count,
                                 "audio_decoded_samples": evidence.output_audio_decoded_sample_count,
                                 "audio_duration_us": evidence.output_audio_duration_us,
                                 "detected_narration_onset_sample": detected_onset,
                                 "max_frame_pts_error_us": str(evidence.max_frame_pts_error_us),
                                 "frame_tolerance_us": str(evidence.frame_tolerance_us), "wall_seconds": evidence.wall_seconds})
            rotated = self._source_with_leadin_and_rotation(root)
            rotated_meta = probe_media(rotated, self.ffprobe)
            self.assertGreater(rotated_meta["video_presentation_start_us"], 0)
            self.assertIn(rotated_meta["rotation"], (90, 270))
            rotated_plan = self._plan(rotated, root)
            rotated_result = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render(rotated_plan, root)
            self.assertEqual((rotated_result.output_width, rotated_result.output_height), (192, 108))
            self.assertEqual(rotated_result.source_frame_count, rotated_result.output_frame_count)
            observed.append({"fixture": rotated.name, "rotation": rotated_meta["rotation"],
                             "video_lead_in_us": rotated_meta["video_presentation_start_us"],
                             "planned_duration_us": rotated_result.planned_duration_us,
                             "actual_duration_us": rotated_result.output_duration_us,
                             "audio_presentation_samples": rotated_result.output_audio_sample_count,
                             "audio_decoded_samples": rotated_result.output_audio_decoded_sample_count,
                             "max_frame_pts_error_us": str(rotated_result.max_frame_pts_error_us),
                             "frame_tolerance_us": str(rotated_result.frame_tolerance_us),
                             "last_frame_duration_us": str(rotated_result.last_frame_duration_us),
                             "wall_seconds": rotated_result.wall_seconds})
            self.assertTrue(any(row["vfr"] for row in observed))
            print("RENDER_CORE_SYNTHETIC_METRICS=" + __import__("json").dumps(observed, sort_keys=True))

    def test_real_ffmpeg_process_tree_cancellation_cleans_partial_output(self):
        with tempfile.TemporaryDirectory(prefix="render-core-cancel-") as temporary:
            root = Path(temporary)
            source = self._source(root, "cancel-source.mp4", 108, 192, vfr=False)
            plan = self._plan(source, root)
            launched = []
            real_popen = subprocess.Popen

            def capture(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                if args and args[0] and args[0][0] == self.ffmpeg:
                    launched.append(process)
                return process

            started = time.monotonic()
            engine = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60,
                                  test_read_rate_factor=0.03, encoder_preference="libx264")
            with patch("app.render_core.subprocess.Popen", side_effect=capture):
                with self.assertRaisesRegex(RenderError, "render_cancelled"):
                    engine.render(plan, root,
                                  cancelled=lambda: bool(launched) and time.monotonic() - started > 0.5)
            self.assertEqual(len(launched), 1)
            self.assertIsNotNone(launched[0].poll(), "FFmpeg process must exit after cancellation")
            self.assertFalse(list(root.glob("render-core-*/render.mp4")),
                             "partial MP4 must not survive cancellation")

    def test_preview_verifies_only_source_frames_inside_canonical_prefix(self):
        with tempfile.TemporaryDirectory(prefix="render-preview-prefix-") as temporary:
            root = Path(temporary)
            source = root / "long-source.mp4"
            subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=192x108:rate=12:duration=12", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-an", "-y", str(source)], check=True, timeout=60)
            plan = self._plan(source, root)
            preview = prefix_render_plan(plan, 10_000_000, root)
            self.assertGreater(plan.time_map.source_duration_us, preview.time_map.source_duration_us)
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=120).render(preview, root)
            self.assertEqual(evidence.source_frame_count, evidence.output_frame_count)
            self.assertLess(evidence.output_duration_us, plan.time_map.output_duration_us)

    def test_aac_true_peak_headroom_handles_full_scale_narration(self):
        with tempfile.TemporaryDirectory(prefix="render-aac-headroom-") as temporary:
            root = Path(temporary)
            source = self._source(root, "source.mp4", 108, 192, vfr=False)
            plan = self._plan(source, root)
            samples = np.arange(48_000, dtype=np.float64)
            signal = (np.sin(2 * np.pi * 440 * samples / 48_000) * 32_000).astype("<i2")
            narration = root / "full-scale.wav"
            with wave.open(str(narration), "wb") as output:
                output.setparams((1, 2, 48_000, len(signal), "NONE", "not compressed"))
                output.writeframes(signal.tobytes())
            full_scale_unit = replace(plan.units[0], audio_path=narration,
                audio_sha256=hashlib.sha256(narration.read_bytes()).hexdigest(), sample_count=len(signal),
                output_end_sample=plan.units[0].output_start_sample + len(signal))
            plan = replace(plan, units=(full_scale_unit,))
            raw_pcm_peak = 20 * np.log10(np.max(np.abs(signal.astype(np.float64))) / 32768)
            self.assertGreater(raw_pcm_peak, -0.3)
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=120).render(plan, root)
            loudness, true_peak = _measure_encoded_audio(self.ffmpeg, evidence.output_path,
                timeout_seconds=60, cancelled=lambda: False)
            self.assertLessEqual(true_peak, -1.0)
            self.assertGreater(loudness, -18.0)
            self.assertLess(loudness, -14.0)

    def test_encoded_aac_markers_before_after_retime_boundary_and_near_end(self):
        with tempfile.TemporaryDirectory(prefix="render-core-aac-markers-") as temporary:
            root = Path(temporary)
            source = self._source(root, "marker-source.mp4", 108, 192, vfr=False)
            plan = self._plan(source, root)
            marker_starts = (37_440, 50_400, plan.output_sample_count - 10_560)
            narration = np.zeros(plan.output_sample_count, dtype=np.float32)
            samples = np.arange(9_600, dtype=np.float32) / 48_000
            marker = (0.35 * np.sin(2 * np.pi * 880 * samples)).astype(np.float32)
            for start in marker_starts:
                narration[start:start + marker.shape[0]] = marker
            narration_path = root / "marker-narration.wav"
            with wave.open(str(narration_path), "wb") as output:
                values = np.rint(narration * 32768).astype("<i2")
                output.setparams((1, 2, 48_000, len(values), "NONE", "not compressed"))
                output.writeframes(values.tobytes())
            background_path = root / "marker-background.wav"
            with wave.open(str(background_path), "wb") as output:
                output.setparams((2, 2, 48_000, plan.output_sample_count, "NONE", "not compressed"))
                output.writeframes(b"\0" * plan.output_sample_count * 4)
            audio_mix = _mix_with_verified_original(plan, background_path, narration_path,
                                                    root / "verified-marker-mix.wav", self.ffmpeg)
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render(
                plan, root, audio_mix=audio_mix)
            measured = _assert_encoded_markers(self, evidence.output_path, marker_starts)
            self.assertEqual(len(measured), 3)
            self.assertEqual(evidence.output_audio_sample_count, plan.output_sample_count)
            self.assertLessEqual(evidence.output_audio_true_peak_dbfs, -1.0)
            self.assertTrue(np.isfinite(evidence.output_audio_loudness_lufs))

    def test_original_audio_render_path_does_not_require_bandit_runtime(self):
        with tempfile.TemporaryDirectory(prefix="render-core-original-audio-pipeline-") as temporary:
            root = Path(temporary)
            source = self._source(root, "pipeline-source.mp4", 108, 192, vfr=False)
            plan = self._plan(source, root)
            with patch.dict("sys.modules", {"app.separation": None}):
                evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(
                    plan, root)
            self.assertTrue(evidence.output_path.is_file())
            self.assertEqual(evidence.source_frame_count, evidence.output_frame_count)
            self.assertEqual(evidence.output_audio_sample_count, plan.output_sample_count)
            self.assertEqual(evidence.planned_duration_us, plan.time_map.output_duration_us)
            self.assertLessEqual(evidence.output_audio_true_peak_dbfs, -1.0)

    def test_original_stereo_audio_is_extracted_retimed_and_ducked_without_bandit(self):
        with tempfile.TemporaryDirectory(prefix="render-core-stereo-original-audio-") as temporary:
            root = Path(temporary)
            source = self._source_with_stereo_audio(root, "stereo-source.mp4", 108, 192)
            plan = self._plan(source, root)
            plan = __import__("dataclasses").replace(plan, source_speech_intervals_us=((200_000, 1_400_000),))
            with patch.dict("sys.modules", {"app.separation": None}):
                evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(
                    plan, root)
            output_probe = probe_media(evidence.output_path, self.ffprobe)
            self.assertEqual(output_probe["audio"]["channels"], 2)
            self.assertEqual(evidence.output_audio_sample_count, plan.output_sample_count)

    def test_mute_original_skips_source_extraction_and_ducking_but_keeps_narration_placement(self):
        with tempfile.TemporaryDirectory(prefix="render-core-muted-original-") as temporary:
            root = Path(temporary)
            source = self._source_with_stereo_audio(root, "muted-source.mp4", 108, 192)
            plan = __import__("dataclasses").replace(self._plan(source, root),
                options=RenderOptions(mute_original_audio=True))
            from app import render_audio
            original_runner = render_audio.run_audio_process
            calls = []

            def capture(command, **kwargs):
                calls.append(list(command))
                return original_runner(command, **kwargs)

            with patch("app.render_audio.run_audio_process", side_effect=capture):
                evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(
                    plan, root)
            self.assertTrue(evidence.output_path.is_file())
            self.assertEqual(evidence.output_audio_sample_count, plan.output_sample_count)
            self.assertEqual(evidence.profile_fingerprint, plan.profile_fingerprint)
            self.assertFalse(any("atempo=" in " ".join(command) for command in calls))
            self.assertFalse(any("-map" in command and str(source) in command for command in calls),
                             "mute must bypass original soundtrack extraction/retime")
            self.assertFalse(any("original-source.wav" in " ".join(command)
                                 or "original-ducked.wav" in " ".join(command) for command in calls))

    def test_horizontal_flip_changes_render_fingerprint_and_pixels(self):
        with tempfile.TemporaryDirectory(prefix="render-core-hflip-") as temporary:
            root = Path(temporary)
            source = self._source(root, "flip-source.mp4", 192, 108, vfr=False)
            base = self._plan(source, root)
            plan = __import__("dataclasses").replace(base, options=RenderOptions(horizontal_flip=True))
            self.assertNotEqual(base.profile_fingerprint, plan.profile_fingerprint)
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(
                plan, root)
            with av.open(str(source)) as src, av.open(str(evidence.output_path)) as out:
                source_frame = next(src.decode(video=0)).to_ndarray(format="rgb24").astype(np.float32)
                output_frame = next(out.decode(video=0)).to_ndarray(format="rgb24").astype(np.float32)
            self.assertEqual(source_frame.shape, output_frame.shape)
            mse_flipped = float(np.mean(np.square(source_frame[:, ::-1] - output_frame)))
            mse_unflipped = float(np.mean(np.square(source_frame - output_frame)))
            self.assertLess(mse_flipped, mse_unflipped * 0.75)
            self.assertEqual(evidence.planned_duration_us, base.time_map.output_duration_us)

    def test_real_ffmpeg_subtitle_mask_flip_caption_and_no_subtitle_fallback(self):
        with tempfile.TemporaryDirectory(prefix="render-core-subtitle-burnin-") as temporary:
            root = Path(temporary)
            source = self._source(root, "subtitle-source.mp4", 192, 108, vfr=False)
            base = self._plan(source, root)
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            unit = __import__("dataclasses").replace(base.units[0], translated_text="Xin chào Việt Nam")
            event = SubtitleRegionEvent("evt-1", 300_000, 1_300_000, 192, 108,
                ((10, 28), (180, 28), (180, 58), (10, 58)), "这是源字幕", 0.94, 0.92,
                ("segment-1",), (unit.unit_id,), "FRAME_VERIFIED", "VERIFIED")
            region_plan = SubtitleRegionPlan(source_hash, 192, 108, "PP-OCRv5_mobile_det",
                "PP-OCRv5_mobile_rec", "3.8.0", "synthetic-ground-truth-1fps-v1", (event,), "VERIFIED",
                transcript_dependency_fingerprint="c" * 64)
            options = RenderOptions(horizontal_flip=True, subtitle_replacement_enabled=True,
                                    subtitle_region_plan=region_plan)
            plan = __import__("dataclasses").replace(base, units=(unit,), options=options)
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(plan, root)
            self.assertEqual(evidence.subtitle_timing_manifest["horizontal_flip_applied_to_mask_coordinates"], True)
            self.assertEqual(evidence.subtitle_timing_manifest["events"][0]["ass_start"], "0:00:00.30")
            with av.open(str(evidence.output_path)) as rendered:
                frame = None
                for item in rendered.decode(video=0):
                    if item.pts is not None and float(item.pts * item.time_base) >= 0.5:
                        frame = item.to_ndarray(format="rgb24")
                        break
            self.assertIsNotNone(frame)
            self.assertLess(float(np.mean(frame[30:44, 15:28])), 25,
                            "source subtitle mask must cover its flipped output polygon")
            self.assertGreater(int(np.count_nonzero(frame[28:58, 10:182] > 180)), 8,
                               "Vietnamese caption must render inside the exact black mask container")

            no_subtitle = SubtitleRegionPlan(source_hash, 192, 108, "PP-OCRv5_mobile_det",
                "PP-OCRv5_mobile_rec", "3.8.0", "synthetic-no-text-1fps-v1", (), "NO_SUBTITLE_DETECTED")
            no_text_plan = __import__("dataclasses").replace(base,
                units=(__import__("dataclasses").replace(base.units[0], translated_text="Chào bạn"),),
                options=RenderOptions(subtitle_replacement_enabled=True, subtitle_region_plan=no_subtitle))
            with self.assertRaisesRegex(RenderError, "subtitle_caption_container_missing"):
                RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(no_text_plan, root)

    def test_real_ffmpeg_square_and_four_three_subtitle_container_pixels(self):
        with tempfile.TemporaryDirectory(prefix="render-core-subtitle-aspect-ratios-") as temporary:
            root = Path(temporary)
            for name, width, height in (("square", 96, 96), ("four-three", 128, 96)):
                with self.subTest(aspect=name):
                    source = self._source(root, f"{name}.mp4", width, height, vfr=False)
                    base = self._plan(source, root)
                    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                    unit = __import__("dataclasses").replace(base.units[0], translated_text="Chào bạn")
                    left, right = width * .1, width * .9
                    top, bottom = height * .68, height * .82
                    event = SubtitleRegionEvent("evt-aspect", 200_000, 1_400_000, width, height,
                        ((left, top), (right, top), (right, bottom), (left, bottom)), "中文字幕", .95, .94,
                        ("segment-1",), (unit.unit_id,), "FRAME_VERIFIED", "VERIFIED")
                    region = SubtitleRegionPlan(source_hash, width, height, "synthetic-det", "synthetic-rec",
                        "test", "aspect-ratio-fixture", (event,), "VERIFIED",
                        transcript_dependency_fingerprint="d" * 64)
                    plan = __import__("dataclasses").replace(base, units=(unit,),
                        options=RenderOptions(subtitle_replacement_enabled=True, subtitle_region_plan=region))
                    evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(plan, root)
                    with av.open(str(evidence.output_path)) as rendered:
                        frame = next(item.to_ndarray(format="rgb24") for item in rendered.decode(video=0)
                                     if item.pts is not None and float(item.pts * item.time_base) >= .5)
                    self.assertEqual((evidence.output_width, evidence.output_height), (width, height))
                    self.assertEqual(evidence.subtitle_timing_manifest["events"][0]["container_geometry"],
                                     evidence.subtitle_timing_manifest["events"][1]["container_geometry"])
                    # A black mask patch away from the centered caption and white caption pixels
                    # must both occupy the approved container in the decoded MP4.
                    x0, x1 = round(width * .12), round(width * .22)
                    y0, y1 = round(height * .69), round(height * .81)
                    self.assertLess(float(np.mean(frame[y0:y1, x0:x1])), 45)
                    cx0, cx1 = round(width * .3), round(width * .7)
                    self.assertGreater(int(np.count_nonzero(frame[y0:y1, cx0:cx1] > 180)), 4)

    def test_subtitle_stream_is_detectable_and_not_copied_into_replacement_output(self):
        with tempfile.TemporaryDirectory(prefix="render-core-subtitle-stream-") as temporary:
            root = Path(temporary)
            silent = self._source(root, "silent-video.mp4", 192, 108, vfr=False)
            subtitles = root / "source-subtitles.srt"
            subtitles.write_text("1\n00:00:00,200 --> 00:00:01,200\n旧中文字幕\n", encoding="utf-8")
            source = root / "video-with-subtitle-stream.mp4"
            subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(silent),
                "-i", str(subtitles), "-map", "0:v:0", "-map", "1:s:0", "-c:v", "copy",
                "-c:s", "mov_text", "-y", str(source)], check=True, timeout=30)
            source_probe = probe_media(source, self.ffprobe)
            source_streams = source_probe["streams"]
            self.assertTrue(any(stream.get("codec_type") == "subtitle" for stream in source_streams))
            self.assertEqual(len(source_probe["subtitle_streams"]), 1)
            self.assertIsInstance(source_probe["subtitle_streams"][0]["index"], int)
            self.assertTrue(source_probe["subtitle_streams"][0]["time_base"])
            self.assertTrue(source_probe["subtitle_streams"][0]["duration_ts"])
            base = self._plan(source, root)
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            manual_mask = SubtitleMaskInterval("manual-container", 200_000, 1_200_000,
                ((20, 68), (172, 68), (172, 96), (20, 96)), "VERIFIED")
            reviewed_region = SubtitleRegionPlan(source_hash, 192, 108, "manual", "not-used", "manual",
                "stream-exclusion-test", (), "VERIFIED", manual_mask_intervals=(manual_mask,))
            plan = __import__("dataclasses").replace(base,
                units=(__import__("dataclasses").replace(base.units[0], translated_text="Xin chào"),),
                options=RenderOptions(subtitle_replacement_enabled=True, subtitle_region_plan=reviewed_region))
            evidence = RenderEngine(self.ffmpeg, self.ffprobe, timeout_seconds=60).render_with_original_audio(
                plan, root)
            self.assertEqual(evidence.subtitle_timing_manifest["excluded_input_subtitle_streams"],
                             source_probe["subtitle_streams"])
            result_streams = probe_media(evidence.output_path, self.ffprobe)["streams"]
            self.assertFalse(any(stream.get("codec_type") == "subtitle" for stream in result_streams))


class RenderApprovedPlanIntegrationTests(unittest.TestCase):
    """Uses the existing synthetic Project -> TTS -> approved SyncPlan path, then real render."""

    def setUp(self):
        self.fixture = getattr(import_module("tests.test_sync_integration"), "SyncRuntimeIntegrationTests")
        self.fixture.setUp(self)

    def tearDown(self):
        self.fixture.tearDown(self)

    def test_deep_validation_and_approved_syncplan_render(self):
        tts = self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-tts-core-000001")
        plan, *_metrics = self.fixture._sync(self, "render-sync-core-000001")
        approved = self.sync.approve(self.project["id"], plan["id"], plan["lock_version"], "render-approve-core-00001")
        prepared = RenderInputValidator(self.db, self.sync).prepare(self.project["id"], approved["id"])
        self.assertEqual(prepared.sync_plan_sha256, approved["plan_sha256"])
        self.assertEqual(prepared.time_map.output_duration_us, approved["plan"]["output_duration_us"])
        self.assertEqual(len(prepared.units), len(tts["units"]))
        narration = self.root / "narration-for-mix.wav"
        background = self.root / "background-for-mix.wav"
        with wave.open(str(background), "wb") as output:
            output.setparams((2, 2, 48_000, prepared.output_sample_count, "NONE", "not compressed"))
            output.writeframes(b"\0" * prepared.output_sample_count * 4)
        assemble_narration_wav(prepared, narration)
        audio_mix = _mix_with_verified_original(prepared, background, narration,
                                                self.root / "verified-audio-mix.wav", self.ffmpeg)
        engine = RenderEngine(self.ffmpeg, self.ffprobe.executable, timeout_seconds=60)
        with self.assertRaisesRegex(RenderError, "render_audio_mix_integrity_failed"):
            engine.render(prepared, self.root, audio_mix=__import__("dataclasses").replace(
                audio_mix, sync_plan_sha256="c" * 64))
        evidence = engine.render(prepared, self.root, audio_mix=audio_mix)
        self.assertTrue(evidence.output_path.is_file())
        self.assertEqual(evidence.source_frame_count, evidence.output_frame_count)
        self.assertEqual(evidence.planned_duration_us, approved["plan"]["output_duration_us"])
        self.assertLessEqual(evidence.max_frame_pts_error_us, evidence.frame_tolerance_us)

    def test_draft_plan_and_tampered_manifest_are_rejected(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-tts-reject-00001")
        draft, *_ = self.fixture._sync(self, "render-sync-draft-00001")
        with self.assertRaisesRegex(RenderError, "not_active_approved"):
            RenderInputValidator(self.db, self.sync).prepare(self.project["id"], draft["id"])
        approved = self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-approve-tamper-01")
        with __import__("contextlib").closing(self.db.connect()) as connection:
            manifest_id = connection.execute("SELECT id FROM artifacts WHERE producer_job_id=? AND kind='sync_plan_manifest'",
                                             (draft["producer_job_id"],)).fetchone()[0]
        artifact = self.artifacts.verify_ready(manifest_id, self.project["id"])
        manifest_path = self.artifacts._path(artifact["managed_relative_path"])
        manifest_path.write_bytes(b"tampered manifest")
        with self.assertRaises(RenderError):
            RenderInputValidator(self.db, self.sync).prepare(self.project["id"], approved["id"])

    def test_sync_approval_rechecks_dependency_identity_inside_transaction(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-tts-race-000001")
        draft, *_ = self.fixture._sync(self, "render-sync-race-000001")
        target_artifact = draft["plan"]["units"][0]["audio_artifact_id"]
        real_verify = self.artifacts.verify_ready
        changed = False

        def change_source_generation_after_hash(artifact_id, project_id=None):
            nonlocal changed
            result = real_verify(artifact_id, project_id)
            if artifact_id == target_artifact and not changed:
                with __import__("contextlib").closing(self.db.connect()) as connection:
                    connection.execute("UPDATE project_processing_sources SET generation=generation+1 WHERE project_id=?",
                                       (self.project["id"],))
                    connection.commit()
                changed = True
            return result

        with patch.object(self.artifacts, "verify_ready", side_effect=change_source_generation_after_hash):
            with self.assertRaisesRegex(SyncError, "sync_plan_stale"):
                self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-approve-race-0001")
        self.assertTrue(changed)


if __name__ == "__main__":
    unittest.main()
