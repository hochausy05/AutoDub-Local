"""Pure chunk-range calculations for Bandit's standard overlap-add fold."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ChunkSelection:
    total_chunks: int
    inference_indices: tuple[int, ...]
    omitted_indices: tuple[int, ...]
    cropped_start_sample: int
    cropped_end_sample: int


def select_contributing_chunks(*, total_chunks: int, samples: int, chunk_samples: int,
                               hop_samples: int, front_pad_samples: int) -> ChunkSelection:
    """Keep only windows intersecting the source span after the padded fold crop.

    StandardTensorChunkedInferenceHandler folds every input window, then crops
    `[front_pad_samples, front_pad_samples + samples)`. Windows outside this
    crop are multiplied into samples that are immediately discarded.
    """
    values = (total_chunks, samples, chunk_samples, hop_samples, front_pad_samples)
    if any(type(value) is not int for value in values):
        raise ValueError("chunk dimensions must be integers")
    if total_chunks <= 0 or samples <= 0 or chunk_samples <= 0 or hop_samples <= 0 or front_pad_samples < 0:
        raise ValueError("chunk dimensions must be positive")
    cropped_start = front_pad_samples
    cropped_end = cropped_start + samples
    first = max(0, (cropped_start - chunk_samples) // hop_samples + 1)
    stop = min(total_chunks, (cropped_end + hop_samples - 1) // hop_samples)
    if stop <= first:
        raise ValueError("no inference window contributes to the retained audio")
    contributing = tuple(range(first, stop))
    omitted = tuple(index for index in range(total_chunks) if index < first or index >= stop)
    return ChunkSelection(total_chunks, contributing, omitted, cropped_start, cropped_end)
