"""Core RENDER-01A validation, Canonical TimeMap execution and verified MP4 output.

This module contains the shared production encode path; previews are bounded prefixes of the same validated plan.
"""

from __future__ import annotations

import hashlib
from itertools import zip_longest
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from contextlib import closing
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

import av

_NVENC_SMOKE_CACHE: dict[str, tuple[float, bool, str]] = {}
_NVENC_SMOKE_LOCK = threading.Lock()
_NVENC_SMOKE_CACHE_TTL_SECONDS = 60.0

if TYPE_CHECKING:
    from app.render_audio import VerifiedAudioMix

from app.artifacts import ArtifactError
from app.database import Database
from app.media import MediaError
from app.render_errors import RenderError
from app.render_subtitles import SUBTITLE_FONT_NAME, SubtitleRegionPlan, build_subtitle_ass
from app.sync import SyncError, SyncService, _canonical, _dependency_identity, _digest
from app.sync_domain import CanonicalTimeMap, SyncInputError, TimeMapInterval


@dataclass(frozen=True)
class RenderUnit:
    unit_id: str
    audio_path: Path
    audio_sha256: str
    sample_rate: int
    sample_count: int
    output_start_sample: int
    output_end_sample: int
    translated_text: str = ""


@dataclass(frozen=True)
class RenderOptions:
    mute_original_audio: bool = False
    horizontal_flip: bool = False
    subtitle_replacement_enabled: bool = False
    subtitle_region_plan: SubtitleRegionPlan | None = None

    def __post_init__(self) -> None:
        if (type(self.mute_original_audio) is not bool or type(self.horizontal_flip) is not bool
                or type(self.subtitle_replacement_enabled) is not bool
                or (self.subtitle_replacement_enabled and self.subtitle_region_plan is None)):
            raise RenderError("render_options_invalid")


@dataclass(frozen=True)
class RenderPlan:
    project_id: str
    sync_plan_id: str
    sync_plan_sha256: str
    active_plan_generation: int
    active_plan_lock_version: int
    source_path: Path
    source_sha256: str
    source_file_size: int
    source_generation: int
    source_timeline_origin_us: int
    time_map: CanonicalTimeMap
    units: tuple[RenderUnit, ...]
    translation_revision_id: str
    translation_generation: int
    tts_manifest_artifact_id: str
    tts_manifest_sha256: str
    sample_rate: int = 48_000
    profile_id: str = "adaptive-original-duck-v1"
    source_transcript_revision_id: str | None = None
    source_asr_run_id: str | None = None
    source_speech_intervals_us: tuple[tuple[int, int], ...] = ()
    options: RenderOptions = RenderOptions()
    preview_duration_us: int | None = None

    @property
    def output_sample_count(self) -> int:
        return self.time_map.quantize_sample(self.time_map.output_duration_us, self.sample_rate)

    @property
    def profile_fingerprint(self) -> str:
        payload = {"profile_id": self.profile_id, "video_codec_policy": "h264_nvenc_smoke_with_libx264_fallback",
                   "pixel_policy": "preserve-even-yuv420-odd-yuv444", "audio_codec": "aac",
                   "sample_rate": self.sample_rate,
                   "mute_original_audio": self.options.mute_original_audio,
                   "horizontal_flip": self.options.horizontal_flip,
                   "subtitle_replacement_enabled": self.options.subtitle_replacement_enabled,
                   "subtitle_region_plan_sha256": (self.options.subtitle_region_plan.fingerprint
                       if self.options.subtitle_replacement_enabled and self.options.subtitle_region_plan else None),
                   "subtitle_font_name": SUBTITLE_FONT_NAME if self.options.subtitle_replacement_enabled else None,
                   "subtitle_font_sha256": hashlib.sha256(
                       (Path(__file__).parent / "assets" / "fonts" / "NotoSans-Regular.ttf").read_bytes()).hexdigest()
                       if self.options.subtitle_replacement_enabled else None,
                   "preview_duration_us": self.preview_duration_us}
        return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RenderEvidence:
    output_path: Path
    sha256: str
    file_size: int
    wall_seconds: float
    source_frame_count: int
    output_frame_count: int
    source_duration_us: int
    planned_duration_us: int
    output_duration_us: int
    output_audio_sample_count: int
    output_audio_decoded_sample_count: int
    output_audio_sample_rate: int
    output_audio_duration_us: int
    max_frame_pts_error_us: Fraction
    frame_tolerance_us: Fraction
    last_frame_duration_us: Fraction
    output_width: int
    output_height: int
    video_time_base: str
    output_audio_loudness_lufs: float
    output_audio_true_peak_dbfs: float
    profile_fingerprint: str = ""
    subtitle_timing_manifest: dict | None = None
    encoder: str = "libx264"
    encoder_selection_reason: str = ""


def _fraction(value: Any, code: str) -> Fraction:
    try:
        result = Fraction(str(value))
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        raise RenderError(code) from exc
    return result


def _sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
                size += len(block)
    except OSError as exc:
        raise RenderError("render_input_unavailable") from exc
    return digest.hexdigest(), size


def _terminate_process_tree(process: subprocess.Popen) -> None:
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


def _timeline_from_json(value: Any) -> CanonicalTimeMap:
    if not isinstance(value, list) or not value:
        raise RenderError("render_timemap_invalid")
    try:
        intervals = tuple(TimeMapInterval(
            interval_id=item["interval_id"], source_start_us=item["source_start_us"],
            source_end_us=item["source_end_us"], output_start_us=item["output_start_us"],
            output_end_us=item["output_end_us"], kind=item["kind"], unit_id=item.get("unit_id"))
            for item in value)
        result = CanonicalTimeMap(intervals[-1].source_end_us, intervals[-1].output_end_us, intervals)
    except (KeyError, TypeError, ValueError, SyncInputError) as exc:
        raise RenderError("render_timemap_invalid") from exc
    for item, interval in zip(value, result.intervals):
        numerator, denominator = item.get("video_rate_numerator"), item.get("video_rate_denominator")
        if type(numerator) is not int or type(denominator) is not int or denominator <= 0:
            raise RenderError("render_timemap_invalid")
        if Fraction(numerator, denominator) != interval.video_rate:
            raise RenderError("render_timemap_rate_mismatch")
    return result


def _map_fraction(time_map: CanonicalTimeMap, source_time_us: Fraction) -> Fraction:
    if source_time_us < 0 or source_time_us > time_map.source_duration_us:
        raise RenderError("render_source_pts_out_of_bounds")
    if source_time_us == time_map.source_duration_us:
        return Fraction(time_map.output_duration_us)
    for interval in time_map.intervals:
        if interval.source_start_us <= source_time_us < interval.source_end_us:
            return Fraction(interval.output_start_us) + (
                (source_time_us - interval.source_start_us) * interval.output_duration_us
                / interval.source_duration_us)
    raise RenderError("render_source_pts_unmapped")


