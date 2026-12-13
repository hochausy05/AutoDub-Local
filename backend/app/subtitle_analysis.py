"""Deterministic OCR-observation matching and conservative subtitle event grouping."""

from __future__ import annotations

from dataclasses import dataclass
import json
import hashlib
import re
import unicodedata
from difflib import SequenceMatcher
import math

from app.render_errors import RenderError
from app.render_subtitles import NormalizedRect, SubtitleAnchor, SubtitleRegionEvent, SubtitleRegionPlan


OCR_ALGORITHM_VERSION = "paddleocr-pts-observation-v1"


@dataclass(frozen=True)
class SourceTranscriptSegment:
    segment_id: str
    start_us: int
    end_us: int
    text: str
    translation_unit_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class OcrObservation:
    pts_us: int
    frame_duration_us: int
    display_width: int
    display_height: int
    polygon: tuple[tuple[float, float], ...]
    text: str
    detection_confidence: float
    recognition_confidence: float
    frame_verified: bool = False


@dataclass(frozen=True)
class SubtitleCandidate:
    observations: tuple[OcrObservation, ...]
    source_segment_ids: tuple[str, ...]
    translation_unit_ids: tuple[str, ...]
    transcript_similarity: float
    subtitle_likelihood: float
    reasons: tuple[str, ...]


def observation_cache_fingerprint(*, source_sha256: str, display_width: int, display_height: int,
                                  detector_model_id: str, recognizer_model_id: str,
                                  runtime_version: str, sampling_config: str) -> str:
    payload = {"source_sha256": source_sha256, "display_width": display_width,
               "display_height": display_height, "detector_model_id": detector_model_id,
               "recognizer_model_id": recognizer_model_id, "runtime_version": runtime_version,
               "sampling_config": sampling_config, "algorithm_version": OCR_ALGORITHM_VERSION}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def classification_cache_fingerprint(*, observations_sha256: str,
                                     transcript_dependency_fingerprint: str) -> str:
    payload = {"observations_sha256": observations_sha256,
               "transcript_dependency_fingerprint": transcript_dependency_fingerprint,
               "algorithm_version": OCR_ALGORITHM_VERSION}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def normalize_chinese_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in value if not char.isspace()
                   and unicodedata.category(char)[0] not in {"P", "Z", "C"})


