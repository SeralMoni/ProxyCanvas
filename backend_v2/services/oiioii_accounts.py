from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable

import config
from services.account_store import AccountStore
from services.oiioii_account_pool import OIIOII_ACCOUNT_POOL


DEFAULT_PAYLOAD = {
    "api_url": "https://api.oiioii.ai",
    "app_url": "https://www.oiioii.ai",
    "auth_url": "https://spb.oiioii.ai/auth/v1",
    "accounts": [],
}
DEFAULT_PROFILE_ROOT = Path(config.PROJECT_ROOT) / "runtime" / "browser-profiles" / "oiioii" if config.FROZEN else (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "auto_token_tool"
    / "runtime"
    / "browser-profiles"
    / "oiioii"
    / "manual-signin"
)
SIGN_IN_RESET_HOUR = 3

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


class OiiOiiAccountService:
    """OiiOii Supabase account config, import, refresh, and display helpers."""

    def read_payload(self) -> dict:
        return AccountStore(config.OIIOII_CONFIG_PATH, DEFAULT_PAYLOAD).read()

    def write_payload(self, payload: dict) -> None:
        AccountStore(config.OIIOII_CONFIG_PATH, DEFAULT_PAYLOAD).write(payload)

    def list_accounts(self, *, refresh: bool = False, logger: LogEvent | None = None) -> dict:
        payload = self.read_payload()
        self._sync_pool_limit()
        refreshed = []
        if refresh:
            refreshed = self.refresh_accounts(payload, logger=logger)
            self.write_payload(payload)
            _log(logger, "OIIOII", "账号池已刷新", "OK", count=len(refreshed))
        accounts = self.provider_accounts(payload)
        return {
            "success": True,
            "provider": "oiioii",
            "count": len(accounts),
            "low_credit_threshold": 0,
            "data": accounts,
        }

    def add_accounts(self, raw_tokens: Any, *, logger: LogEvent | None = None) -> dict:
        incoming = self.normalize_accounts(raw_tokens)
        if not incoming:
            raise ValueError("OiiOii Supabase localStorage JSON, curl capture, or account JSON is required")

        payload = self.read_payload()
        accounts = payload.get("accounts")
        if not isinstance(accounts, list):
            accounts = []
        added = []
        updated = []
        for account in incoming:
            account.setdefault("enabled", True)
            if not account.get("label"):
                account["label"] = (
                    account.get("email")
                    or account.get("nickname")
                    or account.get("user_id")
                    or _mask_token(str(account.get("refresh_token") or account.get("access_token") or ""))
                )
            match_index = self.find_account_index(accounts, account)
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
            "OIIOII",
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
            "provider": "oiioii",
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
            "provider": "oiioii",
            "account_id": account_id,
            "data": self.provider_account(account, 0),
        }

    def update_account(self, account_id: str, *, disabled: bool, logger: LogEvent | None = None) -> dict | None:
        payload = self.read_payload()
        account = self.find_account(account_id, payload=payload)
        if not account:
            return None
        account["enabled"] = not disabled
        account["updated_at"] = _now()
        self.write_payload(payload)
        _log(logger, "OIIOII", "账号状态已更新", "OK", account=account_id[:20], disabled=disabled)
        return {
            "success": True,
            "provider": "oiioii",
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
        _log(logger, "OIIOII", "账号已删除", "OK", account=account_id[:20])
        return {
            "success": True,
            "provider": "oiioii",
            "account_id": account_id,
        }

    def open_manual_sign_in(self, account_id: str, *, logger: LogEvent | None = None) -> dict | None:
        payload = self.read_payload()
        account = self.find_account(account_id, payload=payload)
        if not account:
            return None
        app_url = str(payload.get("app_url") or DEFAULT_PAYLOAD["app_url"]).rstrip("/") or DEFAULT_PAYLOAD["app_url"]
        start_url = str(account.get("manual_sign_in_url") or f"{app_url}/").strip()
        profile_dir = self._account_profile_dir(account)
        profile_dir.mkdir(parents=True, exist_ok=True)
        account["profile_dir"] = str(profile_dir)
        account["last_manual_sign_in_opened_at"] = _now()
        self.write_payload(payload)
        browser = self._open_browser(profile_dir=profile_dir, url=start_url)
        _log(
            logger,
            "OIIOII",
            "已打开手动签到浏览器",
            "OK",
            account=self.account_key(account)[:20],
            browser=browser,
            profile=str(profile_dir),
        )
        return {
            "success": True,
            "provider": "oiioii",
            "account_id": account_id,
            "url": start_url,
            "profile_dir": str(profile_dir),
            "browser": browser,
            "message": "已打开 OiiOii 浏览器窗口。请在网页里登录/完成人机验证/签到，然后回到账号池刷新账号。",
        }

    def provider_accounts(self, payload: dict) -> list[dict]:
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        return [self.provider_account(account, index) for index, account in enumerate(accounts) if isinstance(account, dict)]

    def provider_account(self, account: dict, index: int) -> dict:
        raw_label = str(account.get("label") or "").strip()
        email = str(account.get("email") or "").strip()
        user_id = str(account.get("user_id") or "").strip()
        nickname = str(account.get("nickname") or "").strip()
        label = email or nickname or raw_label or user_id or f"OiiOii #{index + 1}"
        has_credentials = bool(account.get("access_token") or account.get("refresh_token"))
        enabled = bool(account.get("enabled", True))
        runtime_overlay = OIIOII_ACCOUNT_POOL.overlay_for_account(account)
        local_running_count = int(runtime_overlay.get("local_running_jobs") or 0)
        remaining_value = _float(account.get("remaining_credits", account.get("credits", account.get("available_points"))))
        capacity = self.account_credit_capacity()
        total_value = _float(account.get("total_credits", account.get("total_points")))
        if total_value is None:
            total_value = max(capacity, remaining_value or 0) if remaining_value is not None else capacity
        elif remaining_value is not None:
            total_value = max(total_value, remaining_value)
        status = "disabled" if not enabled else ("busy" if local_running_count > 0 else ("available" if has_credentials else "invalid"))
        token_masked = _mask_token(str(account.get("refresh_token") or account.get("access_token") or ""))
        sign_in_status = self._display_daily_sign_in_status(account)
        return {
            "id": user_id or email or raw_label or token_masked or str(index),
            "provider": "oiioii",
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
                "nickname": nickname,
                "label": raw_label,
                "enabled": enabled,
                "token_masked": token_masked,
                "expires_at": account.get("expires_at"),
                "available_points": account.get("available_points"),
                "frozen_points": account.get("frozen_points"),
                "total_points": account.get("total_points"),
                "daily_sign_in_last_date": account.get("daily_sign_in_last_date"),
                "daily_sign_in_status": sign_in_status,
                "raw_daily_sign_in_status": account.get("daily_sign_in_status"),
                "daily_sign_in_added": account.get("daily_sign_in_added"),
                "daily_sign_in_expire_at": account.get("daily_sign_in_expire_at"),
                "last_daily_sign_in_attempt_date": account.get("last_daily_sign_in_attempt_date"),
                "last_daily_sign_in_at": account.get("last_daily_sign_in_at"),
                "last_daily_sign_in_error": account.get("last_daily_sign_in_error"),
                "last_manual_sign_in_opened_at": account.get("last_manual_sign_in_opened_at"),
                "profile_dir": account.get("profile_dir"),
                "last_refresh_error": account.get("last_refresh_error"),
                "local_running_jobs": local_running_count,
                "local_job_ids": runtime_overlay.get("local_job_ids") or [],
                "per_account_limit": runtime_overlay.get("per_account_limit"),
            },
        }

    def account_credit_capacity(self) -> float:
        try:
            providers = config.read_providers_settings().get("providers") or {}
            provider = providers.get("oiioii") if isinstance(providers, dict) else {}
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
            from sdk.oiioii import OiiOiiClient
        except Exception as exc:
            _log(logger, "OIIOII", "SDK 不可用，无法刷新账号", "ERROR", error=exc)
            return []

        all_accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        targets = accounts or all_accounts
        refreshed = []
        for target in targets:
            if not isinstance(target, dict):
                continue
            account = self.find_account(self.account_key(target), payload=payload) or target
            if account_ids and not any(self.account_matches(account, account_id) for account_id in account_ids):
                continue
            if not (account.get("access_token") or account.get("refresh_token")):
                continue
            try:
                client = OiiOiiClient(
                    access_token=account.get("access_token") or "",
                    refresh_token=account.get("refresh_token"),
                    expires_at=account.get("expires_at"),
                    user_id=account.get("user_id"),
                    email=account.get("email"),
                    nickname=account.get("nickname"),
                    anon_key=account.get("anon_key") or payload.get("anon_key"),
                    api_url=payload.get("api_url", DEFAULT_PAYLOAD["api_url"]),
                    app_url=payload.get("app_url", DEFAULT_PAYLOAD["app_url"]),
                    auth_url=payload.get("auth_url", DEFAULT_PAYLOAD["auth_url"]),
                    timeout=int(payload.get("timeout", 60)),
                    generation_timeout=int(payload.get("generation_timeout", 1200)),
                    poll_interval=float(payload.get("poll_interval", 3)),
                    config_path=config.OIIOII_CONFIG_PATH,
                    account_label=account.get("label"),
                )
                points = client.get_points()
                points.limited_buckets = self._query_limited_buckets(client, fallback=points.limited_buckets)
                if self._points_show_daily_reward_claimed(points):
                    self._mark_daily_sign_in_from_points(account, points, logger=logger)
                account.update({
                    "access_token": client.credentials.access_token,
                    "refresh_token": client.credentials.refresh_token,
                    "expires_at": client.credentials.expires_at,
                    "user_id": client.credentials.user_id,
                    "email": client.credentials.email,
                    "nickname": client.credentials.nickname,
                    "available_points": points.available_points,
                    "remaining_credits": points.available_points,
                    "credits": points.available_points,
                    "frozen_points": points.frozen_points,
                    "total_points": points.total_points,
                    "available_limited": points.available_limited,
                    "available_perm": points.available_perm,
                    "limited_buckets": points.limited_buckets,
                    "updated_at": _now(),
                })
                account.pop("last_refresh_error", None)
                refreshed.append(account)
            except Exception as exc:
                account["last_refresh_error"] = str(exc)
                account["updated_at"] = _now()
                _log(logger, "OIIOII", "账号刷新失败", "WARN", account=self.account_key(account)[:20], error=exc)
        return refreshed

    def _claim_daily_sign_in_if_due(self, client: Any, account: dict, *, logger: LogEvent | None = None, force: bool = False) -> None:
        today = _oiioii_sign_in_day()
        if not force and str(account.get("daily_sign_in_last_date") or "") == today:
            account["daily_sign_in_status"] = account.get("daily_sign_in_status") or "skipped"
            return
        account["last_daily_sign_in_attempt_date"] = today
        try:
            payload = client.claim_daily_sign_in_points()
            account.update({
                "daily_sign_in_last_date": today,
                "daily_sign_in_status": "claimed",
                "daily_sign_in_added": payload.get("added"),
                "daily_sign_in_bucket_id": payload.get("bucket_id"),
                "daily_sign_in_bucket_type": payload.get("bucket_type"),
                "daily_sign_in_expire_at": payload.get("expire_at"),
                "daily_sign_in_task_id": payload.get("task_id"),
                "last_daily_sign_in_at": _now(),
            })
            account.pop("last_daily_sign_in_error", None)
            _log(logger, "OIIOII", "每日积分已领取", "OK", account=self.account_key(account)[:20], added=payload.get("added"))
        except Exception as exc:
            error_text = str(exc)
            if "DUPLICATE_BUCKET" in error_text or "今日已获得签到奖励" in error_text:
                account.update({
                    "daily_sign_in_last_date": today,
                    "daily_sign_in_status": "already_claimed",
                    "last_daily_sign_in_at": _now(),
                })
                account.pop("last_daily_sign_in_error", None)
                _log(logger, "OIIOII", "每日积分今日已领取", "OK", account=self.account_key(account)[:20])
                return
            account["daily_sign_in_status"] = "captcha_required" if "CAPTCHA_REQUIRED" in error_text else "failed"
            account["last_daily_sign_in_error"] = error_text
            _log(logger, "OIIOII", "每日积分领取失败", "WARN", account=self.account_key(account)[:20], error=exc)

    def _query_limited_buckets(self, client: Any, *, fallback: list[dict] | None = None) -> list[dict]:
        try:
            buckets = client.query_point_buckets(limit=50)
            return buckets if isinstance(buckets, list) else (fallback or [])
        except Exception:
            return fallback or []

    def _current_sign_in_bucket(self, points_or_account: Any) -> dict | None:
        today = _oiioii_sign_in_day()
        buckets = None
        if isinstance(points_or_account, dict):
            buckets = points_or_account.get("limited_buckets")
        else:
            buckets = getattr(points_or_account, "limited_buckets", None)
            if not isinstance(buckets, list):
                raw = getattr(points_or_account, "raw", None)
                buckets = raw.get("limited_buckets") if isinstance(raw, dict) else []
        for bucket in buckets if isinstance(buckets, list) else []:
            if not isinstance(bucket, dict):
                continue
            if str(bucket.get("type") or "").lower() != "sign_in":
                continue
            created_ts = _parse_time_value(bucket.get("created_at"))
            if created_ts is not None and _oiioii_sign_in_day(created_ts) == today:
                return bucket
        return None

    def _points_show_daily_reward_claimed(self, points: Any) -> bool:
        return self._current_sign_in_bucket(points) is not None

    def _display_daily_sign_in_status(self, account: dict) -> str:
        raw_status = str(account.get("daily_sign_in_status") or "").strip()
        if self._current_sign_in_bucket(account) is not None:
            return raw_status if raw_status in {"claimed", "already_claimed"} else "already_claimed"
        if raw_status == "claimed" and str(account.get("daily_sign_in_last_date") or "") == _oiioii_sign_in_day() and account.get("daily_sign_in_added"):
            return "claimed"
        if raw_status in {"captcha_required", "failed"}:
            return raw_status
        return "not_claimed"

    def _account_has_current_sign_in_bucket(self, account: dict) -> bool:
        return self._current_sign_in_bucket(account) is not None

    def _mark_daily_sign_in_from_points(self, account: dict, points: Any, *, logger: LogEvent | None = None) -> None:
        today = _oiioii_sign_in_day()
        bucket = self._current_sign_in_bucket(points)
        update = {
            "daily_sign_in_last_date": today,
            "daily_sign_in_status": account.get("daily_sign_in_status") if account.get("daily_sign_in_status") == "claimed" else "already_claimed",
            "last_daily_sign_in_at": account.get("last_daily_sign_in_at") or _now(),
        }
        if bucket:
            update.update({
                "daily_sign_in_added": bucket.get("amount"),
                "daily_sign_in_bucket_id": bucket.get("id"),
                "daily_sign_in_bucket_type": bucket.get("type"),
                "daily_sign_in_expire_at": bucket.get("expire_at"),
            })
        account.update(update)
        account.pop("last_daily_sign_in_error", None)
        _log(logger, "OIIOII", "每日积分今日已领取", "OK", account=self.account_key(account)[:20])

    def normalize_accounts(self, raw_tokens: Any) -> list[dict]:
        try:
            from sdk.oiioii import OiiOiiClient
        except Exception as exc:
            raise ValueError(f"OiiOii SDK unavailable: {exc}") from exc

        items = self._expand_raw_items(raw_tokens)
        normalized: list[dict] = []
        for item in items:
            try:
                if isinstance(item, dict):
                    account = self._normalize_dict_account(item, OiiOiiClient)
                elif isinstance(item, (list, tuple)):
                    account = OiiOiiClient.parse_local_storage(item)
                else:
                    text = str(item or "").strip()
                    if not text:
                        continue
                    try:
                        parsed = json.loads(text)
                        account = self._normalize_dict_account(parsed, OiiOiiClient)
                    except Exception:
                        account = OiiOiiClient.parse_curl_capture(text)
                if account.get("access_token"):
                    normalized.append(account)
            except Exception:
                continue
        return normalized

    def _expand_raw_items(self, raw_tokens: Any) -> list[Any]:
        if raw_tokens is None:
            return []
        if isinstance(raw_tokens, dict):
            accounts = raw_tokens.get("accounts")
            if isinstance(accounts, list):
                return accounts
            return [raw_tokens]
        if isinstance(raw_tokens, list):
            if self._looks_like_local_storage_pairs(raw_tokens) or (raw_tokens and all(isinstance(item, str) for item in raw_tokens)):
                return [raw_tokens]
            return raw_tokens
        text = str(raw_tokens or "").strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            return self._expand_raw_items(parsed)
        except Exception:
            return [text]

    def _looks_like_local_storage_pairs(self, items: list[Any]) -> bool:
        for item in items:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and "sb-spb-auth-token" in str(item[0]):
                return True
            if isinstance(item, dict) and "sb-spb-auth-token" in str(item.get("key") or item.get("name")):
                return True
        return False

    def _normalize_dict_account(self, item: dict, client_cls: Any) -> dict:
        if "access_token" in item:
            account = dict(item)
        else:
            account = client_cls.parse_local_storage(item)
            if isinstance(item.get("value"), dict):
                account.update({key: value for key, value in item["value"].items() if key in {"anon_key", "label", "enabled"}})
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        metadata = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
        if user:
            account.setdefault("user_id", user.get("id"))
            account.setdefault("email", user.get("email"))
            account.setdefault("nickname", metadata.get("nickname"))
        return {key: value for key, value in account.items() if value is not None}

    def find_account_index(self, accounts: list, incoming: dict) -> int:
        for index, account in enumerate(accounts):
            if isinstance(account, dict) and self.same_account(account, incoming):
                return index
        return -1

    def same_account(self, left: dict, right: dict) -> bool:
        for key in ("user_id", "email", "refresh_token", "access_token"):
            left_value = str(left.get(key) or "").strip()
            right_value = str(right.get(key) or "").strip()
            if left_value and right_value and left_value == right_value:
                return True
        return False

    def find_account(self, account_id: str, *, payload: dict | None = None) -> dict | None:
        payload = payload or self.read_payload()
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        for account in accounts:
            if isinstance(account, dict) and self.account_matches(account, account_id):
                return account
        return None

    def account_matches(self, account: dict, account_id: str) -> bool:
        target = str(account_id or "").strip()
        if not target:
            return False
        values = {
            str(account.get("user_id") or "").strip(),
            str(account.get("email") or "").strip(),
            str(account.get("label") or "").strip(),
            _mask_token(str(account.get("refresh_token") or account.get("access_token") or "")),
        }
        return target in values

    def account_key(self, account: dict) -> str:
        return str(
            account.get("user_id")
            or account.get("email")
            or account.get("refresh_token")
            or account.get("access_token")
            or account.get("label")
            or ""
        )

    def _sync_pool_limit(self) -> None:
        try:
            provider = config.normalized_providers_settings().get("providers", {}).get("oiioii", {})
            OIIOII_ACCOUNT_POOL.set_per_account_limit(provider.get("perAccountLimit") or 1)
        except Exception:
            OIIOII_ACCOUNT_POOL.set_per_account_limit(1)

    def _account_profile_dir(self, account: dict) -> Path:
        raw = str(account.get("profile_dir") or "").strip()
        if raw:
            return Path(raw)
        key = self.account_key(account) or str(time.time_ns())
        digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:12]
        label = re_safe_filename(str(account.get("email") or account.get("label") or "account"))
        return DEFAULT_PROFILE_ROOT / f"{label}-{digest}"

    def _open_browser(self, *, profile_dir: Path, url: str) -> str:
        args_base = [
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-popup-blocking",
            "--start-maximized",
            url,
        ]
        last_error: Exception | None = None
        for browser_name, exe in _browser_candidates():
            try:
                if sys.platform == "win32":
                    subprocess.Popen(
                        [exe, *args_base],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                    )
                else:
                    subprocess.Popen([exe, *args_base], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return browser_name
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"Cannot open browser for OiiOii manual sign-in: {last_error}")


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _oiioii_sign_in_day(timestamp: float | None = None) -> str:
    value = time.time() if timestamp is None else float(timestamp)
    return time.strftime("%Y-%m-%d", time.localtime(value - SIGN_IN_RESET_HOUR * 3600))


def _parse_time_value(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    from datetime import datetime

    normalized = text.replace("Z", "+00:00")
    for candidate in (normalized, normalized.replace(" ", "T", 1)):
        try:
            return datetime.fromisoformat(candidate).timestamp()
        except ValueError:
            pass
    return None


def re_safe_filename(value: str) -> str:
    import re

    text = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())[:80].strip("._-")
    return text or "account"


def _browser_candidates() -> list[tuple[str, str]]:
    if sys.platform == "win32":
        candidates = [
            ("msedge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            ("msedge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            ("chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            ("chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ]
        return [(name, path) for name, path in candidates if Path(path).exists()]
    candidates = []
    for name in ("microsoft-edge", "msedge", "google-chrome", "chromium", "chromium-browser"):
        try:
            import shutil

            path = shutil.which(name)
        except Exception:
            path = None
        if path:
            candidates.append((name, path))
    return candidates


OIIOII_ACCOUNT_SERVICE = OiiOiiAccountService()
