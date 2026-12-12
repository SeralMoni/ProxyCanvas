from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from services.account_activity import AccountActivity
from services.account_store import ApiKeyAccountStore, credential_id


class AccountPoolError(RuntimeError):
    pass


def configured_keys(provider: dict[str, Any]) -> list[str]:
    if provider.get("configPath"):
        import config
        path = Path(provider["configPath"])
        if not path.is_absolute():
            path = Path(config.PROJECT_ROOT) / path
        return ApiKeyAccountStore(path).keys()
    values = provider.get("apiKeys")
    if not isinstance(values, list) or not values:
        values = [provider.get("apiKey")]
    return list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def key_id(key: str) -> str:
    return credential_id(key)


@dataclass
class ApiKeyAccountLease:
    pool: "ApiKeyAccountPool" = field(repr=False)
    credential_id: str
    token: str
    api_key: str = field(repr=False)

    def release(self) -> None:
        self.pool.release(self)


class ApiKeyAccountPool(AccountActivity):
    """Least-busy leases and balance state; only hashed identities are persisted."""

    def __init__(self, *, account_store: ApiKeyAccountStore | None = None, provider: str = "Provider", base_url: str = ""):
        super().__init__()
        self._active = self._in_flight
        self._reserved: dict[str, dict[str, float]] = {}
        self._last_selected: dict[str, int] = {}
        self._states = account_store.states(base_url) if account_store else {}
        self._allowed_ids: set[str] | None = None
        self._sequence = 0
        self._store = account_store
        self._provider, self._base_url = provider, base_url.rstrip("/")

    def _persist(self, identity: str) -> None:
        if self._store:
            self._store.save_state(identity, self._base_url, self._states.get(identity, {}))

    def mutate_accounts(self, change: Callable[[list[dict[str, Any]]], Any], check_removed: Callable[[set[str]], None]) -> Any:
        if not self._store:
            raise RuntimeError("账号存储未配置")
        removed: set[str] = set()
        with self._condition:
            def update(payload):
                nonlocal removed
                accounts = self._store.accounts(payload)
                before = {key_id(str(account.get("api_key") or "").strip()) for account in accounts}
                result = change(accounts)
                after = {key_id(str(account.get("api_key") or "").strip()) for account in accounts}
                removed = before - after
                if any(self._active.get(identity) for identity in removed):
                    raise ValueError("账号正在执行任务，请先停用，任务结束后再删除")
                check_removed(removed)
                payload["accounts"] = accounts
                return result
            result = self._store.update(update)
            self._allowed_ids = {key_id(key) for key in self._store.keys()}
            for identity in removed:
                self._states.pop(identity, None)
            self._condition.notify_all()
            return result

    def configure(self, keys: list[str]) -> None:
        with self._condition:
            if self._store:
                keys = self._store.keys()
            self._allowed_ids = {key_id(key) for key in keys}
            self._condition.notify_all()

    @contextmanager
    def changing_keys(self, old_keys: list[str], new_keys: list[str], check_removed: Callable[[set[str]], None]):
        """Keep removal checks atomic with leasing, including callers using old adapters."""
        removed = {key_id(key) for key in old_keys} - {key_id(key) for key in new_keys}
        with self._condition:
            if any(self._active.get(identity) for identity in removed):
                raise ValueError("账号正在执行任务，请先停用，任务结束后再删除")
            check_removed(removed)
            yield
            self._allowed_ids = {key_id(key) for key in new_keys}
            for identity in removed:
                self._states.pop(identity, None)
            self._condition.notify_all()

    def snapshots(self, identities: list[str]) -> dict[str, dict[str, Any]]:
        """Read persisted flags once, overlay the current in-memory reservations."""
        with self._condition:
            stored = self._store.states(self._base_url) if self._store else {}
            result = {}
            for identity in identities:
                state = dict(self._states.get(identity, {}))
                if self._store:
                    state["disabled"] = stored.get(identity, {}).get("disabled", False)
                state["local_running_jobs"] = len(self._active.get(identity, ()))
                state["reserved_balance"] = sum(self._reserved.get(identity, {}).values())
                result[identity] = state
            return result

    def snapshot(self, identity: str) -> dict[str, Any]:
        return self.snapshots([identity])[identity]

    def needs_refresh(self, identity: str, ttl: float) -> bool:
        with self._condition:
            return time.time() - float(self._states.get(identity, {}).get("checked_at") or 0) >= max(0, ttl)

    def record_balance(self, identity: str, balance: float | None, *, error: str = "", auth_error: bool = False, force: bool = False) -> None:
        with self._condition:
            state = self._states.setdefault(identity, {})
            state["checked_at"] = time.time()
            if error:
                state["balance_error"] = error[:240]
                if auth_error:
                    state["auth_blocked"] = True
            else:
                state.update(balance=balance, balance_checked_at=time.time(), balance_error="", auth_blocked=False)
                rejected_balance = state.get("rejected_balance")
                if force or (balance is not None and (rejected_balance is None or balance > rejected_balance)):
                    state["credit_blocked"] = False
                    state["last_error"] = ""
            self._persist(identity)
            self._condition.notify_all()

    def set_disabled(self, identity: str, disabled: bool) -> None:
        with self._condition:
            if self._store:
                self._store.set_disabled(identity, disabled)
            self._states.setdefault(identity, {})["disabled"] = bool(disabled)
            self._persist(identity)
            self._condition.notify_all()

    def reserve(self, lease: ApiKeyAccountLease, price: float | None) -> bool:
        if price is None:
            return True
        with self._condition:
            state = self._states.setdefault(lease.credential_id, {})
            reserved = self._reserved.setdefault(lease.credential_id, {})
            balance = None if state.get("balance_error") else state.get("balance")
            other_costs = sum(value for token, value in reserved.items() if token != lease.token)
            state["last_required"] = price
            if balance is not None and balance - other_costs + 1e-9 < price:
                state["last_error"] = "余额不足以支付本次任务"
                self._persist(lease.credential_id)
                return False
            reserved[lease.token] = price
            state["last_error"] = ""
            self._persist(lease.credential_id)
            return True

    def submitted(self, lease: ApiKeyAccountLease) -> None:
        with self._condition:
            price = self._reserved.get(lease.credential_id, {}).pop(lease.token, None)
            state = self._states.setdefault(lease.credential_id, {})
            if price is not None and state.get("balance") is not None and not state.get("balance_error"):
                state["balance"] = max(0.0, state["balance"] - price)
            # A later refresh reconciles outside usage and refunds with the upstream balance.
            state["checked_at"] = 0
            self._persist(lease.credential_id)

    def acquire(self, keys: list[str], *, preferred: str = "", excluded: set[str] | None = None,
                per_key_limit: int = 1, timeout: float = 300, check_cancel: Callable[[], None] | None = None) -> ApiKeyAccountLease:
        by_id = {key_id(key): key for key in keys}
        if not by_id:
            raise AccountPoolError("请先在账号池添加账号")
        if preferred and preferred not in by_id:
            raise AccountPoolError("原任务使用的账号已被移除，请恢复原账号后继续查询")
        candidates = [preferred] if preferred else [identity for identity in by_id if identity not in (excluded or set())]
        if not candidates:
            raise AccountPoolError("没有余额足够且可用的账号，请在账号池查看余额和状态")
        deadline = time.monotonic() + max(0, timeout)
        with self._condition:
            while True:
                if check_cancel:
                    check_cancel()
                now = time.time()
                stored_ids = None
                if self._store:
                    stored = self._store.states(self._base_url)
                    stored_ids = stored.keys()
                    for identity, state in stored.items():
                        self._states.setdefault(identity, {}).update(disabled=state.get("disabled", False))
                eligible = []
                for identity in candidates:
                    if self._allowed_ids is not None and identity not in self._allowed_ids:
                        continue
                    if stored_ids is not None and identity not in stored_ids:
                        continue
                    state = self._states.get(identity, {})
                    # Already-created predictions keep their original credential, even if disabled or low.
                    if preferred:
                        eligible.append(identity)
                        continue
                    if state.get("disabled") or state.get("auth_blocked") or state.get("credit_blocked"):
                        continue
                    if float(state.get("cooldown_until") or 0) > now:
                        continue
                    if not state.get("balance_error") and state.get("balance") is not None and state["balance"] <= 0:
                        continue
                    eligible.append(identity)
                if not eligible:
                    raise AccountPoolError("账号暂不可用，请在账号池检查余额、停用或限流状态")
                available = [identity for identity in eligible if len(self._active.get(identity, ())) < max(1, per_key_limit)]
                if available:
                    identity = min(available, key=lambda item: (len(self._active.get(item, ())), self._last_selected.get(item, 0)))
                    self._sequence += 1
                    self._last_selected[identity] = self._sequence
                    token = uuid.uuid4().hex
                    self._states.setdefault(identity, {})["last_used_at"] = time.time()
                    self._persist(identity)
                    self._active.setdefault(identity, set()).add(token)
                    return ApiKeyAccountLease(self, identity, token, by_id[identity])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AccountPoolError("账号均在执行任务，等待空闲账号超时")
                self._condition.wait(min(1, remaining))

    def reject(self, identity: str, *, status: int = 429, seconds: float = 60, message: str = "") -> None:
        with self._condition:
            state = self._states.setdefault(identity, {})
            state["last_error"] = message[:240]
            if status == 402:
                state.update(credit_blocked=True, rejected_balance=state.get("balance"), rejected_price=state.get("last_required"), checked_at=0)
            elif status in {401, 403}:
                state.update(auth_blocked=True, checked_at=0)
            else:
                state["cooldown_until"] = time.time() + max(1, seconds)
            self._persist(identity)
            self._condition.notify_all()

    def release(self, lease: ApiKeyAccountLease) -> None:
        with self._condition:
            self.release_job(lease.credential_id, lease.token)
            self._reserved.get(lease.credential_id, {}).pop(lease.token, None)
            self._condition.notify_all()


_POOLS: dict[tuple[str, str, str], ApiKeyAccountPool] = {}
_POOLS_LOCK = threading.Lock()


def provider_key_pool(provider_id: str, base_url: str, account_path: str | None = None) -> ApiKeyAccountPool:
    import config
    path = Path(account_path or f"config/{provider_id}_accounts.json")
    if not path.is_absolute():
        path = Path(config.PROJECT_ROOT) / path
    identity = (provider_id, base_url.rstrip("/"), str(path.resolve()))
    with _POOLS_LOCK:
        if identity not in _POOLS:
            _POOLS[identity] = ApiKeyAccountPool(account_store=ApiKeyAccountStore(path), provider=provider_id, base_url=base_url)
        return _POOLS[identity]
