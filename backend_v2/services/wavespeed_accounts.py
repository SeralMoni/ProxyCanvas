from __future__ import annotations

import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Callable

import requests

import config
from services import provider_registry
from services.api_key_pool import ApiKeyAccountPool, configured_keys, key_id, provider_key_pool

_REFRESH_LOCK = threading.Lock()
_REFRESHING: dict[tuple[str, str, str], threading.Lock] = {}


def _iso(value: Any) -> str | None:
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat() if value else None


def refresh_balances(provider_id: str, provider: dict[str, Any], *, pool: ApiKeyAccountPool | None = None,
                     keys: list[str] | None = None, force: bool = False, check_cancel: Callable[[], None] | None = None,
                     workers: int = 4) -> int:
    base = str(provider.get("baseUrl") or "").rstrip("/")
    pool = pool or provider_key_pool(provider_id, base, provider.get("configPath"))
    ttl = max(1, int(provider.get("balanceCacheSeconds") or 60))
    keys = configured_keys(provider) if keys is None else keys
    targets = [key for key in keys if force or pool.needs_refresh(key_id(key), ttl)]
    if not targets:
        return 0

    def refresh(key: str) -> bool:
        identity = key_id(key)
        with _REFRESH_LOCK:
            lock = _REFRESHING.setdefault((provider_id, base, identity), threading.Lock())
        with lock:
            if check_cancel:
                check_cancel()
            if not force and not pool.needs_refresh(identity, ttl):
                return False
            try:
                response = requests.get(f"{base}/balance", headers={"Authorization": f"Bearer {key}"},
                                        timeout=(10, 20), proxies=config.HTTP_PROXIES, allow_redirects=False)
                try:
                    body = response.json()
                    if not isinstance(body, dict):
                        body = {}
                except ValueError:
                    body = {}
                if response.status_code == 429:
                    try:
                        delay = float(response.headers.get("Retry-After") or 60)
                    except ValueError:
                        delay = 60
                    pool.reject(identity, status=429, seconds=max(60, delay), message="余额查询限流")
                if response.status_code != 200 or body.get("code", 200) != 200:
                    pool.record_balance(identity, None, error=f"余额查询失败：HTTP {response.status_code}", auth_error=response.status_code == 401)
                    return False
                balance = float((body.get("data") or {})["balance"])
                if not math.isfinite(balance) or balance < 0:
                    raise ValueError("invalid balance")
                pool.record_balance(identity, balance, force=force)
                return True
            except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                # Network/format failures mean unknown balance, never zero credit.
                pool.record_balance(identity, None, error=f"余额查询失败：{type(exc).__name__}")
                return False

    if workers == 1 or len(targets) == 1:
        return sum(refresh(key) for key in targets)
    with ThreadPoolExecutor(max_workers=min(workers, len(targets)), thread_name_prefix="wavespeed-balance") as executor:
        return sum(executor.map(refresh, targets))


