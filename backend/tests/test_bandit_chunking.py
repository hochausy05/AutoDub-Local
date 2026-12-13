from __future__ import annotations

import unittest

import numpy as np

from app.bandit_chunking import select_contributing_chunks


class BanditChunkSelectionTests(unittest.TestCase):
    def test_short_and_long_fixtures_skip_only_windows_outside_retained_source(self):
        # The full count reproduces upstream StandardTensorChunkedInferenceHandler
        # _pad_and_unfold. Selected counts are derived from the exact fold crop.
        fixtures = (
            (96_000, 51, 9),       # 2 seconds mono
            (120_000, 52, 10),     # 2.5 seconds stereo, processed per channel
            (396_000, 58, 16),     # 8.25 seconds stereo, processed per channel
            (3_456_312, 122, 80),  # authorized 72.0065-second resampled source audio
        )
        chunk, hop, front = 8 * 48_000, 48_000, 14 * 48_000
        for samples, full_count, expected_count in fixtures:
            with self.subTest(samples=samples):
                selected = select_contributing_chunks(total_chunks=full_count, samples=samples,
                                                       chunk_samples=chunk, hop_samples=hop,
                                                       front_pad_samples=front)
                self.assertEqual(len(selected.inference_indices), expected_count)
                self.assertEqual(selected.inference_indices,
                                 tuple(range(selected.inference_indices[0],
                                             selected.inference_indices[-1] + 1)))
                for index in selected.inference_indices:
                    start, end = index * hop, index * hop + chunk
                    self.assertLess(start, selected.cropped_end_sample)
                    self.assertGreater(end, selected.cropped_start_sample)
                for index in selected.omitted_indices:
                    start, end = index * hop, index * hop + chunk
                    self.assertTrue(end <= selected.cropped_start_sample or
                                    start >= selected.cropped_end_sample)
                self.assertEqual(len(selected.inference_indices) + len(selected.omitted_indices), full_count)

    def test_hop_four_chunk_eight_keeps_normalized_overlapping_windows(self):
        chunk, hop, front = 8 * 48_000, 4 * 48_000, 2 * (8 - 4) * 48_000
        samples = 8 * 48_000
        selected = select_contributing_chunks(total_chunks=9, samples=samples, chunk_samples=chunk,
                                              hop_samples=hop, front_pad_samples=front)
        self.assertEqual(selected.inference_indices, tuple(range(1, 4)))
        # Every retained output sample has at least one Hann-window contribution away from its zeros.
        for sample in range(selected.cropped_start_sample + 1, selected.cropped_end_sample - 1, 24_000):
            contributions = 0
            for index in selected.inference_indices:
                local = sample - index * hop
                if 0 < local < chunk:
                    contributions += 1
            self.assertGreaterEqual(contributions, 1)

    def test_omitted_windows_are_exactly_outside_fold_crop(self):
        rng = np.random.default_rng(9042)
        total, samples, chunk, hop, front = 19, 31, 12, 2, 8
        selected = select_contributing_chunks(total_chunks=total, samples=samples,
                                              chunk_samples=chunk, hop_samples=hop,
                                              front_pad_samples=front)
        windows = rng.standard_normal((total, chunk), dtype=np.float64)
        weights = np.hanning(chunk)
        full = np.zeros(samples, dtype=np.float64)
        reduced = np.zeros(samples, dtype=np.float64)
        for index in range(total):
            start = index * hop - front
            left, right = max(0, start), min(samples, start + chunk)
            if right <= left:
                continue
            local_left, local_right = left - start, right - start
            full[left:right] += windows[index, local_left:local_right] * weights[local_left:local_right]
            if index in selected.inference_indices:
                reduced[left:right] += windows[index, local_left:local_right] * weights[local_left:local_right]
        np.testing.assert_array_equal(reduced, full)


if __name__ == "__main__":
    unittest.main()
