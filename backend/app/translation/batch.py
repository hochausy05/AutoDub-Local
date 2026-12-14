"""Persistent adaptive Local Translation batch policy helpers."""
DEFAULT_BATCH = 80
FALLBACK_BATCHES = (60, 40, 20)
POLICY_V2 = "local-batch-80-60-40-20-v2"

def next_batch(units: list[dict], cursor: int, batch_limit: int) -> list[dict]:
    if batch_limit not in (DEFAULT_BATCH, *FALLBACK_BATCHES) or cursor < 0:
        raise ValueError("invalid_local_batch_state")
    return units[cursor:cursor + batch_limit]

def next_fallback_limit(actual_batch_size: int, batch_limit: int, *, legacy: bool = False) -> int | None:
    """Return the largest approved limit strictly below the failed actual request size."""
    allowed = (80, 60) if legacy else (DEFAULT_BATCH, *FALLBACK_BATCHES)
    if batch_limit not in allowed or actual_batch_size < 1 or actual_batch_size > batch_limit:
        raise ValueError("invalid_local_batch_state")
    return next((limit for limit in allowed if limit < actual_batch_size), None)

def is_context_limit(exc: Exception) -> bool:
    code = getattr(exc, "code", "")
    return code in {"local_context_limit", "local_translation_insufficient_output_budget", "local_response_truncated"} or getattr(exc, "fallback_eligible", False)
