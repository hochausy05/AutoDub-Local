"""Verified original-soundtrack retiming, adaptive ducking and narration mixing."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
import wave
from typing import Callable

import numpy as np

from app.render_errors import RenderError
from app.sync_domain import CanonicalTimeMap


SAMPLE_RATE = 48_000


@dataclass(frozen=True)
class AudioMixProfile:
    profile_id: str = "adaptive-original-duck-v1"
    original_idle_gain: float = 0.15
    original_speech_gain: float = 0.05
    original_narration_gain: float = 0.03
    narration_gain: float = 1.0
    pre_duck_ms: float = 100.0
    release_ms: float = 300.0
    merge_gap_ms: float = 120.0
    loudness_target_lufs: float = -16.0
    true_peak_limit_dbfs: float = -1.5
    limiter_ceiling_dbfs: float = -1.5

    def __post_init__(self):
        numeric = (self.original_idle_gain, self.original_speech_gain, self.original_narration_gain,
                   self.narration_gain, self.pre_duck_ms, self.release_ms, self.merge_gap_ms,
                   self.loudness_target_lufs, self.true_peak_limit_dbfs, self.limiter_ceiling_dbfs)
        gains = (self.original_idle_gain, self.original_speech_gain,
                 self.original_narration_gain, self.narration_gain)
        if (not all(math.isfinite(value) for value in numeric) or any(not 0 <= value <= 1 for value in gains)
                or self.pre_duck_ms < 0 or self.release_ms <= 0 or self.merge_gap_ms < 0
                or self.limiter_ceiling_dbfs > 0 or self.true_peak_limit_dbfs > 0):
            raise RenderError("audio_mix_profile_invalid")

    @property
    def fingerprint(self) -> str:
        value = json.dumps(self.__dict__, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class VerifiedAudioMix:
    path: Path
    sha256: str
    sample_rate: int
    sample_count: int
    channel_count: int
    sync_plan_sha256: str
    source_audio_sha256: str | None
    narration_sha256: str
    profile_fingerprint: str
    pre_normalization_loudness_lufs: float | None
    pre_normalization_true_peak_dbfs: float | None
    integrated_loudness_lufs: float | None
    true_peak_dbfs: float | None
    clipped_sample_count: int


@dataclass(frozen=True)
class VerifiedDuckedOriginal:
    path: Path
    sha256: str
    source_audio_sha256: str
    retimed_audio_sha256: str
    sync_plan_sha256: str
    profile_fingerprint: str
    sample_rate: int
    sample_count: int
    channel_count: int
    gain_envelope_sha256: str


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                size += len(block)
                digest.update(block)
    except OSError as exc:
        raise RenderError("audio_input_unavailable") from exc
    return digest.hexdigest(), size


def read_pcm_wav(path: Path) -> tuple[np.ndarray, int, int]:
    try:
        with wave.open(str(path), "rb") as source:
            channels, width, rate, frames = (source.getnchannels(), source.getsampwidth(),
                                              source.getframerate(), source.getnframes())
            if channels not in (1, 2) or width != 2 or rate != SAMPLE_RATE or frames <= 0 or source.getcomptype() != "NONE":
                raise RenderError("stem_invalid")
            data = source.readframes(frames)
        values = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        return values.reshape(frames, channels), rate, channels
    except (wave.Error, OSError, ValueError) as exc:
        if isinstance(exc, RenderError):
            raise
        raise RenderError("stem_invalid") from exc


def verify_stem(path: Path, expected_sha256: str, expected_sample_count: int,
                expected_channels: int | None = None) -> dict:
    actual_hash, size = sha256_file(path)
    samples, rate, channels = read_pcm_wav(path)
    if (actual_hash != expected_sha256 or samples.shape[0] != expected_sample_count
            or (expected_channels is not None and channels != expected_channels)
            or not np.isfinite(samples).all()):
        raise RenderError("stem_invalid")
    return {"sha256": actual_hash, "file_size": size, "sample_rate": rate,
            "sample_count": int(samples.shape[0]), "channel_count": channels,
            "silent": bool(not np.any(samples))}


def _write_pcm16(path: Path, audio: np.ndarray) -> None:
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim == 1:
        audio = audio[:, None]
    if audio.ndim != 2 or audio.shape[1] not in (1, 2) or not np.isfinite(audio).all():
        raise RenderError("audio_validation_failed")
    quantized = np.rint(np.clip(audio, -1.0, 32767.0 / 32768.0) * 32768.0).astype("<i2")
    try:
        with wave.open(str(path), "wb") as output:
            output.setparams((audio.shape[1], 2, SAMPLE_RATE, audio.shape[0], "NONE", "not compressed"))
            output.writeframes(quantized.tobytes())
    except (wave.Error, OSError) as exc:
        raise RenderError("audio_mix_failed") from exc


def _align_narration(narration: np.ndarray, channels: int, total: int) -> np.ndarray:
    if narration.shape[0] != total:
        raise RenderError("stem_alignment_invalid")
    if narration.shape[1] == channels:
        return narration
    if narration.shape[1] == 1 and channels == 2:
        return np.repeat(narration, 2, axis=1)
    raise RenderError("stem_alignment_invalid")


def run_audio_process(command: list[str], *, timeout_seconds: float = 600,
                      cancelled: Callable[[], bool] = lambda: False) -> tuple[bytes, bytes]:
    if cancelled():
        raise RenderError("job_cancelled")
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    except OSError as exc:
        raise RenderError("audio_process_failed") from exc
    deadline = time.monotonic() + timeout_seconds
    while process.poll() is None:
        if cancelled():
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
            process.communicate()
            raise RenderError("job_cancelled")
        if time.monotonic() >= deadline:
            if os.name == "nt":
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=10)
            else:
                process.kill()
            process.wait(timeout=5)
            process.communicate()
            raise RenderError("audio_process_timeout")
        time.sleep(0.02)
    stdout, stderr = process.communicate()
    if process.returncode:
        raise RenderError("audio_process_failed")
    return stdout, stderr


def measure_audio_loudness_true_peak(path: Path, ffmpeg: str, *, timeout_seconds: float = 600,
                                     cancelled: Callable[[], bool] = lambda: False) -> tuple[float, float]:
    _stdout, stderr = run_audio_process(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
         "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "NUL"],
        timeout_seconds=timeout_seconds, cancelled=cancelled)
    summary = stderr.decode("utf-8", errors="replace").rsplit("Summary:", 1)
    if len(summary) != 2:
        raise RenderError("audio_output_measurement_failed")
    loudness = re.search(r"Integrated loudness:\s*I:\s*([-+]?\d+(?:\.\d+)?)\s*LUFS", summary[1])
    true_peak = re.search(r"True peak:\s*Peak:\s*([-+]?\d+(?:\.\d+)?)\s*dBFS", summary[1])
    if not loudness or not true_peak:
        raise RenderError("audio_output_measurement_failed")
    return float(loudness.group(1)), float(true_peak.group(1))


def map_source_intervals_to_samples(time_map: CanonicalTimeMap, intervals_us: tuple[tuple[int, int], ...],
                                    sample_rate: int = SAMPLE_RATE) -> tuple[tuple[int, int], ...]:
    mapped = []
    for start_us, end_us in intervals_us:
        if (type(start_us) is not int or type(end_us) is not int or start_us < 0
                or end_us <= start_us or end_us > time_map.source_duration_us):
            raise RenderError("audio_speech_interval_invalid")
        start = time_map.quantize_sample(time_map.forward(start_us), sample_rate)
        end = time_map.quantize_sample(time_map.forward(end_us), sample_rate)
        if end > start:
            mapped.append((start, end))
    return tuple(mapped)


def _merge_sample_intervals(intervals: tuple[tuple[int, int], ...], total: int,
                            merge_gap: int) -> tuple[tuple[int, int], ...]:
    checked = []
    for start, end in intervals:
        if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > total:
            raise RenderError("audio_speech_interval_invalid")
        checked.append((start, end))
    merged: list[list[int]] = []
    for start, end in sorted(checked):
        if merged and start - merged[-1][1] <= merge_gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((start, end) for start, end in merged)


def adaptive_original_gain_envelope(sample_count: int, source_speech_intervals: tuple[tuple[int, int], ...],
                                    narration_intervals: tuple[tuple[int, int], ...],
                                    profile: AudioMixProfile | None = None) -> np.ndarray:
    profile = profile or AudioMixProfile()
    if type(sample_count) is not int or sample_count <= 0:
        raise RenderError("audio_sample_count_invalid")
    pre = round(profile.pre_duck_ms * SAMPLE_RATE / 1000)
    release = round(profile.release_ms * SAMPLE_RATE / 1000)
    merge_gap = round(profile.merge_gap_ms * SAMPLE_RATE / 1000)
    envelope = np.full(sample_count, profile.original_idle_gain, dtype=np.float32)

    def apply_events(intervals: tuple[tuple[int, int], ...], gain: float) -> None:
        for start, end in _merge_sample_intervals(intervals, sample_count, merge_gap):
            ramp_start = max(0, start - pre)
            ramp_count = start - ramp_start
            if ramp_count:
                ramp = np.linspace(profile.original_idle_gain, gain, ramp_count + 1,
                                   dtype=np.float32)[1:]
                envelope[ramp_start:start] = np.minimum(envelope[ramp_start:start], ramp)
            envelope[start:end] = np.minimum(envelope[start:end], gain)
            release_end = min(sample_count, end + release)
            release_count = release_end - end
            if release_count:
                ramp = np.linspace(gain, profile.original_idle_gain, release_count + 1,
                                   dtype=np.float32)[1:]
                envelope[end:release_end] = np.minimum(envelope[end:release_end], ramp)

    apply_events(source_speech_intervals, profile.original_speech_gain)
    apply_events(narration_intervals, profile.original_narration_gain)
    if (not np.isfinite(envelope).all() or np.min(envelope) < 0
            or np.max(envelope) > profile.original_idle_gain):
        raise RenderError("audio_gain_envelope_invalid")
    return envelope


def apply_adaptive_original_ducking(retimed_original_path: Path, output_path: Path, *,
                                    source_speech_intervals_us: tuple[tuple[int, int], ...],
                                    narration_intervals_samples: tuple[tuple[int, int], ...],
                                    time_map: CanonicalTimeMap, sync_plan_sha256: str,
                                    source_audio_sha256: str, retimed_audio_sha256: str,
                                    profile: AudioMixProfile | None = None) -> VerifiedDuckedOriginal:
    profile = profile or AudioMixProfile()
    original_hash, _ = sha256_file(retimed_original_path)
    if original_hash != retimed_audio_sha256:
        raise RenderError("audio_source_integrity_failed")
    original, rate, channels = read_pcm_wav(retimed_original_path)
    if original.shape[0] != time_map.quantize_sample(time_map.output_duration_us, rate):
        raise RenderError("audio_timeline_alignment_invalid")
    source_intervals = map_source_intervals_to_samples(time_map, source_speech_intervals_us, rate)
    envelope = adaptive_original_gain_envelope(original.shape[0], source_intervals,
                                               narration_intervals_samples, profile)
    ducked = original * envelope[:, None]
    _write_pcm16(output_path, ducked)
    digest, _ = sha256_file(output_path)
    verified = verify_stem(output_path, digest, original.shape[0], channels)
    envelope_hash = hashlib.sha256(envelope.astype("<f4", copy=False).tobytes()).hexdigest()
    return VerifiedDuckedOriginal(output_path, digest, source_audio_sha256, retimed_audio_sha256, sync_plan_sha256,
                                  profile.fingerprint, rate, verified["sample_count"], channels, envelope_hash)


def mix_ducked_original_and_narration(original: VerifiedDuckedOriginal | None, narration_path: Path,
                                      output_path: Path, *, sync_plan_sha256: str,
                                      profile: AudioMixProfile | None = None,
                                      ffmpeg_executable: str | None = None,
                                      cancelled: Callable[[], bool] = lambda: False) -> VerifiedAudioMix:
    profile = profile or AudioMixProfile()
    ffmpeg = ffmpeg_executable or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RenderError("render_ffmpeg_unavailable")
    narration_hash, _ = sha256_file(narration_path)
    narration, rate, narration_channels = read_pcm_wav(narration_path)
    if narration_channels != 1:
        raise RenderError("stem_alignment_invalid")
    if original is None:
        channels = 1
        source_audio_hash = None
        source_audio = np.zeros((narration.shape[0], channels), dtype=np.float32)
    else:
        if (original.sync_plan_sha256 != sync_plan_sha256 or original.profile_fingerprint != profile.fingerprint
                or original.sample_rate != rate):
            raise RenderError("audio_original_provenance_invalid")
        original_hash, _ = sha256_file(original.path)
        if original_hash != original.sha256:
            raise RenderError("audio_source_integrity_failed")
        source_audio, original_rate, channels = read_pcm_wav(original.path)
        if (original_rate != rate or source_audio.shape[0] != narration.shape[0]
                or channels != original.channel_count or original.sample_count != narration.shape[0]):
            raise RenderError("stem_alignment_invalid")
        source_audio_hash = original.source_audio_sha256
    narration = _align_narration(narration, channels, source_audio.shape[0])
    pre_limiter = source_audio + narration * profile.narration_gain
    ceiling = 10.0 ** (profile.limiter_ceiling_dbfs / 20.0)
    peak = float(np.max(np.abs(pre_limiter))) if pre_limiter.size else 0.0
    if peak > ceiling:
        pre_limiter *= ceiling / peak

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="render-audio-mix-", dir=output_path.parent) as work_dir:
        pre_path = Path(work_dir) / "pre-loudness.wav"
        _write_pcm16(pre_path, pre_limiter)
        duration_seconds = source_audio.shape[0] / rate
        filter_graph = (f"loudnorm=I={profile.loudness_target_lufs}:TP={profile.true_peak_limit_dbfs}:LRA=11:print_format=json,"
                        f"alimiter=limit={ceiling:.8f}:level=false,apad,atrim=duration={duration_seconds:.12f},asetpts=N/SR/TB")
        _stdout, stderr = run_audio_process([ffmpeg, "-hide_banner", "-nostats", "-i", str(pre_path), "-af", filter_graph,
                                             "-ar", str(rate), "-c:a", "pcm_s16le", "-y", str(output_path)],
                                            timeout_seconds=600, cancelled=cancelled)
        if not output_path.is_file() or output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
            raise RenderError("audio_mix_failed")
        report = stderr.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(report[report.rfind("{", 0, report.rfind("}")) : report.rfind("}") + 1])
        pre_loudness = float(parsed["input_i"])
        pre_true_peak = float(parsed["input_tp"])
        loudness = float(parsed["output_i"])
        true_peak = float(parsed["output_tp"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        pre_loudness = pre_true_peak = loudness = true_peak = None
    mixed, mixed_rate, mixed_channels = read_pcm_wav(output_path)
    if mixed_rate != SAMPLE_RATE or mixed_channels != channels or mixed.shape[0] != source_audio.shape[0]:
        output_path.unlink(missing_ok=True)
        raise RenderError("audio_validation_failed")
    loudness, true_peak = measure_audio_loudness_true_peak(output_path, ffmpeg, cancelled=cancelled)
    if true_peak > profile.true_peak_limit_dbfs + 0.1:
        output_path.unlink(missing_ok=True)
        raise RenderError("audio_true_peak_exceeded")
    digest, _ = sha256_file(output_path)
    clipped = int(np.count_nonzero(np.abs(mixed) >= 1.0))
    return VerifiedAudioMix(output_path, digest, rate, mixed.shape[0], mixed_channels,
                            sync_plan_sha256, source_audio_hash, narration_hash,
                            profile.fingerprint, pre_loudness, pre_true_peak, loudness, true_peak, clipped)


def retime_background_wav(source_path: Path, output_path: Path, time_map: CanonicalTimeMap,
                          *, source_start_sample: int = 0, ffmpeg_executable: str | None = None,
                          correction_limit_samples: int = 1024, crossfade_samples: int = 240,
                          cancelled: Callable[[], bool] = lambda: False) -> dict:
    """Map the original soundtrack through canonical intervals with absolute boundaries."""
    ffmpeg = ffmpeg_executable or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RenderError("background_retime_failed")
    source_hash, _ = sha256_file(source_path)
    source, _, channels = read_pcm_wav(source_path)
    if type(source_start_sample) is not int or correction_limit_samples < 0 or crossfade_samples < 0:
        raise RenderError("background_retime_failed")
    source_end_sample = source_start_sample + source.shape[0]
    source_timeline_samples = time_map.quantize_sample(time_map.source_duration_us, SAMPLE_RATE)
    output_timeline_samples = time_map.quantize_sample(time_map.output_duration_us, SAMPLE_RATE)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pieces: list[np.ndarray] = []
    measurements = []
    with tempfile.TemporaryDirectory(prefix="background-retime-", dir=output_path.parent) as work:
        for index, interval in enumerate(time_map.intervals):
            source_start = time_map.quantize_sample(interval.source_start_us, SAMPLE_RATE)
            source_end = time_map.quantize_sample(interval.source_end_us, SAMPLE_RATE)
            target_start = time_map.quantize_sample(interval.output_start_us, SAMPLE_RATE)
            target_end = time_map.quantize_sample(interval.output_end_us, SAMPLE_RATE)
            source_count, target_count = source_end - source_start, target_end - target_start
            if source_count <= 0 or target_count <= 0:
                raise RenderError("background_retime_failed")
            segment = np.zeros((source_count, channels), dtype=np.float32)
            copy_start, copy_end = max(source_start, source_start_sample), min(source_end, source_end_sample)
            if copy_end > copy_start:
                segment[copy_start - source_start:copy_end - source_start] = source[copy_start - source_start_sample:copy_end - source_start_sample]
            mode = interval.kind
            actual_before = source_count
            boundary_correction = 0
            if interval.kind == "RETIMED":
                covered_start, covered_end = max(source_start, source_start_sample), min(source_end, source_end_sample)
                if covered_end <= covered_start:
                    segment = np.zeros((target_count, channels), dtype=np.float32)
                    actual_before = target_count
                    mode = "RETIMED_SILENCE"
                else:
                    target_covered_start = target_start + math.floor(
                        (covered_start - source_start) * target_count / source_count + 0.5)
                    target_covered_end = target_start + math.floor(
                        (covered_end - source_start) * target_count / source_count + 0.5)
                    covered_source_count = covered_end - covered_start
                    covered_target_count = target_covered_end - target_covered_start
                    if covered_target_count <= 0:
                        raise RenderError("background_retime_failed")
                    audio_only = segment[covered_start - source_start:covered_end - source_start]
                    tempo = covered_source_count / covered_target_count
                    input_path, result_path = Path(work) / f"segment-{index}.wav", Path(work) / f"retimed-{index}.wav"
                    _write_pcm16(input_path, audio_only)
                    run_audio_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(input_path),
                                       "-af", f"atempo={tempo:.12f}", "-ar", str(SAMPLE_RATE),
                                       "-c:a", "pcm_s16le", "-y", str(result_path)],
                                      timeout_seconds=600, cancelled=cancelled)
                    if not result_path.is_file():
                        raise RenderError("background_retime_failed")
                    adjusted, _, _ = read_pcm_wav(result_path)
                    actual_before = adjusted.shape[0]
                    if abs(actual_before - covered_target_count) > correction_limit_samples:
                        raise RenderError("background_retime_failed")
                    boundary_correction = covered_target_count - actual_before
                    if actual_before > covered_target_count:
                        adjusted = adjusted[:covered_target_count]
                    elif actual_before < covered_target_count:
                        adjusted = np.pad(adjusted, ((0, covered_target_count - actual_before), (0, 0)))
                    segment = np.zeros((target_count, channels), dtype=np.float32)
                    local_start = target_covered_start - target_start
                    segment[local_start:local_start + covered_target_count] = adjusted[:covered_target_count]
                    mode = f"RETIMED_ATEMPO_{tempo:.9f}"
            elif interval.kind == "UNCHANGED":
                if abs(source_count - target_count) > correction_limit_samples:
                    raise RenderError("background_retime_failed")
                boundary_correction = target_count - source_count
                if source_count > target_count:
                    segment = segment[:target_count]
                elif source_count < target_count:
                    segment = np.pad(segment, ((0, target_count - source_count), (0, 0)))
            else:
                raise RenderError("background_retime_failed")
            pieces.append(segment)
            measurements.append({"interval_id": interval.interval_id, "kind": interval.kind,
                                 "source_start_sample": source_start, "source_sample_count": source_count,
                                 "target_start_sample": target_start, "target_sample_count": target_count,
                                 "actual_before_boundary_correction": target_count - boundary_correction,
                                 "boundary_correction_samples": boundary_correction,
                                 "processing": mode})

    output = np.concatenate(pieces, axis=0) if pieces else np.zeros((0, channels), dtype=np.float32)
    if output.shape[0] != output_timeline_samples:
        raise RenderError("background_retime_drift")
    applied = []
    for index in range(1, len(time_map.intervals)):
        if time_map.intervals[index - 1].kind == "UNCHANGED" and time_map.intervals[index].kind == "UNCHANGED":
            continue
        boundary = time_map.quantize_sample(time_map.intervals[index].output_start_us, SAMPLE_RATE)
        width = min(crossfade_samples, boundary, output.shape[0] - boundary)
        if width:
            phase = np.linspace(0.0, 1.0, width, endpoint=True, dtype=np.float32)[:, None]
            before, after = output[boundary - width:boundary].copy(), output[boundary:boundary + width].copy()
            output[boundary - width:boundary] = before * (1.0 - phase) + after * phase
            applied.append({"output_boundary_sample": boundary, "crossfade_samples": width})
    _write_pcm16(output_path, output)
    output_hash, output_size = sha256_file(output_path)
    verified = verify_stem(output_path, output_hash, output_timeline_samples, channels)
    return {"source_sha256": source_hash, "output_sha256": output_hash, "output_size": output_size,
            "sample_rate": SAMPLE_RATE, "source_sample_count": source.shape[0],
            "source_start_sample": source_start_sample, "source_timeline_sample_count": source_timeline_samples,
            "output_sample_count": verified["sample_count"], "channel_count": channels,
            "intervals": measurements, "crossfades": applied,
            "boundary_correction_limit_samples": correction_limit_samples,
            "silence_valid": bool(not np.any(output))}
