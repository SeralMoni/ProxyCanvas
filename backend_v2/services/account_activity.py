from __future__ import annotations

import threading
from datetime import datetime, timezone
from queue import Queue
from typing import Any, Callable


def iso_time(value: float | None) -> str | None:
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat() if value else None


def account_status(*, disabled: bool, running: int, invalid: bool, remaining: float | None,
                   limited: bool = False, low: bool = False) -> str:
    if disabled:
        return "disabled"
    if running:
        return "busy"
    if invalid:
        return "invalid"
    if limited:
        return "rate_limited"
    if low:
        return "low_quota"
    if remaining is None:
        return "unknown"
    return "low_quota" if remaining <= 0 else "available"


class AccountActivity:
    """The shared lock, task leases and running-state overlay for account pools."""

    def __init__(self):
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._in_flight: dict[str, set[str]] = {}

    def release_job(self, identity: str, job_id: str | None = None, *, clear: bool = False) -> None:
        with self._condition:
            jobs = self._in_flight.get(identity)
            if jobs:
                if clear:
                    jobs.clear()
                elif job_id is not None:
                    jobs.discard(str(job_id))
                if not jobs:
                    self._in_flight.pop(identity, None)
            self._condition.notify_all()

    def activity_for(self, identity: str) -> dict[str, Any]:
        with self._lock:
            jobs = sorted(self._in_flight.get(identity) or [])
            return {"account_key": identity, "local_running_jobs": len(jobs), "local_job_ids": jobs}


_REFRESH_QUEUE: Queue[Callable[[], None]] = Queue()
_REFRESH_WORKERS: list[threading.Thread] = []
_REFRESH_LOCK = threading.Lock()
_REFRESHING: set[tuple[str, str]] = set()


def _run_refreshes() -> None:
    while True:
        run = _REFRESH_QUEUE.get()
        try:
            run()
        finally:
            _REFRESH_QUEUE.task_done()


def refresh_accounts_async(provider: str, refresh: Callable[[], Any], *, reason: str, account_id: str = "all", logger=None) -> None:
    """Bound background refreshes and coalesce repeat requests for one account."""
    identity = (provider, account_id)
    with _REFRESH_LOCK:
        if identity in _REFRESHING:
            return
        _REFRESHING.add(identity)
        # These best-effort refreshes must not hold a Werkzeug reload open.
        if not _REFRESH_WORKERS:
            for index in range(4):
                worker = threading.Thread(target=_run_refreshes, name=f"account-refresh-{index + 1}", daemon=True)
                worker.start()
                _REFRESH_WORKERS.append(worker)

    def run():
        try:
            value = refresh()
            if isinstance(value, list):
                count = len(value)
            elif isinstance(value, dict):
                count = value.get("count", 1)
            else:
                count = value if isinstance(value, int) else 0
            if logger:
                logger(provider.upper(), "账号池已刷新", "OK", reason=reason, count=count)
        except Exception as exc:
            if logger:
                logger(provider.upper(), "账号池刷新失败", "WARN", reason=reason, error=type(exc).__name__)
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(identity)
    _REFRESH_QUEUE.put(run)
