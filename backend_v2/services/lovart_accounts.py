from __future__ import annotations

import base64
import json
import math
import secrets
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import BoundedSemaphore, Lock

import config
from services.account_activity import AccountActivity
from services.account_store import AccountStore, credential_id
from services.lovart_mcp import LovartClient, LovartError, authorization_url, exchange_token


REFRESH_WORKERS = 4


def _account_label(number: int) -> str:
    return f"账号 {number}"


class LovartAccounts(AccountActivity):
    def __init__(self):
        super().__init__()
        self._flows: dict[str, tuple[float, str, str]] = {}
        self._account_locks: dict[str, Lock] = {}
        self._refresh_slots = BoundedSemaphore(REFRESH_WORKERS)
        self._refreshing: dict[str, Future[bool]] = {}

    @property
    def store(self):
        provider = config.PROVIDERS_SETTINGS["providers"]["lovart"]
        return AccountStore(config._resolve_project_path(provider["configPath"]), {"accounts": {}})

    def _account(self, identity: str) -> dict | None:
        return self.store.read()["accounts"].get(identity)

    def _account_lock(self, identity: str):
        with self._lock:
            return self._account_locks.setdefault(identity, Lock())

    def _change(self, identity: str, **fields):
        def change(payload):
            account = payload["accounts"].get(identity)
            if account is None:
                return None
            account.update(fields)
            return account
        return self.store.update(change)

    def begin_oauth(self, callback: str) -> str:
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        with self._lock:
            self._flows = {key: flow for key, flow in self._flows.items() if flow[0] > time.monotonic()}
            if len(self._flows) >= 16:
                raise ValueError("Lovart 授权请求过多，请完成已打开的授权")
            self._flows[state] = (time.monotonic() + 600, verifier, callback)
        return authorization_url(callback, state, verifier)

    def finish_oauth(self, state: str, code: str) -> None:
        with self._lock:
            flow = self._flows.pop(state, None)
        if not flow or flow[0] < time.monotonic():
            raise ValueError("Lovart 授权已过期，请重新添加账号")
        if not code:
            raise ValueError("Lovart 未完成授权")
        tokens = exchange_token("authorization_code", code=code, code_verifier=flow[1], redirect_uri=flow[2])
        if not tokens.get("refresh_token"):
            raise LovartError("Lovart 未返回可续期的授权")
        with LovartClient(tokens["access_token"]) as client:
            snapshot = self._credits(client.get_credits())
        identity = self._identity(tokens)
        with self._account_lock(identity):
            def save(payload):
                account = payload["accounts"].setdefault(identity, {"disabled": False})
                account.update(self._token_fields(tokens), **snapshot, error="", invalid=False)
            self.store.update(save)

    @staticmethod
    def _identity(tokens: dict) -> str:
        # Only read a subject after Lovart has accepted the access token.
        subject = tokens.get("user_id") or tokens.get("sub")
        if not subject:
            try:
                encoded = tokens["access_token"].split(".")[1]
                claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
                subject = claims.get("sub")
            except (IndexError, AttributeError, ValueError):
                pass
        return credential_id(f"lovart:{subject or tokens['refresh_token']}")

    @staticmethod
    def _token_fields(tokens: dict) -> dict:
        try:
            expires_in = float(tokens.get("expires_in", 3600))
        except (TypeError, ValueError):
            expires_in = 3600
        if not math.isfinite(expires_in):
            expires_in = 3600
        fields = {"access_token": tokens["access_token"], "expires_at": time.time() + max(0, expires_in)}
        if tokens.get("refresh_token"):
            fields["refresh_token"] = tokens["refresh_token"]
        return fields

    @staticmethod
    def _credits(info: dict) -> dict:
        value = info.get("credits")
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise LovartError("Lovart 未返回有效积分")
        concurrency = info.get("concurrency_limit")
        return {
            "credits": value,
            "concurrency_limit": concurrency if type(concurrency) is int and concurrency > 0 else 1,
            "checked_at": time.time(),
        }

    def _token(self, identity: str, *, rejected_token: str = "") -> str:
        with self._account_lock(identity):
            account = self._account(identity)
            if not account:
                raise LovartError("原 Lovart 账号不存在")
            previous = account.get("access_token")
            if previous and previous != rejected_token and account.get("expires_at", 0) > time.time() + 45:
                return previous
            try:
                tokens = exchange_token("refresh_token", refresh_token=account["refresh_token"])
            except LovartError as exc:
                if exc.status in {400, 401, 403}:
                    self._change(identity, invalid=True, error="授权已失效，请重新添加账号")
                raise
            updated = self._change(identity, **self._token_fields(tokens), invalid=False)
            if updated is None:
                raise LovartError("原 Lovart 账号不存在")
            return tokens["access_token"]

    @contextmanager
    def client(self, identity: str):
        token = self._token(identity)
        client = LovartClient(token)
        try:
            client.__enter__()
        except LovartError as exc:
            if exc.status != 401:
                raise
            client = LovartClient(self._token(identity, rejected_token=token))
            client.__enter__()
        try:
            yield client
        finally:
            client.__exit__()

    def project_for(self, identity: str, client: LovartClient) -> str:
        with self._account_lock(identity):
            account = self._account(identity)
            if account and account.get("project_id"):
                return account["project_id"]
            project_id = client.call("create_project", {"name": "ProxyCanvas"}).get("project_id")
            if not isinstance(project_id, str) or not project_id:
                raise LovartError("Lovart 未返回项目 ID")
            self._change(identity, project_id=project_id)
            return project_id

    def _refresh(self, identity: str) -> bool:
        with self._lock:
            pending = self._refreshing.get(identity)
            if pending is None:
                self._refreshing[identity] = result = Future()
        if pending is not None:
            return pending.result()

        try:
            with self._refresh_slots:
                refreshed = self._fetch_credits(identity)
            result.set_result(refreshed)
            return refreshed
        except BaseException as exc:
            result.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._refreshing.pop(identity)

    def _fetch_credits(self, identity: str) -> bool:
        try:
            with self.client(identity) as client:
                snapshot = self._credits(client.get_credits())
            return self._change(identity, **snapshot, invalid=False, error="") is not None
        except LovartError as exc:
            account = self._account(identity) or {}
            self._change(identity, error=account.get("error") if account.get("invalid") else str(exc))
            return False

    def refresh_at_startup(self) -> int:
        targets = [identity for identity, account in self.store.read()["accounts"].items()
                   if not account.get("disabled")]
        if not targets:
            return 0
        with ThreadPoolExecutor(max_workers=min(REFRESH_WORKERS, len(targets)), thread_name_prefix="lovart-credits") as executor:
            return sum(executor.map(self._refresh, targets))

    def refresh_account(self, identity: str, *, logger=None):
        if self._account(identity) is None:
            return None
        refreshed = self._refresh(identity)
        if refreshed:
            return {"success": True}
        return {"success": False, "error": {"message": (self._account(identity) or {}).get("error") or "Lovart 账号刷新失败"}}

    def list_accounts(self, *, refresh=False, logger=None) -> dict:
        if refresh:
            self.refresh_at_startup()
        rows = []
        for number, (identity, account) in enumerate(self.store.read()["accounts"].items(), 1):
            active = self.activity_for(identity)["local_running_jobs"]
            if account.get("disabled"):
                status = "disabled"
            elif account.get("invalid"):
                status = "invalid"
            elif active:
                status = "busy"
            elif account.get("error") or account.get("credits") is None:
                status = "unknown"
            else:
                status = "low_quota" if account["credits"] <= 0 else "available"
            checked = account.get("checked_at")
            checked_at = datetime.fromtimestamp(checked, timezone.utc).isoformat() if checked else None
            rows.append({
                "id": identity, "label": _account_label(number), "provider": "lovart", "status": status,
                "running_jobs": active,
                "last_used_at": checked_at,
                "quota": {"remaining": None if account.get("error") else account.get("credits"), "unit": "credits"},
                "metadata": {
                    "concurrency_limit": account.get("concurrency_limit", 1),
                    "error": account.get("error"),
                    "checked_at": checked_at,
                },
            })
        return {"success": True, "provider": "lovart", "count": len(rows), "data": rows}

    def update_account(self, identity: str, *, disabled: bool, logger=None):
        return {"success": True} if self._change(identity, disabled=disabled) is not None else None

    def delete_account(self, identity: str, *, logger=None):
        from services.jobs.store import bound_account_jobs

        with self._account_lock(identity), self._condition:
            if self._in_flight.get(identity) or bound_account_jobs(
                config.JOBS_DB_PATH, "lovart", include_terminal=False
            ).get(identity):
                raise ValueError("该账号仍有未完成的任务，请在任务结束后再删除")
            return {"success": True} if self.store.update(
                lambda payload: payload["accounts"].pop(identity, None) is not None
            ) else None

    def reserve(self, job_id: str, *, preferred: str, excluded: set[str], check_active) -> tuple[str, str]:
        with self._condition:
            while True:
                check_active()
                accounts = self.store.read()["accounts"]
                if preferred:
                    candidates = [preferred] if preferred in accounts else []
                else:
                    candidates = [
                        identity for identity, account in accounts.items()
                        if identity not in excluded and not account.get("disabled") and not account.get("invalid")
                        and (account.get("credits") != 0 or account.get("error"))
                    ]
                if not candidates:
                    raise LovartError("找不到原 Lovart 账号" if preferred else "没有可用的 Lovart 账号，请检查授权和积分")
                candidates.sort(key=lambda identity: (len(self._in_flight.get(identity, ())), accounts[identity].get("last_used", 0)))
                for identity in candidates:
                    if len(self._in_flight.get(identity, ())) < accounts[identity].get("concurrency_limit", 1):
                        self._change(identity, last_used=time.time())
                        self._in_flight.setdefault(identity, set()).add(job_id)
                        return identity, _account_label(list(accounts).index(identity) + 1)
                self._condition.wait(timeout=0.5)


LOVART_ACCOUNTS = LovartAccounts()
