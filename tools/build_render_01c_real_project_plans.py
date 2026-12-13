"""Build deterministic review-required Fixed/Dynamic plans from qualification OCR observations."""
from __future__ import annotations
import json
from pathlib import Path
import time
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.subtitle_analysis import OcrObservation, SourceTranscriptSegment, calibrate_fixed_region, classify_and_track_observations


def main():
    root=Path(r"D:\AI\AutoDub-qualification\RENDER-01C-QD")
    manifest=json.loads((root/"source-qualification.json").read_text(encoding="utf-8"))
    ocr=json.loads((root/"real-project-ocr-observations.json").read_text(encoding="utf-8"))
    det_path=root/"all-detection-scores.json"
    if not det_path.is_file(): det_path=root/"calibration-detection-scores.json"
    det_data=json.loads(det_path.read_text(encoding="utf-8"))
    det_by_frame={item["filename"]:item for item in det_data["frames"]}
    geometry=manifest["source_display_geometry"]; width,height=geometry["width"],geometry["height"]
    units_by_segment={}
    for unit in manifest["translation_units"]:
        for sid in json.loads(unit["source_segment_ids_json"]): units_by_segment.setdefault(sid,[]).append(unit["unit_id"])
    segments=tuple(SourceTranscriptSegment(item["segment_id"],item["start_us"],item["end_us"],item["text"],tuple(units_by_segment.get(item["segment_id"],()))) for item in manifest["speech_segments"])
    observations=[]; intervals=[]; fixed_observations=[]; unrecognized_detections=[]
    bench=json.loads((root/"real-project-ocr-benchmark.json").read_text(encoding="utf-8"))
    first_speech=min((item["start_us"] for item in manifest["speech_segments"]),default=0)
    calibration_end=bench["calibration"]["calibration_end_us"]
    for item in manifest["frames"]:
        result=ocr[item["filename"]]; intervals.append((item["pts_us"],item["frame_duration_us"]))
        det_frame=det_by_frame.get(item["filename"],{})
        for poly_index,(poly,text,rec) in enumerate(zip(result["dt_polys"],result["rec_texts"],result["rec_scores"])):
            if not isinstance(text,str) or not text.strip() or not isinstance(rec,(int,float)) or not 0 < float(rec) <= 1:
                unrecognized_detections.append({"filename":item["filename"],"pts_us":item["pts_us"],"polygon":poly,"recognition_score":rec,"review_required":True})
                continue
            def box(p):
                return min(x[0] for x in p),min(x[1] for x in p),max(x[0] for x in p),max(x[1] for x in p)
            target=box(poly); best_score=0.0; best_iou=0.0
            for det_poly,score in zip(det_frame.get("dt_polys",()),det_frame.get("dt_scores",())):
                other=box(det_poly); inter=max(0,min(target[2],other[2])-max(target[0],other[0]))*max(0,min(target[3],other[3])-max(target[1],other[1]))
                area=(target[2]-target[0])*(target[3]-target[1])+(other[2]-other[0])*(other[3]-other[1])-inter
                iou=inter/max(1e-9,area)
                if iou>best_iou: best_iou,best_score=iou,float(score)
            det=best_score if best_iou>=0.5 else 0.0
            if det<=0: continue
            observation=OcrObservation(item["pts_us"],item["frame_duration_us"],width,height,
                tuple((float(point[0]),float(point[1])) for point in poly),text,float(det),float(rec),True)
            observations.append(observation)
            if first_speech<=item["pts_us"]<=calibration_end: fixed_observations.append(observation)
    start=time.perf_counter()
    fixed=calibrate_fixed_region(observations=tuple(fixed_observations),source_sha256=manifest["source_sha256"],
        display_width=width,display_height=height,detector_model_id=bench["runtime"]["detector"],
        recognizer_model_id=bench["runtime"]["recognizer"],runtime_version=f"paddleocr={bench['runtime']['paddleocr']};paddle={bench['runtime']['paddlepaddle']}",
        sampling_config="initial-speech-window-10s-2fps-plus-asr-boundaries",transcript_dependency_fingerprint=manifest["translation_revision"]["fingerprint"])
    fixed_seconds=time.perf_counter()-start
    start=time.perf_counter()
    dynamic,candidates=classify_and_track_observations(observations=tuple(observations),source_sha256=manifest["source_sha256"],
        display_width=width,display_height=height,detector_model_id=bench["runtime"]["detector"],
        recognizer_model_id=bench["runtime"]["recognizer"],runtime_version=f"paddleocr={bench['runtime']['paddleocr']};paddle={bench['runtime']['paddlepaddle']}",
        sampling_config="qualification-2fps-actual-pts-plus-asr-boundaries",transcript_segments=segments,
        transcript_dependency_fingerprint=manifest["translation_revision"]["fingerprint"],sampled_frame_intervals=tuple(intervals))
    dynamic_seconds=time.perf_counter()-start
    (root/"fixed-subtitle-region-plan.json").write_text(fixed.to_json(),encoding="utf-8")
    (root/"dynamic-subtitle-region-plan.json").write_text(dynamic.to_json(),encoding="utf-8")
    summary={"qualification":"read-only Project inputs; both plans require human review and do not approve the DRAFT SyncPlan",
        "fixed":{"plan_sha256":fixed.fingerprint,"status":fixed.review_status,"mode":fixed.detection_mode,
            "anchor":fixed.anchor.__dict__ if fixed.anchor else None,"search_roi":fixed.search_roi.__dict__ if fixed.search_roi else None,
            "calibration_metadata":dict(fixed.calibration_metadata),"recognized_observation_count":len(fixed_observations),
            "planned_events":len(fixed.events),"planning_seconds":fixed_seconds},
        "dynamic":{"plan_sha256":dynamic.fingerprint,"status":dynamic.review_status,"mode":dynamic.detection_mode,
            "recognized_observation_count":len(observations),"candidate_count":len(candidates),"event_count":len(dynamic.events),
            "events_review_required":sum(event.review_status=="REVIEW_REQUIRED" for event in dynamic.events),"planning_seconds":dynamic_seconds,
            "unmatched_or_low_transcript_candidates":sum(candidate.transcript_similarity<0.28 for candidate in candidates)},
        "lineage_mapped_observation_count":sum(bool(candidate.source_segment_ids and candidate.translation_unit_ids) for candidate in candidates),
        "all_observations":len(observations),"unrecognized_detection_count":len(unrecognized_detections),
        "actual_pts_frame_count":len(intervals)}
    (root/"unrecognized-detections-review-required.json").write_text(json.dumps(unrecognized_detections,ensure_ascii=False,indent=2),encoding="utf-8")
    (root/"real-project-subtitle-plan-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False))

if __name__=="__main__":main()
