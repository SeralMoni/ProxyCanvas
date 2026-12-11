from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import struct
import time
import uuid
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .exceptions import (
    OiiOiiAPIError,
    OiiOiiAuthError,
    OiiOiiConfigError,
    OiiOiiGenerationFailedError,
    OiiOiiTimeoutError,
)
from .models import OiiOiiAsset, OiiOiiCredentials, OiiOiiGenerationResult, OiiOiiPoints, OiiOiiTask


DEFAULT_API_URL = "https://api.oiioii.ai"
DEFAULT_APP_URL = "https://www.oiioii.ai"
DEFAULT_AUTH_URL = "https://spb.oiioii.ai/auth/v1"
DEFAULT_CONFIG_PATH = str(Path(__file__).resolve().parents[2] / "config" / "oiioii_accounts.json")
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0"
)
DEFAULT_MCP_METHOD = "generate_image_gpt_image2"
VALID_RESOLUTIONS = {"1K", "2K", "4K"}


class OiiOiiClient:
    def __init__(
        self,
        *,
        access_token: str,
        refresh_token: str | None = None,
        expires_at: int | None = None,
        user_id: str | None = None,
        email: str | None = None,
        nickname: str | None = None,
        anon_key: str | None = None,
        api_url: str = DEFAULT_API_URL,
        app_url: str = DEFAULT_APP_URL,
        auth_url: str = DEFAULT_AUTH_URL,
        timeout: int = 60,
        generation_timeout: int = 1200,
        poll_interval: float = 3,
        token_leeway_seconds: int = 300,
        retry_total: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
        config_path: str | os.PathLike[str] | None = None,
        account_label: str | None = None,
    ):
        if not access_token:
            raise OiiOiiConfigError("access_token is required")
        payload = self._jwt_payload(access_token)
        self.credentials = OiiOiiCredentials(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=self._to_int(expires_at) or self._to_int(payload.get("exp")),
            user_id=user_id or payload.get("sub"),
            email=email or payload.get("email"),
            nickname=nickname or self._metadata_nickname(payload),
        )
        self.anon_key = anon_key
        self.api_url = api_url.rstrip("/")
        self.app_url = app_url.rstrip("/")
        self.auth_url = auth_url.rstrip("/")
        self.timeout = timeout
        self.generation_timeout = generation_timeout
        self.poll_interval = poll_interval
        self.token_leeway_seconds = token_leeway_seconds
        self.user_agent = user_agent
        self.config_path = str(Path(config_path).resolve()) if config_path else None
        self.account_label = account_label
        self.session = session or requests.Session()

        retry_kwargs = {
            "total": retry_total,
            "backoff_factor": 1,
            "status_forcelist": (500, 502, 503, 504),
        }
        try:
            retries = Retry(**retry_kwargs, allowed_methods=("GET", "POST"))
        except TypeError:
            retries = Retry(**retry_kwargs, method_whitelist=("GET", "POST"))
        self.session.mount("https://", HTTPAdapter(max_retries=retries))

    @classmethod
    def from_env(cls, **kwargs: Any) -> "OiiOiiClient":
        return cls(
            access_token=kwargs.pop("access_token", os.getenv("OIIOII_ACCESS_TOKEN") or ""),
            refresh_token=kwargs.pop("refresh_token", os.getenv("OIIOII_REFRESH_TOKEN") or None),
            expires_at=kwargs.pop("expires_at", os.getenv("OIIOII_EXPIRES_AT") or None),
            anon_key=kwargs.pop("anon_key", os.getenv("OIIOII_ANON_KEY") or None),
            **kwargs,
        )

    @classmethod
    def from_config(
        cls,
        path: str | os.PathLike[str] = DEFAULT_CONFIG_PATH,
        *,
        label: str | None = None,
        **kwargs: Any,
    ) -> "OiiOiiClient":
        config_path = Path(path).resolve()
        if not config_path.exists():
            raise OiiOiiConfigError(f"OiiOii config not found: {config_path}")
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        account = cls._select_account(data, label=label)
        merged = {**data, **account, **kwargs}
        return cls(
            access_token=merged.get("access_token") or "",
            refresh_token=merged.get("refresh_token"),
            expires_at=merged.get("expires_at"),
            user_id=merged.get("user_id"),
            email=merged.get("email"),
            nickname=merged.get("nickname"),
            anon_key=merged.get("anon_key"),
            api_url=merged.get("api_url", DEFAULT_API_URL),
            app_url=merged.get("app_url", DEFAULT_APP_URL),
            auth_url=merged.get("auth_url", DEFAULT_AUTH_URL),
            timeout=int(merged.get("timeout", 60)),
            generation_timeout=int(merged.get("generation_timeout", 1200)),
            poll_interval=float(merged.get("poll_interval", 3)),
            token_leeway_seconds=int(merged.get("token_leeway_seconds", 300)),
            retry_total=int(merged.get("retry_total", 3)),
            user_agent=merged.get("user_agent", DEFAULT_USER_AGENT),
            session=merged.get("session"),
            config_path=config_path,
            account_label=label or account.get("label"),
        )

    @classmethod
    def from_local_storage(
        cls,
        value: str | dict[str, Any],
        *,
        anon_key: str | None = None,
        **kwargs: Any,
    ) -> "OiiOiiClient":
        parsed = cls.parse_local_storage(value)
        if anon_key:
            parsed["anon_key"] = anon_key
        return cls(**parsed, **kwargs)

    @classmethod
    def from_curl_capture(cls, text_or_path: str | os.PathLike[str], **kwargs: Any) -> "OiiOiiClient":
        text = cls._text_or_file(text_or_path)
        parsed = cls.parse_curl_capture(text)
        return cls(**parsed, **kwargs)

    @staticmethod
    def parse_local_storage(value: str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(value, str):
            data = json.loads(value)
        else:
            data = value
        if isinstance(data, list):
            selected: Any = None
            for item in data:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    if "sb-spb-auth-token" in str(item[0]):
                        selected = item[1]
                        break
                elif isinstance(item, dict) and "sb-spb-auth-token" in str(item.get("key") or item.get("name")):
                    selected = item.get("value")
                    break
            if selected is None:
                raise OiiOiiConfigError("LocalStorage dump does not contain sb-spb-auth-token")
            data = selected
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict):
            raise OiiOiiConfigError("LocalStorage value must be a JSON object")
        data = dict(data)
        if "value" in data and isinstance(data["value"], dict):
            data = dict(data["value"])
        if "currentSession" in data and isinstance(data["currentSession"], dict):
            data = dict(data["currentSession"])
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        metadata = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
        parsed = {
            "access_token": data.get("access_token"),
            "refresh_token": data.get("refresh_token"),
            "expires_at": data.get("expires_at"),
            "user_id": user.get("id"),
            "email": user.get("email"),
            "nickname": metadata.get("nickname"),
        }
        if not parsed["access_token"]:
            raise OiiOiiConfigError("LocalStorage value does not contain access_token")
        return {key: item for key, item in parsed.items() if item is not None}

    @staticmethod
    def parse_curl_capture(text: str) -> dict[str, Any]:
        auth_match = re.search(r"-H\s+['\"]authorization:\s*Bearer\s+([^'\"]+)['\"]", text, re.I)
        if not auth_match:
            auth_match = re.search(r"authorization:\s*Bearer\s+([A-Za-z0-9_.-]+)", text, re.I)
        if not auth_match:
            raise OiiOiiConfigError("Capture does not contain Authorization Bearer token")
        return {"access_token": auth_match.group(1)}

    def refresh_access_token(self) -> str:
        if not self.credentials.refresh_token:
            raise OiiOiiAuthError("refresh_token is required to refresh OiiOii access_token")
        if not self.anon_key:
            raise OiiOiiAuthError("anon_key is required to refresh Supabase access_token")
        response = self.session.post(
            f"{self.auth_url}/token?grant_type=refresh_token",
            json={"refresh_token": self.credentials.refresh_token},
            headers={
                "accept": "application/json",
                "apikey": self.anon_key,
                "authorization": f"Bearer {self.anon_key}",
                "content-type": "application/json",
                "user-agent": self.user_agent,
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise OiiOiiAuthError(
                f"OiiOii token refresh failed: HTTP {response.status_code}: "
                f"{self._response_excerpt(response)}"
            )
        data = self._json_response(response)
        access_token = data.get("access_token") if isinstance(data, dict) else None
        if not access_token:
            raise OiiOiiAuthError(f"Refresh response has no access_token: {data!r}")
        self.credentials.access_token = access_token
        self.credentials.refresh_token = data.get("refresh_token") or self.credentials.refresh_token
        self.credentials.expires_at = self._to_int(data.get("expires_at")) or (
            int(time.time()) + self._to_int(data.get("expires_in"), 0)
        )
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        metadata = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
        self.credentials.user_id = user.get("id") or self.credentials.user_id
        self.credentials.email = user.get("email") or self.credentials.email
        self.credentials.nickname = metadata.get("nickname") or self.credentials.nickname
        self.persist_credentials()
        return access_token

    def ensure_access_token(self, *, force: bool = False) -> str:
        if force or self.credentials.is_expiring(leeway_seconds=self.token_leeway_seconds):
            if self.credentials.refresh_token and self.anon_key:
                self.refresh_access_token()
            elif force:
                raise OiiOiiAuthError("Cannot refresh without refresh_token and anon_key")
        return self.credentials.access_token

    def get_points(self) -> OiiOiiPoints:
        data = self.post_json("/points/current_user_points", {"data": {}})
        payload = data.get("data") if isinstance(data, dict) else {}
        summary = payload.get("points_summary") if isinstance(payload.get("points_summary"), dict) else {}
        limited_buckets = payload.get("limited_buckets") if isinstance(payload.get("limited_buckets"), list) else []
        return OiiOiiPoints(
            available_points=self._to_int(summary.get("available_points")),
            frozen_points=self._to_int(summary.get("frozen_points")),
            total_points=self._to_int(summary.get("total_points")),
            available_limited=self._to_int(payload.get("available_limited")),
            available_perm=self._to_int(payload.get("available_perm")),
            has_signed_in_today=payload.get("has_signed_in_today") if isinstance(payload.get("has_signed_in_today"), bool) else None,
            limited_buckets=[item for item in limited_buckets if isinstance(item, dict)],
            raw=payload,
        )

    def query_point_buckets(self, *, limit: int = 50) -> list[dict[str, Any]]:
        data = self.post_json(
            "/points/buckets/query",
            {
                "data": {
                    "excludeType": ["points_purchase", "membership_purchase"],
                    "limit": max(1, int(limit or 50)),
                }
            },
        )
        payload = data.get("data") if isinstance(data, dict) else {}
        buckets = payload.get("buckets") if isinstance(payload, dict) else []
        return [item for item in buckets if isinstance(item, dict)]

    def add_points(self, *, point_type: str = "sign_in") -> dict[str, Any]:
        data = self.post_json("/points/add", {"data": {"type": point_type}})
        payload = data.get("data") if isinstance(data, dict) else {}
        return payload if isinstance(payload, dict) else data

    def claim_daily_sign_in_points(self) -> dict[str, Any]:
        return self.add_points(point_type="sign_in")

    def create_workspace(
        self,
        *,
        language: str = "zh",
        feature_flags: Iterable[str] = ("enable_agent_v5",),
        name: str | None = None,
        rename: bool = True,
        update_localization: bool = True,
    ) -> str:
        payload = {
            "data": {
                "workspaceDocument": {
                    "workspaceFeatureFlags": list(feature_flags),
                    "workspaceLocalizationOptions": {"language": language},
                }
            }
        }
        data = self.post_json("/workspace/create_workspace", payload)
        workspace_id = self._extract_workspace_id(data)
        if not workspace_id:
            raise OiiOiiAPIError(f"create_workspace response has no workspaceId: {data!r}")
        if update_localization:
            self.update_localization_options(workspace_id=workspace_id, language=language)
        if rename and name:
            self.rename_workspace(workspace_id=workspace_id, name=name)
        return workspace_id

    def update_localization_options(self, *, workspace_id: str, language: str = "zh") -> dict[str, Any]:
        return self.post_json(
            "/workspace/update_localization_options",
            {"data": {"workspaceId": workspace_id, "localizationOptions": {"language": language}}},
        )

    def rename_workspace(self, *, workspace_id: str, name: str) -> dict[str, Any]:
        return self.post_json(
            "/workspace/rename_workspace",
            {"data": {"workspaceId": workspace_id, "name": name}},
        )

    def check_user_workspace(self, *, workspace_id: str) -> dict[str, Any]:
        return self.post_json("/workspace/check_user_workspace", {"workspaceId": workspace_id})

    def manage_assets(
        self,
        *,
        workspace_id: str,
        add: list[dict[str, Any]] | None = None,
        update: list[dict[str, Any]] | None = None,
        delete: list[dict[str, Any]] | None = None,
        after_asset_id: str | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"workspaceId": workspace_id, "operationId": operation_id or str(uuid.uuid4())}
        if add:
            data["add"] = add
        if update:
            data["update"] = update
        if delete:
            data["delete"] = delete
        if after_asset_id:
            data["afterAssetId"] = after_asset_id
        return self.post_json("/workspace/manage_assets", {"data": data})

    def add_asset_placeholder(
        self,
        *,
        workspace_id: str,
        asset_id: str | None = None,
        title: str = "",
        status: str = "uploading",
        asset_type: str = "image",
        after_asset_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        resolved_asset_id = asset_id or str(uuid.uuid4())
        item: dict[str, Any] = {
            "assetId": resolved_asset_id,
            "metadata": {"generateType": "user_upload", "title": title, **(metadata or {})},
            "status": status,
            "type": asset_type,
            "uri": "",
        }
        self.manage_assets(workspace_id=workspace_id, add=[item], after_asset_id=after_asset_id)
        return resolved_asset_id

    def add_generation_placeholder(
        self,
        *,
        workspace_id: str,
        asset_id: str | None = None,
        aspect_ratio: str = "1:1",
        after_asset_id: str | None = None,
    ) -> str:
        resolved_asset_id = asset_id or str(uuid.uuid4())
        item: dict[str, Any] = {
            "assetId": resolved_asset_id,
            "metadata": {"aspectRatio": aspect_ratio, "ratio": aspect_ratio},
            "status": "empty",
            "type": "image",
            "uri": "",
        }
        self.manage_assets(workspace_id=workspace_id, add=[item], after_asset_id=after_asset_id)
        return resolved_asset_id

    def update_asset_uri(
        self,
        *,
        workspace_id: str,
        asset_id: str,
        uri: str,
        title: str = "",
        asset_type: str = "image",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        item = {
            "assetId": asset_id,
            "metadata": {
                "generateType": "user_upload",
                "title": title,
                "userUpload": "1",
                **(metadata or {}),
            },
            "status": None,
            "type": asset_type,
            "uri": uri,
        }
        return self.manage_assets(workspace_id=workspace_id, update=[item])

    def check_upload_file(
        self,
        *,
        content_md5: str,
        file_name: str,
        file_size: int,
        file_type: str,
    ) -> dict[str, Any]:
        return self.post_json(
            "/res/check_upload_file",
            {
                "contentMd5": content_md5,
                "fileName": file_name,
                "fileSize": file_size,
                "fileType": file_type,
            },
        )

    def upload_file_blob(self, *, file_bytes: bytes, file_name: str, file_type: str) -> dict[str, Any]:
        return self.post_json(
            "/res/upload_file",
            {
                "fileBlob": base64.b64encode(file_bytes).decode("ascii"),
                "fileName": file_name,
                "fileType": file_type,
            },
            timeout=max(self.timeout, 180),
        )

    def upload_image(
        self,
        path: str | os.PathLike[str],
        *,
        workspace_id: str,
        asset_id: str | None = None,
        after_asset_id: str | None = None,
        title: str | None = None,
    ) -> OiiOiiAsset:
        file_path = Path(path)
        if not file_path.is_file():
            raise OiiOiiConfigError(f"Image file not found: {file_path}")
        file_bytes = file_path.read_bytes()
        file_type = self._file_type(file_path)
        file_name = file_path.name
        resolved_title = title or file_path.stem
        resolved_asset_id = self.add_asset_placeholder(
            workspace_id=workspace_id,
            asset_id=asset_id,
            title=resolved_title,
            after_asset_id=after_asset_id,
        )
        md5 = hashlib.md5(file_bytes).hexdigest()
        check_data = self.check_upload_file(
            content_md5=md5,
            file_name=file_name,
            file_size=len(file_bytes),
            file_type=file_type,
        )
        payload = check_data.get("data") if isinstance(check_data, dict) else {}
        uri = payload.get("uri") if isinstance(payload, dict) else None
        if not payload.get("exists"):
            upload_data = self.upload_file_blob(
                file_bytes=file_bytes,
                file_name=file_name,
                file_type=file_type,
            )
            upload_payload = upload_data.get("data") if isinstance(upload_data, dict) else {}
            uri = upload_payload.get("uri") or uri
        if not uri:
            raise OiiOiiAPIError(f"Upload response has no uri: check={check_data!r}")
        width, height = self._image_dimensions(file_path)
        metadata: dict[str, Any] = {}
        if width and height:
            metadata["aspectRatio"] = f"{width}:{height}"
        self.update_asset_uri(
            workspace_id=workspace_id,
            asset_id=resolved_asset_id,
            uri=uri,
            title=resolved_title,
            metadata=metadata,
        )
        return OiiOiiAsset(
            asset_id=resolved_asset_id,
            uri=uri,
            metadata={"title": resolved_title, **metadata},
            raw={"check": check_data},
        )

    def submit_image_generation(
        self,
        *,
        workspace_id: str,
        prompt: str,
        asset_id: str | None = None,
        after_asset_id: str | None = None,
        aspect_ratio: str = "1:1",
        resolution: str = "2K",
        reference_images: Iterable[str] = (),
        image_uri: str = "",
        style_uri: str = "",
        model: str = DEFAULT_MCP_METHOD,
        mcp_method_name: str = DEFAULT_MCP_METHOD,
        num: int = 1,
    ) -> dict[str, Any]:
        resolution = self._normalize_resolution(resolution)
        _ = num
        resolved_asset_id = asset_id or str(uuid.uuid4())
        references = [str(item) for item in reference_images if item]
        bindings = [
            {"index": index, "kind": "image", "label": f"Image_{index}", "uri": uri}
            for index, uri in enumerate(references, start=1)
        ]
        payload: dict[str, Any] = {
            "workspaceId": workspace_id,
            "assetId": resolved_asset_id,
            "aspectRatio": aspect_ratio,
            "imageUri": image_uri,
            "mcpMethodName": mcp_method_name,
            "model": model,
            "prompt": prompt,
            "resolution": resolution,
            "referenceImages": references,
            "imageRefBindings": bindings,
            "styleUri": style_uri,
        }
        if after_asset_id:
            payload["afterAssetId"] = after_asset_id
        return self.post_json("/media/generate_image_asset/submit", payload)

    def sync_tasks(self, *, workspace_id: str) -> list[OiiOiiTask]:
        data = self.get_json(f"/media/canvas_async_tasks/sync?workspaceId={quote(workspace_id)}")
        tasks = data.get("tasks") if isinstance(data, dict) else []
        return [self._task_from_raw(item) for item in tasks if isinstance(item, dict)]

    def wait_for_task(
        self,
        task_id: str,
        *,
        workspace_id: str,
        timeout: int | None = None,
        poll_interval: float | None = None,
    ) -> OiiOiiTask:
        deadline = time.time() + (timeout or self.generation_timeout)
        interval = poll_interval if poll_interval is not None else self.poll_interval
        last_task: OiiOiiTask | None = None
        while time.time() < deadline:
            for task in self.sync_tasks(workspace_id=workspace_id):
                if task.task_id == task_id:
                    last_task = task
                    if task.is_failed:
                        raise OiiOiiGenerationFailedError(task.task_id, task.error_message)
                    if task.is_success:
                        return task
            time.sleep(interval)
        progress = f" progress={last_task.progress}" if last_task else ""
        raise OiiOiiTimeoutError(f"OiiOii task timed out: {task_id}{progress}")

    def get_workspace(self, *, workspace_id: str) -> dict[str, Any]:
        return self.post_json("/workspace/get_workspace", {"data": {"workspaceId": workspace_id}})

    def find_asset(self, *, workspace_id: str, asset_id: str) -> OiiOiiAsset | None:
        data = self.get_workspace(workspace_id=workspace_id)
        workspace = data.get("data", {}).get("workspaceDocument", {}) if isinstance(data, dict) else {}
        assets = workspace.get("assetList") if isinstance(workspace, dict) else []
        for item in assets if isinstance(assets, list) else []:
            if isinstance(item, dict) and item.get("assetId") == asset_id:
                return self._asset_from_raw(item)
        return None

    def get_image_record(self, uri: str) -> dict[str, Any]:
        return self.get_json(f"/genai/image-record/by-uri?uri={quote(uri, safe='')}")

    def create_short_token(self) -> str:
        data = self.post_json("/auth/create_short_token", {"data": {}})
        payload = data.get("data") if isinstance(data, dict) else None
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            for key in ("shortToken", "short_token", "token"):
                if payload.get(key):
                    return str(payload[key])
        for key in ("shortToken", "short_token", "token"):
            if isinstance(data, dict) and data.get(key):
                return str(data[key])
        raise OiiOiiAPIError(f"create_short_token response has no token: {data!r}")

    def read_file_url(
        self,
        uri: str,
        *,
        watermark: bool = False,
        output_format: str = "original",
        short_token: str | None = None,
    ) -> str:
        token = short_token or self.create_short_token()
        wm = "1" if watermark else "0"
        return (
            f"{self.api_url}/res/read_file?uri={quote(uri, safe='')}"
            f"&wm={wm}&format={quote(output_format)}&shortToken={quote(token)}"
        )

    def download_file(
        self,
        uri: str,
        output_path: str | os.PathLike[str],
        *,
        watermark: bool = False,
        output_format: str = "original",
        short_token: str | None = None,
    ) -> Path:
        url = self.read_file_url(
            uri,
            watermark=watermark,
            output_format=output_format,
            short_token=short_token,
        )
        response = self.session.get(
            url,
            headers={"user-agent": self.user_agent},
            allow_redirects=True,
            timeout=max(self.timeout, 180),
        )
        if response.status_code >= 400:
            raise OiiOiiAPIError(
                f"download_file failed: HTTP {response.status_code}: {self._response_excerpt(response)}"
            )
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
        return path

    def generate_image(
        self,
        *,
        workspace_id: str,
        prompt: str,
        reference_paths: Iterable[str | os.PathLike[str]] = (),
        reference_uris: Iterable[str] = (),
        aspect_ratio: str = "1:1",
        resolution: str = "2K",
        num: int = 1,
        wait: bool = True,
        download_dir: str | os.PathLike[str] | None = None,
        watermark: bool = False,
    ) -> list[OiiOiiGenerationResult]:
        if num < 1:
            raise OiiOiiConfigError("num must be >= 1")
        references = [str(item) for item in reference_uris if item]
        last_asset_id: str | None = None
        for path in reference_paths:
            asset = self.upload_image(path, workspace_id=workspace_id, after_asset_id=last_asset_id)
            references.append(asset.uri)
            last_asset_id = asset.asset_id

        results: list[OiiOiiGenerationResult] = []
        for _ in range(num):
            asset_id = str(uuid.uuid4())
            submit = self.submit_image_generation(
                workspace_id=workspace_id,
                prompt=prompt,
                asset_id=asset_id,
                after_asset_id=last_asset_id,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                reference_images=references,
            )
            task_id = submit.get("taskId") if isinstance(submit, dict) else None
            if not task_id:
                raise OiiOiiAPIError(f"submit response has no taskId: {submit!r}")
            result = OiiOiiGenerationResult(task_id=task_id, asset_id=asset_id, raw={"submit": submit})
            results.append(result)
            last_asset_id = asset_id
            if wait:
                task = self.wait_for_task(task_id, workspace_id=workspace_id)
                uri = task.output_uri
                if not uri:
                    asset = self.find_asset(workspace_id=workspace_id, asset_id=asset_id)
                    uri = asset.uri if asset else None
                result.uri = uri
                if uri:
                    try:
                        result.image_record = self.get_image_record(uri)
                    except OiiOiiAPIError:
                        result.image_record = None
                    if download_dir:
                        suffix = Path(uri.split("?", 1)[0]).suffix or ".jpg"
                        out = Path(download_dir) / f"{asset_id}{suffix}"
                        result.download_path = str(
                            self.download_file(uri, out, watermark=watermark)
                        )
        return results

    def get_json(self, path: str) -> dict[str, Any]:
        return self._request("GET", path)

    def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", path, json_payload=payload, timeout=timeout)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_payload: dict[str, Any] | None = None,
        timeout: int | None = None,
        refreshed: bool = False,
    ) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        headers = {
            "accept": "*/*",
            "authorization": f"Bearer {self.ensure_access_token()}",
            "content-type": "application/json",
            "origin": self.app_url,
            "referer": f"{self.app_url}/",
            "user-agent": self.user_agent,
            "x-share-token": "",
            "x-sub-account-id": "",
        }
        response = self.session.request(
            method,
            url,
            json=json_payload,
            headers=headers,
            timeout=timeout or self.timeout,
        )
        if response.status_code in {401, 403} and not refreshed and self.credentials.refresh_token and self.anon_key:
            self.refresh_access_token()
            return self._request(
                method,
                path,
                json_payload=json_payload,
                timeout=timeout,
                refreshed=True,
            )
        if response.status_code >= 400:
            raise OiiOiiAPIError(
                f"OiiOii request failed: {method} {path}: HTTP {response.status_code}: "
                f"{self._response_excerpt(response)}"
            )
        data = self._json_response(response)
        if isinstance(data, dict) and data.get("code") not in {None, "SUCCESS"}:
            raise OiiOiiAPIError(f"OiiOii API error: {data!r}")
        if not isinstance(data, dict):
            raise OiiOiiAPIError(f"Unexpected OiiOii response: {data!r}")
        return data

    def persist_credentials(self) -> None:
        if not self.config_path:
            return
        path = Path(self.config_path)
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        target = self._select_account_for_update(data, label=self.account_label)
        target.update(
            {
                "access_token": self.credentials.access_token,
                "refresh_token": self.credentials.refresh_token,
                "expires_at": self.credentials.expires_at,
                "user_id": self.credentials.user_id,
                "email": self.credentials.email,
                "nickname": self.credentials.nickname,
            }
        )
        if self.anon_key:
            target["anon_key"] = self.anon_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def _select_account(data: dict[str, Any], *, label: str | None = None) -> dict[str, Any]:
        accounts = data.get("accounts")
        if isinstance(accounts, list):
            enabled = [item for item in accounts if isinstance(item, dict) and item.get("enabled", True)]
            if label:
                for item in accounts:
                    if not isinstance(item, dict):
                        continue
                    if label in {
                        str(item.get("label") or ""),
                        str(item.get("email") or ""),
                        str(item.get("user_id") or ""),
                    }:
                        return item
                raise OiiOiiConfigError(f"OiiOii account not found: {label}")
            if enabled:
                return enabled[0]
            if accounts and isinstance(accounts[0], dict):
                return accounts[0]
            return {}
        return data

    @staticmethod
    def _select_account_for_update(data: dict[str, Any], *, label: str | None = None) -> dict[str, Any]:
        accounts = data.setdefault("accounts", [])
        if not isinstance(accounts, list):
            data["accounts"] = accounts = []
        if label:
            for item in accounts:
                if not isinstance(item, dict):
                    continue
                if label in {
                    str(item.get("label") or ""),
                    str(item.get("email") or ""),
                    str(item.get("user_id") or ""),
                }:
                    return item
        if accounts and isinstance(accounts[0], dict):
            return accounts[0]
        account: dict[str, Any] = {"label": label or "default", "enabled": True}
        accounts.append(account)
        return account

    @staticmethod
    def _task_from_raw(raw: dict[str, Any]) -> OiiOiiTask:
        payload = raw.get("result_payload") if isinstance(raw.get("result_payload"), dict) else {}
        output_uri = raw.get("output_uri")
        if not output_uri and isinstance(payload, dict):
            output_uri = payload.get("outputUri")
            if not output_uri and isinstance(payload.get("output_uris"), list) and payload["output_uris"]:
                output_uri = payload["output_uris"][0]
        asset_id = payload.get("assetId") if isinstance(payload, dict) else None
        return OiiOiiTask(
            task_id=str(raw.get("task_id") or raw.get("taskId") or ""),
            status=str(raw.get("status") or ""),
            progress=raw.get("progress"),
            output_uri=output_uri,
            asset_id=asset_id,
            error_code=raw.get("error_code"),
            error_message=raw.get("error_message"),
            raw=raw,
        )

    @staticmethod
    def _asset_from_raw(raw: dict[str, Any]) -> OiiOiiAsset:
        return OiiOiiAsset(
            asset_id=str(raw.get("assetId") or ""),
            uri=str(raw.get("uri") or ""),
            type=str(raw.get("type") or "image"),
            status=raw.get("status"),
            hash=raw.get("hash"),
            metadata=raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {},
            raw=raw,
        )

    @staticmethod
    def _json_response(response: requests.Response) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise OiiOiiAPIError(f"Invalid JSON response: {response.text[:500]}") from exc

    @staticmethod
    def _response_excerpt(response: requests.Response, limit: int = 500) -> str:
        text = response.text or ""
        return text[:limit] + ("..." if len(text) > limit else "")

    @staticmethod
    def _jwt_payload(token: str | None) -> dict[str, Any]:
        if not token or token.count(".") != 2:
            return {}
        segment = token.split(".")[1]
        segment += "=" * (-len(segment) % 4)
        try:
            return json.loads(base64.urlsafe_b64decode(segment.encode("ascii")).decode("utf-8"))
        except Exception:
            return {}

    @staticmethod
    def _metadata_nickname(payload: dict[str, Any]) -> str | None:
        metadata = payload.get("user_metadata")
        if isinstance(metadata, dict):
            value = metadata.get("nickname")
            return str(value) if value else None
        return None

    @staticmethod
    def _to_int(value: Any, default: int | None = None) -> int | None:
        if value is None or value == "":
            return default
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _text_or_file(value: str | os.PathLike[str]) -> str:
        text = str(value)
        if "\n" in text or "\r" in text or len(text) > 240:
            return text
        path = Path(text)
        try:
            if path.exists():
                return path.read_text(encoding="utf-8-sig")
        except OSError:
            return text
        return text

    @staticmethod
    def _normalize_resolution(value: str) -> str:
        normalized = str(value or "2K").strip().upper()
        if normalized not in VALID_RESOLUTIONS:
            raise OiiOiiConfigError(f"Unsupported resolution: {value}")
        return normalized

    @classmethod
    def _extract_workspace_id(cls, data: Any) -> str | None:
        if isinstance(data, str):
            return data if cls._looks_like_uuid(data) else None
        if not isinstance(data, dict):
            return None
        for key in ("workspaceId", "workspace_id", "id"):
            value = data.get(key)
            if isinstance(value, str) and cls._looks_like_uuid(value):
                return value
        payload = data.get("data")
        if payload is not data:
            found = cls._extract_workspace_id(payload)
            if found:
                return found
        workspace = data.get("workspace")
        if workspace is not data:
            found = cls._extract_workspace_id(workspace)
            if found:
                return found
        document = data.get("workspaceDocument")
        if document is not data:
            found = cls._extract_workspace_id(document)
            if found:
                return found
        return None

    @staticmethod
    def _looks_like_uuid(value: str) -> bool:
        return bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value))

    @staticmethod
    def _file_type(path: Path) -> str:
        suffix = path.suffix.lower().lstrip(".")
        if suffix in {"jpg", "jpeg"}:
            return "jpg"
        if suffix in {"png", "webp", "gif"}:
            return suffix
        guessed = mimetypes.guess_type(path.name)[0] or ""
        return guessed.split("/", 1)[1] if "/" in guessed else "bin"

    @staticmethod
    def _image_dimensions(path: Path) -> tuple[int | None, int | None]:
        data = path.read_bytes()
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
        if data[:3] == b"\xff\xd8":
            index = 2
            while index + 9 < len(data):
                if data[index] != 0xFF:
                    index += 1
                    continue
                marker = data[index + 1]
                index += 2
                if marker in {0xD8, 0xD9}:
                    continue
                if index + 2 > len(data):
                    break
                size = struct.unpack(">H", data[index:index + 2])[0]
                if marker in set(range(0xC0, 0xC4)) | set(range(0xC5, 0xC8)) | set(range(0xC9, 0xCC)) | {0xCD, 0xCE, 0xCF}:
                    if index + 7 < len(data):
                        return struct.unpack(">HH", data[index + 3:index + 7])[::-1]
                index += size
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            if data[12:16] == b"VP8X" and len(data) >= 30:
                width = 1 + int.from_bytes(data[24:27], "little")
                height = 1 + int.from_bytes(data[27:30], "little")
                return width, height
            if data[12:16] == b"VP8 " and len(data) >= 30:
                width, height = struct.unpack("<HH", data[26:30])
                return width & 0x3FFF, height & 0x3FFF
            if data[12:16] == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return width, height
        return None, None