def compile_setpts_expression(time_map: CanonicalTimeMap, source_timeline_origin_us: int) -> str:
    """Compile one piecewise rational expression; no rounded display rates are used."""
    expression = "PTS"
    for interval in reversed(time_map.intervals):
        source_start = interval.source_start_us + source_timeline_origin_us
        source_end = interval.source_end_us + source_timeline_origin_us
        relative = f"(PTS-{source_timeline_origin_us}-{interval.source_start_us})"
        mapped = (f"({interval.output_start_us}+{relative}*{interval.output_duration_us}/"
                  f"{interval.source_duration_us})")
        expression = f"if(lt(PTS,{source_end}),{mapped},{expression})"
    return f"settb=expr=1/1000000,setpts='{expression}'"


class RenderInputValidator:
    """Re-reads authoritative state; SyncService.status() is not treated as deep validation."""

    def __init__(self, database: Database, sync: SyncService):
        self.database, self.sync, self.artifacts, self.media = database, sync, sync.artifacts, sync.media

    def prepare(self, project_id: str, sync_plan_id: str) -> RenderPlan:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT * FROM sync_plans WHERE project_id=? AND id=?",
                                     (project_id, sync_plan_id)).fetchone()
            active = connection.execute("SELECT plan_id,generation,lock_version FROM project_active_sync_plans WHERE project_id=?",
                                        (project_id,)).fetchone()
            manifest_row = connection.execute("""SELECT id FROM artifacts WHERE project_id=? AND producer_job_id=?
                AND kind='sync_plan_manifest' AND status='READY' ORDER BY published_at DESC LIMIT 1""",
                (project_id, row["producer_job_id"] if row else "")).fetchone()
        if row is None or not active or active["plan_id"] != sync_plan_id or row["status"] != "APPROVED":
            raise RenderError("render_sync_plan_not_active_approved")
        if row["conflict_count"] != 0 or not manifest_row:
            raise RenderError("render_sync_plan_conflicted_or_manifest_missing")
        try:
            plan_json = json.loads(row["plan_json"])
            dependencies = json.loads(row["dependencies_json"])
            if _digest(plan_json) != row["plan_sha256"]:
                raise RenderError("render_sync_plan_digest_invalid")
            manifest = self.artifacts.verify_ready(manifest_row["id"], project_id)
            manifest_path = self.artifacts._path(manifest["managed_relative_path"])
            manifest_bytes = manifest_path.read_bytes()
            if hashlib.sha256(manifest_bytes).hexdigest() != manifest["sha256"]:
                raise RenderError("render_sync_manifest_integrity_failed")
            manifest_json = json.loads(manifest_bytes.decode("utf-8"))
            if _canonical(manifest_json) != _canonical(plan_json) or manifest["content_fingerprint"] != row["plan_sha256"]:
                raise RenderError("render_sync_manifest_plan_mismatch")
            inputs = self.sync._current_inputs(project_id)
        except (ArtifactError, MediaError, SyncError, OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, RenderError):
                raise
            raise RenderError("render_dependency_validation_failed") from exc
        live_dependencies = {"source": inputs["source"],
            "translation_revision_id": inputs["run"]["translation_revision_id"],
            "translation_fingerprint": inputs["run"]["revision_fingerprint"],
            "translation_generation": inputs["revision_generation"], "tts_run_id": inputs["run"]["id"],
            "tts_input_fingerprint": inputs["run"]["input_fingerprint"],
            "tts_manifest_artifact_id": inputs["manifest"]["id"],
            "tts_manifest_sha256": inputs["manifest"]["sha256"]}
        if _canonical(live_dependencies) != _canonical(dependencies):
            raise RenderError("render_sync_dependencies_stale")
        if (plan_json.get("schema_version") != 1 or plan_json.get("kind") != "adaptive_sync_plan"
                or plan_json.get("project_id") != project_id or plan_json.get("conflict_count") != 0
                or plan_json.get("source") != dependencies.get("source")
                or plan_json.get("translation_revision_id") != dependencies.get("translation_revision_id")
                or plan_json.get("translation_fingerprint") != dependencies.get("translation_fingerprint")
                or plan_json.get("tts_run_id") != dependencies.get("tts_run_id")
                or plan_json.get("tts_manifest_artifact_id") != dependencies.get("tts_manifest_artifact_id")
                or plan_json.get("tts_manifest_sha256") != dependencies.get("tts_manifest_sha256")
                or row["source_sha256"] != dependencies.get("source", {}).get("sha256")
                or row["source_generation"] != dependencies.get("source", {}).get("generation")
                or row["translation_revision_id"] != dependencies.get("translation_revision_id")
                or row["translation_fingerprint"] != dependencies.get("translation_fingerprint")
                or row["tts_run_id"] != dependencies.get("tts_run_id")
                or row["tts_manifest_artifact_id"] != dependencies.get("tts_manifest_artifact_id")):
            raise RenderError("render_sync_record_mismatch")
        time_map = _timeline_from_json(plan_json.get("time_map"))
        if time_map.source_duration_us != plan_json.get("source_duration_us") or time_map.output_duration_us != plan_json.get("output_duration_us"):
            raise RenderError("render_timemap_duration_mismatch")
        if time_map.source_duration_us != inputs["source"]["duration_us"]:
            raise RenderError("render_source_duration_mismatch")
        manifest_units = {item["unit_id"]: item for item in inputs["units"]}
        units_by_id: dict[str, RenderUnit] = {}
        previous_end = -1
        previous_position = -1
        plan_units = plan_json.get("units")
        if (not isinstance(plan_units, list) or len(plan_units) != len(manifest_units)
                or len({item.get("unit_id") for item in plan_units if isinstance(item, dict)}) != len(plan_units)):
            raise RenderError("render_unit_mapping_invalid")
        for item in plan_units:
            unit_id = item.get("unit_id")
            current = manifest_units.get(unit_id)
            if (not current or item.get("action") == "CONFLICT" or item.get("conflict_code")
                    or item.get("logical_unit_key") != current["logical_unit_key"]
                    or item.get("position") != current["position"]
                    or item.get("source_start_us") != current["start_us"]
                    or item.get("source_end_us") != current["end_us"]
                    or item.get("translation_revision_id") != inputs["run"]["translation_revision_id"]):
                raise RenderError("render_unit_mapping_invalid")
            start_sample, end_sample = item.get("output_start_sample"), item.get("output_end_sample")
            artifact_id, expected_hash = item.get("audio_artifact_id"), item.get("audio_sha256")
            count, rate = item.get("sample_count"), item.get("sample_rate")
            if (type(start_sample) is not int or type(end_sample) is not int or type(count) is not int
                    or type(rate) is not int or rate != 48_000 or count <= 0
                    or end_sample != start_sample + count or start_sample < previous_end
                    or item["position"] <= previous_position or end_sample > time_map.quantize_sample(time_map.output_duration_us, rate)
                    or not isinstance(artifact_id, str) or not isinstance(expected_hash, str)):
                raise RenderError("render_narration_placement_invalid")
            start_us = time_map.forward(item["source_start_us"]) + item.get("manual_offset_us", 0)
            if time_map.quantize_sample(start_us, rate) != start_sample:
                raise RenderError("render_narration_placement_mismatch")
            gap_used = item.get("gap_used_us")
            if type(gap_used) is not int or gap_used < 0:
                raise RenderError("render_narration_placement_invalid")
            allowed_end = time_map.forward(item["source_end_us"]) + gap_used
            if end_sample > time_map.quantize_sample(allowed_end, rate):
                raise RenderError("render_narration_placement_outside_unit_region")
            try:
                artifact = self.artifacts.verify_ready(artifact_id, project_id)
                if artifact["sha256"] != expected_hash or artifact["kind"] not in {"sync_audio", "vieneu_audio"}:
                    raise RenderError("render_audio_identity_mismatch")
                audio_path = self.artifacts._path(artifact["managed_relative_path"])
                with wave.open(str(audio_path), "rb") as source_wav:
                    if (source_wav.getframerate() != rate or source_wav.getnframes() != count
                            or source_wav.getnchannels() != 1 or source_wav.getsampwidth() != 2
                            or source_wav.getcomptype() != "NONE"):
                        raise RenderError("render_audio_sample_mismatch")
            except (ArtifactError, wave.Error, OSError) as exc:
                if isinstance(exc, RenderError):
                    raise
                raise RenderError("render_audio_artifact_invalid") from exc
            translated_text = current.get("accepted_text")
            if not isinstance(translated_text, str) or not translated_text.strip():
                raise RenderError("render_subtitle_caption_mapping_invalid")
            units_by_id[unit_id] = RenderUnit(unit_id, audio_path, expected_hash, rate, count,
                                              start_sample, end_sample, translated_text)
            previous_end, previous_position = end_sample, item["position"]
        for interval in time_map.intervals:
            if interval.kind == "RETIMED":
                mapped = units_by_id.get(interval.unit_id or "")
                if (mapped is None or next((item for item in plan_units if item["unit_id"] == interval.unit_id), {}).get("source_start_us") != interval.source_start_us
                        or next((item for item in plan_units if item["unit_id"] == interval.unit_id), {}).get("source_end_us") != interval.source_end_us):
                    raise RenderError("render_timemap_unit_missing")
        translation_revision_id = inputs["run"].get("translation_revision_id")
        if not isinstance(translation_revision_id, str):
            raise RenderError("render_source_transcript_missing")
        with closing(self.database.connect()) as connection:
            transcript = connection.execute(
                """SELECT t.transcript_revision_id,r.run_id,r.status,p.revision_id AS active_revision_id
                   FROM translation_runs t JOIN transcript_revisions r
                   ON r.project_id=t.project_id AND r.id=t.transcript_revision_id
                   LEFT JOIN project_active_transcript_revisions p ON p.project_id=t.project_id
                   WHERE t.project_id=? AND t.id=(SELECT run_id FROM translation_revisions
                   WHERE project_id=? AND id=?)""", (project_id, project_id, translation_revision_id)).fetchone()
            transcript_revision_id = transcript["transcript_revision_id"] if transcript else None
            if (transcript is None or transcript["status"] != "ACCEPTED"
                    or transcript["active_revision_id"] != transcript_revision_id):
                raise RenderError("render_source_transcript_stale")
            asr_rows = connection.execute(
                "SELECT start_us,end_us FROM segments WHERE project_id=? AND run_id=? ORDER BY position",
                (project_id, transcript["run_id"])).fetchall()
        source_speech_intervals = tuple((int(item["start_us"]), int(item["end_us"])) for item in asr_rows)
        if any(start < 0 or end <= start or end > time_map.source_duration_us
               for start, end in source_speech_intervals):
            raise RenderError("render_source_transcript_invalid")
        with closing(self.database.connect()) as connection:
            translation_text_rows = connection.execute(
                "SELECT unit_id,final_text FROM translation_revision_units WHERE revision_id=? ORDER BY position",
                (translation_revision_id,)).fetchall()
        translated_text_by_unit = {item["unit_id"]: item["final_text"] for item in translation_text_rows}
        if (len(translated_text_by_unit) != len(units_by_id)
                or set(translated_text_by_unit) != set(units_by_id)
                or any(not isinstance(text, str) or not text.strip() for text in translated_text_by_unit.values())):
            raise RenderError("render_translation_mapping_invalid")
        units_by_id = {unit_id: replace(unit, translated_text=translated_text_by_unit[unit_id])
                       for unit_id, unit in units_by_id.items()}
        source = self.media.get_transcription_source(project_id, dependencies["source"]["asset_id"])
        source_probe = probe_media(source["path"])
        if (source["sha256"] != dependencies["source"]["sha256"] or source["file_size"] != dependencies["source"].get("file_size")
                or source_probe["video_width"] <= 0 or source_probe["video_height"] <= 0
                or source_probe["video_presentation_start_us"] != inputs["source"]["presentation_start_us"]
                or source_probe["video_presentation_start_us"] + source_probe["video_presentation_duration_us"] != time_map.source_duration_us):
            raise RenderError("render_source_validation_failed")
        return RenderPlan(project_id, sync_plan_id, row["plan_sha256"],
                          active["generation"], active["lock_version"], source["path"], source["sha256"],
                          source["file_size"], dependencies["source"]["generation"],
                          source_probe["timeline_origin_us"], time_map,
                          tuple(units_by_id[item["unit_id"]] for item in sorted(plan_units, key=lambda x: x["position"])),
                          dependencies["translation_revision_id"], dependencies["translation_generation"],
                          dependencies["tts_manifest_artifact_id"], dependencies["tts_manifest_sha256"],
                          source_transcript_revision_id=transcript_revision_id,
                          source_asr_run_id=transcript["run_id"],
                          source_speech_intervals_us=source_speech_intervals)


