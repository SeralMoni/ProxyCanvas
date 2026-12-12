from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

import config
from services.account_store import AccountStore
from services.kavilo_account_pool import KAVILO_ACCOUNT_POOL


DEFAULT_PAYLOAD = {
    "app_url": "https://www.kavilocreativeai.app",
    "clerk_url": "https://clerk.kavilocreativeai.app",
    "convex_url": "https://knowing-pika-356.convex.cloud",
    "accounts": [],
}

LogEvent = Callable[..., None]


def _mask_token(token: str) -> str:
    token = str(token or "")
    if len(token) <= 12:
        return "*" * len(token)
    return f"{token[:6]}...{token[-6:]}"


def _log(logger: LogEvent | None, scope: str, message: str, level: str = "INFO", **fields: Any) -> None:
    if not logger:
        return
    try:
        logger(scope, message, level, **fields)
    except Exception:
        pass


class KaviloAccountService:
    """Kavilo account config, import, refresh, and display helpers."""

    def read_payload(self) -> dict:
        return AccountStore(config.KAVILO_CONFIG_PATH, DEFAULT_PAYLOAD).read()

    def write_payload(self, payload: dict) -> None:
        AccountStore(config.KAVILO_CONFIG_PATH, DEFAULT_PAYLOAD).write(payload)

    def list_accounts(self, *, refresh: bool = False, logger: LogEvent | None = None) -> dict:
        payload = self.read_payload()
        refreshed = []
        if refresh:
            refreshed = self.refresh_accounts(payload, logger=logger)
            self.write_payload(payload)
            _log(logger, "KAVILO", "账号池已刷新", "OK", count=len(refreshed))
        accounts = self.provider_accounts(payload)
        return {
            "success": True,
            "provider": "kavilo",
            "count": len(accounts),
            "low_credit_threshold": 0,
            "data": accounts,
        }

    def add_accounts(self, raw_tokens: Any, *, logger: LogEvent | None = None) -> dict:
        incoming = self.normalize_accounts(raw_tokens)
        if not incoming:
            raise ValueError("Kavilo Clerk curl capture or account JSON is required")

        payload = self.read_payload()
        accounts = payload.get("accounts")
        if not isinstance(accounts, list):
            accounts = []
        added = []
        updated = []
        for account in incoming:
            match_index = self.find_account_index(accounts, account)
            account.setdefault("enabled", True)
            if not account.get("label"):
                account["label"] = (
                    account.get("email")
                    or account.get("user_id")
                    or account.get("session_id")
                    or _mask_token(str(account.get("client_token") or ""))
                )
            if match_index >= 0:
                existing = accounts[match_index]
                accounts[match_index] = {**existing, **account}
                updated.append(account.get("label") or self.account_key(account))
            else:
                accounts.append(account)
                added.append(account)

        payload["accounts"] = accounts
        refreshed = self.refresh_accounts(payload, accounts=incoming, logger=logger)
        self.write_payload(payload)
        _log(
            logger,
            "KAVILO",
            "账号已导入",
            "OK",
            added=len(added),
            updated=len(updated),
            total=len(accounts),
            refreshed=len(refreshed),
        )
        return {
            "success": True,
            "added": len(added),
            "updated": len(updated),
            "skipped": 0,
            "total": len(accounts),
            "provider": "kavilo",
            "count": len(added) + len(updated),
            "refreshed": len(refreshed),
        }

    def refresh_account(self, account_id: str, *, logger: LogEvent | None = None) -> dict | None:
        payload = self.read_payload()
        account = self.find_account(account_id, payload=payload)
        if not account:
            return None
        self.refresh_accounts(payload, account_ids={account_id}, logger=logger)
        self.write_payload(payload)
        return {
            "success": True,
            "provider": "kavilo",
            "account_id": account_id,
            "data": self.provider_account(account, 0),
        }

    def update_account(self, account_id: str, *, disabled: bool, logger: LogEvent | None = None) -> dict | None:
        payload = self.read_payload()
        account = self.find_account(account_id, payload=payload)
        if not account:
            return None
        account["enabled"] = not disabled
        account["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.write_payload(payload)
        _log(logger, "KAVILO", "账号状态已更新", "OK", account=account_id[:20], disabled=disabled)
        return {
            "success": True,
            "provider": "kavilo",
            "account_id": account_id,
            "disabled": disabled,
        }

    def delete_account(self, account_id: str, *, logger: LogEvent | None = None) -> dict | None:
        payload = self.read_payload()
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        before = len(accounts)
        payload["accounts"] = [
            account for account in accounts
            if not (isinstance(account, dict) and self.account_matches(account, account_id))
        ]
        if len(payload["accounts"]) == before:
            return None
        self.write_payload(payload)
        _log(logger, "KAVILO", "账号已删除", "OK", account=account_id[:20])
        return {
            "success": True,
            "provider": "kavilo",
            "account_id": account_id,
        }

    def provider_accounts(self, payload: dict) -> list[dict]:
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        return [self.provider_account(account, index) for index, account in enumerate(accounts) if isinstance(account, dict)]

    def provider_account(self, account: dict, index: int) -> dict:
        raw_label = str(account.get("label") or "").strip()
        email = str(account.get("email") or "").strip()
        user_id = str(account.get("user_id") or "").strip()
        session_id = str(account.get("session_id") or "").strip()
        label = email or raw_label or user_id or session_id or f"Kavilo #{index + 1}"
        has_credentials = bool((account.get("client_token") and account.get("session_id")) or account.get("session_token"))
        enabled = bool(account.get("enabled", True))
        runtime_overlay = KAVILO_ACCOUNT_POOL.overlay_for_account(account)
        local_running_count = int(runtime_overlay.get("local_running_jobs") or 0)
        remaining = account.get("remaining_credits", account.get("credits"))
        try:
            remaining_value = float(remaining) if remaining is not None else None
        except (TypeError, ValueError):
            remaining_value = None
        total = (
            account.get("total_credits")
            or account.get("total_credit")
            or account.get("credit_limit")
            or account.get("max_credits")
            or account.get("quota_total")
        )
        try:
            total_value = float(total) if total is not None else None
        except (TypeError, ValueError):
            total_value = None
        capacity = self.account_credit_capacity()
        if total_value is None:
            total_value = max(capacity, remaining_value or 0) if remaining_value is not None else capacity
        elif remaining_value is not None:
            total_value = max(total_value, remaining_value)
        status = "disabled" if not enabled else ("busy" if local_running_count > 0 else ("available" if has_credentials else "invalid"))
        token_masked = _mask_token(str(account.get("client_token") or account.get("session_token") or ""))
        return {
            "id": user_id or email or session_id or raw_label or token_masked or str(index),
            "provider": "kavilo",
            "label": label,
            "status": status,
            "quota": {
                "total": total_value,
                "remaining": remaining_value,
                "unit": "credits",
            },
            "running_jobs": local_running_count,
            "checked_at": account.get("updated_at"),
            "last_used_at": account.get("updated_at"),
            "tags": [],
            "metadata": {
                "email": email,
                "user_id": user_id,
                "session_id": session_id,
                "project_id": account.get("project_id"),
                "referral_code": account.get("referral_code"),
                "referral_path": account.get("referral_path"),
                "referral_signup_bonus_credits": account.get("referral_signup_bonus_credits"),
                "first_purchase_rebate_percent": account.get("first_purchase_rebate_percent"),
                "label": raw_label,
                "enabled": enabled,
                "token_masked": token_masked,
                "session_expires_at": account.get("session_expires_at"),
                "last_refresh_error": account.get("last_refresh_error"),
                "local_running_jobs": local_running_count,
                "local_job_ids": runtime_overlay.get("local_job_ids") or [],
            },
        }

    def account_credit_capacity(self) -> float:
        try:
            providers = config.read_providers_settings().get("providers") or {}
            provider = providers.get("kavilo") if isinstance(providers, dict) else {}
            return max(1.0, float((provider or {}).get("accountCreditCapacity") or 200))
        except Exception:
            return 200.0

    def refresh_accounts(
        self,
        payload: dict,
        *,
        account_ids: set[str] | None = None,
        accounts: list[dict] | None = None,
        logger: LogEvent | None = None,
    ) -> list[dict]:
        try:
            from sdk.kavilo import KaviloClient
        except Exception as exc:
            _log(logger, "KAVILO", "SDK 不可用，无法刷新账号", "ERROR", error=exc)
            return []

        all_accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        targets = accounts or all_accounts
        refreshed = []
        for index, target in enumerate(targets):
            if not isinstance(target, dict):
                continue
            account = self.find_account(self.account_key(target), payload=payload) or target
            if account_ids and not any(self.account_matches(account, account_id) for account_id in account_ids):
                continue
            has_refreshable_credentials = bool(account.get("client_token") and account.get("session_id"))
            has_session_credentials = bool(account.get("session_token"))
            if not (has_refreshable_credentials or has_session_credentials):
                continue
            try:
                client = KaviloClient(
                    client_token=account.get("client_token"),
                    session_id=account.get("session_id"),
                    project_id=account.get("project_id"),
                    user_id=account.get("user_id"),
                    email=account.get("email"),
                    session_token=account.get("session_token"),
                    session_expires_at=account.get("session_expires_at"),
                    app_url=payload.get("app_url", "https://www.kavilocreativeai.app"),
                    clerk_url=payload.get("clerk_url", "https://clerk.kavilocreativeai.app"),
                    convex_url=payload.get("convex_url", "https://knowing-pika-356.convex.cloud"),
                    clerk_api_version=payload.get("clerk_api_version", "2026-05-12"),
                    clerk_js_version=payload.get("clerk_js_version", "6.20.0"),
                    timeout=int(payload.get("timeout", 60)),
                    generation_timeout=int(payload.get("generation_timeout", 1200)),
                    poll_interval=float(payload.get("poll_interval", 3)),
                )
                if has_refreshable_credentials:
                    client.refresh_session_token()
                elif client.credentials.session_is_expiring():
                    raise RuntimeError("Kavilo account only has an expired/non-refreshable session_token")
                if not account.get("referral_code"):
                    try:
                        referral_status = client.get_referral_program_status()
                        if isinstance(referral_status, dict):
                            referral_code = referral_status.get("referralCode") or extract_referral_code(referral_status.get("referralPath"))
                            if referral_code:
                                account["referral_code"] = referral_code
                            if referral_status.get("referralPath"):
                                account["referral_path"] = referral_status.get("referralPath")
                            if referral_status.get("referralSignupBonusCredits") is not None:
                                account["referral_signup_bonus_credits"] = referral_status.get("referralSignupBonusCredits")
                            if referral_status.get("firstPurchaseRebatePercent") is not None:
                                account["first_purchase_rebate_percent"] = referral_status.get("firstPurchaseRebatePercent")
                    except Exception:
                        pass
                if not client.project_id:
                    try:
                        client.discover_project_id(persist=False)
                    except Exception:
                        pass
                account["client_token"] = client.credentials.client_token
                account["session_id"] = client.credentials.session_id
                account["session_token"] = client.credentials.session_token
                account["session_expires_at"] = client.credentials.session_expires_at
                account["user_id"] = client.credentials.user_id or account.get("user_id")
                account["email"] = client.credentials.email or account.get("email")
                if client.project_id:
                    account["project_id"] = client.project_id
                try:
                    remaining_credits = client.get_remaining_credits()
                    if remaining_credits is not None:
                        account["remaining_credits"] = remaining_credits
                        account["credits"] = remaining_credits
                except Exception:
                    pass
                account["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                account.pop("last_refresh_error", None)
                refreshed.append(account)
            except Exception as exc:
                account["last_refresh_error"] = str(exc)
                _log(logger, "KAVILO", "账号刷新失败", "WARN", account=str(account.get("label") or index)[:20], error=exc)
        return refreshed

    def find_account(self, account_id: str, *, payload: dict | None = None) -> dict | None:
        payload = payload if payload is not None else self.read_payload()
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        for account in accounts:
            if isinstance(account, dict) and self.account_matches(account, account_id):
                return account
        return None

    def account_matches(self, account: dict, account_id: str) -> bool:
        account_id = str(account_id or "")
        token = str(account.get("client_token") or "")
        session_token = str(account.get("session_token") or "")
        matches = {
            str(account.get("user_id") or ""),
            str(account.get("email") or ""),
            str(account.get("session_id") or ""),
            str(account.get("label") or ""),
            token,
            _mask_token(token) if token else "",
            session_token,
            _mask_token(session_token) if session_token else "",
        }
        return account_id in matches

    def account_key(self, account: dict) -> str:
        return str(
            account.get("session_id")
            or account.get("user_id")
            or account.get("email")
            or account.get("client_token")
            or account.get("session_token")
            or account.get("label")
            or ""
        )

    def find_account_index(self, accounts: list, incoming: dict) -> int:
        incoming_keys = {
            str(incoming.get("session_id") or ""),
            str(incoming.get("user_id") or ""),
            str(incoming.get("email") or ""),
            str(incoming.get("client_token") or ""),
            str(incoming.get("session_token") or ""),
        }
        incoming_keys.discard("")
        if not incoming_keys:
            return -1
        for index, account in enumerate(accounts):
            if not isinstance(account, dict):
                continue
            existing_keys = {
                str(account.get("session_id") or ""),
                str(account.get("user_id") or ""),
                str(account.get("email") or ""),
                str(account.get("client_token") or ""),
                str(account.get("session_token") or ""),
            }
            existing_keys.discard("")
            if incoming_keys & existing_keys:
                return index
        return -1

    def normalize_accounts(self, value: Any) -> list[dict]:
        raw_items = parse_account_input(value)
        accounts = []
        for item in raw_items:
            account = account_from_raw(item)
            if account:
                accounts.append(account)
        return accounts


def extract_referral_code(path_or_url: Any) -> str:
    match = re.search(r"(?:[?&]ref=)([A-Za-z0-9_-]+)", str(path_or_url or ""))
    if not match:
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", match.group(1)).upper()


def parse_account_input(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        if isinstance(value.get("accounts"), list):
            return value.get("accounts") or []
        return [value]
    text = str(value or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        return parse_account_input(parsed)
    except Exception:
        pass
    return [{"curl": text}]


def account_from_raw(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get("value") if isinstance(raw.get("value"), dict) else raw
    if isinstance(value.get("curl"), str):
        try:
            from sdk.kavilo import KaviloClient

            parsed = KaviloClient.parse_curl_capture(value["curl"])
            value = {**value, **parsed}
        except Exception:
            return None
    account = {
        "label": value.get("label") or value.get("email") or value.get("user_id") or value.get("session_id"),
        "email": value.get("email"),
        "user_id": value.get("user_id") or value.get("uid"),
        "session_id": value.get("session_id"),
        "client_token": value.get("client_token") or value.get("__client"),
        "session_token": value.get("session_token"),
        "session_expires_at": value.get("session_expires_at") or value.get("expires_at"),
        "project_id": value.get("project_id"),
        "referral_code": value.get("referral_code") or value.get("referralCode") or extract_referral_code(value.get("referral_path") or value.get("referralPath")),
        "referral_path": value.get("referral_path") or value.get("referralPath"),
        "referral_signup_bonus_credits": value.get("referral_signup_bonus_credits") or value.get("referralSignupBonusCredits"),
        "first_purchase_rebate_percent": value.get("first_purchase_rebate_percent") or value.get("firstPurchaseRebatePercent"),
    }
    if "enabled" in value:
        account["enabled"] = bool(value.get("enabled"))
    for key in ("credits", "remaining_credits"):
        if value.get(key) is not None:
            account[key] = value.get(key)
    if not ((account.get("client_token") and account.get("session_id")) or account.get("session_token")):
        return None
    if not account.get("label"):
        account["label"] = account.get("email") or account.get("user_id") or account.get("session_id") or _mask_token(str(account.get("client_token") or ""))
    return {key: val for key, val in account.items() if val not in (None, "")}


KAVILO_ACCOUNT_SERVICE = KaviloAccountService()
