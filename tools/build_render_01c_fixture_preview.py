"""Build a persistent synthetic subtitle replacement preview using real FFmpeg."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.render_core import RenderEngine, RenderOptions
from app.render_subtitles import SubtitleRegionEvent, SubtitleRegionPlan, build_subtitle_ass
from tests.test_render_core import RenderCoreSyntheticTests


def main() -> None:
    destination = Path(os.environ.get("RENDER_01C_PREVIEW_DIR",
        r"D:\AI\AutoDub-qualification\RENDER-01C\integration-preview"))
    destination.mkdir(parents=True, exist_ok=True)
    source = destination / "synthetic-source-with-subtitle.mp4"
    source_text = destination / "synthetic-source-text.txt"
    before = destination / "before.png"
    after = destination / "after.png"
    side_by_side = destination / "before-after.png"
    output_video = destination / "synthetic-subtitle-replacement-preview.mp4"
    source_text.write_text("这是原始中文字幕", encoding="utf-8")
    ffmpeg = __import__("shutil").which("ffmpeg")
    ffprobe = __import__("shutil").which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg and FFprobe are required")
    filter_graph = ("drawbox=x=0:y=0:w=1280:h=540:color=steelblue:t=fill,"
                    r"drawtext=fontfile='C\:/Windows/Fonts/msyh.ttc':"
                    "textfile='synthetic-source-text.txt':fontcolor=white:fontsize=60:"
                    "borderw=3:bordercolor=black:x=312:y=568")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
        "color=c=0x2f517e:s=1280x720:r=12:d=2", "-vf", filter_graph, "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-an", "-y", str(source)], check=True, timeout=60, cwd=destination)

    helper = RenderCoreSyntheticTests()
    helper.ffmpeg, helper.ffprobe = ffmpeg, ffprobe
    plan = helper._plan(source, destination)
    unit = plan.units[0]
    translated = __import__("dataclasses").replace(unit, translated_text="Xin chào Việt Nam")
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    event = SubtitleRegionEvent("synthetic-reviewed-fixture-event", 200_000, 1_350_000, 1280, 720,
        ((284, 554), (1000, 554), (1000, 656), (284, 656)), "这是原始中文字幕", .99, .99,
        ("synthetic-segment-1",), (unit.unit_id,), "FRAME_VERIFIED", "VERIFIED")
    region_plan = SubtitleRegionPlan(source_sha, 1280, 720, "PP-OCRv5_mobile_det",
        "PP-OCRv5_mobile_rec", "synthetic-fixture-manual-ground-truth-v1",
        "synthetic fixed source frame; manually annotated; no OCR inference", (event,), "VERIFIED",
        transcript_dependency_fingerprint="c" * 64)
    plan = __import__("dataclasses").replace(plan, units=(translated,),
        options=RenderOptions(subtitle_replacement_enabled=True, subtitle_region_plan=region_plan))
    engine = RenderEngine(ffmpeg, ffprobe, timeout_seconds=60)
    evidence = engine.render_with_original_audio(plan, destination)
    evidence.output_path.replace(output_video)
    plan_path = destination / "subtitle-region-plan.synthetic-manual-ground-truth.json"
    plan_path.write_text(region_plan.to_json(), encoding="utf-8")
    ass_path = destination / "subtitle-replacement.ass"
    subtitle_generation_started = time.perf_counter()
    ass_content, _manifest = build_subtitle_ass(region_plan, source_sha256=source_sha,
        width=1280, height=720, time_map=plan.time_map,
        unit_ranges=((translated.unit_id, translated.translated_text,
                      translated.output_start_sample, translated.output_end_sample),),
        output_sample_count=plan.output_sample_count, sample_rate=plan.sample_rate,
        horizontal_flip=False)
    subtitle_generation_seconds = time.perf_counter() - subtitle_generation_started
    ass_path.write_text(ass_content, encoding="utf-8-sig")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-vf", "select=eq(n\\,6)", "-frames:v", "1", "-y", str(before)], check=True, timeout=60)
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(output_video),
        "-vf", "select=eq(n\\,6)", "-frames:v", "1", "-y", str(after)], check=True, timeout=60)
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(before), "-i", str(after),
        "-filter_complex", "hstack=inputs=2", "-frames:v", "1", "-y", str(side_by_side)],
        check=True, timeout=60)
    evidence_json = {"fixture_only": True, "manual_synthetic_ground_truth": True,
        "not_ocr_output": True, "source_video_sha256": source_sha,
        "output_video_sha256": hashlib.sha256(output_video.read_bytes()).hexdigest(),
        "render_profile_fingerprint": evidence.profile_fingerprint,
        "width": evidence.output_width, "height": evidence.output_height,
        "source_frames": evidence.source_frame_count, "output_frames": evidence.output_frame_count,
        "source_duration_us": evidence.source_duration_us,
        "planned_duration_us": evidence.planned_duration_us,
        "output_duration_us": evidence.output_duration_us,
        "audio_samples": evidence.output_audio_sample_count,
        "loudness_lufs": evidence.output_audio_loudness_lufs,
        "true_peak_dbfs": evidence.output_audio_true_peak_dbfs,
        "ffmpeg_render_wall_seconds": evidence.wall_seconds,
        "subtitle_generation_seconds": subtitle_generation_seconds,
        "subtitle_timing_manifest": evidence.subtitle_timing_manifest,
        "limitation": "Synthetic render only; no real Project visual media; does not qualify production OCR accuracy."}
    (destination / "render-evidence.json").write_text(
        json.dumps(evidence_json, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"destination": str(destination), "output": str(output_video),
        "before": str(before), "after": str(after), "side_by_side": str(side_by_side),
        "evidence": evidence_json}, indent=2, default=str))


if __name__ == "__main__":
    main()
