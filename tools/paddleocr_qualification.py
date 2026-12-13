"""Standalone PaddleOCR qualification on generated images; never used by production rendering."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import unicodedata

from PIL import Image, ImageDraw, ImageFont
import psutil


DET_NAME = "PP-OCRv5_mobile_det"
REC_NAME = "PP-OCRv5_mobile_rec"
RUNTIME_VERSION = "paddleocr=3.8.0;paddlepaddle=3.2.0;paddlex=3.8.0"
FONT_PATH = Path(r"C:\Windows\Fonts\msyh.ttc")


@dataclass(frozen=True)
class GroundTruth:
    text: str
    box: tuple[int, int, int, int]


def _place(draw: ImageDraw.ImageDraw, text: str, *, font: ImageFont.FreeTypeFont,
           xy: tuple[int, int], fill=(255, 255, 255), outline=(0, 0, 0), stroke=2) -> GroundTruth:
    draw.text(xy, text, font=font, fill=fill, stroke_width=stroke, stroke_fill=outline)
    box = draw.textbbox(xy, text, font=font, stroke_width=stroke)
    return GroundTruth(text, box)


def build_fixtures(root: Path) -> dict[str, list[GroundTruth]]:
    if not FONT_PATH.is_file():
        raise RuntimeError("Chinese fixture font Microsoft YaHei is unavailable")
    root.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(str(FONT_PATH), 28)
    small = ImageFont.truetype(str(FONT_PATH), 18)
    fixtures: dict[str, list[GroundTruth]] = {}
    cases = [
        ("01_one_line_bottom.png", "solid", ["中文字幕一句"], (20, 292), font),
        ("02_two_lines.png", "solid", ["第一行科学字幕", "第二行继续说明"], (20, 270), font),
        ("03_white_black_outline.png", "gradient", ["白字黑边，清晰可读"], (20, 298), font),
        ("04_colored_bar.png", "solid", ["彩色背景条上的字幕"], (20, 300), font),
        ("05_small_text.png", "solid", ["较小的中文字幕"], (20, 320), small),
        ("06_upper_position.png", "solid", ["字幕位置改变"], (48, 42), font),
        ("07_complex_background.png", "texture", ["复杂背景上的白色字幕"], (20, 298), font),
        ("08_diagram_labels.png", "diagram", [], (0, 0), font),
        ("09_formula_labels.png", "formula", [], (0, 0), font),
        ("10_logo_credit.png", "credit", [], (0, 0), font),
        ("11_no_subtitle.png", "solid", [], (0, 0), font),
        ("12_shifted_left.png", "solid", ["左侧位置字幕"], (12, 242), font),
        ("13_traditional_chinese.png", "solid", ["這是一句繁體字幕"], (72, 292), font),
    ]
    for name, style, texts, origin, chosen_font in cases:
        if style == "gradient":
            image = Image.new("RGB", (640, 360))
            pixels = image.load()
            for y in range(image.height):
                for x in range(image.width):
                    pixels[x, y] = (int(24 + x * 0.22), int(55 + y * 0.25), int(98 + ((x + y) % 90)))
        elif style == "texture":
            image = Image.new("RGB", (640, 360), (42, 68, 92))
            d = ImageDraw.Draw(image)
            for x in range(0, 640, 18):
                d.line((x, 0, 640 - x // 2, 360), fill=(65 + x % 80, 96, 135), width=2)
        else:
            image = Image.new("RGB", (640, 360), (58, 84, 119))
        draw = ImageDraw.Draw(image)
        truth: list[GroundTruth] = []
        if style == "solid" and name == "04_colored_bar.png":
            draw.rounded_rectangle((12, 286, 628, 348), radius=12, fill=(38, 95, 158))
        if style in {"solid", "gradient", "texture"} and texts:
            for index, text in enumerate(texts):
                truth.append(_place(draw, text, font=chosen_font, xy=(origin[0], origin[1] + index * 38)))
        elif style == "diagram":
            draw.rectangle((50, 45, 588, 294), outline=(230, 230, 230), width=2)
            truth += [_place(draw, "粒子", font=font, xy=(100, 100)),
                      _place(draw, "细胞膜", font=font, xy=(420, 212))]
            draw.line((160, 120, 410, 210), fill="white", width=3)
        elif style == "formula":
            truth += [_place(draw, "E = mc²", font=ImageFont.truetype(str(FONT_PATH), 34), xy=(180, 132)),
                      _place(draw, "浓度 0.25 mol/L", font=font, xy=(106, 224))]
        elif style == "credit":
            truth += [_place(draw, "科学院", font=small, xy=(495, 14)),
                      _place(draw, "© 2025 科学频道", font=small, xy=(425, 333))]
        image.save(root / name)
        fixtures[name] = truth
    return fixtures


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in value if not char.isspace() and unicodedata.category(char)[0] not in {"P", "Z"})


def _edit_distance(left: str, right: str) -> int:
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def _iou(a: tuple[int, int, int, int], b: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    intersection = max(0, x2 - x1) * max(0, y2 - y1)
    union = ((a[2] - a[0]) * (a[3] - a[1])
             + (b[2] - b[0]) * (b[3] - b[1]) - intersection)
    return intersection / union if union else 0.0


def build_temporal_video(root: Path) -> tuple[Path, dict[str, tuple[int, int, str, str]]]:
    frame_dir = root / "timeline-source-frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(str(FONT_PATH), 26)
    bounds = {"seg-a": (400_000, 1_200_000, "欢迎来到科学视频", "unit-a"),
              "seg-b": (1_700_000, 2_300_000, "实验结果已经显示", "unit-b")}
    for index in range(90):
        image = Image.new("RGB", (640, 360), (47 + index // 10, 81, 126))
        draw = ImageDraw.Draw(image)
        active = None
        if 12 <= index < 36:
            active = (bounds["seg-a"][2], 296)
        elif 51 <= index < 69:
            active = (bounds["seg-b"][2], 46)
        if active:
            text, y = active
            box = draw.textbbox((0, 0), text, font=font, stroke_width=2)
            x = (640 - (box[2] - box[0])) // 2
            draw.text((x, y), text, font=font, fill="white", stroke_width=2, stroke_fill="black")
        image.save(frame_dir / f"frame-{index:04d}.png")
    video = root / "synthetic-temporal-source.mp4"
    ffmpeg = os.environ.get("FFMPEG", "ffmpeg")
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-framerate", "30", "-i",
               str(frame_dir / "frame-%04d.png"), "-c:v", "libx264", "-crf", "16",
               "-pix_fmt", "yuv420p", "-an", "-y", str(video)]
    subprocess.run(command, check=True, timeout=120)
    return video, bounds


def _run_temporal_benchmark(ocr, output: Path, source_video: Path,
                            bounds: dict[str, tuple[int, int, str, str]]) -> dict:
    import av
    import numpy as np
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from app.subtitle_analysis import (OcrObservation, SourceTranscriptSegment,
        classify_and_track_observations, observation_cache_fingerprint)

    sampled_dir = output / "sampled-frames"
    overlay_dir = output / "temporal-overlays"
    sampled_dir.mkdir(parents=True, exist_ok=True)
    overlay_dir.mkdir(parents=True, exist_ok=True)
    source_sha = hashlib.sha256(source_video.read_bytes()).hexdigest()
    observations = []
    observations_json = []
    sampled_frame_intervals = []
    sample_interval_us = 500_000
    next_base_target_us = 0
    previous_rois = None
    last_change_sample_us = -10**12
    base_count = refinement_count = 0
    refinement_budget = 30
    inference_seconds = 0.0
    frame_index = 0
    with av.open(str(source_video)) as container:
        stream = container.streams.video[0]
        display_width, display_height = stream.codec_context.width, stream.codec_context.height
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            pts_us = round(float(frame.pts * frame.time_base) * 1_000_000)
            frame_duration_us = (round(float(frame.duration * frame.time_base) * 1_000_000)
                                 if frame.duration else round(1_000_000 / float(stream.average_rate)))
            rgb = frame.to_ndarray(format="rgb24")
            bands = (rgb[:int(display_height * 0.34)],
                     rgb[int(display_height * 0.33):int(display_height * 0.67)],
                     rgb[int(display_height * 0.66):])
            gray_bands = tuple(band.mean(axis=2).astype(np.uint8) for band in bands)
            diffs = ([float(np.abs(current.astype(np.int16) - previous.astype(np.int16)).mean())
                      for current, previous in zip(gray_bands, previous_rois)]
                     if previous_rois is not None else [0.0, 0.0, 0.0])
            diff = max(diffs)
            previous_rois = gray_bands
            is_base = pts_us >= next_base_target_us
            if is_base:
                next_base_target_us = pts_us + sample_interval_us
            is_change = (diff >= 3.0 and pts_us - last_change_sample_us >= 100_000
                         and refinement_count < refinement_budget)
            if not (is_base or is_change):
                frame_index += 1
                continue
            if is_base:
                base_count += 1
            else:
                refinement_count += 1
                last_change_sample_us = pts_us
            reason = "BASE_PTS_2FPS" if is_base else "MULTI_BAND_FRAME_DIFFERENCE"
            image_path = sampled_dir / f"frame-{len(observations_json):03d}-pts-{pts_us:09d}.png"
            Image.fromarray(rgb).save(image_path)
            started = time.perf_counter()
            result = next(iter(ocr.predict(str(image_path)))).json["res"]
            inference_seconds += time.perf_counter() - started
            polys = result.get("dt_polys") or []
            texts, scores = result.get("rec_texts") or [], result.get("rec_scores") or []
            image = Image.fromarray(rgb.copy())
            draw = ImageDraw.Draw(image)
            frame_observations = []
            for poly, text, score in zip(polys, texts, scores):
                polygon = tuple((float(point[0]), float(point[1])) for point in poly)
                observations.append(OcrObservation(pts_us, frame_duration_us, display_width, display_height,
                    polygon, text, 0.5, float(score), False))
                frame_observations.append({"polygon": poly, "text": text, "confidence": float(score)})
                draw.polygon(polygon, outline=(40, 255, 80), width=3)
            image.save(overlay_dir / image_path.name)
            observations_json.append({"pts_us": pts_us, "frame_duration_us": frame_duration_us,
                "sample_reason": reason, "maximum_band_mean_absolute_difference": round(diff, 4),
                "top_center_bottom_differences": [round(value, 4) for value in diffs],
                "observations": frame_observations})
            sampled_frame_intervals.append((pts_us, frame_duration_us))
            frame_index += 1

    transcript = tuple(SourceTranscriptSegment(segment_id, start, end, text, (unit_id,))
                       for segment_id, (start, end, text, unit_id) in bounds.items())
    tracking_started = time.perf_counter()
    plan, candidates = classify_and_track_observations(observations=tuple(observations),
        source_sha256=source_sha, display_width=display_width, display_height=display_height,
        detector_model_id=DET_NAME, recognizer_model_id=REC_NAME, runtime_version=RUNTIME_VERSION,
        sampling_config="base=2fps;top-center-bottom-diff=3.0;cooldown=100ms;refinement-budget=30;pts-sample-v2",
        transcript_segments=transcript, transcript_dependency_fingerprint="e" * 64,
        sampled_frame_intervals=tuple(sampled_frame_intervals))
    tracking_seconds = time.perf_counter() - tracking_started
    cache_path = output / "synthetic-ocr-observations.cache.json"
    cache_payload = [{"pts_us": item.pts_us, "frame_duration_us": item.frame_duration_us,
        "display_width": item.display_width, "display_height": item.display_height,
        "polygon": item.polygon, "text": item.text,
        "detection_confidence": item.detection_confidence,
        "recognition_confidence": item.recognition_confidence,
        "frame_verified": item.frame_verified} for item in observations]
    cache_path.write_text(json.dumps(cache_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    cache_replay_started = time.perf_counter()
    replay_values = json.loads(cache_path.read_text(encoding="utf-8"))
    replay_observations = tuple(OcrObservation(**{**item, "polygon": tuple(tuple(point) for point in item["polygon"])})
                                for item in replay_values)
    replay_plan, _replay_candidates = classify_and_track_observations(observations=replay_observations,
        source_sha256=source_sha, display_width=display_width, display_height=display_height,
        detector_model_id=DET_NAME, recognizer_model_id=REC_NAME, runtime_version=RUNTIME_VERSION,
        sampling_config="base=2fps;top-center-bottom-diff=3.0;cooldown=100ms;refinement-budget=30;pts-sample-v2",
        transcript_segments=transcript, transcript_dependency_fingerprint="e" * 64,
        sampled_frame_intervals=tuple(sampled_frame_intervals))
    cache_replay_seconds = time.perf_counter() - cache_replay_started
    if replay_plan.fingerprint != plan.fingerprint:
        raise RuntimeError("OCR observation cache replay was not deterministic")
    event_results = []
    event_by_segments = {segment_id: event for event in plan.events for segment_id in event.source_segment_ids}
    for candidate in candidates:
        start = min(item.pts_us for item in candidate.observations)
        event = next((event_by_segments[segment_id] for segment_id in candidate.source_segment_ids
                      if segment_id in event_by_segments), None)
        end = event.source_end_us if event else max(item.pts_us + item.frame_duration_us
                                                    for item in candidate.observations)
        if event:
            start = event.source_start_us
        errors = []
        for segment_id in candidate.source_segment_ids:
            expected_start, expected_end, _text, _unit = bounds[segment_id]
            errors.append({"segment_id": segment_id, "start_error_us": start - expected_start,
                           "end_error_us": end - expected_end})
        event_results.append({"recognized_text": candidate.observations[0].text,
            "observation_count": len(candidate.observations), "source_segment_ids": candidate.source_segment_ids,
            "translation_unit_ids": candidate.translation_unit_ids,
            "transcript_similarity": candidate.transcript_similarity,
            "subtitle_likelihood": candidate.subtitle_likelihood, "reasons": candidate.reasons,
            "measured_start_us": start, "measured_end_us": end,
            "boundary_errors": errors, "review_status": "REVIEW_REQUIRED"})
    cache_key = observation_cache_fingerprint(source_sha256=source_sha,
        display_width=display_width, display_height=display_height, detector_model_id=DET_NAME,
        recognizer_model_id=REC_NAME, runtime_version=RUNTIME_VERSION,
        sampling_config="base=2fps;top-center-bottom-diff=3.0;cooldown=100ms;refinement-budget=30;pts-sample-v2")
    report = {"synthetic_video": str(source_video), "source_sha256": source_sha,
        "duration_seconds": 3.0, "source_frames": frame_index if frame_index else 90,
        "ocr_sampled_frames": len(observations_json), "base_samples": base_count,
        "refinement_samples": refinement_count, "average_inference_seconds_per_sampled_frame":
            inference_seconds / max(1, len(observations_json)), "ocr_inference_wall_seconds": inference_seconds,
        "frame_difference_regions": "top, center and bottom thirds; sample when any band exceeds threshold; decoded frames streamed",
        "sampling_cache_key": cache_key, "plan_status": plan.review_status,
        "tracking_and_plan_seconds": tracking_seconds,
        "cache_replay": {"ocr_inference_calls": 0, "loaded_observations": len(replay_observations),
                         "elapsed_seconds": cache_replay_seconds,
                         "identical_plan_fingerprint": replay_plan.fingerprint == plan.fingerprint},
        "observation_cache_path": str(cache_path),
        "plan_sha256": plan.fingerprint, "events": event_results,
        "observations": observations_json,
        "limitation": "VFR/rotated real Project video not inspected; fixture is synthetic CFR and does not qualify production temporal recall."}
    (output / "subtitle-region-plan.synthetic-review-required.json").write_text(plan.to_json(), encoding="utf-8")
    (output / "temporal-benchmark.json").write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    return report


def run(output: Path, model_root: Path) -> dict:
    import paddle
    import paddlex
    from paddleocr import PaddleOCR

    fixture_dir, overlay_dir = output / "sample-frames", output / "overlays"
    ground_truth = build_fixtures(fixture_dir)
    init_start = time.perf_counter()
    process = psutil.Process()
    rss_before = process.memory_info().rss
    peak_rss_bytes = [rss_before]
    stop_sampler = threading.Event()
    def sample_rss() -> None:
        while not stop_sampler.wait(0.025):
            peak_rss_bytes[0] = max(peak_rss_bytes[0], process.memory_info().rss)
    rss_sampler = threading.Thread(target=sample_rss, daemon=True)
    rss_sampler.start()
    ocr = PaddleOCR(
        text_detection_model_name=DET_NAME,
        text_detection_model_dir=str(model_root / f"{DET_NAME}_infer"),
        text_recognition_model_name=REC_NAME,
        text_recognition_model_dir=str(model_root / f"{REC_NAME}_infer"),
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        device="cpu",
        text_det_limit_side_len=736,
        text_det_limit_type="min",
    )
    initialization_seconds = time.perf_counter() - init_start
    overlay_dir.mkdir(parents=True, exist_ok=True)
    cases = []
    total_tp = total_fp = total_fn = 0
    cer_edits = cer_chars = 0
    inference_seconds = 0.0
    cpu_start = process.cpu_times()
    peak_rss = rss_before
    for name, truth in ground_truth.items():
        started = time.perf_counter()
        prediction = next(iter(ocr.predict(str(fixture_dir / name)))).json["res"]
        latency = time.perf_counter() - started
        inference_seconds += latency
        peak_rss = max(peak_rss, process.memory_info().rss)
        raw_polys = prediction.get("dt_polys") or []
        texts = prediction.get("rec_texts") or []
        scores = prediction.get("rec_scores") or []
        boxes = []
        for poly in raw_polys:
            xs, ys = [float(point[0]) for point in poly], [float(point[1]) for point in poly]
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
        used: set[int] = set()
        matches = []
        for gt in truth:
            candidates = sorted((( _iou(gt.box, box), index) for index, box in enumerate(boxes)
                                 if index not in used), reverse=True)
            if candidates and candidates[0][0] >= 0.25:
                overlap, index = candidates[0]
                used.add(index)
                total_tp += 1
                norm_gt, norm_pred = _normalize(gt.text), _normalize(texts[index])
                edits = _edit_distance(norm_gt, norm_pred)
                cer_edits += edits
                cer_chars += max(1, len(norm_gt))
                matches.append({"ground_truth": gt.text, "recognized": texts[index], "confidence": float(scores[index]),
                                "iou": overlap, "cer": edits / max(1, len(norm_gt))})
            else:
                total_fn += 1
                cer_edits += len(_normalize(gt.text))
                cer_chars += max(1, len(_normalize(gt.text)))
                matches.append({"ground_truth": gt.text, "recognized": None, "confidence": None, "iou": 0,
                                "cer": 1.0})
        total_fp += len(boxes) - len(used)
        image = Image.open(fixture_dir / name).convert("RGB")
        draw = ImageDraw.Draw(image)
        for index, (box, text) in enumerate(zip(boxes, texts)):
            draw.rectangle(box, outline=(40, 255, 80), width=2)
            draw.text((int(box[0]), max(0, int(box[1]) - 18)), f"{index}:{text}", fill=(255, 240, 40))
        image.save(overlay_dir / name)
        cases.append({"image": name, "ground_truth_count": len(truth), "prediction_count": len(boxes),
                      "latency_seconds": latency, "observations": [
                          {"polygon": poly, "text": text, "confidence": float(score)}
                          for poly, text, score in zip(raw_polys, texts, scores)], "matches": matches})
    temporal_root = output / "temporal-fixture"
    temporal_root.mkdir(parents=True, exist_ok=True)
    temporal_video, temporal_bounds = build_temporal_video(temporal_root)
    temporal = _run_temporal_benchmark(ocr, output, temporal_video, temporal_bounds)
    stop_sampler.set()
    rss_sampler.join(timeout=1)
    peak_rss_bytes[0] = max(peak_rss_bytes[0], process.memory_info().rss)
    cpu_end = process.cpu_times()
    precision = total_tp / (total_tp + total_fp) if total_tp + total_fp else 1.0
    recall = total_tp / (total_tp + total_fn) if total_tp + total_fn else 1.0
    report = {
        "qualification": "synthetic-frame-only; no Project media; OCR predictions are observations, never auto-VERIFIED",
        "runtime": {"python": os.sys.version, "paddlepaddle": paddle.__version__,
                    "paddleocr": "3.8.0", "paddlex": paddlex.__version__, "device": "cpu"},
        "models": {"detection": DET_NAME, "recognition": REC_NAME,
                   "detection_archive_sha256": hashlib.sha256((model_root / f"{DET_NAME}_infer.tar").read_bytes()).hexdigest(),
                   "recognition_archive_sha256": hashlib.sha256((model_root / f"{REC_NAME}_infer.tar").read_bytes()).hexdigest()},
        "configuration": {"use_doc_orientation_classify": False, "use_doc_unwarping": False,
                          "use_textline_orientation": False, "text_det_limit_side_len": 736,
                          "text_det_limit_type": "min", "image_count": len(cases), "sampling": "static-image benchmark"},
        "timing": {"model_initialization_seconds": initialization_seconds,
                   "total_inference_seconds": inference_seconds,
                   "average_inference_seconds_per_frame": inference_seconds / max(1, len(cases)),
                   "process_cpu_seconds": (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)},
        "memory": {"rss_before_model_mb": rss_before / 1048576,
                   "rss_after_model_mb": process.memory_info().rss / 1048576,
                   "peak_observed_rss_mb": max(peak_rss, peak_rss_bytes[0]) / 1048576,
                   "sampling_interval_ms": 25},
        "metrics": {"true_positive_boxes": total_tp, "false_positive_boxes": total_fp,
                    "false_negative_boxes": total_fn, "precision": precision, "recall": recall,
                    "character_error_rate": cer_edits / max(1, cer_chars),
                    "cer_edit_count": cer_edits, "cer_reference_char_count": cer_chars},
        "cases": cases,
        "temporal": {key: temporal[key] for key in ("duration_seconds", "source_frames", "ocr_sampled_frames",
            "base_samples", "refinement_samples", "average_inference_seconds_per_sampled_frame",
            "ocr_inference_wall_seconds", "tracking_and_plan_seconds", "cache_replay",
            "plan_status", "events")},
        "limitations": ["Synthetic rendered text does not represent real hardcoded subtitle typography or compression.",
                        "The separate temporal video fixture is synthetic CFR and does not qualify real video boundary recall.",
                        "No Project visual media was inspected.",
                        "Predictions require source transcript mapping and review before any event can be VERIFIED."],
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "benchmark.json").write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    args = parser.parse_args()
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    report = run(args.output, args.models)
    print(json.dumps({"output": str(args.output), "metrics": report["metrics"],
                      "timing": report["timing"], "memory": report["memory"]}, ensure_ascii=True))


if __name__ == "__main__":
    main()
