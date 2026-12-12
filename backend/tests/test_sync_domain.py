from fractions import Fraction
import unittest

from app.sync_domain import (CanonicalTimeMap, SyncInputError, SyncPolicy, SyncUnitInput,
                             SyncUnitPlan, TimeMapInterval, build_time_map, plan_units)


def unit(*, start=0, end=4_000_000, effective=3_000_000, raw=3_600_000, base=120, pos=0, uid="u1"):
    return SyncUnitInput(uid, f"logical-{uid}", pos, start, end, effective, raw, base, (f"s-{uid}",))


class SyncDomainTests(unittest.TestCase):
    def test_keep_and_gap(self):
        for effective, action in ((1_000_000, "KEEP_ORIGINAL"), (4_000_000, "KEEP_ORIGINAL"),
                                  (4_100_000, "USE_GAP"), (4_500_000, "USE_GAP")):
            with self.subTest(effective=effective):
                self.assertEqual(plan_units([unit(effective=effective)], 5_000_000)[0].action, action)

    def test_audio_only_selects_smallest_candidate_that_fits(self):
        result = plan_units([unit(effective=4_800_000, raw=5_760_000)], 4_000_000)[0]
        self.assertEqual(result.action, "AUDIO_TEMPO_ONLY")
        self.assertEqual(result.audio_rate_centi, 145)
        self.assertEqual(result.video_rate, 1)

    def test_balanced_uses_audio_and_video(self):
        result = plan_units([unit(effective=5_200_000, raw=6_240_000)], 4_000_000)[0]
        self.assertEqual(result.action, "BALANCED_AUDIO_VIDEO")
        self.assertEqual(result.audio_rate_centi, 135)
        self.assertLess(result.video_rate, 1)

    def test_video_only_is_possible_when_base_audio_fits_after_retime(self):
        result = plan_units([unit(effective=4_800_000, raw=6_960_000, base=145)], 4_500_000)[0]
        self.assertEqual(result.action, "VIDEO_SLOWDOWN_ONLY")

    def test_base_rate_above_normal_bound_is_not_reduced(self):
        result = plan_units([unit(effective=5_200_000, raw=7_800_000, base=150)], 4_000_000)[0]
        self.assertEqual(result.audio_rate_centi, 150)

    def test_extended_is_opt_in_and_bounded(self):
        value = unit(effective=7_000_000, raw=8_400_000)
        normal = plan_units([value], 4_000_000)[0]
        extended = plan_units([value], 4_000_000, SyncPolicy(extended_limits_enabled=True))[0]
        self.assertEqual(normal.action, "CONFLICT")
        self.assertTrue(extended.action == "CONFLICT" or extended.extended)

    def test_base_rates_are_preserved_as_lower_bound(self):
        for base in (100, 120, 140, 150):
            with self.subTest(base=base):
                result = plan_units([unit(effective=5_200_000, raw=5_200_000 * base // 100, base=base)], 4_000_000)[0]
                self.assertGreaterEqual(result.audio_rate_centi, base)

    def test_next_unit_gap_is_shared_once_and_not_overlapped(self):
        a = unit(end=2_000_000, effective=2_200_000, raw=2_640_000, pos=0, uid="a")
        b = unit(start=2_250_000, end=3_000_000, effective=500_000, raw=600_000, pos=1, uid="b")
        out = plan_units([a, b], 4_000_000)
        self.assertLessEqual(out[0].gap_used_us, 250_000)
        self.assertEqual(out[1].position, 1)

    def test_manual_override_uses_bounded_following_gap(self):
        a = unit(end=2_000_000, effective=2_200_000, raw=2_640_000, pos=0, uid="a")
        b = unit(start=2_250_000, end=3_000_000, effective=500_000, raw=600_000, pos=1, uid="b")
        out = plan_units([a, b], 4_000_000,
                         overrides={"a": {"audio_rate_centi": 120, "video_rate_centi": 100}})
        self.assertTrue(out[0].manual_override)
        self.assertEqual(out[0].gap_used_us, 200_000)

    def test_manual_minimum_video_rate_rounding_stays_within_policy(self):
        value = unit(effective=1_000_000, raw=1_200_000)
        result = plan_units([value], 4_000_000,
            overrides={value.unit_id: {"audio_rate_centi": 120, "video_rate_centi": 85}})[0]
        self.assertEqual(result.action, "VIDEO_SLOWDOWN_ONLY")
        self.assertGreaterEqual(result.video_rate, Fraction(85, 100))

    def test_invalid_boundaries_are_rejected(self):
        for value in (unit(start=0, end=0), unit(start=-1, end=1), unit(start=6, end=7)):
            with self.subTest(unit=value):
                with self.assertRaises(SyncInputError):
                    plan_units([value], 5)

    def test_overlap_duplicate_identity_and_positions_are_rejected(self):
        overlaps = plan_units([unit(end=3_000_000), unit(start=2_000_000, end=4_000_000, pos=1, uid="u2")], 5_000_000)
        self.assertTrue(all(item.action == "CONFLICT" and item.conflict_code == "SOURCE_WINDOW_OVERLAP" for item in overlaps))
        with self.assertRaisesRegex(SyncInputError, "duplicate"):
            plan_units([unit(uid="x"), unit(uid="x", pos=1)], 5_000_000)
        with self.assertRaisesRegex(SyncInputError, "position"):
            plan_units([unit(pos=1)], 5_000_000)

    def test_policy_rejects_unsafe_or_invalid_values(self):
        cases = ({"normal_max_audio_rate_centi": 151}, {"normal_min_video_rate_centi": 74},
                 {"video_balance_weight_milli": 1001}, {"max_gap_usage_us": -1},
                 {"allow_video_speedup": True}, {"algorithm_version": 2})
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(SyncInputError):
                    SyncPolicy(**kwargs).canonical_json()

    def test_policy_fingerprint_is_canonical_and_stable(self):
        self.assertEqual(SyncPolicy().fingerprint, SyncPolicy().fingerprint)

    def test_time_map_identity_and_forward_inverse(self):
        tm = CanonicalTimeMap(10, 10, (TimeMapInterval("i", 0, 10, 0, 10, "UNCHANGED"),))
        self.assertEqual(tm.forward(5), 5)
        self.assertEqual(tm.inverse(5), 5)

    def test_time_map_retime_has_continuity_and_exact_inverse(self):
        plans = (SyncUnitPlan("u1", 0, "VIDEO_SLOWDOWN_ONLY", 120, Fraction(4, 5), 5, 5, 0, False),)
        tm = build_time_map(10, plans, (unit(start=0, end=4, effective=4, raw=4),))
        self.assertEqual(tm.output_duration_us, 11)
        self.assertEqual(tm.forward(4), 5)
        self.assertEqual(tm.inverse(5), 4)
        self.assertEqual(tm.forward(2), Fraction(5, 2))

    def test_timemap_rejects_gaps_nonmonotonic_and_speedup(self):
        with self.assertRaises(SyncInputError):
            CanonicalTimeMap(10, 10, (TimeMapInterval("i", 1, 10, 0, 10, "UNCHANGED"),))
        with self.assertRaises(SyncInputError):
            CanonicalTimeMap(10, 9, (TimeMapInterval("i", 0, 10, 0, 9, "RETIMED"),))

    def test_absolute_sample_quantization_does_not_accumulate(self):
        self.assertEqual(CanonicalTimeMap.quantize_sample(1_000_001, 48_000), 48_000)
        self.assertEqual(CanonicalTimeMap.quantize_sample(Fraction(1_000_000, 48_000), 48_000), 1)

    def test_sample_exact_placement_checks_boundary_and_overlap(self):
        u1 = unit(end=2_000_000, effective=1_000_000, raw=1_200_000, pos=0, uid="a")
        u2 = unit(start=2_000_000, end=4_000_000, effective=1_000_000, raw=1_200_000, pos=1, uid="b")
        plans = plan_units([u1, u2], 5_000_000)
        tm = build_time_map(5_000_000, plans, (u1, u2))
        valid = tm.place_narration((u1, u2), plans, {"a": 48_000, "b": 48_000})
        self.assertEqual([p.start_sample for p in valid], [0, 96_000])
        with self.assertRaisesRegex(SyncInputError, "outside_unit_region"):
            tm.place_narration((u1, u2), plans, {"a": 120_000, "b": 48_000})

    def test_results_are_deterministic(self):
        units = [unit(effective=5_200_000, raw=6_240_000)]
        self.assertEqual(plan_units(units, 4_000_000), plan_units(units, 4_000_000))

    def test_large_timemap_supports_binary_search_and_exact_inverse(self):
        count, stride = 10_000, 1_000_000
        intervals = []
        source = output = 0
        for index in range(count):
            extension = 100_000 if index % 100 == 0 else 0
            intervals.append(TimeMapInterval(f"i{index}", source, source + stride, output,
                output + stride + extension, "RETIMED" if extension else "UNCHANGED"))
            source += stride
            output += stride + extension
        mapping = CanonicalTimeMap(source, output, tuple(intervals))
        for time_us in (0, 1, stride, 123_456_789, source // 2, source - 1, source):
            with self.subTest(time_us=time_us):
                output_time = mapping.forward(time_us)
                back = mapping.inverse(int(output_time))
                self.assertLessEqual(abs(back - time_us), 1)


if __name__ == "__main__":
    unittest.main()
