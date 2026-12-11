from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import struct
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .exceptions import (
    KaviloAPIError,
    KaviloAuthError,
    KaviloConfigError,
    KaviloGenerationFailedError,
    KaviloTimeoutError,
)
from .models import KaviloAsset, KaviloBatch, KaviloCredentials, KaviloGeneration


DEFAULT_APP_URL = "https://www.kavilocreativeai.app"
DEFAULT_CLERK_URL = "https://clerk.kavilocreativeai.app"
DEFAULT_CONVEX_URL = "https://knowing-pika-356.convex.cloud"
DEFAULT_CONFIG_PATH = str(Path(__file__).resolve().parents[2] / "config" / "kavilo_accounts.json")
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0"
)
VALID_QUALITIES = {"medium", "high"}
VALID_RESOLUTIONS = {"2k", "4k"}
VALID_OUTPUT_FORMATS = {"png", "jpeg", "jpg", "webp"}


class KaviloClient:
    def __init__(
        self,
        *,
        client_token: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        user_id: str | None = None,
        email: str | None = None,
        session_token: str | None = None,
        session_expires_at: int | None = None,
        app_url: str = DEFAULT_APP_URL,
        clerk_url: str = DEFAULT_CLERK_URL,
        convex_url: str = DEFAULT_CONVEX_URL,
        clerk_api_version: str = "2026-05-12",
        clerk_js_version: str = "6.20.0",
        timeout: int = 60,
        generation_timeout: int = 1200,
        poll_interval: float = 3,
        token_leeway_seconds: int = 15,
        retry_total: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
        config_path: str | os.PathLike[str] | None = None,
        account_label: str | None = None,
        credential_callback: Callable[[KaviloCredentials], None] | None = None,
    ):
        if not session_token and not (client_token and session_id):
            raise KaviloConfigError("session_token or client_token + session_id is required")
        parsed_payload: dict[str, Any] = {}
        if session_token and session_token.count(".") == 2:
            parsed_payload = self._jwt_payload(session_token)
            session_id = session_id or parsed_payload.get("sid")
            user_id = user_id or parsed_payload.get("sub")
            email = email or parsed_payload.get("email")
            session_expires_at = session_expires_at or parsed_payload.get("exp")
        self.credentials = KaviloCredentials(
            client_token=client_token or "",
            session_id=session_id or "",
            user_id=user_id,
            email=email,
            session_token=session_token,
            session_expires_at=self._to_int(session_expires_at),
        )
        self.project_id = project_id
        self.app_url = app_url.rstrip("/")
        self.clerk_url = clerk_url.rstrip("/")
        self.convex_url = convex_url.rstrip("/")
        self.clerk_api_version = clerk_api_version
        self.clerk_js_version = clerk_js_version
        self.timeout = timeout
        self.generation_timeout = generation_timeout
        self.poll_interval = poll_interval
        self.token_leeway_seconds = token_leeway_seconds
        self.user_agent = user_agent
        self.config_path = str(Path(config_path).resolve()) if config_path else None
        self.account_label = account_label
        self.credential_callback = credential_callback
        self.session = session or requests.Session()

        retries = Retry(
            total=retry_total,
            backoff_factor=1,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=("GET", "POST"),
        )
        self.session.mount("https://", HTTPAdapter(max_retries=retries))

    @classmethod
    def from_config(
        cls,
        path: str | os.PathLike[str] = DEFAULT_CONFIG_PATH,
        *,
        label: str | None = None,
        **kwargs: Any,
    ) -> "KaviloClient":
        config_path = Path(path).resolve()
        if not config_path.exists():
            raise KaviloConfigError(f"Kavilo config not found: {config_path}")
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        account = cls._select_account(data, label=label)
        merged = {**data, **account, **kwargs}
        return cls(
            client_token=merged.get("client_token") or merged.get("__client"),
            session_id=merged.get("session_id"),
            project_id=merged.get("project_id"),
            user_id=merged.get("user_id"),
            email=merged.get("email"),
            session_token=merged.get("session_token"),
            session_expires_at=merged.get("session_expires_at"),
            app_url=merged.get("app_url", DEFAULT_APP_URL),
            clerk_url=merged.get("clerk_url", DEFAULT_CLERK_URL),
            convex_url=merged.get("convex_url", DEFAULT_CONVEX_URL),
            clerk_api_version=merged.get("clerk_api_version", "2026-05-12"),
            clerk_js_version=merged.get("clerk_js_version", "6.20.0"),
            timeout=int(merged.get("timeout", 60)),
            generation_timeout=int(merged.get("generation_timeout", 1200)),
            poll_interval=float(merged.get("poll_interval", 3)),
            token_leeway_seconds=int(merged.get("token_leeway_seconds", 15)),
            retry_total=int(merged.get("retry_total", 3)),
            user_agent=merged.get("user_agent", DEFAULT_USER_AGENT),
            session=merged.get("session"),
            config_path=config_path,
            account_label=label or account.get("label"),
            credential_callback=merged.get("credential_callback"),
        )

    @classmethod
    def from_curl_capture(
        cls,
        path: str | os.PathLike[str],
        *,
        project_id: str | None = None,
        config_path: str | os.PathLike[str] | None = None,
        account_label: str | None = None,
        **kwargs: Any,
    ) -> "KaviloClient":
        text = Path(path).read_text(encoding="utf-8-sig")
        parsed = cls.parse_curl_capture(text)
        return cls(
            client_token=parsed["client_token"],
            session_id=parsed["session_id"],
            project_id=project_id or parsed.get("project_id"),
            config_path=config_path,
            account_label=account_label,
            **kwargs,
        )

    @staticmethod
    def parse_curl_capture(text: str) -> dict[str, str]:
        client_match = re.search(r"(?:^|[;\s])__client=([^;'\s]+)", text or "")
        session_match = re.search(r"/sessions/(sess_[^/]+)/", text or "")
        if not session_match:
            session_match = re.search(r"(sess_[A-Za-z0-9_-]+)", text or "")
        project_match = re.search(r'"projectId"\s*:\s*"([^"]+)"', text or "")
        cookie_project_match = re.search(r"projectId=([^&'\s]+)", text or "")
        if not client_match or not session_match:
            raise KaviloConfigError("Capture does not contain __client and session_id")
        data = {
            "client_token": client_match.group(1),
            "session_id": session_match.group(1),
        }
        project_id = (
            (project_match.group(1) if project_match else None)
            or (cookie_project_match.group(1) if cookie_project_match else None)
        )
        if project_id:
            data["project_id"] = project_id
        return data

    @classmethod
    def from_browser_cookies(
        cls,
        *,
        user_data_dir: str | os.PathLike[str],
        browser_channel: str | None = None,
        headless: bool = False,
        timeout_ms: int = 30000,
        **kwargs: Any,
    ) -> "KaviloClient":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise KaviloConfigError("Playwright is required for browser cookie import") from exc

        with sync_playwright() as playwright:
            launch_kwargs: dict[str, Any] = {"headless": headless}
            if browser_channel:
                launch_kwargs["channel"] = browser_channel
            context = playwright.chromium.launch_persistent_context(
                str(Path(user_data_dir).expanduser()),
                **launch_kwargs,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(DEFAULT_APP_URL, wait_until="domcontentloaded", timeout=timeout_ms)
                cookies = context.cookies([DEFAULT_APP_URL, DEFAULT_CLERK_URL])
            finally:
                context.close()

        cookie_map = {item["name"]: item["value"] for item in cookies}
        client_token = cookie_map.get("__client")
        active_context = cookie_map.get("clerk_active_context", "")
        session_id = active_context.split(":", 1)[0] if active_context.startswith("sess_") else ""
        if not client_token or not session_id:
            raise KaviloAuthError("Kavilo Clerk cookies were not found in the browser profile")
        return cls(client_token=client_token, session_id=session_id, **kwargs)

    def ensure_session_token(self, *, force: bool = False) -> str:
        if force or self.credentials.session_is_expiring(
            leeway_seconds=self.token_leeway_seconds
        ):
            if not (self.credentials.client_token and self.credentials.session_id):
                if self.credentials.session_token and not force:
                    return self.credentials.session_token
                raise KaviloAuthError("Clerk client_token/session_id unavailable for refresh")
            self.refresh_session_token()
        if not self.credentials.session_token:
            raise KaviloAuthError("Clerk session token is unavailable")
        return self.credentials.session_token

    def refresh_session_token(self) -> str:
        if not (self.credentials.client_token and self.credentials.session_id):
            raise KaviloAuthError("Clerk client_token/session_id unavailable for refresh")

        # Try the default tokens endpoint first (in Kavilo's setup, the default token has aud: convex)
        tokens_error = ""
        response = self._post_clerk_session("tokens", data={"organization_id": ""})
        if response.status_code >= 400:
            tokens_error = f"tokens HTTP {response.status_code}: {self._response_excerpt(response)}"
            # Fallback to tokens/convex
            response = self._post_clerk_session("tokens/convex", data={})
            if response.status_code >= 400:
                tokens_error = f"{tokens_error}; tokens/convex HTTP {response.status_code}: {self._response_excerpt(response)}"
                # Fallback to touch
                response = self._post_clerk_session(
                    "touch",
                    data={"active_organization_id": "", "intent": "focus"},
                )

        if response.status_code >= 400:
            touch_error = f"touch HTTP {response.status_code}: {self._response_excerpt(response)}"
            detail = f"{tokens_error}; {touch_error}" if tokens_error else touch_error
            raise KaviloAuthError(
                f"Clerk token refresh failed: {detail}"
            )
        data = self._json_response(response, auth=True)
        token = self._find_token(data)
        if not token:
            raise KaviloAuthError(f"Clerk response has no JWT: {data!r}")
        payload = self._jwt_payload(token)
        self.credentials.session_token = token
        self.credentials.session_expires_at = self._to_int(payload.get("exp"))
        self.credentials.session_id = payload.get("sid") or self.credentials.session_id
        self.credentials.user_id = payload.get("sub") or self.credentials.user_id
        self.credentials.email = payload.get("email") or self._find_email(data) or self.credentials.email
        if not self.credentials.email:
            try:
                client_info = self.get_clerk_user_info()
                if client_info:
                    self.credentials.email = self._find_email(client_info)
            except Exception:
                pass
        rotated_client = self._rotated_client_token(response)
        if rotated_client:
            self.credentials.client_token = rotated_client
        self._credentials_changed()
        return token

    def _post_clerk_session(self, action: str, *, data: dict[str, str]) -> requests.Response:
        url = (
            f"{self.clerk_url}/v1/client/sessions/{self.credentials.session_id}/{action}"
            f"?__clerk_api_version={self.clerk_api_version}"
            f"&_clerk_js_version={self.clerk_js_version}"
        )
        return self.session.post(
            url,
            data=data,
            headers={
                "accept": "*/*",
                "content-type": "application/x-www-form-urlencoded",
                "cookie": f"__client={self.credentials.client_token}",
                "origin": self.app_url,
                "referer": f"{self.app_url}/",
                "user-agent": self.user_agent,
            },
            timeout=self.timeout,
        )

    def get_clerk_user_info(self) -> dict | None:
        url = (
            f"{self.clerk_url}/v1/client"
            f"?__clerk_api_version={self.clerk_api_version}"
            f"&_clerk_js_version={self.clerk_js_version}"
        )
        response = self.session.get(
            url,
            headers={
                "accept": "*/*",
                "cookie": f"__client={self.credentials.client_token}",
                "origin": self.app_url,
                "referer": f"{self.app_url}/",
                "user-agent": self.user_agent,
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def get_remaining_credits(self) -> float | None:
        try:
            res = self.query("billing:getCreditStatus", {})
            if isinstance(res, dict) and "creditBalance" in res:
                return self._to_float(res["creditBalance"])
        except Exception:
            pass
        try:
            res = self.query("billing:getUserUsageLimit", {})
            if isinstance(res, dict) and "userRemainingCredits" in res:
                return self._to_float(res["userRemainingCredits"])
        except Exception:
            pass
        return None

    def persist_credentials(self) -> None:
        if not self.config_path:
            return
        path = Path(self.config_path)
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        target = self._select_account_for_update(data, label=self.account_label)
        target.update(
            {
                "client_token": self.credentials.client_token,
                "session_id": self.credentials.session_id,
                "project_id": self.project_id,
                "user_id": self.credentials.user_id,
                "email": self.credentials.email,
                "session_token": self.credentials.session_token,
                "session_expires_at": self.credentials.session_expires_at,
            }
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def convex_call(self, kind: str, path: str, args: dict[str, Any]) -> Any:
        if kind not in {"query", "mutation", "action"}:
            raise KaviloConfigError(f"Unsupported Convex function kind: {kind}")
        response = self.session.post(
            f"{self.convex_url}/api/{kind}",
            json={"path": path, "args": args, "format": "json"},
            headers={
                "accept": "application/json",
                "authorization": f"Bearer {self.ensure_session_token()}",
                "content-type": "application/json",
                "origin": self.app_url,
                "user-agent": self.user_agent,
            },
            timeout=self.timeout,
        )
        if response.status_code in {401, 403}:
            response = self.session.post(
                f"{self.convex_url}/api/{kind}",
                json={"path": path, "args": args, "format": "json"},
                headers={
                    "accept": "application/json",
                    "authorization": f"Bearer {self.ensure_session_token(force=True)}",
                    "content-type": "application/json",
                    "origin": self.app_url,
                    "user-agent": self.user_agent,
                },
                timeout=self.timeout,
            )
        if response.status_code >= 400:
            raise KaviloAPIError(
                f"Convex {kind} failed: HTTP {response.status_code}: "
                f"{self._response_excerpt(response)}"
            )
        data = self._json_response(response)
        if isinstance(data, dict) and data.get("status") == "error":
            raise KaviloAPIError(
                str(data.get("errorMessage") or data.get("errorData") or data)
            )
        if isinstance(data, dict) and data.get("status") == "success" and "value" in data:
            return data["value"]
        return data

    def query(self, path: str, args: dict[str, Any]) -> Any:
        return self.convex_call("query", path, args)

    def mutation(self, path: str, args: dict[str, Any]) -> Any:
        return self.convex_call("mutation", path, args)

    def action(self, path: str, args: dict[str, Any]) -> Any:
        return self.convex_call("action", path, args)

    def ensure_welcome_credits(self, *, referral_code: str | None = None) -> Any:
        args: dict[str, Any] = {}
        normalized = self.normalize_referral_code(referral_code)
        if normalized:
            args["referralCode"] = normalized
        return self.mutation("billing:ensureWelcomeCredits", args)

    def get_referral_program_status(self) -> dict[str, Any]:
        data = self.query("billing:getReferralProgramStatus", {})
        if not isinstance(data, dict):
            raise KaviloAPIError(f"Unexpected referral status response: {data!r}")
        return data

    @staticmethod
    def normalize_referral_code(value: str | None) -> str | None:
        normalized = re.sub(r"[^A-Za-z0-9]", "", str(value or "").strip()).upper()
        return normalized or None

    def upload_reference(
        self,
        path: str | os.PathLike[str],
        *,
        project_id: str | None = None,
    ) -> KaviloAsset:
        file_path = Path(path)
        if not file_path.is_file():
            raise KaviloConfigError(f"Reference image not found: {file_path}")
        resolved_project_id = self._require_project_id(project_id)
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        size = file_path.stat().st_size
        width, height = self._image_dimensions(file_path)
        intent = self.mutation(
            "projects:generateProjectImageReferenceUploadUrl",
            {
                "contentType": content_type,
                "projectId": resolved_project_id,
                "size": size,
            },
        )
        if not isinstance(intent, dict) or not intent.get("uploadUrl"):
            raise KaviloAPIError(f"Unexpected upload intent response: {intent!r}")
        with file_path.open("rb") as handle:
            upload_response = self.session.post(
                intent["uploadUrl"],
                data=handle,
                headers={
                    "content-type": content_type,
                    "origin": self.app_url,
                    "user-agent": self.user_agent,
                },
                timeout=max(self.timeout, 120),
            )
        if upload_response.status_code >= 400:
            raise KaviloAPIError(
                f"Convex storage upload failed: HTTP {upload_response.status_code}: "
                f"{self._response_excerpt(upload_response)}"
            )
        upload_data = self._json_response(upload_response)
        storage_id = (
            upload_data.get("storageId") if isinstance(upload_data, dict) else None
        )
        if not storage_id:
            raise KaviloAPIError(f"Upload response has no storageId: {upload_data!r}")
        raw = self.mutation(
            "projects:createProjectImageReferenceAsset",
            {
                "contentType": content_type,
                "fileName": file_path.name,
                "height": height,
                "projectId": resolved_project_id,
                "size": size,
                "storageId": storage_id,
                "uploadIntentId": intent["uploadIntentId"],
                "width": width,
            },
        )
        initial_asset = self._asset_from_raw(raw)

        # Wait for the reference asset content moderation/review to complete (usually ~10-15s)
        import time
        start_time = time.time()
        poll_interval = 2.0
        timeout = 90.0
        target_asset_id = initial_asset.asset_id

        while time.time() - start_time < timeout:
            assets = self.query(
                "projects:listProjectImageReferenceAssets",
                {"projectId": resolved_project_id}
            )
            for asset_item in assets if isinstance(assets, list) else []:
                if isinstance(asset_item, dict) and asset_item.get("assetId") == target_asset_id:
                    if asset_item.get("reviewAssetReady") is True:
                        return self._asset_from_raw(asset_item)
                    if asset_item.get("reviewStatus") == "failed" or asset_item.get("reviewErrorMessage"):
                        raise KaviloAPIError(
                            f"Reference asset content moderation failed: {asset_item.get('reviewErrorMessage') or 'Violated safety rules'}"
                        )
                    break
            time.sleep(poll_interval)

        raise KaviloAPIError(
            f"Timeout waiting for reference asset review of {target_asset_id}"
        )

    def create_image_generation(
        self,
        prompt: str,
        *,
        project_id: str | None = None,
        reference_asset_ids: Iterable[str] = (),
        aspect_ratio: str = "1:1",
        quality: str = "medium",
        resolution: str = "2k",
        output_format: str = "png",
        count: int = 1,
    ) -> list[str]:
        self._validate_generation_options(
            quality=quality,
            resolution=resolution,
            output_format=output_format,
            count=count,
        )
        result = self.action(
            "projects:createImageGenerationFromParams",
            {
                "aspectRatio": aspect_ratio,
                "count": count,
                "model": "gpt-image-2",
                "outputFormat": "jpeg" if output_format == "jpg" else output_format,
                "projectId": self._require_project_id(project_id),
                "prompt": prompt,
                "quality": quality,
                "referenceAssets": list(reference_asset_ids),
                "resolution": resolution,
            },
        )
        if not isinstance(result, list) or not all(isinstance(item, str) for item in result):
            raise KaviloAPIError(f"Unexpected generation response: {result!r}")
        return result

    def generate_images(
        self,
        prompt: str,
        *,
        project_id: str | None = None,
        reference_paths: Iterable[str | os.PathLike[str]] = (),
        reference_asset_ids: Iterable[str] = (),
        aspect_ratio: str = "1:1",
        quality: str = "medium",
        resolution: str = "2k",
        output_format: str = "png",
        num: int = 1,
        wait: bool = True,
        independent_requests: bool = True,
    ) -> KaviloBatch:
        asset_ids = list(reference_asset_ids)
        for path in reference_paths:
            asset_ids.append(self.upload_reference(path, project_id=project_id).asset_id)
        generation_ids: list[str] = []
        if independent_requests:
            for _ in range(num):
                generation_ids.extend(
                    self.create_image_generation(
                        prompt,
                        project_id=project_id,
                        reference_asset_ids=asset_ids,
                        aspect_ratio=aspect_ratio,
                        quality=quality,
                        resolution=resolution,
                        output_format=output_format,
                        count=1,
                    )
                )
        else:
            generation_ids = self.create_image_generation(
                prompt,
                project_id=project_id,
                reference_asset_ids=asset_ids,
                aspect_ratio=aspect_ratio,
                quality=quality,
                resolution=resolution,
                output_format=output_format,
                count=num,
            )
        if not wait:
            return KaviloBatch(
                [KaviloGeneration(generation_id=item, status="pending") for item in generation_ids]
            )
        return self.wait_for_generations(generation_ids)

    def list_recent_generations(
        self,
        *,
        generation_type: str = "image",
        cursor: str | None = None,
        num_items: int = 36,
        page_id: int = 1,
    ) -> dict[str, Any]:
        data = self.query(
            "projects:listRecentGenerationItemsPage",
            {
                "paginationOpts": {
                    "cursor": cursor,
                    "id": page_id,
                    "numItems": num_items,
                },
                "type": generation_type,
            },
        )
        if not isinstance(data, dict):
            raise KaviloAPIError(f"Unexpected generation list response: {data!r}")
        return data

    def discover_project_id(self, *, persist: bool = True) -> str:
        try:
            page = self.list_recent_generations(num_items=36)
            for raw in page.get("page") or []:
                if isinstance(raw, dict) and raw.get("projectId"):
                    self.project_id = str(raw["projectId"])
                    if persist and self.config_path:
                        self.persist_credentials()
                    return self.project_id
        except Exception:
            pass

        try:
            project_id = self.mutation("projects:getOrCreateQuickCreateProject", {"locale": "zh"})
            if isinstance(project_id, str) and project_id:
                self.project_id = project_id
                if persist and self.config_path:
                    self.persist_credentials()
                return project_id
        except Exception as exc:
            raise KaviloConfigError(
                f"Could not discover or create project_id: {exc}"
            ) from exc

        raise KaviloConfigError(
            "Could not discover project_id from recent generations; provide it explicitly"
        )

    def get_generations(
        self,
        generation_ids: Iterable[str],
        *,
        max_pages: int = 5,
        page_size: int = 36,
    ) -> dict[str, KaviloGeneration]:
        wanted = set(generation_ids)
        found: dict[str, KaviloGeneration] = {}
        cursor: str | None = None
        for page_id in range(1, max_pages + 1):
            page = self.list_recent_generations(
                cursor=cursor,
                num_items=page_size,
                page_id=page_id,
            )
            for raw in page.get("page") or []:
                if not isinstance(raw, dict):
                    continue
                generation_id = str(raw.get("_id") or raw.get("id") or "")
                if generation_id in wanted:
                    found[generation_id] = self._generation_from_raw(raw)
            if wanted <= found.keys() or page.get("isDone"):
                break
            cursor = page.get("continueCursor")
            if not cursor:
                break
        return found

    def wait_for_generations(
        self,
        generation_ids: Iterable[str],
        *,
        timeout: int | None = None,
        poll_interval: float | None = None,
        raise_on_all_failed: bool = True,
    ) -> KaviloBatch:
        ids = list(dict.fromkeys(generation_ids))
        deadline = time.monotonic() + (timeout or self.generation_timeout)
        interval = self.poll_interval if poll_interval is None else poll_interval
        latest: dict[str, KaviloGeneration] = {}
        while True:
            latest.update(self.get_generations(ids))
            if all(item in latest and latest[item].is_terminal for item in ids):
                batch = KaviloBatch([latest[item] for item in ids])
                if batch.status == "FAILED" and raise_on_all_failed:
                    raise KaviloGenerationFailedError(ids, batch.errors())
                return batch
            if time.monotonic() >= deadline:
                raise KaviloTimeoutError(
                    f"Kavilo generations timed out: {', '.join(ids)}"
                )
            time.sleep(interval)

    def download_results(
        self,
        batch: KaviloBatch,
        output_dir: str | os.PathLike[str],
        *,
        deduplicate: bool = True,
    ) -> list[Path]:
        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        hashes: set[str] = set()
        for generation in batch.results():
            response = self.session.get(
                generation.output_url,
                headers={"user-agent": self.user_agent},
                timeout=max(self.timeout, 120),
            )
            if response.status_code >= 400:
                raise KaviloAPIError(
                    f"Generation download failed: HTTP {response.status_code}: "
                    f"{self._response_excerpt(response)}"
                )
            digest = hashlib.sha256(response.content).hexdigest()
            if deduplicate and digest in hashes:
                continue
            hashes.add(digest)
            suffix = self._url_suffix(generation.output_url, default=".png")
            destination = directory / f"kavilo_{generation.generation_id}{suffix}"
            destination.write_bytes(response.content)
            saved.append(destination)
        return saved

    def _require_project_id(self, project_id: str | None) -> str:
        value = project_id or self.project_id
        if not value:
            value = self.discover_project_id()
        return value

    @staticmethod
    def _validate_generation_options(
        *,
        quality: str,
        resolution: str,
        output_format: str,
        count: int,
    ) -> None:
        if quality not in VALID_QUALITIES:
            raise KaviloConfigError("quality must be medium or high")
        if resolution not in VALID_RESOLUTIONS:
            raise KaviloConfigError("resolution must be 2k or 4k")
        if output_format not in VALID_OUTPUT_FORMATS:
            raise KaviloConfigError("output_format must be png, jpeg, jpg, or webp")
        if count < 1:
            raise KaviloConfigError("count must be at least 1")

    @staticmethod
    def _asset_from_raw(raw: Any) -> KaviloAsset:
        if not isinstance(raw, dict):
            raise KaviloAPIError(f"Unexpected asset response: {raw!r}")
        asset_id = raw.get("assetId")
        if not asset_id:
            raise KaviloAPIError(f"Asset response has no assetId: {raw!r}")
        return KaviloAsset(
            asset_id=str(asset_id),
            url=str(raw.get("url") or ""),
            file_name=str(raw.get("fileName") or raw.get("title") or ""),
            content_type=str(raw.get("contentType") or ""),
            size=int(raw.get("size") or 0),
            width=int(raw.get("width") or 0),
            height=int(raw.get("height") or 0),
            review_status=raw.get("reviewStatus"),
            raw=raw,
        )

    @staticmethod
    def _generation_from_raw(raw: dict[str, Any]) -> KaviloGeneration:
        return KaviloGeneration(
            generation_id=str(raw.get("_id") or raw.get("id") or ""),
            status=str(raw.get("status") or raw.get("taskStage") or "pending"),
            task_stage=raw.get("taskStage"),
            project_id=raw.get("projectId"),
            prompt=raw.get("prompt"),
            model_label=raw.get("modelLabel"),
            output_url=raw.get("outputUrl"),
            thumbnail_url=raw.get("thumbnailUrl"),
            error_message=raw.get("errorMessage") or raw.get("safeErrorMessage"),
            credit_cost=KaviloClient._to_float(raw.get("creditCost")),
            credit_charged_at=KaviloClient._to_float(raw.get("creditChargedAt")),
            credit_refunded_at=KaviloClient._to_float(raw.get("creditRefundedAt")),
            created_at=KaviloClient._to_float(raw.get("createdAt")),
            completed_at=KaviloClient._to_float(raw.get("completedAt")),
            failed_at=KaviloClient._to_float(raw.get("failedAt")),
            provider_params=raw.get("providerParams") or {},
            reference_assets=raw.get("referenceAssets") or [],
            raw=raw,
        )

    def _credentials_changed(self) -> None:
        if self.credential_callback:
            self.credential_callback(self.credentials)
        if self.config_path:
            self.persist_credentials()

    @staticmethod
    def _select_account(data: dict[str, Any], *, label: str | None) -> dict[str, Any]:
        accounts = data.get("accounts")
        if not isinstance(accounts, list):
            return data
        if label is None:
            for account in accounts:
                if isinstance(account, dict) and account.get("enabled", True):
                    return account
            raise KaviloConfigError("No enabled Kavilo account in config")
        for account in accounts:
            if isinstance(account, dict) and KaviloClient._account_matches_selector(account, label):
                return account
        raise KaviloConfigError(f"Kavilo account label not found: {label}")

    @staticmethod
    def _select_account_for_update(data: dict[str, Any], *, label: str | None) -> dict[str, Any]:
        accounts = data.get("accounts")
        if not isinstance(accounts, list):
            if label is not None:
                account = {"label": label, "enabled": True}
                data["accounts"] = [account]
                return account
            return data
        if label is None:
            for account in accounts:
                if isinstance(account, dict) and account.get("enabled", True):
                    return account
            account: dict[str, Any] = {"enabled": True}
            accounts.append(account)
            return account
        for account in accounts:
            if isinstance(account, dict) and KaviloClient._account_matches_selector(account, label):
                return account
        account = {"label": label, "enabled": True}
        accounts.append(account)
        return account

    @staticmethod
    def _account_matches_selector(account: dict[str, Any], selector: str | None) -> bool:
        value = str(selector or "").strip()
        if not value:
            return False
        keys = {
            str(account.get("label") or ""),
            str(account.get("email") or ""),
            str(account.get("user_id") or ""),
            str(account.get("session_id") or ""),
            str(account.get("client_token") or account.get("__client") or ""),
        }
        return value in keys

    @staticmethod
    def _find_token(data: Any) -> str | None:
        if isinstance(data, str) and data.count(".") == 2:
            return data
        if isinstance(data, dict):
            for key in ("jwt", "token", "session_token", "__session"):
                value = data.get(key)
                if isinstance(value, str) and value.count(".") == 2:
                    return value
            for value in data.values():
                token = KaviloClient._find_token(value)
                if token:
                    return token
        if isinstance(data, list):
            for value in data:
                token = KaviloClient._find_token(value)
                if token:
                    return token
        return None

    @staticmethod
    def _find_email(data: Any) -> str | None:
        if isinstance(data, dict):
            email = data.get("email") or data.get("email_address")
            if isinstance(email, str) and "@" in email:
                return email
            identifier = data.get("identifier")
            if isinstance(identifier, str) and "@" in identifier:
                return identifier
            for value in data.values():
                found = KaviloClient._find_email(value)
                if found:
                    return found
        if isinstance(data, list):
            for value in data:
                found = KaviloClient._find_email(value)
                if found:
                    return found
        return None

    @staticmethod
    def _rotated_client_token(response: requests.Response) -> str | None:
        value = response.cookies.get("__client")
        if value:
            return value
        import re

        header = response.headers.get("set-cookie", "")
        match = re.search(r"(?:^|,\s*)__client=([^;]+)", header)
        return match.group(1) if match else None

    @staticmethod
    def _jwt_payload(token: str) -> dict[str, Any]:
        try:
            encoded = token.split(".")[1]
            encoded += "=" * ((4 - len(encoded) % 4) % 4)
            return json.loads(base64.urlsafe_b64decode(encoded))
        except (IndexError, ValueError, json.JSONDecodeError) as exc:
            raise KaviloAuthError("Clerk returned an invalid JWT") from exc

    @staticmethod
    def _image_dimensions(path: Path) -> tuple[int, int]:
        with path.open("rb") as handle:
            header = handle.read(24)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24:
                return struct.unpack(">II", header[16:24])
            if header[:2] != b"\xff\xd8":
                raise KaviloConfigError(f"Unsupported image format: {path.name}")
            handle.seek(2)
            while True:
                marker_start = handle.read(1)
                if not marker_start:
                    break
                if marker_start != b"\xff":
                    continue
                marker = handle.read(1)
                while marker == b"\xff":
                    marker = handle.read(1)
                if marker in {b"\xd8", b"\xd9"}:
                    continue
                length_raw = handle.read(2)
                if len(length_raw) != 2:
                    break
                length = struct.unpack(">H", length_raw)[0]
                if marker and marker[0] in {
                    0xC0,
                    0xC1,
                    0xC2,
                    0xC3,
                    0xC5,
                    0xC6,
                    0xC7,
                    0xC9,
                    0xCA,
                    0xCB,
                    0xCD,
                    0xCE,
                    0xCF,
                }:
                    data = handle.read(5)
                    if len(data) == 5:
                        height, width = struct.unpack(">HH", data[1:5])
                        return width, height
                    break
                handle.seek(max(length - 2, 0), 1)
        raise KaviloConfigError(f"Could not read image dimensions: {path.name}")

    @staticmethod
    def _json_response(response: requests.Response, *, auth: bool = False) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            error_type = KaviloAuthError if auth else KaviloAPIError
            raise error_type(f"Expected JSON response: {response.text[:300]}") from exc

    @staticmethod
    def _response_excerpt(response: requests.Response, limit: int = 500) -> str:
        try:
            text = response.text
        except Exception:
            return "<unreadable response>"
        return text[:limit].replace("\n", " ")

    @staticmethod
    def _url_suffix(url: str | None, *, default: str) -> str:
        if not url:
            return default
        suffix = Path(url.split("?", 1)[0]).suffix.lower()
        return suffix if suffix in {".png", ".jpg", ".jpeg", ".webp"} else default

    @staticmethod
    def _to_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