class WaveSpeedAccountService:
    """WaveSpeed protocol operations behind the shared account storage and routes."""

    def _provider(self) -> dict[str, Any]:
        provider_registry.migrate_account_credentials("wavespeed")
        return provider_registry.get_provider("wavespeed") or {}

    def bound_jobs(self, provider_id: str = "wavespeed") -> dict[str, list[str]]:
        from services.jobs.store import bound_account_jobs
        return bound_account_jobs(config.JOBS_DB_PATH, provider_id,
                                  terminal_errors=("WaveSpeed failed:", "WaveSpeed cancelled:", "WaveSpeed deleted:"))

    def guard_provider_update(self, provider_id: str, old: dict[str, Any], new: dict[str, Any]):
        if all(old.get(key) == new.get(key) for key in ("baseUrl", "configPath")):
            return nullcontext()
        pool = provider_key_pool(provider_id, str(old.get("baseUrl") or ""), old.get("configPath"))

        def check(removed: set[str]) -> None:
            if removed and any(self.bound_jobs(provider_id).get(identity) for identity in removed):
                raise ValueError("账号仍绑定未完成或待继续查询的任务，请先停用，任务处理完成后再删除")
        keys = configured_keys(old)
        return pool.changing_keys(keys, [], check)

    def refresh_at_startup(self) -> int:
        provider = self._provider()
        if not provider.get("enabled", True):
            return 0
        return refresh_balances("wavespeed", provider, workers=1)

    def list_accounts(self, *, refresh: bool = False, logger=None) -> dict[str, Any]:
        provider = self._provider()
        keys = configured_keys(provider)
        pool = provider_key_pool("wavespeed", str(provider.get("baseUrl") or ""), provider.get("configPath"))
        count = refresh_balances("wavespeed", provider, pool=pool, force=True) if refresh else 0
        if refresh and logger:
            logger("WAVESPEED", "账号余额已刷新", "OK", count=count, total=len(keys))
        bound = self.bound_jobs()
        accounts = []
        for index, key in enumerate(keys, 1):
            identity = key_id(key)
            state = pool.snapshot(identity)
            balance = None if state.get("balance_error") else state.get("balance")
            running = int(state.get("local_running_jobs") or 0)
            if state.get("disabled"):
                status = "disabled"
            elif running:
                status = "busy"
            elif state.get("auth_blocked"):
                status = "invalid"
            elif float(state.get("cooldown_until") or 0) > time.time():
                status = "rate_limited"
            elif state.get("credit_blocked"):
                status = "low_quota"
            elif balance is None:
                status = "unknown"
            elif balance <= 0 or balance + 1e-9 < float(state.get("last_required") or 0):
                status = "low_quota"
            else:
                status = "available"
            masked = "••••" + key[-6:]
            accounts.append({
                "id": identity, "provider": "wavespeed", "label": f"账号 {index}", "status": status,
                "quota": {"remaining": balance, "unit": "USD"}, "running_jobs": running,
                "last_used_at": _iso(state.get("last_used_at")), "tags": [],
                "metadata": {"token_masked": masked, "currency": "USD", "balance_checked_at": _iso(state.get("balance_checked_at")),
                             "last_error": state.get("balance_error") or state.get("last_error") or "",
                             "delete_blocked": bool(bound.get(identity) or running), "disabled": bool(state.get("disabled")),
                             "cooldown_until": _iso(state.get("cooldown_until"))},
            })
        return {"success": True, "provider": "wavespeed", "count": len(accounts), "data": accounts}

    def add_accounts(self, raw: Any, *, logger=None) -> dict[str, Any]:
        values = raw if isinstance(raw, list) else re.split(r"[\s,;]+", str(raw or ""))
        incoming = list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))
        if not incoming:
            raise ValueError("请填写 WaveSpeed API Key，每行一个")
        provider = self._provider()
        pool = provider_key_pool("wavespeed", str(provider.get("baseUrl") or ""), provider.get("configPath"))
        def add(accounts):
            current = {str(account.get("api_key") or "").strip() for account in accounts}
            added = [key for key in incoming if key not in current]
            accounts.extend({"api_key": key, "enabled": True, "states": {}} for key in added)
            return added, len(accounts)
        added, total = pool.mutate_accounts(add, lambda removed: None)
        count = refresh_balances("wavespeed", provider, pool=pool, keys=added, force=True) if added else 0
        return {"success": True, "provider": "wavespeed", "added": len(added), "skipped": len(incoming) - len(added), "total": total, "refreshed": count}

    def refresh_account(self, account_id: str, *, logger=None) -> dict[str, Any] | None:
        provider = self._provider()
        key = next((key for key in configured_keys(provider) if key_id(key) == account_id), None)
        if not key:
            return None
        refresh_balances("wavespeed", provider, keys=[key], force=True)
        account = next((account for account in self.list_accounts()["data"] if account["id"] == account_id), None)
        if account is None:
            return None
        return {"success": True, "provider": "wavespeed", "account_id": account_id, "data": account}

    def update_account(self, account_id: str, *, disabled: bool, logger=None) -> dict[str, Any] | None:
        provider = self._provider()
        if not any(key_id(key) == account_id for key in configured_keys(provider)):
            return None
        provider_key_pool("wavespeed", str(provider.get("baseUrl") or ""), provider.get("configPath")).set_disabled(account_id, disabled)
        return {"success": True, "provider": "wavespeed", "account_id": account_id, "disabled": disabled}

    def delete_account(self, account_id: str, *, logger=None) -> dict[str, Any] | None:
        provider = self._provider()
        pool = provider_key_pool("wavespeed", str(provider.get("baseUrl") or ""), provider.get("configPath"))
        def remove(accounts):
            before = len(accounts)
            accounts[:] = [account for account in accounts if key_id(str(account.get("api_key") or "").strip()) != account_id]
            return len(accounts) != before
        def check(removed):
            if removed and self.bound_jobs().get(account_id):
                raise ValueError("账号仍绑定未完成或待继续查询的任务，请先停用，任务处理完成后再删除")
        if not pool.mutate_accounts(remove, check):
            return None
        return {"success": True, "provider": "wavespeed", "account_id": account_id}

WAVESPEED_ACCOUNT_SERVICE = WaveSpeedAccountService()
