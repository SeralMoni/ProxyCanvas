from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, TypeVar

from services.file_io import atomic_write_bytes

T = TypeVar("T")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def credential_id(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class AccountStore:
    """Shared account JSON I/O, with atomic writes and serialized updates."""

    def __init__(self, path: str | Path, defaults: dict[str, Any] | None = None):
        self.path = Path(path).resolve()
        self.defaults = defaults or {}
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(os.path.normcase(str(self.path)), threading.RLock())

    def read(self) -> dict[str, Any]:
        with self.lock:
            try:
                value = json.loads(self.path.read_text(encoding="utf-8-sig"))
            except FileNotFoundError:
                return copy.deepcopy(self.defaults)
            if not isinstance(value, dict):
                raise ValueError("账号文件必须是 JSON 对象")
            return value

    def write(self, payload: dict[str, Any]) -> None:
        with self.lock:
            data = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            atomic_write_bytes(self.path, data.encode("utf-8"))

    def update(self, change: Callable[[dict[str, Any]], T]) -> T:
        with self.lock:
            payload = self.read()
            result = change(payload)
            self.write(payload)
            return result


class ApiKeyAccountStore(AccountStore):
    """API credentials and their account snapshots share the account file."""

    def __init__(self, path: str | Path):
        super().__init__(path, {"schemaVersion": 1, "accounts": []})

    @staticmethod
    def accounts(payload: dict[str, Any]) -> list[dict[str, Any]]:
        accounts = payload.setdefault("accounts", [])
        if not isinstance(accounts, list):
            raise ValueError("账号文件的 accounts 必须是数组")
        return [account for account in accounts if isinstance(account, dict)]

    def keys(self) -> list[str]:
        return list(dict.fromkeys(str(account.get("api_key") or "").strip()
                                 for account in self.accounts(self.read()) if str(account.get("api_key") or "").strip()))

    def states(self, base_url: str) -> dict[str, dict[str, Any]]:
        result = {}
        for account in self.accounts(self.read()):
            key = str(account.get("api_key") or "").strip()
            if key:
                state = (account.get("states") or {}).get(base_url.rstrip("/"), {})
                result[credential_id(key)] = {**state, "disabled": not account.get("enabled", True)}
        return result

    def save_state(self, identity: str, base_url: str, state: dict[str, Any]) -> None:
        def change(payload):
            for account in self.accounts(payload):
                if credential_id(str(account.get("api_key") or "").strip()) == identity:
                    account.setdefault("states", {})[base_url.rstrip("/")] = {k: v for k, v in state.items() if k != "disabled"}
                    return
        self.update(change)

    def set_disabled(self, identity: str, disabled: bool) -> None:
        def change(payload):
            for account in self.accounts(payload):
                if credential_id(str(account.get("api_key") or "").strip()) == identity:
                    account["enabled"] = not disabled
                    return
        self.update(change)

    def import_legacy(self, keys: list[str], base_url: str, states: dict[str, dict[str, Any]]) -> None:
        def change(payload):
            accounts = payload.setdefault("accounts", [])
            present = {str(account.get("api_key") or "").strip() for account in self.accounts(payload)}
            for key in keys:
                if key not in present:
                    state = states.get(credential_id(key), {})
                    accounts.append({"api_key": key, "enabled": not state.get("disabled", False),
                                     "states": {base_url.rstrip("/"): {k: v for k, v in state.items() if k != "disabled"}}})
                    present.add(key)
        self.update(change)
