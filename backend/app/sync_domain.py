"""Deterministic SYNC-01 planning primitives (no media/runtime dependencies)."""

from __future__ import annotations

import bisect
import hashlib
import json
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Literal, Sequence


class SyncInputError(ValueError):
    """Invalid or ambiguous synchronization input."""

    def __init__(self, code: str, unit_id: str | None = None):
        self.code = code
        self.unit_id = unit_id
        super().__init__(code)


@dataclass(frozen=True)
class SyncPolicy:
    algorithm: str = "adaptive_balanced"
    algorithm_version: int = 1
    allow_video_slowdown: bool = True
    normal_max_audio_rate_centi: int = 145
    normal_min_video_rate_centi: int = 85
    extended_limits_enabled: bool = False
    extended_max_audio_rate_centi: int = 150
    extended_min_video_rate_centi: int = 75
    audio_rate_step_centi: int = 5
    video_balance_weight_milli: int = 500
    audio_only_overflow_threshold_milli: int = 200
    max_gap_usage_us: int = 500_000
    manual_shift_limit_us: int = 500_000
    allow_video_speedup: bool = False
    allow_narration_overlap: bool = False
    allow_audio_truncation: bool = False

    def validate(self) -> None:
        numeric_fields = ("algorithm_version", "normal_max_audio_rate_centi", "normal_min_video_rate_centi",
                          "extended_max_audio_rate_centi", "extended_min_video_rate_centi", "audio_rate_step_centi",
                          "video_balance_weight_milli", "audio_only_overflow_threshold_milli", "max_gap_usage_us",
                          "manual_shift_limit_us")
        if any(type(getattr(self, name)) is not int for name in numeric_fields):
            raise SyncInputError("sync_policy_invalid")
        if self.algorithm != "adaptive_balanced" or self.algorithm_version != 1:
            raise SyncInputError("sync_policy_version_unsupported")
        if type(self.extended_limits_enabled) is not bool or type(self.allow_video_slowdown) is not bool:
            raise SyncInputError("sync_policy_invalid")
        if self.allow_video_speedup or self.allow_narration_overlap or self.allow_audio_truncation:
            raise SyncInputError("sync_unsafe_policy")
        if not 100 <= self.normal_max_audio_rate_centi <= 150:
            raise SyncInputError("sync_policy_invalid")
        if not 75 <= self.normal_min_video_rate_centi <= 100:
            raise SyncInputError("sync_policy_invalid")
        if not 100 <= self.extended_max_audio_rate_centi <= 150:
            raise SyncInputError("sync_policy_invalid")
        if not 75 <= self.extended_min_video_rate_centi <= 100:
            raise SyncInputError("sync_policy_invalid")
        if self.audio_rate_step_centi != 5:
            raise SyncInputError("sync_policy_invalid")
        if not 0 <= self.video_balance_weight_milli <= 1000:
            raise SyncInputError("sync_policy_invalid")
        if not 0 <= self.audio_only_overflow_threshold_milli <= 10_000:
            raise SyncInputError("sync_policy_invalid")
        if not 0 <= self.max_gap_usage_us <= 500_000 or not 0 <= self.manual_shift_limit_us <= 500_000:
            raise SyncInputError("sync_policy_invalid")

    def canonical_json(self) -> str:
        self.validate()
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SyncUnitInput:
    unit_id: str
    logical_unit_key: str
    position: int
    source_start_us: int
    source_end_us: int
    effective_duration_us: int
    raw_duration_us: int
    base_audio_rate_centi: int
    source_segment_ids: tuple[str, ...] = ()


Action = Literal["KEEP_ORIGINAL", "USE_GAP", "AUDIO_TEMPO_ONLY", "VIDEO_SLOWDOWN_ONLY", "BALANCED_AUDIO_VIDEO", "CONFLICT"]


@dataclass(frozen=True)
class SyncUnitPlan:
    unit_id: str
    position: int
    action: Action
    audio_rate_centi: int
    video_rate: Fraction
    video_duration_us: int
    audio_duration_us: int
    gap_used_us: int
    extended: bool
    conflict_code: str | None = None
    manual_offset_us: int = 0
    manual_override: bool = False


