from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.account_activity import AccountActivity


DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 300


def account_key(account: dict[str, Any]) -> str:
    return str(
        account.get("email")
        or account.get("user_id")
        or account.get("session_id")
        or account.get("client_token")
        or account.get("session_token")
        or account.get("label")
        or ""
    )


def account_selector(account: dict[str, Any]) -> str | None:
    value = str(
        account.get("email")
        or account.get("user_id")
        or account.get("session_id")
        or account.get("label")
        or ""
    ).strip()
    return value or None


@dataclass
class KaviloAccountLease:
    pool: "KaviloAccountPool"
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

class KaviloAccountPool(AccountActivity):
    def __init__(self, *, per_account_limit: int = 1):
        self.per_account_limit = max(1, int(per_account_limit or 1))
        super().__init__()

    def acquire(
        self,
        config_path: str,
        *,
        required_credits: int,
        job_id: str | None = None,
        timeout_seconds: int = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
    ) -> KaviloAccountLease:
        deadline = time.time() + max(1, int(timeout_seconds or DEFAULT_ACQUIRE_TIMEOUT_SECONDS))
        last_reason = ""
        with self._condition:
            while True:
                account, last_reason = self._select_account_locked(config_path, required_credits=required_credits)
                if account is not None:
                    key = account_key(account)
                    running = self._in_flight.setdefault(key, set())
                    running.add(str(job_id or f"anonymous-{time.time_ns()}"))
                    return KaviloAccountLease(
                        pool=self,
                        account_key=key,
                        selector=account_selector(account),
                        account=account,
                        job_id=job_id,
                    )
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise RuntimeError(last_reason or f"No available idle Kavilo account for {required_credits} credits.")
                self._condition.wait(min(2.0, remaining))

    def release(self, lease: KaviloAccountLease) -> None:
        self.release_job(lease.account_key, lease.job_id, clear=not bool(lease.job_id))

    def overlay_for_account(self, account: dict[str, Any]) -> dict[str, Any]:
        return self.activity_for(account_key(account))

    def _select_account_locked(self, config_path: str, *, required_credits: int) -> tuple[dict[str, Any] | None, str]:
        path = Path(config_path)
        if not path.exists():
            return None, f"Kavilo config not found: {config_path}"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            return None, f"Kavilo config unreadable: {exc}"
        accounts = data.get("accounts") if isinstance(data, dict) and isinstance(data.get("accounts"), list) else []
        candidates: list[tuple[tuple[float, int], dict[str, Any]]] = []
        busy_eligible = 0
        for index, account in enumerate(accounts):
            if not isinstance(account, dict):
                continue
            if not account.get("enabled", True):
                continue
            has_refreshable_credentials = bool(account.get("client_token") and account.get("session_id"))
            has_session_credentials = bool(account.get("session_token"))
            if not (has_refreshable_credentials or has_session_credentials):
                continue
            credits = _float(account.get("remaining_credits", account.get("credits")))
            if credits is not None and credits < required_credits:
                continue
            key = account_key(account)
            running = len(self._in_flight.get(key) or [])
            if running >= self.per_account_limit:
                busy_eligible += 1
                continue
            credit_score = credits if credits is not None else 10**12
            candidates.append(((credit_score, index), account))
        if candidates:
            candidates.sort(key=lambda item: item[0])
            return candidates[0][1], ""
        if busy_eligible:
            return None, f"All Kavilo accounts with >= {required_credits} credits are currently running tasks."
        return None, f"No available Kavilo account for {required_credits} credits."


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


KAVILO_ACCOUNT_POOL = KaviloAccountPool()
