from __future__ import annotations

import unittest
from dataclasses import replace

from app.render_errors import RenderError
from app.subtitle_analysis import (OcrObservation, SourceTranscriptSegment,
    classification_cache_fingerprint, calibrate_fixed_region, classify_and_track_observations,
    normalize_chinese_text, observation_cache_fingerprint)


class SubtitleAnalysisTests(unittest.TestCase):
    def _observation(self, pts: int, text: str, *, x: int = 100, y: int = 600,
                     width: int = 500, height: int = 60, verified: bool = False):
        return OcrObservation(pts, 33_333, 1280, 720,
            ((x, y), (x + width, y), (x + width, y + height), (x, y + height)), text,
            0.93, 0.88, verified)

    def test_chinese_normalization_handles_punctuation_and_spacing(self):
        self.assertEqual(normalize_chinese_text("　這是一句，字幕！"), normalize_chinese_text("這 是 一 句字幕"))

    def test_partial_transcript_match_maps_ids_without_auto_verifying(self):
        segments = (SourceTranscriptSegment("seg-1", 1_000_000, 2_000_000,
                    "欢迎来到科学实验的课堂", ("unit-1", "unit-2")),)
        observations = (self._observation(1_200_000, "欢迎来到科学实验"),)
        plan, candidates = classify_and_track_observations(observations=observations,
            source_sha256="a" * 64, display_width=1280, display_height=720,
            detector_model_id="PP-OCRv5_mobile_det", recognizer_model_id="PP-OCRv5_mobile_rec",
            runtime_version="paddleocr=3.8.0", sampling_config="2fps-v1", transcript_segments=segments,
            transcript_dependency_fingerprint="b" * 64)
        self.assertEqual(len(plan.events), 1)
        self.assertEqual(plan.review_status, "REVIEW_REQUIRED")
        self.assertEqual(plan.events[0].review_status, "REVIEW_REQUIRED")
        self.assertEqual(plan.events[0].source_segment_ids, ("seg-1",))
        self.assertEqual(plan.events[0].translation_unit_ids, ("unit-1", "unit-2"))
        self.assertGreater(candidates[0].transcript_similarity, 0.5)

    def test_persistent_same_subtitle_is_grouped_with_pts_and_frame_evidence(self):
        observations = (self._observation(1_000_000, "字幕持续显示", verified=True),
                       self._observation(1_500_000, "字幕持续显示", verified=True),
                       self._observation(2_000_000, "字幕持续显示", verified=True))
        plan, candidates = classify_and_track_observations(observations=observations,
            source_sha256="c" * 64, display_width=1280, display_height=720,
            detector_model_id="det", recognizer_model_id="rec", runtime_version="runtime",
            sampling_config="2fps-v1", transcript_segments=(), transcript_dependency_fingerprint="d" * 64)
        self.assertEqual(len(plan.events), 1)
        event = plan.events[0]
        self.assertEqual((event.source_start_us, event.source_end_us), (1_000_000, 2_033_333))
        self.assertEqual(event.temporal_status, "FRAME_VERIFIED")
        self.assertEqual(event.review_status, "REVIEW_REQUIRED")
        self.assertEqual(len(candidates[0].observations), 3)

    def test_changed_text_at_same_region_remains_two_events(self):
        observations = (self._observation(1_000_000, "第一句实验结果"),
                       self._observation(1_500_000, "完全不同的内容"))
        plan, _ = classify_and_track_observations(observations=observations,
            source_sha256="e" * 64, display_width=1280, display_height=720,
            detector_model_id="det", recognizer_model_id="rec", runtime_version="runtime",
            sampling_config="2fps-v1", transcript_segments=(), transcript_dependency_fingerprint="f" * 64)
        self.assertEqual(len(plan.events), 2)

    def test_unmatched_scientific_label_and_low_confidence_never_auto_mask(self):
        label = replace(self._observation(1_000_000, "细胞膜标签", x=420, y=210,
                                          width=130, height=28),
                        detection_confidence=0.12, recognition_confidence=0.08)
        plan, candidates = classify_and_track_observations(observations=(label,),
            source_sha256="9" * 64, display_width=1280, display_height=720,
            detector_model_id="det", recognizer_model_id="rec", runtime_version="runtime",
            sampling_config="2fps-v1", transcript_segments=(), transcript_dependency_fingerprint="8" * 64)
        self.assertEqual(plan.review_status, "REVIEW_REQUIRED")
        self.assertEqual(plan.events[0].review_status, "REVIEW_REQUIRED")
        self.assertEqual(plan.events[0].source_segment_ids, ())
        self.assertEqual(plan.events[0].translation_unit_ids, ())
        self.assertEqual(candidates[0].reasons, ("unmatched-visible-text-needs-review",))

    def test_observation_and_classification_cache_dependencies_are_separate(self):
        common = dict(source_sha256="1" * 64, display_width=1280, display_height=720,
            detector_model_id="det-v1", recognizer_model_id="rec-v1", runtime_version="3.8.0",
            sampling_config="pts-2fps-v1")
        observations_a = observation_cache_fingerprint(**common)
        observations_b = observation_cache_fingerprint(**common)
        self.assertEqual(observations_a, observations_b)
        class_a = classification_cache_fingerprint(observations_sha256=observations_a,
                                                    transcript_dependency_fingerprint="2" * 64)
        class_b = classification_cache_fingerprint(observations_sha256=observations_a,
                                                    transcript_dependency_fingerprint="3" * 64)
        self.assertEqual(observations_a, observations_b,
                         "translation/transcript edit must not force the OCR model over source frames again")
        self.assertNotEqual(class_a, class_b)

    def test_no_text_is_explicit_and_malformed_detection_is_rejected(self):
        kwargs = dict(source_sha256="a" * 64, display_width=1280, display_height=720,
            detector_model_id="det", recognizer_model_id="rec", runtime_version="runtime",
            sampling_config="2fps-v1", transcript_segments=(), transcript_dependency_fingerprint="b" * 64)
        plan, events = classify_and_track_observations(observations=(), **kwargs)
        self.assertEqual(plan.review_status, "NO_SUBTITLE_DETECTED")
        self.assertEqual(plan.events, ())
        self.assertEqual(events, ())
        with self.assertRaisesRegex(RenderError, "subtitle_observation_invalid"):
            classify_and_track_observations(observations=(replace(self._observation(100, "x"),
                                                                     frame_duration_us=0),), **kwargs)

    def test_fixed_calibration_returns_separate_anchor_search_roi_and_review_gate(self):
        observations = (self._observation(1_000_000, "短句"), self._observation(1_500_000, "更长的一句来源字幕", width=640))
        plan = calibrate_fixed_region(observations=observations, source_sha256="a" * 64,
            display_width=1280, display_height=720, detector_model_id="det", recognizer_model_id="rec",
            runtime_version="paddle=3.8", sampling_config="initial-calibration-2fps",
            transcript_dependency_fingerprint="b" * 64)
        self.assertEqual(plan.detection_mode, "FIXED_REGION")
        self.assertEqual(plan.review_status, "REVIEW_REQUIRED")
        self.assertIsNotNone(plan.anchor)
        self.assertIsNotNone(plan.search_roi)
        left, top, right, bottom = map(float, dict(plan.calibration_metadata)["mask_rect_px"].split(","))
        mask_width = (right-left)/1280
        self.assertGreater(plan.search_roi.right-plan.search_roi.left, mask_width)
        self.assertIn("cluster_support", dict(plan.calibration_metadata))

    def test_fixed_calibration_does_not_call_intro_silence_no_subtitle(self):
        plan = calibrate_fixed_region(observations=(self._observation(6_000_000, "字幕开始"),),
            source_sha256="c" * 64, display_width=1280, display_height=720,
            detector_model_id="det", recognizer_model_id="rec", runtime_version="runtime",
            sampling_config="speech-boundary-calibration", transcript_dependency_fingerprint="d" * 64)
        self.assertEqual(plan.review_status, "REVIEW_REQUIRED")
        self.assertEqual(plan.detection_mode, "FIXED_REGION")
        self.assertIsNone(plan.anchor)


if __name__ == "__main__":
    unittest.main()