def probe_media(path: Path, ffprobe_executable: str | None = None) -> dict[str, Any]:
    executable = ffprobe_executable or shutil.which("ffprobe")
    if not executable:
        raise RenderError("render_ffprobe_unavailable")
    result = subprocess.run([executable, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False)
    if result.returncode:
        raise RenderError("render_ffprobe_failed")
    try:
        value = json.loads(result.stdout.decode("utf-8"))
        fmt = value["format"]
        video = next(stream for stream in value["streams"] if stream.get("codec_type") == "video")
        audio = next((stream for stream in value["streams"] if stream.get("codec_type") == "audio"), None)
        origin = round(float(fmt.get("start_time", 0) or 0) * 1_000_000)
        duration = round(float(fmt["duration"]) * 1_000_000)
        video_start = round((float(video.get("start_time", fmt.get("start_time", 0)) or 0)
                             - float(fmt.get("start_time", 0) or 0)) * 1_000_000)
        video_duration = round(float(video.get("duration", 0) or 0) * 1_000_000)
        subtitle_streams = tuple({"index": int(stream["index"]),
                "codec_name": stream.get("codec_name"), "time_base": stream.get("time_base"),
                "start_time": stream.get("start_time"), "duration_ts": stream.get("duration_ts"),
                "duration": stream.get("duration"),
                "language": (stream.get("tags") or {}).get("language")}
                for stream in value["streams"] if stream.get("codec_type") == "subtitle")
        return {"timeline_origin_us": origin, "duration_us": duration,
                "video_presentation_start_us": video_start,
                "video_presentation_duration_us": video_duration or max(0, duration - video_start),
                "video_width": int(video["width"]), "video_height": int(video["height"]),
                "video_time_base": video["time_base"], "video_codec": video.get("codec_name"),
                "avg_frame_rate": video.get("avg_frame_rate"), "r_frame_rate": video.get("r_frame_rate"),
                "sample_aspect_ratio": video.get("sample_aspect_ratio"), "display_aspect_ratio": video.get("display_aspect_ratio"),
                "rotation": _rotation(video), "color_range": video.get("color_range"),
                "color_space": video.get("color_space"), "color_transfer": video.get("color_transfer"),
                "color_primaries": video.get("color_primaries"), "streams": value["streams"],
                "subtitle_streams": subtitle_streams,
                "audio": audio}
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RenderError("render_media_metadata_invalid") from exc


def _rotation(video: dict[str, Any]) -> int:
    tags = video.get("tags") or {}
    rotation = (tags.get("rotate") or 0)
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            rotation = side["rotation"]
            break
    try:
        return int(round(float(rotation))) % 360
    except (ValueError, TypeError):
        return 0


def _measure_encoded_audio(ffmpeg: str, path: Path, *, timeout_seconds: float,
                           cancelled: Callable[[], bool]) -> tuple[float, float]:
    from app.render_audio import run_audio_process

    _stdout, stderr = run_audio_process(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
         "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "NUL"],
        timeout_seconds=timeout_seconds, cancelled=cancelled)
    summary = stderr.decode("utf-8", errors="replace").rsplit("Summary:", 1)
    if len(summary) != 2:
        raise RenderError("render_encoded_audio_measurement_failed")
    loudness = re.search(r"Integrated loudness:\s*I:\s*([-+]?\d+(?:\.\d+)?)\s*LUFS", summary[1])
    true_peak = re.search(r"True peak:\s*Peak:\s*([-+]?\d+(?:\.\d+)?)\s*dBFS", summary[1])
    if not loudness or not true_peak:
        raise RenderError("render_encoded_audio_measurement_failed")
    return float(loudness.group(1)), float(true_peak.group(1))


def _verify_video_mapping(plan: RenderPlan, output: Path) -> tuple[int, int, int, Fraction, Fraction, Fraction, Fraction]:
    """Decode and compare each frame incrementally so long videos do not accumulate PTS in RAM."""
    count = width = height = 0
    time_base = Fraction(0)
    source_time_base = Fraction(0)
    max_error = Fraction(0)
    previous_output = Fraction(-1)
    last_frame_duration = Fraction(0)
    sentinel = object()
    try:
        with av.open(str(plan.source_path)) as source_container, av.open(str(output)) as output_container:
            source_stream = source_container.streams.video[0]
            output_stream = output_container.streams.video[0]
            time_base = Fraction(output_stream.time_base)
            source_time_base = Fraction(source_stream.time_base)
            decoded_source_frames = source_container.decode(source_stream)

            def expected_source_frames():
                # Preview plans are a strict prefix of the approved TimeMap. Compare
                # only source frames represented by that prefix, with its exclusive
                # source/output endpoints; the source file itself may be much longer.
                for frame in decoded_source_frames:
                    if frame.pts is None:
                        yield frame
                        continue
                    source_seconds = Fraction(frame.pts) * Fraction(frame.time_base)
                    source_time_us = source_seconds * 1_000_000 - plan.source_timeline_origin_us
                    if source_time_us < 0 or source_time_us >= plan.time_map.source_duration_us:
                        continue
                    if _map_fraction(plan.time_map, source_time_us) >= plan.time_map.output_duration_us:
                        continue
                    yield frame

            source_frames = expected_source_frames()
            output_frames = output_container.decode(output_stream)
            for source_frame, output_frame in zip_longest(source_frames, output_frames, fillvalue=sentinel):
                if source_frame is sentinel or output_frame is sentinel:
                    raise RenderError("render_frame_count_mismatch")
                if source_frame.pts is None or output_frame.pts is None:
                    raise RenderError("render_frame_pts_missing")
                source_seconds = Fraction(source_frame.pts) * Fraction(source_frame.time_base)
                output_seconds = Fraction(output_frame.pts) * Fraction(output_frame.time_base)
                if output_seconds <= previous_output:
                    raise RenderError("render_output_pts_not_monotonic")
                prior_output = previous_output
                previous_output = output_seconds
                source_time_us = source_seconds * 1_000_000 - plan.source_timeline_origin_us
                expected_output_us = _map_fraction(plan.time_map, source_time_us)
                max_error = max(max_error, abs(output_seconds * 1_000_000 - expected_output_us))
                if count == 0:
                    width, height = output_frame.width, output_frame.height
                if output_frame.duration and output_frame.duration > 0:
                    last_frame_duration = Fraction(output_frame.duration) * Fraction(output_frame.time_base) * 1_000_000
                elif prior_output >= 0:
                    last_frame_duration = output_seconds * 1_000_000 - prior_output * 1_000_000
                count += 1
    except (av.FFmpegError, OSError, IndexError) as exc:
        raise RenderError("render_decode_failed") from exc
    if count == 0:
        raise RenderError("render_video_frames_missing")
    maximum_slope = max(Fraction(item.output_duration_us, item.source_duration_us) for item in plan.time_map.intervals)
    tolerance = max(Fraction(time_base) * 1_000_000,
                    Fraction(source_time_base) * maximum_slope * 1_000_000, Fraction(1))
    return count, width, height, time_base, max_error, tolerance, max(last_frame_duration, tolerance)


def _decoded_audio(path: Path) -> tuple[int, int]:
    samples = 0
    sample_rate = 0
    try:
        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is None:
                raise RenderError("render_audio_stream_missing")
            sample_rate = stream.rate
            for frame in container.decode(stream):
                samples += frame.samples
    except (av.FFmpegError, OSError) as exc:
        raise RenderError("render_decode_failed") from exc
    return samples, sample_rate


def prefix_render_plan(plan: RenderPlan, duration_us: int, scratch: Path) -> RenderPlan:
    """Return a sample-aligned prefix plan for the shared production renderer."""
    if type(duration_us) is not int or duration_us <= 0 or not scratch.is_dir():
        raise RenderError("render_preview_duration_invalid")
    target_us = min(duration_us, plan.time_map.output_duration_us)
    target_samples = plan.time_map.quantize_sample(target_us, plan.sample_rate)
    if target_samples <= 0:
        raise RenderError("render_preview_duration_invalid")
    intervals: list[TimeMapInterval] = []
    for interval in plan.time_map.intervals:
        if interval.output_start_us >= target_us:
            break
        if interval.output_end_us <= target_us:
            intervals.append(interval)
            continue
        output_end = target_us
        exact_source_length = Fraction(interval.source_duration_us * (output_end - interval.output_start_us),
                                       interval.output_duration_us)
        source_length = (2 * exact_source_length.numerator + exact_source_length.denominator) // (2 * exact_source_length.denominator)
        source_end = min(interval.source_end_us, interval.source_start_us + max(1, source_length))
        kind = "UNCHANGED" if source_end - interval.source_start_us == output_end - interval.output_start_us else "RETIMED"
        intervals.append(TimeMapInterval(interval.interval_id, interval.source_start_us, source_end,
            interval.output_start_us, output_end, kind, interval.unit_id))
        break
    if not intervals:
        raise RenderError("render_preview_duration_invalid")
    source_end_us = intervals[-1].source_end_us
    time_map = CanonicalTimeMap(source_end_us, target_us, tuple(intervals), plan.time_map.quantization_version)
    total_samples = time_map.quantize_sample(target_us, plan.sample_rate)
    units: list[RenderUnit] = []
    for index, unit in enumerate(plan.units):
        if unit.output_start_sample >= total_samples:
            break
        end_sample = min(unit.output_end_sample, total_samples)
        sample_count = end_sample - unit.output_start_sample
        if sample_count <= 0:
            continue
        audio_path, audio_hash = unit.audio_path, unit.audio_sha256
        if sample_count != unit.sample_count:
            audio_path = scratch / f"preview-unit-{index:04d}.wav"
            try:
                with wave.open(str(unit.audio_path), "rb") as source:
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getnframes()) != (1, 2, unit.sample_rate, unit.sample_count):
                        raise RenderError("render_audio_sample_mismatch")
                    frames = source.readframes(sample_count)
                if len(frames) != sample_count * 2:
                    raise RenderError("render_audio_sample_mismatch")
                with wave.open(str(audio_path), "wb") as output:
                    output.setparams((1, 2, unit.sample_rate, sample_count, "NONE", "not compressed"))
                    output.writeframes(frames)
            except (wave.Error, OSError) as exc:
                raise RenderError("render_preview_audio_clip_failed") from exc
            audio_hash, _size = _sha256(audio_path)
        units.append(replace(unit, audio_path=audio_path, audio_sha256=audio_hash,
            sample_count=sample_count, output_end_sample=end_sample))
    subtitle_plan = plan.options.subtitle_region_plan
    if plan.options.subtitle_replacement_enabled and subtitle_plan is not None:
        events = tuple(replace(event, source_end_us=min(event.source_end_us, source_end_us))
            for event in subtitle_plan.events if event.source_start_us < source_end_us)
        masks = tuple(replace(mask, source_end_us=min(mask.source_end_us, source_end_us))
            for mask in subtitle_plan.manual_mask_intervals if mask.source_start_us < source_end_us)
        subtitle_plan = replace(subtitle_plan, events=events, manual_mask_intervals=masks)
    speech = tuple((start, min(end, source_end_us)) for start, end in plan.source_speech_intervals_us
        if start < source_end_us)
    options = replace(plan.options, subtitle_region_plan=subtitle_plan)
    return replace(plan, time_map=time_map, units=tuple(units), source_speech_intervals_us=speech,
        options=options, preview_duration_us=target_us)


