"""Offline PP-OCRv5 Fixed/Dynamic comparison for frames explicitly authorized for qualification."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time

import numpy as np
import psutil
from PIL import Image, ImageDraw


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True, help="source-qualification.json")
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(args.input.read_text(encoding="utf-8"))
    frames = manifest["frames"]
    speech = manifest["speech_segments"]
    first_speech = min((item["start_us"] for item in speech), default=0)
    calibration_end = first_speech + 10_000_000
    calibration = [item for item in frames if first_speech <= item["pts_us"] <= calibration_end]
    if len(calibration) < 8:
        for segment in speech[1:]:
            calibration_end = segment["start_us"] + 8_000_000
            calibration = [item for item in frames if first_speech <= item["pts_us"] <= calibration_end]
            if len(calibration) >= 8: break
    if len(calibration) < 2: raise SystemExit("insufficient_speech_calibration_frames")

    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    import paddle
    import paddlex
    from paddleocr import PaddleOCR, TextDetection
    det_name, rec_name = "PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec"
    det_path = args.models / f"{det_name}_infer"
    rec_path = args.models / f"{rec_name}_infer"
    if not det_path.is_dir() or not rec_path.is_dir(): raise SystemExit("local_paddle_models_missing")
    process = psutil.Process()
    peak_rss = [process.memory_info().rss]
    started = time.perf_counter()
    ocr = PaddleOCR(text_detection_model_name=det_name, text_detection_model_dir=str(det_path),
        text_recognition_model_name=rec_name, text_recognition_model_dir=str(rec_path),
        use_doc_orientation_classify=False, use_doc_unwarping=False,
        use_textline_orientation=False, device="cpu", text_det_limit_side_len=736,
        text_det_limit_type="min")
    initialization_seconds = time.perf_counter() - started
    observations: dict[str, dict] = {}
    full_started = time.perf_counter()
    full_seconds = 0.0
    for index, item in enumerate(frames):
        frame_path = args.input.parent / "source-calibration-frames" / item["filename"]
        image = np.load(frame_path, allow_pickle=False)
        frame_started = time.perf_counter()
        result = next(iter(ocr.predict(image))).json["res"]
        elapsed = time.perf_counter() - frame_started
        full_seconds += elapsed
        observations[item["filename"]] = {"pts_us": item["pts_us"], "frame_duration_us": item["frame_duration_us"],
            "full_ocr_seconds": elapsed, "dt_polys": result.get("dt_polys") or [],
            "rec_texts": result.get("rec_texts") or [], "rec_scores": [float(x) for x in (result.get("rec_scores") or [])],
            "det_scores": [float(x) for x in (result.get("dt_scores") or [])]}
        if index % 8 == 0: peak_rss[0] = max(peak_rss[0], process.memory_info().rss)
    full_total = time.perf_counter() - full_started

    # Fixed mode uses full recognition only for calibration frames. Subsequent detections
    # are detect-only, cropped to the calibrated broad ROI, and therefore do not retain text.
    calibrated_names = {item["filename"] for item in calibration}
    from functools import reduce
    bounds = manifest["source_display_geometry"]
    frame_w, frame_h = bounds["width"], bounds["height"]
    cal_polygons = []
    for item in calibration:
        result = observations[item["filename"]]
        for poly in result["dt_polys"]:
            cal_polygons.append(poly)
    if cal_polygons:
        xs = [point[0] for poly in cal_polygons for point in poly]
        ys = [point[1] for poly in cal_polygons for point in poly]
        mx0, my0, mx1, my1 = min(xs), min(ys), max(xs), max(ys)
        pad_x, pad_y = max(50, (mx1-mx0)*0.42), max(40, (my1-my0)*1.4)
        rw, rh = min(frame_w*.84, (mx1-mx0)+pad_x*2), min(frame_h*.42, (my1-my0)+pad_y*2)
        cx, cy = (mx0+mx1)/2, (my0+my1)/2
        roi = [max(0, min(frame_w-rw, cx-rw/2)), max(0, min(frame_h-rh, cy-rh/2)),
               max(0, min(frame_w-rw, cx-rw/2))+rw, max(0, min(frame_h-rh, cy-rh/2))+rh]
    else:
        roi = [0, 0, frame_w, frame_h]
    detection = TextDetection(model_name=det_name, model_dir=str(det_path), device="cpu",
        limit_side_len=736, limit_type="min")
    detect_started = time.perf_counter()
    detect_only_frames = []
    detect_only_seconds = 0.0
    for item in frames:
        if item["filename"] in calibrated_names: continue
        image = np.load(args.input.parent / "source-calibration-frames" / item["filename"], allow_pickle=False)
        x0, y0, x1, y1 = map(int, roi)
        crop = image[y0:y1, x0:x1]
        if crop.size == 0: crop = image
        tick = time.perf_counter()
        result = next(iter(detection.predict(crop))).json["res"]
        elapsed = time.perf_counter() - tick
        detect_only_seconds += elapsed
        polygons = result.get("dt_polys") or []
        detect_only_frames.append({"filename": item["filename"], "pts_us": item["pts_us"],
            "detection_seconds": elapsed, "box_count": len(polygons),
            "polygons_roi_local": polygons})
        peak_rss[0] = max(peak_rss[0], process.memory_info().rss)
    detect_wall = time.perf_counter() - detect_started

    overlays = args.output / "ocr-overlays"
    overlays.mkdir(exist_ok=True)
    representative = sorted(frames, key=lambda item: abs(item["pts_us"]-first_speech))[:1]
    # Also keep the frame with the most recognized lines to audit the busiest subtitle geometry.
    densest = max(frames, key=lambda item: len(observations[item["filename"]]["rec_texts"]))
    if densest not in representative: representative.append(densest)
    for item in representative:
        image = Image.fromarray(np.load(args.input.parent / "source-calibration-frames" / item["filename"]).astype("uint8"))
        draw = ImageDraw.Draw(image)
        for poly, text in zip(observations[item["filename"]]["dt_polys"], observations[item["filename"]]["rec_texts"]):
            points = [(int(x), int(y)) for x, y in poly]
            draw.polygon(points, outline=(40, 255, 90), width=3)
            draw.text((points[0][0], max(0, points[0][1]-20)), text, fill=(255, 240, 40))
        x0, y0, x1, y1 = map(int, roi)
        draw.rectangle((x0,y0,x1,y1), outline=(50,160,255), width=4)
        draw.rectangle((int(mx0) if cal_polygons else 0, int(my0) if cal_polygons else 0,
                        int(mx1) if cal_polygons else 2, int(my1) if cal_polygons else 2), outline=(255,80,90), width=4)
        image.save(overlays / item["filename"].replace(".npy", ".jpg"), quality=92)
    for item in frames:
        observations[item["filename"]]["full_ocr_frame"] = True
        observations[item["filename"]]["calibration_frame"] = item["filename"] in calibrated_names
    (args.output / "real-project-ocr-observations.json").write_text(json.dumps(observations, ensure_ascii=False), encoding="utf-8")
    result = {"qualification": "authorized tts-VieNeu media, read-only; OCR detections are observations only",
        "runtime": {"python": os.sys.version, "paddlepaddle": paddle.__version__, "paddleocr": "3.8.0", "paddlex": paddlex.__version__, "device": "cpu", "detector": det_name, "recognizer": rec_name},
        "calibration": {"first_accepted_speech_start_us": first_speech, "calibration_end_us": calibration_end,
            "full_ocr_frame_count": len(calibration), "other_full_ocr_frame_count": len(frames)-len(calibration),
            "sampling_basis": "decoded actual PTS at 2fps plus accepted ASR boundaries"},
        "fixed_mode_work": {"full_ocr_frames": len(calibration), "detect_only_frames": len(detect_only_frames),
            "detection_only_roi": roi, "recognition_wall_seconds": sum(observations[n]["full_ocr_seconds"] for n in calibrated_names),
            "detect_only_wall_seconds": detect_wall, "detect_only_inference_seconds": detect_only_seconds,
            "caveat": "Remainder full OCR below is separate Dynamic qualification; production Fixed tracker/cache is not yet wired."},
        "dynamic_mode_work": {"full_ocr_frames": len(frames), "detection_only_frames": 0,
            "recognition_wall_seconds": full_seconds, "total_wall_seconds": full_total},
        "timing": {"model_initialization_seconds": initialization_seconds, "dynamic_total_wall_seconds": full_total,
            "dynamic_average_seconds_per_frame": full_seconds/max(1,len(frames)),
            "fixed_full_recognition_seconds": sum(observations[n]["full_ocr_seconds"] for n in calibrated_names),
            "fixed_detection_only_seconds": detect_only_seconds, "peak_rss_mb": peak_rss[0]/1048576},
        "fixed_geometry": {"anchor": [(mx0+mx1)/(2*frame_w), my1/frame_h] if cal_polygons else None,
            "search_roi_normalized": [roi[0]/frame_w,roi[1]/frame_h,roi[2]/frame_w,roi[3]/frame_h],
            "observed_mask_union_px": [mx0,my0,mx1,my1] if cal_polygons else None},
        "frame_count": len(frames), "detection_only_frame_count": len(detect_only_frames),
        "observations_path": "real-project-ocr-observations.json", "overlays": [p.name for p in overlays.iterdir()]}
    (args.output / "real-project-ocr-benchmark.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__": main()
