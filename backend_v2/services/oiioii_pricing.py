from __future__ import annotations

from typing import Any


DEFAULT_CREDIT_COSTS = {
    "2k": 11,
    "4k": 20,
}


def estimate_credits(provider_config: dict[str, Any] | None, resolution: str, n: int) -> int:
    config = provider_config or {}
    costs = config.get("creditCosts") if isinstance(config.get("creditCosts"), dict) else DEFAULT_CREDIT_COSTS
    key = str(resolution or "2K").strip().lower()
    try:
        per_image = int(costs.get(key, DEFAULT_CREDIT_COSTS.get(key, DEFAULT_CREDIT_COSTS["2k"])))
    except (TypeError, ValueError):
        per_image = DEFAULT_CREDIT_COSTS.get(key, DEFAULT_CREDIT_COSTS["2k"])
    try:
        count = int(n)
    except (TypeError, ValueError):
        count = 1
    return max(1, per_image) * max(1, count)
