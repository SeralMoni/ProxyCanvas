from __future__ import annotations

from typing import Any


def estimate_credits(provider_config: dict[str, Any] | None, quality: str, resolution: str, n: int) -> int:
    q = str(quality or "medium").strip().lower()
    r = str(resolution or "2k").strip().lower()
    config = provider_config if isinstance(provider_config, dict) else {}
    credit_costs = config.get("creditCosts") if isinstance(config.get("creditCosts"), dict) else {}
    resolution_costs = credit_costs.get(r) if isinstance(credit_costs.get(r), dict) else {}
    cost_per_image = _int(resolution_costs.get(q), 0)
    if cost_per_image <= 0:
        cost_per_image = _int(credit_costs.get(f"{r}.{q}"), 0)
    if cost_per_image <= 0:
        cost_per_image = _int(credit_costs.get(q), 0)
    if cost_per_image <= 0:
        cost_per_image = 11
    return max(1, cost_per_image) * max(1, _int(n, 1))


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
