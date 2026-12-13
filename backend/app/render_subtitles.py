"""Typed subtitle-region plan and deterministic ASS burn-in generation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import re
import struct
from functools import lru_cache
from typing import Literal

from app.render_errors import RenderError
from app.sync_domain import CanonicalTimeMap


ReviewStatus = Literal["VERIFIED", "REVIEW_REQUIRED", "NO_SUBTITLE_DETECTED", "UNSUPPORTED"]
TemporalStatus = Literal["FRAME_VERIFIED", "APPROXIMATE", "UNKNOWN"]
DetectionMode = Literal["FIXED_REGION", "DYNAMIC_REGION"]
SUBTITLE_FONT_NAME = "Noto Sans"


@dataclass(frozen=True)
class SubtitleContainerGeometry:
    """One normalized rectangle used by both source masking and translated text."""

    source_display_width: int
    source_display_height: int
    normalized_center_x: float
    normalized_center_y: float
    normalized_width: float
    normalized_height: float
    orientation_policy: Literal["PORTRAIT", "LANDSCAPE"]
    line_count: int
    alignment: Literal["center"] = "center"
    geometry_version: str = "subtitle-container-v1"

    @classmethod
    def from_polygon(cls, polygon: tuple[tuple[float, float], ...], width: int, height: int) -> "SubtitleContainerGeometry":
        if width <= 0 or height <= 0 or len(polygon) < 4:
            raise RenderError("subtitle_geometry_invalid")
        left = min(point[0] for point in polygon)
        right = max(point[0] for point in polygon)
        top = min(point[1] for point in polygon)
        bottom = max(point[1] for point in polygon)
        rect = NormalizedRect(left / width, top / height, right / width, bottom / height)
        portrait = height > width
        return cls(width, height, (rect.left + rect.right) / 2, (rect.top + rect.bottom) / 2,
                   rect.right - rect.left, rect.bottom - rect.top,
                   "PORTRAIT" if portrait else "LANDSCAPE", 2 if portrait else 1)

    def pixel_rect(self) -> tuple[int, int, int, int]:
        width, height = self.source_display_width, self.source_display_height
        left = max(0, round((self.normalized_center_x - self.normalized_width / 2) * width))
        right = min(width, round((self.normalized_center_x + self.normalized_width / 2) * width))
        top = max(0, round((self.normalized_center_y - self.normalized_height / 2) * height))
        bottom = min(height, round((self.normalized_center_y + self.normalized_height / 2) * height))
        return left, top, right, bottom


def subtitle_container_polygon(polygon: tuple[tuple[float, float], ...], width: int, height: int) -> tuple[tuple[float, float], ...]:
    """Keep observed X/anchor, while fixing height for the source orientation and observed glyph bounds."""
    geometry = SubtitleContainerGeometry.from_polygon(polygon, width, height)
    left, top, right, bottom = geometry.pixel_rect()
    observed_height = bottom - top
    font_px = max(12, round(height * 0.042))
    padding_y = max(4, round(height * 0.008))
    policy_height = geometry.line_count * font_px * 1.24 + 2 * padding_y
    container_height = max(observed_height + 2 * max(3, round(height * 0.006)), round(policy_height))
    container_height = min(height, container_height)
    center_y = (top + bottom) / 2
    half_height = container_height / 2
    center_y = max(half_height, min(height - half_height, center_y))
    return ((left, center_y - half_height), (right, center_y - half_height),
            (right, center_y + half_height), (left, center_y + half_height))


@lru_cache(maxsize=1)
def _noto_metrics() -> tuple[int, dict[int, int], tuple[int, ...]]:
    font_path = __import__("pathlib").Path(__file__).parent / "assets" / "fonts" / "NotoSans-Regular.ttf"
    try:
        data = font_path.read_bytes()
        table_count = struct.unpack_from(">H", data, 4)[0]
        tables = {}
        for index in range(table_count):
            offset = 12 + index * 16
            tag, _checksum, table_offset, length = struct.unpack_from(">4sIII", data, offset)
            tables[tag.decode("ascii")] = (table_offset, length)
        head = tables["head"][0]
        units_per_em = struct.unpack_from(">H", data, head + 18)[0]
        hhea = tables["hhea"][0]
        metric_count = struct.unpack_from(">H", data, hhea + 34)[0]
        maxp = tables["maxp"][0]
        glyph_count = struct.unpack_from(">H", data, maxp + 4)[0]
        hmtx = tables["hmtx"][0]
        advances = []
        for index in range(metric_count):
            advances.append(struct.unpack_from(">H", data, hmtx + index * 4)[0])
        if not advances:
            raise ValueError("font_has_no_metrics")
        advances.extend([advances[-1]] * max(0, glyph_count - len(advances)))
        cmap_offset = tables["cmap"][0]
        encoding_count = struct.unpack_from(">H", data, cmap_offset + 2)[0]
        subtable = None
        for index in range(encoding_count):
            record = cmap_offset + 4 + index * 8
            platform, encoding, relative = struct.unpack_from(">HHI", data, record)
            if platform == 3 and encoding in (1, 10):
                candidate = cmap_offset + relative
                if struct.unpack_from(">H", data, candidate)[0] == 4:
                    subtable = candidate
                    if encoding == 10:
                        break
        if subtable is None:
            raise ValueError("font_unicode_cmap_missing")
        seg_count = struct.unpack_from(">H", data, subtable + 6)[0] // 2
        end_base = subtable + 14
        end_codes = struct.unpack_from(f">{seg_count}H", data, end_base)
        start_base = end_base + seg_count * 2 + 2
        start_codes = struct.unpack_from(f">{seg_count}H", data, start_base)
        delta_base = start_base + seg_count * 2
        deltas = struct.unpack_from(f">{seg_count}h", data, delta_base)
        range_base = delta_base + seg_count * 2
        range_offsets = struct.unpack_from(f">{seg_count}H", data, range_base)
        char_to_glyph: dict[int, int] = {}
        for codepoint in range(0x20, 0x10000):
            for segment in range(seg_count):
                if start_codes[segment] <= codepoint <= end_codes[segment]:
                    if range_offsets[segment] == 0:
                        glyph = (codepoint + deltas[segment]) & 0xFFFF
                    else:
                        address = range_base + segment * 2 + range_offsets[segment] + (codepoint - start_codes[segment]) * 2
                        glyph = struct.unpack_from(">H", data, address)[0]
                        if glyph:
                            glyph = (glyph + deltas[segment]) & 0xFFFF
                    char_to_glyph[codepoint] = glyph
                    break
        return units_per_em, char_to_glyph, tuple(advances)
    except (OSError, KeyError, ValueError, struct.error) as exc:
        raise RenderError("subtitle_font_metrics_unavailable") from exc


def _text_width(text: str, font_size: int) -> float:
    units_per_em, cmap, advances = _noto_metrics()
    width = 0
    for character in text:
        glyph = cmap.get(ord(character), 0)
        width += advances[min(glyph, len(advances) - 1)]
    return width * font_size / units_per_em


@dataclass(frozen=True)
class NormalizedRect:
    left: float
    top: float
    right: float
    bottom: float

    def __post_init__(self) -> None:
        if (any(not math.isfinite(value) for value in (self.left, self.top, self.right, self.bottom))
                or not (0 <= self.left < self.right <= 1 and 0 <= self.top < self.bottom <= 1)):
            raise RenderError("subtitle_geometry_invalid")


@dataclass(frozen=True)
class SubtitleAnchor:
    x: float
    y: float
    alignment: Literal["center", "bottom-center", "left-aligned"] = "center"

    def __post_init__(self) -> None:
        if (not math.isfinite(self.x) or not math.isfinite(self.y) or not 0 <= self.x <= 1
                or not 0 <= self.y <= 1 or self.alignment not in {"center", "bottom-center", "left-aligned"}):
            raise RenderError("subtitle_geometry_invalid")


@dataclass(frozen=True)
class SubtitleRegionEvent:
    event_id: str
    source_start_us: int
    source_end_us: int
    source_display_width: int
    source_display_height: int
    polygon: tuple[tuple[float, float], ...]
    recognized_source_text: str
    detection_confidence: float
    recognition_confidence: float
    source_segment_ids: tuple[str, ...]
    translation_unit_ids: tuple[str, ...]
    temporal_status: TemporalStatus
    review_status: ReviewStatus


@dataclass(frozen=True)
class SubtitleMaskInterval:
    """A manually confirmed source-time mask, independent of caption timing."""

    interval_id: str
    source_start_us: int
    source_end_us: int
    polygon: tuple[tuple[float, float], ...]
    review_status: ReviewStatus = "VERIFIED"


@dataclass(frozen=True)
class SubtitleRegionPlan:
    source_sha256: str
    source_display_width: int
    source_display_height: int
    detection_model_id: str
    recognition_model_id: str
    runtime_version: str
    sampling_config: str
    events: tuple[SubtitleRegionEvent, ...]
    review_status: ReviewStatus
    schema_version: int = 1
    algorithm_version: str = "subtitle-regions-v1"
    transcript_dependency_fingerprint: str | None = None
    detection_mode: DetectionMode = "FIXED_REGION"
    source_asset_id: str | None = None
    anchor: SubtitleAnchor | None = None
    search_roi: NormalizedRect | None = None
    calibration_metadata: tuple[tuple[str, str], ...] = ()
    detection_provenance: str = "accepted-transcript-plus-ocr-observations"
    manual_mask_intervals: tuple[SubtitleMaskInterval, ...] = ()

    def __post_init__(self) -> None:
        if (self.schema_version != 1 or not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256)
                or self.source_display_width <= 0 or self.source_display_height <= 0
                or not self.detection_model_id or not self.recognition_model_id or not self.runtime_version
                or not self.sampling_config or self.detection_mode not in {"FIXED_REGION", "DYNAMIC_REGION"}
                or (self.source_asset_id is not None and not self.source_asset_id.strip())
                or not self.detection_provenance or self.review_status not in
                {"VERIFIED", "REVIEW_REQUIRED", "NO_SUBTITLE_DETECTED", "UNSUPPORTED"}):
            raise RenderError("subtitle_plan_invalid")
        if self.review_status == "NO_SUBTITLE_DETECTED" and self.events:
            raise RenderError("subtitle_plan_invalid")
        if self.transcript_dependency_fingerprint is not None and not re.fullmatch(
                r"[0-9a-f]{64}", self.transcript_dependency_fingerprint):
            raise RenderError("subtitle_plan_invalid")
        seen: set[str] = set()
        for mask in self.manual_mask_intervals:
            if (not mask.interval_id or mask.interval_id in seen or mask.source_start_us < 0
                    or mask.source_end_us <= mask.source_start_us or len(mask.polygon) < 4
                    or mask.review_status not in {"VERIFIED", "REVIEW_REQUIRED", "UNSUPPORTED"}
                    or any(not math.isfinite(x) or not math.isfinite(y) or x < 0 or y < 0
                           or x > self.source_display_width or y > self.source_display_height
                           for x, y in mask.polygon)):
                raise RenderError("subtitle_plan_invalid")
            seen.add(mask.interval_id)
        for event in self.events:
            if (not event.event_id or event.event_id in seen or event.source_start_us < 0
                    or event.source_end_us <= event.source_start_us
                    or event.source_display_width != self.source_display_width
                    or event.source_display_height != self.source_display_height
                    or len(event.polygon) < 4 or not event.recognized_source_text.strip()
                    or not math.isfinite(event.detection_confidence)
                    or not 0 <= event.detection_confidence <= 1
                    or not math.isfinite(event.recognition_confidence)
                    or not 0 <= event.recognition_confidence <= 1
                    or event.review_status not in {"VERIFIED", "REVIEW_REQUIRED", "NO_SUBTITLE_DETECTED", "UNSUPPORTED"}
                    or event.temporal_status not in {"FRAME_VERIFIED", "APPROXIMATE", "UNKNOWN"}
                    or (event.review_status == "VERIFIED"
                        and (not event.source_segment_ids or not event.translation_unit_ids))
                    or any(not math.isfinite(x) or not math.isfinite(y)
                           or x < 0 or y < 0 or x > self.source_display_width or y > self.source_display_height
                           for x, y in event.polygon)
                    or len(set(event.source_segment_ids)) != len(event.source_segment_ids)
                    or len(set(event.translation_unit_ids)) != len(event.translation_unit_ids)):
                raise RenderError("subtitle_plan_invalid")
            seen.add(event.event_id)

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_json(self) -> str:
        value = {**asdict(self), "plan_sha256": self.fingerprint}
        return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def _time_us(value: int, *, end: bool) -> str:
    """ASS has centisecond timestamps: starts floor, ends ceil to avoid subtitle leakage."""
    centis = math.ceil(value / 10_000) if end else math.floor(value / 10_000)
    hours, centis = divmod(centis, 360_000)
    minutes, centis = divmod(centis, 6_000)
    seconds, centis = divmod(centis, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def _escape_ass(text: str) -> str:
    safe = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return safe.replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\N")


def _caption_lines(text: str, geometry: SubtitleContainerGeometry, *, horizontal_flip: bool = False) -> tuple[str, int]:
    left, top, right, bottom = geometry.pixel_rect()
    container_width, container_height = right - left, bottom - top
    if container_width <= 0 or container_height <= 0:
        raise RenderError("subtitle_geometry_invalid")
    line_count = geometry.line_count
    horizontal_padding = max(8, round(container_width * 0.04))
    vertical_padding = max(4, round(container_height * 0.08))
    available_width = container_width - 2 * horizontal_padding
    available_height = container_height - 2 * vertical_padding
    font_size = max(12, round(min(container_height / (line_count * 1.28), available_height / (line_count * 1.2))))
    minimum_font_size = max(12, round(font_size * 0.65))
    words = text.split()
    if not words:
        raise RenderError("render_subtitle_caption_mapping_invalid")
    lines: list[str] = []
    fitted_font_size = font_size
    for candidate_size in range(font_size, minimum_font_size - 1, -1):
        candidate_lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}" if current else word
            if _text_width(candidate, candidate_size) <= available_width:
                current = candidate
            else:
                if not current:
                    candidate_lines = []
                    break
                candidate_lines.append(current)
                current = word
        if current:
            candidate_lines.append(current)
        if (candidate_lines and len(candidate_lines) <= geometry.line_count
                and all(_text_width(line, candidate_size) <= available_width for line in candidate_lines)):
            lines, fitted_font_size = candidate_lines, candidate_size
            break
    if not lines:
        raise RenderError("render_subtitle_caption_too_long")
    if len(lines) > 1 and geometry.orientation_policy == "LANDSCAPE":
        raise RenderError("render_subtitle_caption_too_long")
    if geometry.orientation_policy == "PORTRAIT" and len(lines) == 1:
        lines = [lines[0]]
    left, top, right, bottom = geometry.pixel_rect()
    center_x = round((left + right) / 2)
    center_y = round((top + bottom) / 2)
    if horizontal_flip:
        center_x = geometry.source_display_width - center_x
    override = f"{{\\an5\\pos({center_x},{center_y})\\fs{fitted_font_size}}}"
    return override + _escape_ass("\n".join(lines)), fitted_font_size


def _polyline(points: tuple[tuple[float, float], ...], width: int, height: int, flip: bool) -> str:
    xs = [width - x if flip else x for x, _ in points]
    ys = [y for _, y in points]
    pad_x, pad_y = max(8, round(width * 0.006)), max(5, round(height * 0.006))
    left, right = max(0, math.floor(min(xs) - pad_x)), min(width, math.ceil(max(xs) + pad_x))
    top, bottom = max(0, math.floor(min(ys) - pad_y)), min(height, math.ceil(max(ys) + pad_y))
    return f"m {left} {top} l {right} {top} {right} {bottom} {left} {bottom} c"


def _container_drawing(geometry: SubtitleContainerGeometry, *, flip: bool) -> str:
    left, top, right, bottom = geometry.pixel_rect()
    if flip:
        left, right = geometry.source_display_width - right, geometry.source_display_width - left
    return f"m {left} {top} l {right} {top} {right} {bottom} {left} {bottom} c"


def build_subtitle_ass(plan: SubtitleRegionPlan, *, source_sha256: str, width: int, height: int,
                       time_map: CanonicalTimeMap, unit_ranges: tuple[tuple[str, str, int, int], ...],
                       output_sample_count: int, sample_rate: int, horizontal_flip: bool,
                       font_name: str = SUBTITLE_FONT_NAME) -> tuple[str, dict]:
    """Return mask/caption ASS and frame-auditable timing manifest.

    unit_ranges contains (unit_id, accepted Vietnamese text, output_start_sample, output_end_sample).
    """
    if (plan.source_sha256 != source_sha256 or (plan.source_display_width, plan.source_display_height) != (width, height)
            or plan.review_status in {"REVIEW_REQUIRED", "UNSUPPORTED"}
            or any(event.review_status != "VERIFIED" for event in plan.events)
            or sample_rate <= 0 or output_sample_count <= 0 or not font_name.strip()):
        raise RenderError("render_subtitle_plan_requires_review")
    unit_map = {unit_id: (text, start, end) for unit_id, text, start, end in unit_ranges}
    if len(unit_map) != len(unit_ranges) or any(not text.strip() or start < 0 or end <= start
                                                  or end > output_sample_count
                                                  for text, start, end in unit_map.values()):
        raise RenderError("render_subtitle_caption_mapping_invalid")
    event_mapped: list[tuple[SubtitleRegionEvent, int, int]] = []
    associated: dict[str, list[int]] = {}
    for event in plan.events:
        if event.source_end_us > time_map.source_duration_us:
            raise RenderError("render_subtitle_interval_out_of_bounds")
        start_us, end_us = time_map.forward(event.source_start_us), time_map.forward(event.source_end_us)
        start_sample = time_map.quantize_sample(start_us, sample_rate)
        end_sample = time_map.quantize_sample(end_us, sample_rate)
        event_mapped.append((event, start_us, end_us))
        for unit_id in event.translation_unit_ids:
            if unit_id not in unit_map:
                raise RenderError("render_subtitle_caption_mapping_invalid")
            associated.setdefault(unit_id, []).append(end_sample)

    header = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
              "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
              "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
              f"Style: Caption,{font_name},{max(12, round(height * 0.042))},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{max(1, round(height * 0.002))},0,2,{max(10, round(width * 0.06))},{max(10, round(width * 0.06))},{max(10, round(height * 0.055))},1",
              "Style: Mask,Arial,1,&H00000000,&H00000000,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
              "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    lines = []
    manifest_events = []
    event_geometries: dict[str, SubtitleContainerGeometry] = {}
    for event, start_us, end_us in event_mapped:
        start, end = _time_us(start_us, end=False), _time_us(end_us, end=True)
        geometry = SubtitleContainerGeometry.from_polygon(event.polygon, width, height)
        event_geometries[event.event_id] = geometry
        drawing = _container_drawing(geometry, flip=horizontal_flip)
        lines.append(f"Dialogue: 0,{start},{end},Mask,,0,0,0,,{{\\p1\\pos(0,0)}}{drawing}{{\\p0}}")
        manifest_events.append({"event_id": event.event_id, "mapped_start_us": start_us, "mapped_end_us": end_us,
                                "ass_start": start, "ass_end": end, "mask_polygon": drawing,
                                "container_geometry": asdict(geometry),
                                "temporal_status": event.temporal_status})

    fixed_geometry: SubtitleContainerGeometry | None = None
    for mask in plan.manual_mask_intervals:
        if mask.review_status != "VERIFIED" or mask.source_end_us > time_map.source_duration_us:
            raise RenderError("render_subtitle_plan_requires_review")
        start_us, end_us = time_map.forward(mask.source_start_us), time_map.forward(mask.source_end_us)
        start, end = _time_us(start_us, end=False), _time_us(end_us, end=True)
        geometry = SubtitleContainerGeometry.from_polygon(mask.polygon, width, height)
        fixed_geometry = fixed_geometry or geometry
        drawing = _container_drawing(geometry, flip=horizontal_flip)
        lines.append(f"Dialogue: 0,{start},{end},Mask,,0,0,0,,{{\\p1\\pos(0,0)}}{drawing}{{\\p0}}")
        manifest_events.append({"mask_interval_id": mask.interval_id, "mapped_start_us": start_us,
                                "mapped_end_us": end_us, "ass_start": start, "ass_end": end,
                                "mask_polygon": drawing, "container_geometry": asdict(geometry),
                                "provenance": "user-confirmed-manual-mask"})

    unit_order = list(unit_ranges)
    seen_caption: set[str] = set()
    for index, (unit_id, text, start_sample, end_sample) in enumerate(unit_order):
        if plan.events and unit_id not in associated:
            continue
        if unit_id in seen_caption:
            continue
        seen_caption.add(unit_id)
        start_us = round(start_sample * 1_000_000 / sample_rate)
        caption_end_sample = max([end_sample, *associated.get(unit_id, [])])
        next_start = unit_order[index + 1][2] if index + 1 < len(unit_order) else output_sample_count
        caption_end_sample = min(caption_end_sample, next_start, output_sample_count)
        if caption_end_sample <= start_sample:
            raise RenderError("render_subtitle_caption_timing_invalid")
        end_us = round(caption_end_sample * 1_000_000 / sample_rate)
        start, end = _time_us(start_us, end=False), _time_us(end_us, end=True)
        geometry = (event_geometries.get(next((event.event_id for event in plan.events
            if unit_id in event.translation_unit_ids), "")) or fixed_geometry)
        if geometry is None:
            raise RenderError("subtitle_caption_container_missing")
        caption, font_size = _caption_lines(text, geometry, horizontal_flip=horizontal_flip)
        lines.append(f"Dialogue: 1,{start},{end},Caption,,0,0,0,,{caption}")
        manifest_events.append({"caption_unit_id": unit_id, "output_start_sample": start_sample,
                                "output_end_sample": caption_end_sample, "ass_start": start, "ass_end": end,
                                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                "container_geometry": asdict(geometry), "font_size_px": font_size})
    return "\n".join(header + lines) + "\n", {"plan_sha256": plan.fingerprint,
        "time_quantization": "ASS centiseconds; mask starts floor/end ceil; caption starts floor/end ceil",
        "horizontal_flip_applied_to_mask_coordinates": horizontal_flip, "events": manifest_events}