@dataclass(frozen=True)
class TimeMapInterval:
    interval_id: str
    source_start_us: int
    source_end_us: int
    output_start_us: int
    output_end_us: int
    kind: Literal["UNCHANGED", "RETIMED"]
    unit_id: str | None = None

    @property
    def source_duration_us(self) -> int:
        return self.source_end_us - self.source_start_us

    @property
    def output_duration_us(self) -> int:
        return self.output_end_us - self.output_start_us

    @property
    def video_rate(self) -> Fraction:
        return Fraction(self.source_duration_us, self.output_duration_us)


@dataclass(frozen=True)
class NarrationPlacement:
    unit_id: str
    start_sample: int
    end_sample: int
    sample_rate: int
    output_onset_us: Fraction


@dataclass(frozen=True)
class CanonicalTimeMap:
    source_duration_us: int
    output_duration_us: int
    intervals: tuple[TimeMapInterval, ...]
    quantization_version: str = "absolute-half-up-us-sample-v1"
    _source_ends: tuple[int, ...] = field(init=False, repr=False, compare=False)
    _output_ends: tuple[int, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.validate()
        object.__setattr__(self, "_source_ends", tuple(item.source_end_us for item in self.intervals))
        object.__setattr__(self, "_output_ends", tuple(item.output_end_us for item in self.intervals))

    def validate(self) -> None:
        if self.source_duration_us <= 0 or self.output_duration_us <= 0 or not self.intervals:
            raise SyncInputError("timemap_invalid")
        source = output = 0
        for interval in self.intervals:
            if interval.source_start_us != source or interval.output_start_us != output:
                raise SyncInputError("timemap_discontinuous")
            if interval.source_end_us <= source or interval.output_end_us <= output:
                raise SyncInputError("timemap_not_monotonic")
            if interval.output_duration_us < interval.source_duration_us:
                raise SyncInputError("timemap_speedup_forbidden")
            if interval.kind == "UNCHANGED" and interval.output_duration_us != interval.source_duration_us:
                raise SyncInputError("timemap_unchanged_interval_invalid")
            source, output = interval.source_end_us, interval.output_end_us
        if source != self.source_duration_us or output != self.output_duration_us:
            raise SyncInputError("timemap_coverage_invalid")

    @staticmethod
    def _map(time_us: int, intervals: tuple[TimeMapInterval, ...], ends: tuple[int, ...], *, inverse: bool) -> Fraction:
        duration = intervals[-1].output_end_us if inverse else intervals[-1].source_end_us
        if type(time_us) is not int or not 0 <= time_us <= duration:
            raise SyncInputError("timemap_time_out_of_bounds")
        if time_us == duration:
            return Fraction(intervals[-1].source_end_us if inverse else intervals[-1].output_end_us)
        index = bisect.bisect_right(ends, time_us)
        item = intervals[index]
        left = item.output_start_us if inverse else item.source_start_us
        right = item.output_end_us if inverse else item.source_end_us
        target_left = item.source_start_us if inverse else item.output_start_us
        target_right = item.source_end_us if inverse else item.output_end_us
        return Fraction(target_left) + Fraction(time_us - left, right - left) * (target_right - target_left)

    def forward(self, source_time_us: int) -> Fraction:
        return self._map(source_time_us, self.intervals, self._source_ends, inverse=False)

    def inverse(self, output_time_us: int) -> Fraction:
        return self._map(output_time_us, self.intervals, self._output_ends, inverse=True)

    @staticmethod
    def quantize_sample(absolute_time_us: int | Fraction, sample_rate: int) -> int:
        if sample_rate <= 0:
            raise SyncInputError("sample_rate_invalid")
        exact = Fraction(absolute_time_us) * sample_rate / 1_000_000
        # Round an absolute non-negative position half-up; never accumulate rounded durations.
        return (2 * exact.numerator + exact.denominator) // (2 * exact.denominator)

    def place_narration(self, units: Sequence[SyncUnitInput], plans: Sequence[SyncUnitPlan],
                        sample_counts: dict[str, int], sample_rate: int = 48_000,
                        offsets_us: dict[str, int] | None = None,
                        policy: SyncPolicy | None = None) -> tuple[NarrationPlacement, ...]:
        policy = policy or SyncPolicy()
        policy.validate()
        offsets_us = offsets_us or {}
        unit_by_id, plan_by_id = {u.unit_id: u for u in units}, {p.unit_id: p for p in plans}
        if len(unit_by_id) != len(units) or len(plan_by_id) != len(plans) or set(unit_by_id) != set(plan_by_id):
            raise SyncInputError("sync_unit_mapping_invalid")
        placements = []
        ordered = sorted(units, key=lambda u: u.position)
        for unit in ordered:
            samples = sample_counts.get(unit.unit_id)
            offset = offsets_us.get(unit.unit_id, plan_by_id[unit.unit_id].manual_offset_us)
            if type(samples) is not int or samples <= 0 or type(offset) is not int or abs(offset) > policy.manual_shift_limit_us:
                raise SyncInputError("manual_placement_invalid", unit.unit_id)
            onset = self.forward(unit.source_start_us) + offset
            onset_sample = self.quantize_sample(onset, sample_rate)
            end_sample = onset_sample + samples
            if onset_sample < 0 or end_sample <= onset_sample:
                raise SyncInputError("narration_placement_invalid", unit.unit_id)
            if end_sample > self.quantize_sample(self.output_duration_us, sample_rate):
                raise SyncInputError("video_boundary_exceeded", unit.unit_id)
            plan = plan_by_id[unit.unit_id]
            allowed_end = self.forward(unit.source_end_us) + plan.gap_used_us
            # Quantized placement must remain within the chosen local video/gap region.
            if end_sample > self.quantize_sample(allowed_end, sample_rate):
                raise SyncInputError("narration_placement_outside_unit_region", unit.unit_id)
            placements.append(NarrationPlacement(unit.unit_id, onset_sample, end_sample, sample_rate, onset))
        for previous, current in zip(placements, placements[1:]):
            if current.start_sample < previous.end_sample:
                raise SyncInputError("narration_overlap", current.unit_id)
        return tuple(placements)


def build_time_map(source_duration_us: int, plans: Sequence[SyncUnitPlan], units: Sequence[SyncUnitInput]) -> CanonicalTimeMap:
    by_unit = {u.unit_id: u for u in units}
    if len(by_unit) != len(units):
        raise SyncInputError("sync_unit_identity_duplicate")
    retimed: list[tuple[int, int, str, int]] = []
    for plan in plans:
        if plan.video_duration_us < 0 or plan.unit_id not in by_unit:
            raise SyncInputError("timemap_plan_invalid")
        unit = by_unit[plan.unit_id]
        if plan.video_duration_us > unit.source_end_us - unit.source_start_us:
            retimed.append((unit.source_start_us, unit.source_end_us, unit.unit_id, plan.video_duration_us))
    retimed.sort()
    cursor = 0
    pieces: list[tuple[int, int, str, str | None]] = []
    for start, end, unit_id, duration in retimed:
        if start < cursor or start < 0 or end > source_duration_us or end <= start:
            raise SyncInputError("source_window_overlap")
        if start > cursor:
            pieces.append((cursor, start, "UNCHANGED", None))
        pieces.append((start, end, "RETIMED", unit_id))
        cursor = end
    if cursor < source_duration_us:
        pieces.append((cursor, source_duration_us, "UNCHANGED", None))
    if not pieces:
        pieces.append((0, source_duration_us, "UNCHANGED", None))
    retimed_durations = {(start, end, unit_id): duration for start, end, unit_id, duration in retimed}
    out = 0
    intervals: list[TimeMapInterval] = []
    for index, (start, end, kind, unit_id) in enumerate(pieces):
        duration = retimed_durations.get((start, end, unit_id), end - start)
        intervals.append(TimeMapInterval(f"tm-{index:06d}", start, end, out, out + duration, kind, unit_id))
        out += duration
    return CanonicalTimeMap(source_duration_us, out, tuple(intervals))


def _ceil_duration(raw_duration_us: int, rate_centi: int) -> int:
    return (raw_duration_us * 100 + rate_centi - 1) // rate_centi


def _rates(base: int, maximum: int, step: int) -> list[int]:
    values = [base]
    rate = ((base + step - 1) // step) * step
    while rate <= maximum:
        if rate > base:
            values.append(rate)
        rate += step
    return sorted(set(values))


def plan_units(units: Sequence[SyncUnitInput], source_duration_us: int, policy: SyncPolicy | None = None,
               overrides: dict[str, dict[str, int | None]] | None = None) -> tuple[SyncUnitPlan, ...]:
    policy = policy or SyncPolicy()
    policy.validate()
    if source_duration_us <= 0:
        raise SyncInputError("source_duration_invalid")
    ids = [u.unit_id for u in units]
    keys = [u.logical_unit_key for u in units]
    if any(not value for value in ids + keys) or len(set(ids)) != len(ids) or len(set(keys)) != len(keys):
        raise SyncInputError("sync_unit_identity_duplicate")
    ordered = sorted(units, key=lambda u: (u.position, u.unit_id))
    overrides = overrides or {}
    if set(overrides) - set(ids):
        raise SyncInputError("sync_override_unit_unknown")
    for unit_id, override in overrides.items():
        if not isinstance(override, dict) or set(override) - {"audio_rate_centi", "video_rate_centi", "offset_us"}:
            raise SyncInputError("sync_override_invalid")
        for key, value in override.items():
            if value is not None and type(value) is not int:
                raise SyncInputError("sync_override_invalid")
        audio_rate = override.get("audio_rate_centi")
        video_rate = override.get("video_rate_centi")
        offset = override.get("offset_us", 0)
        if audio_rate is not None and (not 80 <= audio_rate <= 150 or audio_rate % 5):
            raise SyncInputError("sync_override_audio_rate_invalid")
        if video_rate is not None and not 75 <= video_rate <= 100:
            raise SyncInputError("sync_override_video_rate_invalid")
        if abs(offset) > policy.manual_shift_limit_us:
            raise SyncInputError("sync_override_offset_invalid")
    if [u.position for u in ordered] != list(range(len(ordered))):
        raise SyncInputError("sync_unit_position_invalid")
    for unit in ordered:
        if not (0 <= unit.source_start_us < unit.source_end_us <= source_duration_us):
            raise SyncInputError("source_window_invalid")
        if unit.effective_duration_us <= 0 or unit.raw_duration_us <= 0 or not 100 <= unit.base_audio_rate_centi <= 150:
            raise SyncInputError("audio_metadata_invalid")
    overlap_ids: set[str] = set()
    for prev, cur in zip(ordered, ordered[1:]):
        if cur.source_start_us < prev.source_end_us:
            overlap_ids.update((prev.unit_id, cur.unit_id))

    result: list[SyncUnitPlan] = []
    for index, unit in enumerate(ordered):
        window = unit.source_end_us - unit.source_start_us
        next_start = ordered[index + 1].source_start_us if index + 1 < len(ordered) else source_duration_us
        gap_available = max(0, next_start - unit.source_end_us)
        gap_limit = min(gap_available, policy.max_gap_usage_us)
        if unit.unit_id in overlap_ids:
            result.append(SyncUnitPlan(unit.unit_id, unit.position, "CONFLICT", unit.base_audio_rate_centi,
                                       Fraction(1), window, unit.effective_duration_us, 0, False,
                                       "SOURCE_WINDOW_OVERLAP"))
            continue
        override = overrides.get(unit.unit_id)
        if override is not None:
            requested_audio_rate = override.get("audio_rate_centi")
            rate = unit.base_audio_rate_centi if requested_audio_rate is None else requested_audio_rate
            offset = override.get("offset_us")
            offset = 0 if offset is None else offset
            if requested_audio_rate is not None and rate < unit.base_audio_rate_centi:
                # Manual audio rates are absolute and may slow only when explicitly selected.
                pass
            maximum = max(policy.normal_max_audio_rate_centi, unit.base_audio_rate_centi)
            minimum_video = policy.normal_min_video_rate_centi
            if policy.extended_limits_enabled:
                maximum = max(maximum, policy.extended_max_audio_rate_centi)
                minimum_video = policy.extended_min_video_rate_centi
            if rate > maximum or (rate < unit.base_audio_rate_centi and requested_audio_rate is None):
                result.append(SyncUnitPlan(unit.unit_id, unit.position, "CONFLICT", rate, Fraction(1), window,
                    unit.effective_duration_us, 0, False, "AUDIO_RATE_LIMIT", offset, True))
                continue
            duration = _ceil_duration(unit.raw_duration_us, rate)
            gap = min(gap_limit, max(0, next_start - unit.source_end_us))
            requested_video = override.get("video_rate_centi")
            # Floor the integer duration so the realized rational rate stays at or above
            # the user's requested minimum (ceiling could make 0.85x become 0.849999...).
            length = window if requested_video is None else (window * 100) // requested_video
            video = Fraction(window, length)
            extended = rate > policy.normal_max_audio_rate_centi or video < Fraction(policy.normal_min_video_rate_centi, 100)
            if not policy.allow_video_slowdown and length > window:
                feasible_override = False
            else:
                feasible_override = video >= Fraction(minimum_video, 100) and duration + offset <= length + gap
            if not feasible_override:
                result.append(SyncUnitPlan(unit.unit_id, unit.position, "CONFLICT", rate, Fraction(1), window,
                    duration, 0, False, "MANUAL_OVERRIDE_CONFLICT", offset, True))
                continue
            gap_used = min(gap, max(0, duration + offset - length))
            action = "KEEP_ORIGINAL" if rate == unit.base_audio_rate_centi and length == window and duration <= window else (
                "USE_GAP" if rate == unit.base_audio_rate_centi and length == window else
                "VIDEO_SLOWDOWN_ONLY" if rate == unit.base_audio_rate_centi else
                "AUDIO_TEMPO_ONLY" if length == window else "BALANCED_AUDIO_VIDEO")
            result.append(SyncUnitPlan(unit.unit_id, unit.position, action, rate, video, length, duration,
                gap_used, extended, None, offset, True))
            continue
        audio = unit.effective_duration_us
        base = unit.base_audio_rate_centi
        if audio <= window:
            result.append(SyncUnitPlan(unit.unit_id, unit.position, "KEEP_ORIGINAL", base, Fraction(1), window, audio, 0, False))
            continue
        if audio <= window + gap_limit:
            result.append(SyncUnitPlan(unit.unit_id, unit.position, "USE_GAP", base, Fraction(1), window, audio, audio - window, False))
            continue

        normal_max = max(policy.normal_max_audio_rate_centi, base)
        normal_video_min = policy.normal_min_video_rate_centi if policy.allow_video_slowdown else 100
        overflow_milli = max(0, (audio - (window + gap_limit)) * 1000 // max(1, window + gap_limit))

        def candidates(audio_max: int, video_min: int):
            feasible = []
            for rate in _rates(base, audio_max, policy.audio_rate_step_centi):
                duration = _ceil_duration(unit.raw_duration_us, rate)
                needed_window = max(window, duration - gap_limit)
                video = Fraction(window, needed_window)
                if video < Fraction(video_min, 100):
                    continue
                if duration > needed_window + gap_limit:
                    continue
                feasible.append((rate, duration, needed_window, video))
            return feasible

        audio_only = [(r, d, l, v) for r, d, l, v in candidates(normal_max, 100) if l == window and d <= window + gap_limit]
        if audio_only and overflow_milli <= policy.audio_only_overflow_threshold_milli:
            rate, duration, length, video = min(audio_only, key=lambda c: (c[0], c[1]))
            result.append(SyncUnitPlan(unit.unit_id, unit.position, "AUDIO_TEMPO_ONLY", rate, video, length, duration,
                                       max(0, duration - window), False))
            continue

        balance_target = window + gap_limit + (max(0, audio - window - gap_limit) * policy.video_balance_weight_milli // 1000)

        def rank(items):
            # Deterministic bounded search: approach the balanced local horizon, then minimize
            # audio change from the TTS base; prefer the less retimed candidate on exact ties.
            return sorted(items, key=lambda c: (abs((c[2] + gap_limit) - balance_target), c[0] - base,
                                                c[2] - window, c[0], c[2]))

        feasible = rank(candidates(normal_max, normal_video_min))
        extended = False
        if not feasible and policy.extended_limits_enabled:
            feasible = rank(candidates(max(policy.extended_max_audio_rate_centi, base),
                                       policy.extended_min_video_rate_centi if policy.allow_video_slowdown else 100))
            extended = bool(feasible)
        if not feasible:
            result.append(SyncUnitPlan(unit.unit_id, unit.position, "CONFLICT", base, Fraction(1), window, audio, 0,
                                       False, "NO_FEASIBLE_COMBINATION"))
            continue
        rate, duration, length, video = feasible[0]
        action: Action = "VIDEO_SLOWDOWN_ONLY" if rate == base else "BALANCED_AUDIO_VIDEO"
        result.append(SyncUnitPlan(unit.unit_id, unit.position, action, rate, video, length, duration,
                                   max(0, min(gap_limit, duration - length)), extended))
    return tuple(result)