def _similarity(left: str, right: str) -> float:
    a, b = normalize_chinese_text(left), normalize_chinese_text(right)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return min(len(a), len(b)) / max(len(a), len(b))
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _box(poly: tuple[tuple[float, float], ...]) -> tuple[float, float, float, float]:
    xs, ys = [point[0] for point in poly], [point[1] for point in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    left, top, right, bottom = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    overlap = max(0.0, right - left) * max(0.0, bottom - top)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return overlap / max(1e-9, area_a + area_b - overlap)


def calibrate_fixed_region(*, observations: tuple[OcrObservation, ...], source_sha256: str,
                           display_width: int, display_height: int, detector_model_id: str,
                           recognizer_model_id: str, runtime_version: str, sampling_config: str,
                           transcript_dependency_fingerprint: str,
                           minimum_support: int = 2) -> SubtitleRegionPlan:
    """Estimate a stable anchor and a deliberately wider search ROI from calibration observations.

    This is geometry calibration only. It never decides that text is a subtitle or verifies a mask;
    plans with a detected region remain REVIEW_REQUIRED until a human confirms them.
    """
    if minimum_support < 2 or display_width <= 0 or display_height <= 0:
        raise RenderError("subtitle_calibration_invalid")
    candidates = [item for item in observations
                  if item.display_width == display_width and item.display_height == display_height
                  and item.detection_confidence >= 0.35 and item.recognition_confidence >= 0.35]
    clusters: list[list[OcrObservation]] = []
    for item in sorted(candidates, key=lambda value: (value.pts_us, value.text)):
        box = _box(item.polygon)
        best_cluster = None
        best_score = 0.0
        for cluster in clusters:
            boxes = [_box(value.polygon) for value in cluster]
            center_x = sum((b[0] + b[2]) / 2 for b in boxes) / len(boxes)
            center_y = sum((b[1] + b[3]) / 2 for b in boxes) / len(boxes)
            distance = math.hypot((box[0] + box[2]) / 2 - center_x, (box[1] + box[3]) / 2 - center_y)
            overlap = max(_iou(box, prior) for prior in boxes)
            score = overlap - distance / math.hypot(display_width, display_height) * 0.18
            if score > best_score and (overlap >= 0.10 or distance / math.hypot(display_width, display_height) <= 0.025):
                best_cluster, best_score = cluster, score
        if best_cluster is None:
            clusters.append([item])
        else:
            best_cluster.append(item)
    supported = [cluster for cluster in clusters if len(cluster) >= minimum_support]
    if not supported:
        return SubtitleRegionPlan(source_sha256, display_width, display_height, detector_model_id,
            recognizer_model_id, runtime_version, sampling_config, (), "REVIEW_REQUIRED",
            transcript_dependency_fingerprint=transcript_dependency_fingerprint,
            detection_mode="FIXED_REGION", detection_provenance="fixed-region-calibration-no-confident-cluster")

    # Prefer repeated, transcript-like observations; box area is intentionally not a selection criterion.
    def rank(cluster: list[OcrObservation]) -> tuple[float, int, float]:
        mean_confidence = sum(item.detection_confidence * item.recognition_confidence for item in cluster) / len(cluster)
        return (mean_confidence + min(0.2, len(cluster) * 0.025), len(cluster), -_box(cluster[0].polygon)[1])
    selected = max(supported, key=rank)
    boxes = [_box(item.polygon) for item in selected]
    left, top = min(box[0] for box in boxes), min(box[1] for box in boxes)
    right, bottom = max(box[2] for box in boxes), max(box[3] for box in boxes)
    char_height = max(1.0, sorted((box[3] - box[1]) for box in boxes)[len(boxes) // 2])
    mask_pad_x, mask_pad_y = max(6.0, char_height * 0.32), max(4.0, char_height * 0.24)
    mask = (max(0.0, left - mask_pad_x), max(0.0, top - mask_pad_y),
            min(float(display_width), right + mask_pad_x), min(float(display_height), bottom + mask_pad_y))
    observed_width, observed_height = max(1.0, right-left), max(1.0, bottom-top)
    roi_pad_x = max(char_height * 2.3, observed_width * 0.42, display_width * 0.035)
    roi_pad_y = max(char_height * 2.0, observed_height * 0.85, display_height * 0.025)
    roi_width = min(display_width * 0.84, mask[2]-mask[0] + 2*roi_pad_x)
    roi_height = min(display_height * 0.42, mask[3]-mask[1] + 2*roi_pad_y)
    center_x, center_y = (mask[0]+mask[2])/2, (mask[1]+mask[3])/2
    roi_left = min(max(0.0, center_x-roi_width/2), display_width-roi_width)
    roi_top = min(max(0.0, center_y-roi_height/2), display_height-roi_height)
    normalized_roi = NormalizedRect(roi_left/display_width, roi_top/display_height,
        (roi_left+roi_width)/display_width, (roi_top+roi_height)/display_height)
    normalized_anchor = SubtitleAnchor((left+right)/(2*display_width), bottom/display_height,
        "bottom-center" if abs((left+right)/2-display_width/2) <= display_width*0.08 else "center")
    return SubtitleRegionPlan(source_sha256, display_width, display_height, detector_model_id,
        recognizer_model_id, runtime_version, sampling_config, (), "REVIEW_REQUIRED",
        transcript_dependency_fingerprint=transcript_dependency_fingerprint,
        detection_mode="FIXED_REGION", anchor=normalized_anchor, search_roi=normalized_roi,
        calibration_metadata=(("observation_count", str(len(observations))),
                              ("cluster_support", str(len(selected))),
                              ("median_character_height_px", f"{char_height:.2f}"),
                              ("mask_rect_px", ",".join(f"{v:.2f}" for v in mask))),
        detection_provenance="deterministic-spatial-cluster-human-review-required")


def _best_transcript_match(observation: OcrObservation,
                           segments: tuple[SourceTranscriptSegment, ...],
                           boundary_tolerance_us: int) -> tuple[SourceTranscriptSegment | None, float]:
    midpoint = observation.pts_us + observation.frame_duration_us // 2
    best: tuple[SourceTranscriptSegment | None, float] = (None, 0.0)
    for segment in segments:
        time_near = segment.start_us - boundary_tolerance_us <= midpoint <= segment.end_us + boundary_tolerance_us
        similarity = _similarity(observation.text, segment.text)
        # A temporal mismatch can still be returned as a weak candidate for reviewer visibility.
        weighted = similarity if time_near else similarity * 0.55
        if weighted > best[1]:
            best = segment, weighted
    return best


def classify_and_track_observations(*, observations: tuple[OcrObservation, ...], source_sha256: str,
                                    display_width: int, display_height: int,
                                    detector_model_id: str, recognizer_model_id: str, runtime_version: str,
                                    sampling_config: str, transcript_segments: tuple[SourceTranscriptSegment, ...],
                                    transcript_dependency_fingerprint: str,
                                    boundary_tolerance_us: int = 500_000,
                                    max_event_gap_us: int = 1_000_000,
                                    sampled_frame_intervals: tuple[tuple[int, int], ...] = ()) -> tuple[SubtitleRegionPlan, tuple[SubtitleCandidate, ...]]:
    if (boundary_tolerance_us < 0 or max_event_gap_us < 0
            or not re.fullmatch(r"[0-9a-f]{64}", source_sha256)
            or not re.fullmatch(r"[0-9a-f]{64}", transcript_dependency_fingerprint)
            or any(o.display_width != display_width or o.display_height != display_height
                   or o.pts_us < 0 or o.frame_duration_us <= 0 or len(o.polygon) < 4
                   or not o.text.strip() or not math.isfinite(o.detection_confidence)
                   or not math.isfinite(o.recognition_confidence)
                   or not 0 <= o.detection_confidence <= 1 or not 0 <= o.recognition_confidence <= 1
                   for o in observations)):
        raise RenderError("subtitle_observation_invalid")
    ordered = tuple(sorted(observations, key=lambda item: (item.pts_us, _box(item.polygon), item.text)))
    groups: list[list[OcrObservation]] = []
    for observation in ordered:
        target = None
        for group in reversed(groups):
            prior = group[-1]
            gap = observation.pts_us - (prior.pts_us + prior.frame_duration_us)
            if gap > max_event_gap_us:
                break
            # Same phrase and similar location indicate one persistent subtitle across sampled frames.
            if (_similarity(prior.text, observation.text) >= 0.62
                    and _iou(_box(prior.polygon), _box(observation.polygon)) >= 0.25):
                target = group
                break
        if target is None:
            groups.append([observation])
        else:
            target.append(observation)

    candidates: list[SubtitleCandidate] = []
    events: list[SubtitleRegionEvent] = []
    for group in groups:
        text = max(group, key=lambda item: item.recognition_confidence).text
        matched: dict[str, tuple[SourceTranscriptSegment, float]] = {}
        for item in group:
            segment, score = _best_transcript_match(item, transcript_segments, boundary_tolerance_us)
            if segment and score >= 0.28:
                matched[segment.segment_id] = (segment, max(score, matched.get(segment.segment_id, (segment, 0.0))[1]))
        source_ids = tuple(sorted(matched))
        unit_ids = tuple(dict.fromkeys(unit for seg, _score in matched.values() for unit in seg.translation_unit_ids))
        transcript_similarity = max((score for _segment, score in matched.values()), default=0.0)
        box = _box(group[0].polygon)
        box_width, box_height = box[2] - box[0], box[3] - box[1]
        relative_height = box_height / display_height
        bottom = box[1] >= display_height * 0.60
        compact = 0.004 <= relative_height <= 0.16 and box_width <= display_width * 0.98
        persistence = min(1.0, len(group) / 3.0)
        likelihood = (0.36 * transcript_similarity + 0.27 * float(bottom)
                      + 0.17 * float(compact) + 0.12 * persistence
                      + 0.08 * sum(item.detection_confidence for item in group) / len(group))
        reasons = []
        if transcript_similarity:
            reasons.append("source-text-partial-match")
        if bottom:
            reasons.append("lower-screen-position")
        if len(group) > 1:
            reasons.append("temporal-persistence")
        if not reasons:
            reasons.append("unmatched-visible-text-needs-review")
        candidates.append(SubtitleCandidate(tuple(group), source_ids, unit_ids, transcript_similarity,
                                             likelihood, tuple(reasons)))

        width = sum(item.display_width for item in group) / len(group)
        height = sum(item.display_height for item in group) / len(group)
        left = min(_box(item.polygon)[0] for item in group)
        top = min(_box(item.polygon)[1] for item in group)
        right = max(_box(item.polygon)[2] for item in group)
        bottom_edge = max(_box(item.polygon)[3] for item in group)
        start = min(item.pts_us for item in group)
        end = max(item.pts_us + item.frame_duration_us for item in group)
        group_box = (left, top, right, bottom_edge)
        last_group_pts = max(item.pts_us for item in group)
        for frame_pts, frame_duration in sorted(sampled_frame_intervals):
            if frame_pts < last_group_pts + group[-1].frame_duration_us or frame_pts >= end + max_event_gap_us:
                continue
            at_frame = [item for item in ordered if item.pts_us == frame_pts]
            continuing = any(_iou(group_box, _box(item.polygon)) >= 0.25
                             and _similarity(text, item.text) >= 0.62 for item in at_frame)
            if not continuing:
                end = frame_pts
                break
        identity = f"{start}:{end}:{text}:{left:.1f}:{top:.1f}:{right:.1f}:{bottom_edge:.1f}"
        event_id = "sub-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        detection_conf = sum(item.detection_confidence for item in group) / len(group)
        recognition_conf = sum(item.recognition_confidence for item in group) / len(group)
        events.append(SubtitleRegionEvent(
            event_id=event_id, source_start_us=start, source_end_us=end,
            source_display_width=round(width), source_display_height=round(height),
            polygon=((left, top), (right, top), (right, bottom_edge), (left, bottom_edge)),
            recognized_source_text=text, detection_confidence=detection_conf,
            recognition_confidence=recognition_conf, source_segment_ids=source_ids,
            translation_unit_ids=unit_ids,
            temporal_status=("FRAME_VERIFIED" if all(item.frame_verified for item in group) else "APPROXIMATE"),
            # OCR confidence and transcript similarity never imply human verification.
            review_status="REVIEW_REQUIRED"))

    plan_status = "NO_SUBTITLE_DETECTED" if not events else "REVIEW_REQUIRED"
    return SubtitleRegionPlan(source_sha256=source_sha256, source_display_width=display_width,
        source_display_height=display_height, detection_model_id=detector_model_id,
        recognition_model_id=recognizer_model_id, runtime_version=runtime_version,
        sampling_config=sampling_config, events=tuple(events), review_status=plan_status,
        transcript_dependency_fingerprint=transcript_dependency_fingerprint,
        detection_mode="DYNAMIC_REGION"), tuple(candidates)