def assemble_narration_wav(plan: RenderPlan, output: Path, *, chunk_frames: int = 48_000) -> int:
    """Stream verified mono PCM units into their absolute output sample positions."""
    if chunk_frames <= 0 or plan.sample_rate != 48_000:
        raise RenderError("render_audio_profile_unsupported")
    total = plan.output_sample_count
    cursor = 0
    silence = b"\0" * min(chunk_frames, 48_000) * 2
    try:
        with wave.open(str(output), "wb") as target:
            target.setparams((1, 2, plan.sample_rate, total, "NONE", "not compressed"))
            for unit in plan.units:
                if unit.output_start_sample < cursor or unit.output_end_sample != unit.output_start_sample + unit.sample_count:
                    raise RenderError("render_narration_overlap")
                if _sha256(unit.audio_path)[0] != unit.audio_sha256:
                    raise RenderError("render_audio_integrity_failed")
                gap = unit.output_start_sample - cursor
                while gap:
                    frames = min(gap, len(silence) // 2)
                    target.writeframesraw(silence[:frames * 2])
                    gap -= frames
                count = 0
                with wave.open(str(unit.audio_path), "rb") as source:
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getnframes()) != (1, 2, unit.sample_rate, unit.sample_count):
                        raise RenderError("render_audio_sample_mismatch")
                    while frames := source.readframes(chunk_frames):
                        count += len(frames) // 2
                        target.writeframesraw(frames)
                if count != unit.sample_count:
                    raise RenderError("render_audio_integrity_failed")
                cursor = unit.output_end_sample
            if cursor > total:
                raise RenderError("render_narration_out_of_bounds")
            tail = total - cursor
            while tail:
                frames = min(tail, len(silence) // 2)
                target.writeframesraw(silence[:frames * 2])
                tail -= frames
    except (wave.Error, OSError) as exc:
        output.unlink(missing_ok=True)
        raise RenderError("render_narration_assembly_failed") from exc
    with wave.open(str(output), "rb") as checked:
        if checked.getnframes() != total or checked.getframerate() != plan.sample_rate:
            raise RenderError("render_narration_sample_count_invalid")
    return total


class RenderEngine:
    def __init__(self, ffmpeg_executable: str | None = None, ffprobe_executable: str | None = None,
                 timeout_seconds: float = 3600, test_read_rate_factor: float | None = None,
                 encoder_preference: str | None = None):
        self.ffmpeg = ffmpeg_executable or shutil.which("ffmpeg")
        self.ffprobe = ffprobe_executable or shutil.which("ffprobe")
        self.timeout_seconds = timeout_seconds
        self.test_read_rate_factor = test_read_rate_factor
        self.encoder_preference = encoder_preference or os.environ.get("AUTODUB_RENDER_ENCODER", "auto")
        self.encoder_selection_reason = ""

    def _nvenc_smoke(self) -> tuple[bool, str]:
        if not self.ffmpeg: return False, "ffmpeg_unavailable"
        now = time.monotonic()
        with _NVENC_SMOKE_LOCK:
            cached = _NVENC_SMOKE_CACHE.get(self.ffmpeg)
            if cached and now - cached[0] < _NVENC_SMOKE_CACHE_TTL_SECONDS:
                return cached[1], cached[2]
        command = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
            # NVENC rejects dimensions below its minimum even when the GPU and driver work.
            "testsrc2=duration=0.25:size=320x240:rate=24", "-frames:v", "1", "-an", "-c:v", "h264_nvenc",
            "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0", "-pix_fmt", "yuv420p", "-f", "null", "-"]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=30, check=False)
            diagnostic = result.stderr.decode("utf-8", errors="replace")[-1200:]
            value = (result.returncode == 0, diagnostic or ("nvenc_smoke_pass" if result.returncode == 0 else "nvenc_smoke_failed"))
        except (OSError, subprocess.TimeoutExpired) as exc:
            value = (False, type(exc).__name__)
        with _NVENC_SMOKE_LOCK: _NVENC_SMOKE_CACHE[self.ffmpeg] = (time.monotonic(), value[0], value[1])
        return value

    def _select_encoder(self) -> str:
        if self.encoder_preference == "libx264":
            self.encoder_selection_reason = "cpu_encoder_requested"
            return "libx264"
        if self.encoder_preference not in {"auto", "h264_nvenc"}:
            raise RenderError("render_encoder_preference_invalid")
        ready, diagnostic = self._nvenc_smoke()
        diagnostic_lower = diagnostic.lower()
        safe_reason = "nvenc_smoke_failed"
        if "unknown encoder" in diagnostic_lower or "not found" in diagnostic_lower:
            safe_reason = "nvenc_encoder_unavailable"
        elif "no capable devices" in diagnostic_lower or "cannot load" in diagnostic_lower:
            safe_reason = "nvenc_device_unavailable"
        elif diagnostic in {"TimeoutExpired", "OSError"}:
            safe_reason = "nvenc_probe_timeout" if diagnostic == "TimeoutExpired" else "nvenc_probe_failed"
        self.encoder_selection_reason = "nvenc_smoke_pass" if ready else f"fallback_libx264:{safe_reason}"
        return "h264_nvenc" if ready else "libx264"

    def render_with_original_audio(self, plan: RenderPlan, scratch_parent: Path,
                                   cancelled: Callable[[], bool] = lambda: False) -> RenderEvidence:
        """Extract, TimeMap-retime, ASR/narration-duck and mix verified source audio without AI separation."""
        from app.render_audio import (AudioMixProfile, apply_adaptive_original_ducking,
                                     mix_ducked_original_and_narration, read_pcm_wav,
                                     retime_background_wav, run_audio_process, sha256_file)

        if not self.ffmpeg or not self.ffprobe:
            raise RenderError("render_media_tools_unavailable")
        if cancelled():
            raise RenderError("render_cancelled")
        with tempfile.TemporaryDirectory(prefix="render-audio-pipeline-", dir=scratch_parent) as temporary:
            workspace = Path(temporary)
            narration = workspace / "narration.wav"
            extracted = workspace / "original-source.wav"
            retimed = workspace / "original-output-timeline.wav"
            ducked_path = workspace / "original-ducked.wav"
            mixed = workspace / "verified-audio-mix.wav"
            assemble_narration_wav(plan, narration)
            if cancelled():
                raise RenderError("render_cancelled")
            profile = AudioMixProfile(profile_id=plan.profile_id)
            original = None
            source_probe = None if plan.options.mute_original_audio else probe_media(plan.source_path, self.ffprobe)
            audio_stream = source_probe.get("audio") if source_probe is not None else None
            if audio_stream is not None:
                stream_index = audio_stream.get("index")
                if type(stream_index) is not int:
                    raise RenderError("render_source_audio_metadata_invalid")
                source_channels = int(audio_stream.get("channels") or 0)
                command = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(plan.source_path),
                           "-map", f"0:{stream_index}", "-vn", "-ar", str(plan.sample_rate),
                           "-c:a", "pcm_s16le"]
                if source_channels > 2:
                    command += ["-ac", "2"]
                command += ["-y", str(extracted)]
                run_audio_process(command, timeout_seconds=self.timeout_seconds, cancelled=cancelled)
                _audio, _rate, extracted_channels = read_pcm_wav(extracted)
                if source_channels in (1, 2) and extracted_channels != source_channels:
                    raise RenderError("render_source_audio_layout_changed")
                start_time = audio_stream.get("start_time")
                try:
                    stream_start_abs_us = (round(float(start_time) * 1_000_000)
                                           if start_time not in (None, "N/A") else source_probe["timeline_origin_us"])
                except (TypeError, ValueError):
                    raise RenderError("render_source_audio_metadata_invalid")
                stream_start_relative_us = (stream_start_abs_us - source_probe["timeline_origin_us"]
                                            - source_probe["video_presentation_start_us"])
                source_start_sample = plan.time_map.quantize_sample(stream_start_relative_us, plan.sample_rate)
                retime = retime_background_wav(extracted, retimed, plan.time_map,
                                               source_start_sample=source_start_sample,
                                               ffmpeg_executable=self.ffmpeg, cancelled=cancelled)
                source_audio_hash, _ = sha256_file(extracted)
                original = apply_adaptive_original_ducking(
                    retimed, ducked_path, time_map=plan.time_map,
                    source_speech_intervals_us=plan.source_speech_intervals_us,
                    narration_intervals_samples=tuple((unit.output_start_sample, unit.output_end_sample)
                                                      for unit in plan.units),
                    sync_plan_sha256=plan.sync_plan_sha256,
                    source_audio_sha256=source_audio_hash,
                    retimed_audio_sha256=retime["output_sha256"], profile=profile)
            audio_mix = mix_ducked_original_and_narration(
                original, narration, mixed, sync_plan_sha256=plan.sync_plan_sha256,
                profile=profile, ffmpeg_executable=self.ffmpeg, cancelled=cancelled)
            return self.render(plan, scratch_parent, audio_mix=audio_mix, cancelled=cancelled)

    def render(self, plan: RenderPlan, scratch_parent: Path, *, audio_mix: "VerifiedAudioMix | None" = None,
               background_wav: Path | None = None, cancelled: Callable[[], bool] = lambda: False) -> RenderEvidence:
        if not self.ffmpeg or not self.ffprobe:
            raise RenderError("render_media_tools_unavailable")
        if not scratch_parent.is_dir():
            raise RenderError("render_scratch_unavailable")
        actual_hash, actual_size = _sha256(plan.source_path)
        if actual_hash != plan.source_sha256 or actual_size != plan.source_file_size:
            raise RenderError("render_source_changed")
        source_probe = probe_media(plan.source_path, self.ffprobe)
        if source_probe["video_width"] <= 0 or source_probe["video_height"] <= 0:
            raise RenderError("render_source_invalid")
        if audio_mix is not None and background_wav is not None:
            raise RenderError("render_audio_contract_conflict")
        if plan.options.mute_original_audio and background_wav is not None:
            raise RenderError("render_muted_original_audio_mix_invalid")
        if audio_mix is not None:
            try:
                mix_hash, _ = _sha256(audio_mix.path)
                if (mix_hash != audio_mix.sha256 or audio_mix.sync_plan_sha256 != plan.sync_plan_sha256
                        or audio_mix.sample_rate != plan.sample_rate
                        or audio_mix.sample_count != plan.output_sample_count
                        or audio_mix.channel_count not in (1, 2)
                        or (plan.options.mute_original_audio and audio_mix.source_audio_sha256 is not None)
                        or (audio_mix.source_audio_sha256 is not None and len(audio_mix.source_audio_sha256) != 64)
                        or len(audio_mix.narration_sha256) != 64
                        or len(audio_mix.profile_fingerprint) != 64):
                    raise RenderError("render_audio_mix_integrity_failed")
                with wave.open(str(audio_mix.path), "rb") as mixed:
                    if (mixed.getnchannels() != audio_mix.channel_count or mixed.getsampwidth() != 2
                            or mixed.getframerate() != plan.sample_rate or mixed.getnframes() != plan.output_sample_count
                            or mixed.getcomptype() != "NONE"):
                        raise RenderError("render_audio_mix_alignment_invalid")
            except (wave.Error, OSError) as exc:
                raise RenderError("render_audio_mix_invalid") from exc
        if background_wav is not None:
            bg_hash, _ = _sha256(background_wav)
            if len(bg_hash) != 64:
                raise RenderError("render_background_invalid")
            try:
                with wave.open(str(background_wav), "rb") as bg:
                    if bg.getnchannels() not in (1, 2) or bg.getsampwidth() != 2 or bg.getframerate() != plan.sample_rate:
                        raise RenderError("render_background_invalid")
            except (wave.Error, OSError) as exc:
                raise RenderError("render_background_invalid") from exc
        work = Path(tempfile.mkdtemp(prefix="render-core-", dir=scratch_parent))
        narration = work / "narration.wav"
        output = work / "render.mp4"
        graph = work / "filter.txt"
        try:
            if audio_mix is None:
                assemble_narration_wav(plan, narration)
            video_filter = compile_setpts_expression(plan.time_map, plan.source_timeline_origin_us)
            geometry_width, geometry_height = source_probe["video_width"], source_probe["video_height"]
            if source_probe["rotation"] % 180 != 0:
                geometry_width, geometry_height = geometry_height, geometry_width
            source_start_seconds = plan.source_timeline_origin_us / 1_000_000
            source_end_seconds = (plan.source_timeline_origin_us + plan.time_map.source_duration_us) / 1_000_000
            # Limit input frames to the source domain represented by this plan.
            # A preview prefix otherwise lets later source frames fall through the
            # piecewise setpts expression unchanged and leak into the preview.
            video_filters = [f"select='gte(t,{source_start_seconds:.6f})*lt(t,{source_end_seconds:.6f})'"]
            if plan.options.horizontal_flip:
                video_filters.append("hflip")
            video_filters.append(video_filter)
            if plan.preview_duration_us is not None:
                # setpts above sets a 1 MHz time base; end_pts is exclusive and
                # avoids retaining the boundary frame at exactly the preview end.
                video_filters.append(f"trim=end_pts={plan.preview_duration_us}")
            subtitle_validation = None
            subtitle_path = None
            if plan.options.subtitle_replacement_enabled:
                region_plan = plan.options.subtitle_region_plan
                if region_plan is None:
                    raise RenderError("render_subtitle_plan_missing")
                units = tuple((unit.unit_id, unit.translated_text, unit.output_start_sample, unit.output_end_sample)
                              for unit in plan.units)
                ass_content, subtitle_validation = build_subtitle_ass(
                    region_plan, source_sha256=plan.source_sha256, width=geometry_width, height=geometry_height,
                    time_map=plan.time_map, unit_ranges=units, output_sample_count=plan.output_sample_count,
                    sample_rate=plan.sample_rate, horizontal_flip=plan.options.horizontal_flip,
                    font_name=SUBTITLE_FONT_NAME)
                subtitle_validation["excluded_input_subtitle_streams"] = source_probe["subtitle_streams"]
                subtitle_path = work / "subtitles.ass"
                subtitle_path.write_text(ass_content, encoding="utf-8-sig", newline="\n")
                fonts_dir = work / "fonts"
                fonts_dir.mkdir()
                shutil.copyfile(Path(__file__).parent / "assets" / "fonts" / "NotoSans-Regular.ttf",
                                fonts_dir / "NotoSans-Regular.ttf")
                video_filters.append("ass=filename=subtitles.ass:fontsdir=fonts")
            graph_text = f"[0:v:0]{','.join(video_filters)}[vout];\n"
            command = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-copyts"]
            if self.test_read_rate_factor is not None:
                if self.test_read_rate_factor <= 0:
                    raise RenderError("render_test_read_rate_invalid")
                command += ["-readrate", str(self.test_read_rate_factor)]
            command += ["-i", str(plan.source_path)]
            if audio_mix is not None:
                command += ["-i", str(audio_mix.path)]
                graph_text += (f"[1:a:0]aformat=sample_rates={plan.sample_rate}:channel_layouts=mono|stereo,"
                               f"apad,atrim=end_sample={plan.output_sample_count},asetpts=PTS-STARTPTS[aout]")
            else:
                command += ["-i", str(narration)]
            if audio_mix is None and background_wav is not None:
                command += ["-i", str(background_wav)]
                graph_text += f"[1:a:0]atrim=end_sample={plan.output_sample_count},asetpts=PTS-STARTPTS[narr];\n"
                graph_text += (f"[2:a:0]aformat=sample_rates={plan.sample_rate}:channel_layouts=mono,"
                               f"apad,atrim=end_sample={plan.output_sample_count},asetpts=PTS-STARTPTS[bg];\n")
                graph_text += "[narr][bg]amix=inputs=2:duration=longest:normalize=0[aout]"
            elif audio_mix is None:
                graph_text += "[1:a:0]anull[aout]"
            # The original soundtrack path is normalized in render_audio.py. A final
            # mix-wide guard is still required here because AAC can overshoot PCM
            # peaks; -2.5 dBFS source headroom measured safely below the -1 dBTP
            # publication limit on both narration-only and ducked mixes.
            graph_text += (f";\n[aout]loudnorm=I=-16:TP=-2.5:LRA=11,"
                           f"alimiter=limit=0.749894209:level=false:attack=5:release=50,"
                           f"aresample={plan.sample_rate},apad,atrim=end_sample={plan.output_sample_count},"
                           f"asetpts=N/SR/TB[aout_safe]")
            graph.write_text(graph_text, encoding="utf-8", newline="\n")
            encoder = self._select_encoder()
            video_encoder_args = (["-c:v", "libx264", "-preset", "medium", "-crf", "18"] if encoder == "libx264"
                else ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0"])
            command += ["-filter_complex_script", str(graph), "-map", "[vout]", "-map", "[aout_safe]",
                        "-fps_mode:v", "vfr", "-enc_time_base:v", "1:1000000", "-video_track_timescale", "1000000",
                        *video_encoder_args,
                        "-pix_fmt", "yuv420p" if source_probe["video_width"] % 2 == 0 and source_probe["video_height"] % 2 == 0 else "yuv444p",
                        "-c:a", "aac", "-b:a", "192k", "-ar", str(plan.sample_rate), "-movflags", "+faststart", "-y", str(output)]
            color_options = (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                             ("color_space", "-colorspace"), ("color_range", "-color_range"))
            for key, option in color_options:
                value = source_probe.get(key)
                if isinstance(value, str) and value not in {"", "unknown", "unspecified"}:
                    insertion = command.index("-c:a")
                    command[insertion:insertion] = [option, value]
            started = time.perf_counter()
            def run_encode(argv: list[str]):
                try:
                    running = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=work)
                    deadline = time.monotonic() + self.timeout_seconds
                    while running.poll() is None:
                        if cancelled():
                            _terminate_process_tree(running)
                            raise RenderError("render_cancelled")
                        if time.monotonic() >= deadline:
                            _terminate_process_tree(running)
                            raise RenderError("render_ffmpeg_timeout")
                        time.sleep(0.05)
                    return running, running.communicate()
                except OSError as exc:
                    raise RenderError("render_ffmpeg_failed") from exc
            process, (stdout, stderr) = run_encode(command)
            if (process.returncode != 0 or not output.is_file() or output.stat().st_size == 0) and encoder == "h264_nvenc":
                output.unlink(missing_ok=True)
                codec_index = command.index("-c:v")
                pixel_index = command.index("-pix_fmt", codec_index)
                command[codec_index:pixel_index] = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
                encoder = "libx264"
                self.encoder_selection_reason = "fallback_libx264:nvenc_render_failed"
                process, (stdout, stderr) = run_encode(command)
            wall = time.perf_counter() - started
            if process.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
                raise RenderError("render_ffmpeg_failed")
            output_probe = probe_media(output, self.ffprobe)
            frame_count, output_width, output_height, output_tb, max_error, frame_tolerance, last_frame_duration = _verify_video_mapping(plan, output)
            expected_rotation = source_probe["rotation"] % 180 != 0
            expected_width, expected_height = ((source_probe["video_height"], source_probe["video_width"])
                                               if expected_rotation else (source_probe["video_width"], source_probe["video_height"]))
            if (output_width, output_height) != (expected_width, expected_height):
                raise RenderError("render_display_geometry_mismatch")
            if (source_probe["sample_aspect_ratio"] not in {None, "N/A"}
                    and output_probe["sample_aspect_ratio"] != source_probe["sample_aspect_ratio"]):
                raise RenderError("render_sample_aspect_ratio_changed")
            for key in ("color_range", "color_space", "color_transfer", "color_primaries"):
                source_value = source_probe.get(key)
                if source_value not in {None, "unknown", "unspecified"} and output_probe.get(key) != source_value:
                    raise RenderError("render_color_metadata_changed")
            if max_error > frame_tolerance:
                raise RenderError("render_frame_timing_out_of_tolerance")
            audio_samples, audio_rate = _decoded_audio(output)
            if audio_rate != plan.sample_rate:
                raise RenderError("render_audio_rate_mismatch")
            audio_stream = output_probe.get("audio")
            if not audio_stream or audio_stream.get("start_time") not in {"0.000000", "0.000000000"}:
                raise RenderError("render_audio_start_invalid")
            try:
                effective_stream_duration = Fraction(int(audio_stream["duration_ts"])) * Fraction(audio_stream["time_base"])
                effective_samples = round(effective_stream_duration * audio_rate)
                effective_duration_us = round(effective_stream_duration * 1_000_000)
            except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
                raise RenderError("render_audio_duration_invalid") from exc
            # AAC packets add encoder padding; the MP4 presentation duration may differ by at most one AAC frame.
            audio_tolerance = Fraction(1024 * 1_000_000, plan.sample_rate)
            audio_duration = Fraction(audio_samples * 1_000_000, audio_rate)
            expected_audio_duration = Fraction(plan.output_sample_count * 1_000_000, plan.sample_rate)
            if abs(audio_duration - expected_audio_duration) > audio_tolerance:
                raise RenderError("render_audio_duration_mismatch")
            if abs(effective_samples - plan.output_sample_count) > 1024:
                raise RenderError("render_audio_presentation_sample_mismatch")
            output_loudness, output_true_peak = _measure_encoded_audio(
                self.ffmpeg, output, timeout_seconds=self.timeout_seconds, cancelled=cancelled)
            if output_true_peak > -1.0:
                raise RenderError("render_encoded_audio_true_peak_exceeded")
            if output_probe["duration_us"] <= 0:
                raise RenderError("render_output_duration_invalid")
            if abs(Fraction(output_probe["duration_us"]) - Fraction(plan.time_map.output_duration_us)) > last_frame_duration:
                raise RenderError("render_output_duration_out_of_tolerance")
            digest, size = _sha256(output)
            return RenderEvidence(output, digest, size, round(wall, 4), frame_count, frame_count,
                                  plan.time_map.source_duration_us, plan.time_map.output_duration_us,
                                  output_probe["duration_us"], effective_samples, audio_samples, audio_rate,
                                  effective_duration_us, max_error,
                                  frame_tolerance, last_frame_duration, output_width, output_height,
                                  output_probe["video_time_base"], output_loudness, output_true_peak,
                                  plan.profile_fingerprint, subtitle_validation, encoder,
                                  self.encoder_selection_reason)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
