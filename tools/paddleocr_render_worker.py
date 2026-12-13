"""Offline, subprocess-isolated PaddleOCR frame sampler for Render Jobs."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import hashlib


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    args = parser.parse_args()
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    manifest = json.loads(args.input.read_text(encoding="utf-8"))
    source = Path(manifest["source_path"])
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != manifest["source_sha256"]:
        raise RuntimeError("subtitle_source_changed")

    import av
    import numpy as np
    from PIL import Image
    from paddleocr import PaddleOCR

    models = args.models.resolve(strict=True)
    det_name, rec_name = "PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec"
    det_dir, rec_dir = models / f"{det_name}_infer", models / f"{rec_name}_infer"
    if not det_dir.is_dir() or not rec_dir.is_dir():
        raise RuntimeError("subtitle_ocr_models_missing")
    runtime = PaddleOCR(text_detection_model_name=det_name, text_detection_model_dir=str(det_dir),
        text_recognition_model_name=rec_name, text_recognition_model_dir=str(rec_dir),
        use_doc_orientation_classify=False, use_doc_unwarping=False,
        use_textline_orientation=False, device="cpu", text_det_limit_side_len=736,
        text_det_limit_type="min")

    mode = manifest["detection_mode"]
    if mode == "FIXED_REGION":
        targets = {int(round(value * 1_000_000)) for value in np.arange(0, 10.001, 0.5)}
        speech = [int(segment["start_us"]) for segment in manifest.get("transcript_segments", [])
                  if 10_000_000 <= int(segment["start_us"]) <= 60_000_000]
        for start in speech[:5]:
            targets.update({max(0, start - 150_000), start, start + 250_000})
        base_interval, change_threshold, refinement_budget = 500_000, None, 0
        sampling = "fixed=0-10s@2fps;fallback=5 accepted speech starts up to 60s;review-gated-v2"
    elif mode == "DYNAMIC_REGION":
        targets = set()
        base_interval, change_threshold, refinement_budget = 2_000_000, 3.0, 60
        sampling = "dynamic=0.5fps+top-center-bottom-diff>=3.0;cooldown=100ms;refinement-budget=60;review-gated-v2"
    else:
        raise RuntimeError("subtitle_detection_mode_invalid")

    args.output.mkdir(parents=True, exist_ok=True)
    selected: list[tuple[int, int, int, int, Path, str]] = []
    previous_bands = None
    last_refinement = -10**12
    next_base = 0
    fixed_targets = sorted(targets)
    fixed_target_index = 0
    with av.open(str(source)) as container:
        stream = next((item for item in container.streams if item.type == "video"), None)
        if stream is None:
            raise RuntimeError("subtitle_video_stream_missing")
        width, height = int(stream.codec_context.width), int(stream.codec_context.height)
        stream_start_us = (round(float(stream.start_time * stream.time_base) * 1_000_000)
                           if stream.start_time is not None else 0)
        rotation = int(manifest.get("rotation", 0)) % 360
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            pts_us = round(float(frame.pts * frame.time_base) * 1_000_000) - stream_start_us
            duration_us = (round(float(frame.duration * frame.time_base) * 1_000_000)
                           if frame.duration else max(1, round(1_000_000 / float(stream.average_rate))))
            image = frame.to_ndarray(format="rgb24")
            if rotation in {90, 180, 270}:
                image = np.rot90(image, k=rotation // 90).copy()
            display_height, display_width = image.shape[:2]
            if mode == "DYNAMIC_REGION":
                sample = pts_us >= next_base
                reason = "BASE_PTS_2FPS" if sample else ""
                if sample:
                    next_base = pts_us + base_interval
            else:
                sample, reason = False, ""
                while fixed_target_index < len(fixed_targets) and fixed_targets[fixed_target_index] <= pts_us:
                    target = fixed_targets[fixed_target_index]
                    if pts_us - target <= 100_000:
                        sample, reason = True, "FIXED_CALIBRATION_OR_SPEECH_BOUNDARY"
                    fixed_target_index += 1
            if mode == "DYNAMIC_REGION" and change_threshold is not None:
                bands = (image[:int(display_height*.34):4, ::4].mean(axis=2),
                         image[int(display_height*.33):int(display_height*.67):4, ::4].mean(axis=2),
                         image[int(display_height*.66)::4, ::4].mean(axis=2))
                difference = (max((float(np.abs(a-b).mean()) for a,b in zip(bands, previous_bands)), default=0.0)
                              if previous_bands is not None else 0.0)
                previous_bands = bands
                if (not sample and difference >= change_threshold and pts_us-last_refinement >= 100_000
                        and sum(item[5] != "BASE_PTS_2FPS" for item in selected) < refinement_budget):
                    sample, reason, last_refinement = True, "MULTI_BAND_FRAME_DIFFERENCE", pts_us
            if sample:
                path = args.output / f"frame-{len(selected):04d}.png"
                Image.fromarray(image).save(path)
                selected.append((pts_us, duration_us, display_width, display_height, path, reason))

    observations = []
    for pts_us, duration_us, width, height, path, reason in selected:
        result = next(iter(runtime.predict(str(path)))).json["res"]
        polygons = result.get("dt_polys") or []
        texts, detection_scores = result.get("rec_texts") or [], result.get("dt_scores") or []
        recognition_scores = result.get("rec_scores") or []
        for index, polygon in enumerate(polygons):
            if index >= len(texts) or index >= len(recognition_scores):
                continue
            observations.append({"pts_us": pts_us, "frame_duration_us": duration_us,
                "display_width": width, "display_height": height,
                "polygon": [[float(point[0]), float(point[1])] for point in polygon],
                "text": str(texts[index]),
                "detection_confidence": float(detection_scores[index]) if index < len(detection_scores) else 0.5,
                "recognition_confidence": float(recognition_scores[index]),
                "frame_verified": False, "sample_reason": reason})
    payload = {"schema_version": 1, "source_sha256": manifest["source_sha256"],
        "detection_mode": mode, "detector_model_id": det_name, "recognizer_model_id": rec_name,
        "runtime_version": "paddleocr=3.8.0;paddlepaddle=3.2.0;paddlex=3.8.0;python=3.11.9",
        "sampling_config": sampling, "sampled_frame_count": len(selected),
        "observations": observations}
    args.output.joinpath("observations.json").write_text(json.dumps(payload, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
