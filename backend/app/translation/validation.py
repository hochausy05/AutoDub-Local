"""Strict labeled-line response validation."""
import re
from app.translation.service import TranslationError, normalize_translation_unit

_LINE = re.compile(r"^\[(\d+)\] (.*)$")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

def parse_labeled_response(response: str, expected_count: int) -> list[str]:
    if not isinstance(response, str) or not expected_count:
        raise TranslationError("local_response_invalid", diagnostic_reason="empty_response", expected_line_count=expected_count, actual_line_count=0, fallback_eligible=True)
    if not response.strip():
        raise TranslationError("local_response_invalid", diagnostic_reason="empty_response", expected_line_count=expected_count, actual_line_count=0, fallback_eligible=True)
    lines = response.strip().splitlines()
    if len(lines) != expected_count:
        raise TranslationError("local_response_invalid", diagnostic_reason="expected_line_count_mismatch", expected_line_count=expected_count, actual_line_count=len(lines), fallback_eligible=True)
    result = []
    seen = set()
    for expected, line in enumerate(lines, 1):
        match = _LINE.fullmatch(line.strip())
        if not match:
            raise TranslationError("local_response_invalid", diagnostic_reason="missing_or_malformed_label", expected_line_count=expected_count, actual_line_count=len(lines), fallback_eligible=True)
        label = int(match.group(1))
        if label in seen:
            raise TranslationError("local_response_invalid", diagnostic_reason="duplicate_label", expected_line_count=expected_count, actual_line_count=len(lines), fallback_eligible=True)
        seen.add(label)
        if label != expected:
            raise TranslationError("local_response_invalid", diagnostic_reason="incorrect_label_order", expected_line_count=expected_count, actual_line_count=len(lines), fallback_eligible=True)
        try:
            text = normalize_translation_unit(match.group(2))
        except TranslationError as exc:
            raise TranslationError("local_response_invalid", diagnostic_reason="empty_normalized_unit", expected_line_count=expected_count, actual_line_count=len(lines)) from exc
        if _HAN.search(text):
            raise TranslationError("local_response_invalid", diagnostic_reason="source_language_characters_remaining", expected_line_count=expected_count, actual_line_count=len(lines))
        result.append(text)
    return result
