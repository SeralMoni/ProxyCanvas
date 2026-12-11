from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from services.account_activity import AccountActivity


DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 300


def account_key(account: dict[str, Any]) -> str:
    return str(
        account.get("user_id")
        or account.get("email")
        or account.get("refresh_token")
        or account.get("access_token")
        or account.get("label")
        or ""
    )


def account_selector(account: dict[str, Any]) -> str | None:
    value = str(
        account.get("email")
        or account.get("user_id")
        or account.get("label")
        or ""
    ).strip()
    return value or None


@dataclass
class OiiOiiAccountLease:
    pool: "OiiOiiAccountPool"
    account_key: str
    selector: str | None
    account: dict[str, Any]
    job_id: str | None = None
    released: bool = False

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        self.pool.release(self)

class OiiOiiAccountPool(AccountActivity):
    def __init__(self, *, per_account_limit: int = 1):
        self.per_account_limit = max(1, int(per_account_limit or 1))
        super().__init__()

    def set_per_account_limit(self, value: int | None) -> None:
        with self._condition:
            try:
                parsed = int(value or 1)
            except (TypeError, ValueError):
                parsed = 1
            self.per_account_limit = max(1, parsed)
            self._condition.notify_all()

    def acquire(
        self,
        config_path: str,
        *,
        required_credits: int,
        job_id: str | None = None,
        timeout_seconds: int = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
    ) -> OiiOiiAccountLease:
        deadline = time.time() + max(1, int(timeout_seconds or DEFAULT_ACQUIRE_TIMEOUT_SECONDS))
        last_reason = ""
        with self._condition:
            while True:
                account, last_reason = self._select_account_locked(config_path, required_credits=required_credits)
                if account is not None:
                    key = account_key(account)
                    running = self._in_flight.setdefault(key, set())
                    lease_job_id = str(job_id or f"anonymous-{time.time_ns()}")
                    running.add(lease_job_id)
                    return OiiOiiAccountLease(
                        pool=self,
                        account_key=key,
                        selector=account_selector(account),
                        account=account,
                        job_id=lease_job_id,
                    )
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise RuntimeError(last_reason or f"No available OiiOii account for {required_credits} credits.")
                self._condition.wait(min(2.0, remaining))

    def release(self, lease: OiiOiiAccountLease) -> None:
        self.release_job(lease.account_key, lease.job_id, clear=not bool(lease.job_id))

    def overlay_for_account(self, account: dict[str, Any]) -> dict[str, Any]:
        return self.activity_for(account_key(account))

    def _select_account_locked(self, config_path: str, *, required_credits: int) -> tuple[dict[str, Any] | None, str]:
        path = Path(config_path)
        if not path.exists():
            return None, f"OiiOii config not found: {config_path}"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            return None, f"OiiOii config unreadable: {exc}"
        accounts = data.get("accounts") if isinstance(data, dict) and isinstance(data.get("accounts"), list) else []
        candidates: list[tuple[tuple[float, float, float, float, float, float, float, int], dict[str, Any]]] = []
        busy_eligible = 0
        for index, account in enumerate(accounts):
            if not isinstance(account, dict):
                continue
            if not account.get("enabled", True):
                continue
            if not (account.get("access_token") or account.get("refresh_token")):
                continue
            credits = _float(account.get("remaining_credits", account.get("credits", account.get("available_points"))))
            if credits is not None and credits < required_credits:
                continue
            key = account_key(account)
            running = len(self._in_flight.get(key) or [])
            if running >= self.per_account_limit:
                busy_eligible += 1
                continue
            sign_in = limited_credit_window(
                account,
                required_credits=required_credits,
                max_available=credits,
                bucket_type="sign_in",
            )
            limited = limited_credit_window(
                account,
                required_credits=required_credits,
                max_available=credits,
                exclude_type="sign_in",
            )
            credit_score = credits if credits is not None else 10**12
            candidates.append(((
                0 if sign_in["available"] > 0 else 1,
                -sign_in["coverage"],
                sign_in["earliest_expire_ts"],
                0 if limited["available"] > 0 else 1,
                -limited["coverage"],
                limited["earliest_expire_ts"],
                credit_score,
                index,
            ), account))
        if candidates:
            candidates.sort(key=lambda item: item[0])
            return candidates[0][1], ""
        if busy_eligible:
            return None, f"All OiiOii accounts with >= {required_credits} credits are currently running tasks."
        return None, f"No available OiiOii account for {required_credits} credits."


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def limited_credit_window(
    account: dict[str, Any],
    *,
    required_credits: int,
    now: float | None = None,
    max_available: float | None = None,
    bucket_type: str | None = None,
    exclude_type: str | None = None,
) -> dict[str, float]:
    now_ts = time.time() if now is None else float(now)
    bucket_windows: list[tuple[float, float]] = []
    earliest = float("inf")
    buckets = account.get("limited_buckets")
    if not isinstance(buckets, list):
        return {"available": 0.0, "coverage": 0.0, "earliest_expire_ts": earliest}
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        current_type = str(bucket.get("type") or "").lower()
        if bucket_type and current_type != bucket_type.lower():
            continue
        if exclude_type and current_type == exclude_type.lower():
            continue
        status = str(bucket.get("status") or "active").lower()
        if status and status != "active":
            continue
        amount = _float(bucket.get("available_amount"))
        if amount is None or amount <= 0:
            continue
        expire_ts = _parse_expire_ts(bucket.get("expire_at"))
        if expire_ts is not None and expire_ts <= now_ts:
            continue
        bucket_windows.append((expire_ts if expire_ts is not None else float("inf"), amount))
    if not bucket_windows:
        return {"available": 0.0, "coverage": 0.0, "earliest_expire_ts": earliest}
    remaining_limit = max_available if max_available is not None and max_available >= 0 else None
    available = 0.0
    for expire_ts, amount in sorted(bucket_windows, key=lambda item: item[0]):
        if remaining_limit is not None and remaining_limit <= 0:
            break
        usable = min(amount, remaining_limit) if remaining_limit is not None else amount
        if usable <= 0:
            continue
        available += usable
        earliest = min(earliest, expire_ts)
        if remaining_limit is not None:
            remaining_limit -= usable
    return {
        "available": available,
        "coverage": min(max(0.0, float(required_credits or 0)), available),
        "earliest_expire_ts": earliest,
    }


def _parse_expire_ts(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    for candidate in (normalized, normalized.replace(" ", "T", 1)):
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.timestamp()
        except ValueError:
            pass
    return None


OIIOII_ACCOUNT_POOL = OiiOiiAccountPool()
