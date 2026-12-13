from __future__ import annotations

import unittest

from app.render_errors import RenderError
from app.render_subtitles import (SubtitleContainerGeometry, SubtitleMaskInterval,
    SubtitleRegionEvent, SubtitleRegionPlan, _caption_lines, build_subtitle_ass,
    subtitle_container_polygon)
from app.sync_domain import CanonicalTimeMap, TimeMapInterval


class RenderSubtitleContractTests(unittest.TestCase):
    def test_caption_keeps_vietnamese_marks_and_wraps_to_two_lines(self):
        geometry = SubtitleContainerGeometry.from_polygon(((16, 500), (624, 500), (624, 630), (16, 630)), 640, 1000)
        value, _font_size = _caption_lines("Điện tích được đo bằng điện áp và dòng điện", geometry)
        self.assertIn("Điện", value)
        self.assertIn(r"\N", value)
        self.assertLessEqual(value.count(r"\N"), 1)
        self.assertEqual(geometry.orientation_policy, "PORTRAIT")
        self.assertEqual(geometry.line_count, 2)

    def test_caption_that_cannot_fit_two_lines_is_blocked_without_truncation(self):
        geometry = SubtitleContainerGeometry.from_polygon(((16, 500), (624, 500), (624, 630), (16, 630)), 640, 1000)
        with self.assertRaisesRegex(RenderError, "render_subtitle_caption_too_long"):
            _caption_lines("word " * 100, geometry)

    def test_container_policy_expands_to_fixed_orientation_height_and_safe_bounds(self):
        landscape = subtitle_container_polygon(((40, 900), (400, 900), (400, 930), (40, 930)), 1920, 1080)
        vertical = subtitle_container_polygon(((500, 1700), (900, 1700), (900, 1740), (500, 1740)), 1080, 1920)
        self.assertGreater(landscape[2][1] - landscape[0][1], 30)
        self.assertGreater(vertical[2][1] - vertical[0][1], 40)
        self.assertLessEqual(vertical[2][1], 1920)

    def test_verified_subtitle_requires_explicit_source_and_translation_lineage(self):
        with self.assertRaisesRegex(RenderError, "subtitle_plan_invalid"):
            SubtitleRegionPlan("a" * 64, 640, 360, "det", "rec", "runtime", "config",
                (SubtitleRegionEvent("event", 0, 100_000, 640, 360,
                    ((10, 10), (50, 10), (50, 30), (10, 30)), "中文字幕", .99, .99,
                    (), (), "FRAME_VERIFIED", "VERIFIED"),), "VERIFIED")

    def test_mask_interval_is_independent_and_longer_than_narration_interval(self):
        time_map = CanonicalTimeMap(2_000_000, 2_000_000,
            (TimeMapInterval("identity", 0, 2_000_000, 0, 2_000_000, "UNCHANGED"),))
        event = SubtitleRegionEvent("event", 200_000, 1_600_000, 640, 360,
            ((10, 10), (200, 10), (200, 50), (10, 50)), "中文字幕", .9, .9,
            ("segment",), ("unit",), "APPROXIMATE", "VERIFIED")
        plan = SubtitleRegionPlan("a" * 64, 640, 360, "det", "rec", "runtime", "config",
            (event,), "VERIFIED")
        ass, manifest = build_subtitle_ass(plan, source_sha256="a" * 64, width=640, height=360,
            time_map=time_map, unit_ranges=(("unit", "Chào Việt Nam", 24_000, 48_000),),
            output_sample_count=96_000, sample_rate=48_000, horizontal_flip=False)
        mask = manifest["events"][0]
        caption = manifest["events"][1]
        self.assertEqual(mask["ass_start"], "0:00:00.20")
        narration_end_sample = 48_000
        narration_end_us = narration_end_sample * 1_000_000 / 48_000
        self.assertGreater(mask["mapped_end_us"], narration_end_us)
        self.assertEqual(caption["output_start_sample"], 24_000)
        self.assertEqual(mask["container_geometry"], caption["container_geometry"])
        self.assertIn("Chào Việt Nam", ass)

    def test_no_default_caption_rectangle_is_created_without_a_reviewed_mask(self):
        time_map = CanonicalTimeMap(1_000_000, 1_000_000,
            (TimeMapInterval("identity", 0, 1_000_000, 0, 1_000_000, "UNCHANGED"),))
        plan = SubtitleRegionPlan("a" * 64, 640, 360, "det", "rec", "runtime", "config", (), "NO_SUBTITLE_DETECTED")
        with self.assertRaisesRegex(RenderError, "subtitle_caption_container_missing"):
            build_subtitle_ass(plan, source_sha256="a" * 64, width=640, height=360,
                time_map=time_map, unit_ranges=(("unit", "Chào bạn", 0, 12_000),),
                output_sample_count=48_000, sample_rate=48_000, horizontal_flip=False)


if __name__ == "__main__":
    unittest.main()
