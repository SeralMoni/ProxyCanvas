from __future__ import annotations

import json
import mimetypes
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .exceptions import (
    WeavyAPIError,
    WeavyAuthError,
    WeavyBatchFailedError,
    WeavyConfigError,
    WeavyTimeoutError,
)
from .models import (
    WeavyAsset,
    WeavyBatch,
    WeavyCredentials,
    WeavyNodeRun,
    WeavyRecipe,
    WeavyRecipeRun,
)


DEFAULT_API_URL = "https://api.weavy.ai"
DEFAULT_APP_URL = "https://app.weavy.ai"
DEFAULT_FIREBASE_API_KEY = os.environ.get("WEAVY_FIREBASE_API_KEY", "")
DEFAULT_APP_VERSION = "4.1.557"
DEFAULT_CONFIG_PATH = str(Path(__file__).resolve().parents[2] / "config" / "weavy_config.json")
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0"
)
FIREBASE_DB_NAME = "firebaseLocalStorageDb"
FIREBASE_STORE_NAME = "firebaseLocalStorage"
FIREBASE_KEY_PREFIX = "firebase:authUser:"


class WeavyClient:
    def __init__(
        self,
        *,
        refresh_token: str | None = None,
        id_token: str | None = None,
        expires_at: int | None = None,
        api_key: str = DEFAULT_FIREBASE_API_KEY,
        uid: str | None = None,
        email: str | None = None,
        api_url: str = DEFAULT_API_URL,
        app_url: str = DEFAULT_APP_URL,
        app_version: str = DEFAULT_APP_VERSION,
        timeout: int = 60,
        generation_timeout: int = 1200,
        poll_interval: float = 3,
        token_leeway_seconds: int = 300,
        retry_total: int = 3,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
        config_path: str | os.PathLike[str] | None = None,
        account_label: str | None = None,
        credential_callback: Callable[[WeavyCredentials], None] | None = None,
    ):
        if not refresh_token and not id_token:
            raise WeavyConfigError("refresh_token or id_token is required")

        self.credentials = WeavyCredentials(
            api_key=api_key,
            refresh_token=refresh_token,
            id_token=id_token,
            expires_at=self._to_int(expires_at),
            uid=uid,
            email=email,
        )
        self.api_url = api_url.rstrip("/")
        self.app_url = app_url.rstrip("/")
        self.app_version = app_version
        self.timeout = timeout
        self.generation_timeout = generation_timeout
        self.poll_interval = poll_interval
        self.token_leeway_seconds = token_leeway_seconds
        self.user_agent = user_agent
        self.config_path = str(Path(config_path).resolve()) if config_path else None
        self.account_label = account_label
        self.credential_callback = credential_callback
        self.session = session or requests.Session()

        retry_kwargs = {
            "total": retry_total,
            "backoff_factor": 1,
            "status_forcelist": (500, 502, 503, 504),
        }
        try:
            retries = Retry(**retry_kwargs, allowed_methods=("GET", "POST", "PUT"))
        except TypeError:
            retries = Retry(**retry_kwargs, method_whitelist=("GET", "POST", "PUT"))
        self.session.mount("https://", HTTPAdapter(max_retries=retries))

    @classmethod
    def from_env(cls, **kwargs: Any) -> "WeavyClient":
        return cls(
            refresh_token=kwargs.pop("refresh_token", os.getenv("WEAVY_REFRESH_TOKEN") or None),
            id_token=kwargs.pop("id_token", os.getenv("WEAVY_ID_TOKEN") or None),
            expires_at=kwargs.pop("expires_at", os.getenv("WEAVY_EXPIRES_AT") or None),
            api_key=kwargs.pop("api_key", os.getenv("WEAVY_FIREBASE_API_KEY", DEFAULT_FIREBASE_API_KEY)),
            uid=kwargs.pop("uid", os.getenv("WEAVY_UID") or None),
            email=kwargs.pop("email", os.getenv("WEAVY_EMAIL") or None),
            **kwargs,
        )

    @classmethod
    def from_config(
        cls,
        path: str | os.PathLike[str] = DEFAULT_CONFIG_PATH,
        *,
        label: str | None = None,
        **kwargs: Any,
    ) -> "WeavyClient":
        config_path = Path(path).resolve()
        if not config_path.exists():
            raise WeavyConfigError(f"Weavy config not found: {config_path}")
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        account = cls._select_account(data, label=label)
        merged = {**data, **account, **kwargs}
        return cls(
            refresh_token=merged.get("refresh_token"),
            id_token=merged.get("id_token") or merged.get("access_token"),
            expires_at=merged.get("expires_at") or merged.get("expiration_time"),
            api_key=merged.get("api_key", DEFAULT_FIREBASE_API_KEY),
            uid=merged.get("uid"),
            email=merged.get("email"),
            api_url=merged.get("api_url", DEFAULT_API_URL),
            app_url=merged.get("app_url", DEFAULT_APP_URL),
            app_version=merged.get("app_version", DEFAULT_APP_VERSION),
            timeout=int(merged.get("timeout", 60)),
            generation_timeout=int(merged.get("generation_timeout", 1200)),
            poll_interval=float(merged.get("poll_interval", 3)),
            token_leeway_seconds=int(merged.get("token_leeway_seconds", 300)),
            retry_total=int(merged.get("retry_total", 3)),
            user_agent=merged.get("user_agent", DEFAULT_USER_AGENT),
            session=merged.get("session"),
            config_path=config_path,
            account_label=label or account.get("label"),
            credential_callback=merged.get("credential_callback"),
        )

    @classmethod
    def from_indexeddb(
        cls,
        *,
        user_data_dir: str | os.PathLike[str] | None = None,
        browser_channel: str | None = None,
        headless: bool = False,
        timeout_ms: int = 30000,
        config_path: str | os.PathLike[str] | None = None,
        account_label: str | None = None,
        **kwargs: Any,
    ) -> "WeavyClient":
        credentials = cls.read_credentials_from_indexeddb(
            user_data_dir=user_data_dir,
            browser_channel=browser_channel,
            headless=headless,
            timeout_ms=timeout_ms,
        )
        return cls(
            refresh_token=credentials.refresh_token,
            id_token=credentials.id_token,
            expires_at=credentials.expires_at,
            api_key=credentials.api_key,
            uid=credentials.uid,
            email=credentials.email,
            config_path=config_path,
            account_label=account_label,
            **kwargs,
        )

    @classmethod
    def read_credentials_from_indexeddb(
        cls,
        *,
        user_data_dir: str | os.PathLike[str] | None = None,
        browser_channel: str | None = None,
        headless: bool = False,
        timeout_ms: int = 30000,
    ) -> WeavyCredentials:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise WeavyConfigError(
                "Playwright is required for IndexedDB import. Install it and its browser runtime first."
            ) from exc

        with sync_playwright() as playwright:
            launch_kwargs: dict[str, Any] = {"headless": headless}
            if browser_channel:
                launch_kwargs["channel"] = browser_channel

            if user_data_dir:
                context = playwright.chromium.launch_persistent_context(
                    str(Path(user_data_dir).expanduser()),
                    **launch_kwargs,
                )
                browser = None
            else:
                browser = playwright.chromium.launch(**launch_kwargs)
                context = browser.new_context()

            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(DEFAULT_APP_URL, wait_until="domcontentloaded", timeout=timeout_ms)
                raw = page.evaluate(
                    """async ({dbName, storeName, keyPrefix}) => {
                        const db = await new Promise((resolve, reject) => {
                            const request = indexedDB.open(dbName);
                            request.onerror = () => reject(request.error);
                            request.onsuccess = () => resolve(request.result);
                        });
                        try {
                            return await new Promise((resolve, reject) => {
                                const transaction = db.transaction(storeName, "readonly");
                                const store = transaction.objectStore(storeName);
                                const request = store.getAll();
                                request.onerror = () => reject(request.error);
                                request.onsuccess = () => {
                                    const rows = request.result || [];
                                    resolve(rows.find(row =>
                                        String(row.fbase_key || row.key || "").startsWith(keyPrefix)
                                    ) || null);
                                };
                            });
                        } finally {
                            db.close();
                        }
                    }""",
                    {
                        "dbName": FIREBASE_DB_NAME,
                        "storeName": FIREBASE_STORE_NAME,
                        "keyPrefix": FIREBASE_KEY_PREFIX,
                    },
                )
            finally:
                context.close()
                if browser:
                    browser.close()

        if not isinstance(raw, dict):
            raise WeavyAuthError("No Weavy Firebase credentials found in IndexedDB")
        value = raw.get("value") if isinstance(raw.get("value"), dict) else raw
        manager = value.get("stsTokenManager") if isinstance(value.get("stsTokenManager"), dict) else {}
        credentials = WeavyCredentials(
            api_key=str(value.get("apiKey") or DEFAULT_FIREBASE_API_KEY),
            refresh_token=manager.get("refreshToken"),
            id_token=manager.get("accessToken"),
            expires_at=cls._to_int(manager.get("expirationTime")),
            uid=value.get("uid"),
            email=value.get("email"),
        )
        if not credentials.refresh_token and not credentials.id_token:
            raise WeavyAuthError("IndexedDB record does not contain Firebase tokens")
        return credentials

    @property
    def id_token(self) -> str:
        self.ensure_access_token()
        if not self.credentials.id_token:
            raise WeavyAuthError("Firebase ID token is unavailable")
        return self.credentials.id_token

    def ensure_access_token(self, *, force: bool = False) -> str:
        if force or self.credentials.is_expiring(leeway_seconds=self.token_leeway_seconds):
            if not self.credentials.refresh_token:
                if self.credentials.id_token:
                    return self.credentials.id_token
                raise WeavyAuthError("Firebase refresh token is unavailable")
            self.refresh_access_token()
        if not self.credentials.id_token:
            raise WeavyAuthError("Firebase ID token is unavailable")
        return self.credentials.id_token

    def refresh_access_token(self) -> WeavyCredentials:
        refresh_token = self.credentials.refresh_token
        if not refresh_token:
            raise WeavyAuthError("Firebase refresh token is required")
        if not self.credentials.api_key:
            raise WeavyAuthError("Set api_key in the local Weavy config or set WEAVY_FIREBASE_API_KEY")
        response = self.session.post(
            f"https://securetoken.googleapis.com/v1/token?key={self.credentials.api_key}",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
            headers={"content-type": "application/x-www-form-urlencoded"},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise WeavyAuthError(
                f"Firebase token refresh failed: HTTP {response.status_code}: "
                f"{self._response_excerpt(response)}"
            )
        data = response.json()
        self.credentials.id_token = data.get("id_token") or data.get("access_token")
        if not self.credentials.id_token:
            raise WeavyAuthError("Firebase token refresh response has no ID token")
        self.credentials.refresh_token = data.get("refresh_token") or refresh_token
        self.credentials.uid = data.get("user_id") or self.credentials.uid
        expires_in = self._to_int(data.get("expires_in")) or 3600
        self.credentials.expires_at = int(time.time() * 1000) + expires_in * 1000
        self._credentials_changed()
        return self.credentials

    def persist_credentials(self) -> None:
        if not self.config_path:
            return
        path = Path(self.config_path)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        else:
            data = {}
        target = self._select_account_for_update(data, label=self.account_label)
        target.update(
            {
                "api_key": self.credentials.api_key,
                "refresh_token": self.credentials.refresh_token,
                "id_token": self.credentials.id_token,
                "expires_at": self.credentials.expires_at,
                "uid": self.credentials.uid,
                "email": self.credentials.email,
            }
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def headers(self, *, recipe_id: str | None = None, json_content: bool = True) -> dict[str, str]:
        headers = {
            "accept": "application/json, text/plain, */*",
            "authorization": f"Bearer {self.id_token}",
            "origin": self.app_url,
            "user-agent": self.user_agent,
            "x-app-version": self.app_version,
            "x-weavy-auth-provider": "firebase",
        }
        if recipe_id:
            headers["x-app-recipeid"] = recipe_id
        if json_content:
            headers["content-type"] = "application/json"
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        recipe_id: str | None = None,
        json_body: Any | None = None,
        files: Any | None = None,
        data: Any | None = None,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> Any:
        url = path if path.startswith(("http://", "https://")) else f"{self.api_url}{path}"
        response = self.session.request(
            method,
            url,
            params=params,
            json=json_body,
            files=files,
            data=data,
            headers=self.headers(recipe_id=recipe_id, json_content=files is None),
            timeout=timeout or self.timeout,
        )
        if response.status_code in {401, 403} and self.credentials.refresh_token:
            self.ensure_access_token(force=True)
            self._rewind_files(files)
            response = self.session.request(
                method,
                url,
                params=params,
                json=json_body,
                files=files,
                data=data,
                headers=self.headers(recipe_id=recipe_id, json_content=files is None),
                timeout=timeout or self.timeout,
            )
        return self._parse_response(response)

    def get_user(self) -> dict[str, Any]:
        data = self.request("GET", "/api/v1/users")
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected user response: {data!r}")
        return data

    def get_workspaces(self) -> Any:
        return self.request("GET", "/api/v1/workspaces")

    def get_credit_balance(self) -> int | None:
        data = self.get_workspaces()
        return self._extract_credit_balance(data)

    def create_recipe(self) -> WeavyRecipe:
        data = self.request("POST", "/api/v1/recipes/create", json_body={})
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected create recipe response: {data!r}")
        recipe_id = self._first_string(data, ("recipeId", "recipe_id", "id"))
        if not recipe_id:
            raise WeavyAPIError(f"Create recipe response has no recipe ID: {data!r}")
        return WeavyRecipe(recipe_id=recipe_id, raw=data)

    def get_recipe(self, recipe_id: str) -> dict[str, Any]:
        data = self.request("GET", f"/api/v1/recipes/{recipe_id}", recipe_id=recipe_id)
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected recipe response: {data!r}")
        return data

    def list_recipes(self, *, recipe_id: str | None = None) -> Any:
        return self.request("GET", "/api/v1/recipes", recipe_id=recipe_id)

    def save_recipe(
        self,
        recipe_id: str,
        *,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]] | None = None,
        last_updated_at: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "nodes": nodes,
            "edges": edges or [],
            "v3": True,
            "lastUpdatedAt": last_updated_at or self._iso_now(),
        }
        data = self.request(
            "POST",
            f"/api/v1/recipes/{recipe_id}/save",
            recipe_id=recipe_id,
            json_body=payload,
        )
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected save recipe response: {data!r}")
        return data

    def set_recipe_poster(self, recipe_id: str, poster_url: str) -> dict[str, Any]:
        data = self.request(
            "PUT",
            f"/api/v1/recipes/{recipe_id}/poster",
            recipe_id=recipe_id,
            json_body={"poster": poster_url},
        )
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected poster response: {data!r}")
        return data

    def upload_asset(
        self,
        path: str | os.PathLike[str],
        *,
        recipe_id: str,
        media_type: str | None = None,
    ) -> WeavyAsset:
        file_path = Path(path)
        if not file_path.is_file():
            raise WeavyConfigError(f"Asset not found: {file_path}")
        resolved_type = media_type or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        with file_path.open("rb") as handle:
            data = self.request(
                "POST",
                "/api/v1/assets/upload",
                recipe_id=recipe_id,
                files={"file": (file_path.name, handle, resolved_type)},
                data={"type": resolved_type},
            )
        if not isinstance(data, dict):
            raise WeavyAPIError(f"Unexpected upload response: {data!r}")
        return self._asset_from_raw(data, name=file_path.name)

    def execute_recipe(
        self,
        recipe_id: str,
        *,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]] | None = None,
        number_of_runs: int = 1,
    ) -> WeavyBatch:
        payload = {
            "numberOfRuns": int(number_of_runs),
            "nodes": nodes,
            "edges": edges or [],
        }
        data = self.request(
            "POST",
            f"/api/v1/batches/recipes/{recipe_id}/execute",
            recipe_id=recipe_id,
            json_body=payload,
        )
        return self._batch_from_raw(data)

    def get_batch_status(self, recipe_id: str, batch_id: str) -> WeavyBatch:
        data = self.request(
            "GET",
            f"/api/v1/batches/recipes/{recipe_id}/batches/{batch_id}/status",
            recipe_id=recipe_id,
        )
        return self._batch_from_raw(data)

    def wait_for_batch(
        self,
        recipe_id: str,
        batch_id: str,
        *,
        timeout: int | None = None,
        poll_interval: float | None = None,
        raise_on_all_failed: bool = True,
    ) -> WeavyBatch:
        deadline = time.monotonic() + (timeout or self.generation_timeout)
        interval = self.poll_interval if poll_interval is None else poll_interval
        while True:
            batch = self.get_batch_status(recipe_id, batch_id)
            if batch.is_terminal:
                if batch.is_failed and raise_on_all_failed:
                    errors = batch.errors()
                    raise WeavyBatchFailedError(
                        batch.batch_id,
                        errors[0] if errors else "all recipe runs failed",
                        batch.raw,
                    )
                return batch
            if time.monotonic() >= deadline:
                raise WeavyTimeoutError(f"Weavy batch timed out: {batch_id}")
            time.sleep(interval)

    def generate_image_edit(
        self,
        prompt: str,
        image_path: str | os.PathLike[str] | Iterable[str | os.PathLike[str]],
        *,
        recipe_id: str | None = None,
        model: str = "GPT Image 2",
        quality: str = "medium",
        size: str = "2048x2048",
        number_of_runs: int = 1,
        wait: bool = True,
        save_canvas: bool = True,
    ) -> WeavyBatch:
        resolved_recipe_id = recipe_id or self.create_recipe().recipe_id
        image_paths = self._coerce_path_list(image_path)
        if not image_paths:
            raise WeavyConfigError("At least one reference image is required for image edit")
        assets = [
            self.upload_asset(path, recipe_id=resolved_recipe_id)
            for path in image_paths
        ]
        nodes, edges, model_node = self.build_image_edit_graph(
            prompt=prompt,
            assets=assets,
            model=model,
            quality=quality,
            size=size,
        )
        if save_canvas:
            self.save_recipe(resolved_recipe_id, nodes=nodes, edges=edges)
        batch = self.execute_recipe(
            resolved_recipe_id,
            nodes=[model_node],
            edges=edges,
            number_of_runs=number_of_runs,
        )
        if not wait:
            return batch
        completed = self.wait_for_batch(resolved_recipe_id, batch.batch_id)
        if save_canvas:
            self.apply_batch_results(model_node, completed)
            self.save_recipe(resolved_recipe_id, nodes=nodes, edges=edges)
        return completed

    def generate_image(
        self,
        prompt: str,
        *,
        recipe_id: str | None = None,
        model: str = "GPT Image 2",
        quality: str = "medium",
        size: str = "1024x1024",
        background: str = "opaque",
        output_format: str = "png",
        number_of_runs: int = 1,
        wait: bool = True,
        save_canvas: bool = True,
    ) -> WeavyBatch:
        resolved_recipe_id = recipe_id or self.create_recipe().recipe_id
        nodes, edges, model_node = self.build_image_generation_graph(
            prompt=prompt,
            model=model,
            quality=quality,
            size=size,
            background=background,
            output_format=output_format,
        )
        if save_canvas:
            self.save_recipe(resolved_recipe_id, nodes=nodes, edges=edges)
        batch = self.execute_recipe(
            resolved_recipe_id,
            nodes=[model_node],
            edges=edges,
            number_of_runs=number_of_runs,
        )
        if not wait:
            return batch
        completed = self.wait_for_batch(resolved_recipe_id, batch.batch_id)
        if save_canvas:
            self.apply_batch_results(model_node, completed)
            self.save_recipe(resolved_recipe_id, nodes=nodes, edges=edges)
        return completed

    @classmethod
    def build_image_generation_graph(
        cls,
        *,
        prompt: str,
        model: str = "GPT Image 2",
        quality: str = "medium",
        size: str = "1024x1024",
        background: str = "opaque",
        output_format: str = "png",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        prompt_id = str(uuid.uuid4())
        model_id = str(uuid.uuid4())
        prompt_node = cls._build_prompt_node(prompt_id, prompt, position={"x": 0, "y": 100})
        model_node = cls._build_image_generation_model_node(
            node_id=model_id,
            prompt_node_id=prompt_id,
            prompt=prompt,
            model=model,
            quality=quality,
            size=size,
            background=background,
            output_format=output_format,
        )
        edges = [
            cls._edge(prompt_id, model_id, "prompt", "prompt", "text", "text"),
        ]
        return [prompt_node, model_node], edges, model_node

    @classmethod
    def build_image_edit_graph(
        cls,
        *,
        prompt: str,
        asset: WeavyAsset | None = None,
        assets: Iterable[WeavyAsset] | None = None,
        model: str = "GPT Image 2",
        quality: str = "medium",
        size: str = "2048x2048",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        image_assets = cls._coerce_asset_list(asset=asset, assets=assets)
        if not image_assets:
            raise WeavyConfigError("At least one reference image is required for image edit")
        prompt_id = str(uuid.uuid4())
        model_id = str(uuid.uuid4())
        image_values = [
            item.as_node_file(insertion_order=0)
            for item in image_assets
        ]
        import_nodes = [
            cls._build_import_node(
                node_id=str(uuid.uuid4()),
                image=image_value,
                position={"x": index * 500, "y": 0},
            )
            for index, image_value in enumerate(image_values)
        ]
        prompt_node = cls._build_prompt_node(prompt_id, prompt, position={"x": 0, "y": 500})
        model_node = cls._build_image_edit_model_node(
            node_id=model_id,
            prompt_node_id=prompt_id,
            import_nodes=[
                {
                    "node_id": node["id"],
                    "image": image_value,
                    "input_id": cls._image_input_id(index),
                }
                for index, (node, image_value) in enumerate(zip(import_nodes, image_values))
            ],
            prompt=prompt,
            model=model,
            quality=quality,
            size=size,
        )
        edges = [
            cls._edge(node["id"], model_id, "file", cls._image_input_id(index), "any", "image")
            for index, node in enumerate(import_nodes)
        ]
        edges.append(cls._edge(prompt_id, model_id, "prompt", "prompt", "text", "text"))
        return [*import_nodes, prompt_node, model_node], edges, model_node

    @staticmethod
    def _build_import_node(
        *,
        node_id: str,
        image: dict[str, Any],
        position: dict[str, int],
    ) -> dict[str, Any]:
        return {
            "id": node_id,
            "type": "import",
            "isModel": False,
            "data": {
                "handles": {
                    "output": {
                        "file": {
                            "type": "any",
                            "label": "File",
                            "order": 0,
                            "format": "uri",
                            "description": "The uploaded file",
                        }
                    }
                },
                "name": "File",
                "version": 3,
                "files": [image],
                "selectedIndex": 0,
                "result": image,
                "output": {"file": image},
            },
            "position": position,
        }

    @staticmethod
    def _build_prompt_node(
        node_id: str,
        prompt: str,
        *,
        position: dict[str, int],
    ) -> dict[str, Any]:
        return {
            "id": node_id,
            "type": "promptV3",
            "isModel": False,
            "data": {
                "handles": {
                    "input": [],
                    "output": {
                        "prompt": {
                            "type": "text",
                            "order": 0,
                            "format": "text",
                            "description": "Text prompt",
                        }
                    },
                },
                "name": "Prompt",
                "color": "Yambo_Green",
                "label": "prompt",
                "version": 3,
                "prompt": prompt,
                "result": {"prompt": prompt},
                "displayMode": "source-value",
                "output": {"type": "text", "prompt": prompt},
            },
            "position": position,
        }

    @staticmethod
    def apply_batch_results(model_node: dict[str, Any], batch: WeavyBatch) -> None:
        results = batch.results()
        data = model_node.setdefault("data", {})
        data["result"] = results
        data["generations"] = [
            {
                "batchId": item.get("batchId") or batch.batch_id,
                "order": item.get("order", index),
                "secondaryOrder": item.get("secondaryOrder", 0),
                "kind": item,
            }
            for index, item in enumerate(results)
        ]
        if results:
            data["output"] = {"image": results[0]}
            data["selectedOutput"] = 0

    @classmethod
    def _build_image_edit_model_node(
        cls,
        *,
        node_id: str,
        prompt_node_id: str,
        import_nodes: list[dict[str, Any]],
        prompt: str,
        model: str,
        quality: str,
        size: str,
    ) -> dict[str, Any]:
        model_name = "gpt_image_1_edit"
        params = {
            "size": size,
            "model": model,
            "quality": quality,
            "number_of_images": 1,
            "prompt": prompt,
        }
        params.update({item["input_id"]: item["image"] for item in import_nodes})
        input_handles: dict[str, Any] = {}
        kind_inputs: list[list[Any]] = [
            [
                {
                    "id": "prompt",
                    "title": "prompt",
                    "description": "Prompt for image edit",
                    "validTypes": ["text"],
                    "required": True,
                },
                {
                    "nodeId": prompt_node_id,
                    "outputId": "prompt",
                    "string": prompt,
                },
            ],
        ]
        for index, item in enumerate(import_nodes):
            input_id = item["input_id"]
            required = index == 0
            if index == 0:
                input_handles[input_id] = {
                    "id": str(uuid.uuid4()),
                    "type": "image",
                    "label": input_id,
                    "order": index + 1,
                    "format": "uri",
                    "required": required,
                    "description": "Image to edit",
                }
            kind_inputs.append(
                [
                    {
                        "id": input_id,
                        "title": "image" if index == 0 else f"Image {index}",
                        "description": "Image to edit" if index == 0 else "",
                        "validTypes": ["image"],
                        "required": required,
                    },
                    {
                        "nodeId": item["node_id"],
                        "outputId": "file",
                        "file": item["image"],
                    },
                ]
            )
        input_handles["prompt"] = {
            "id": str(uuid.uuid4()),
            "type": "text",
            "label": "prompt",
            "order": 0,
            "format": "text",
            "required": True,
            "description": "Prompt for image edit",
        }
        for index, item in enumerate(import_nodes[1:], start=1):
            input_id = item["input_id"]
            input_handles[input_id] = {
                "id": str(uuid.uuid4()),
                "type": "image",
                "label": input_id,
                "order": index + 1,
                "format": "uri",
                "required": False,
                "description": "",
            }
        return {
            "id": node_id,
            "type": "custommodelV2",
            "visibility": "private",
            "isModel": True,
            "data": {
                "handles": {
                    "input": input_handles,
                    "output": {
                        "image": {
                            "id": str(uuid.uuid4()),
                            "type": "image",
                            "label": "image",
                            "order": 0,
                            "format": "uri",
                            "description": "Result image",
                        }
                    },
                },
                "name": "ChatGPT Images 2.0 Edit",
                "description": "Edit images with OpenAI's GPT Image 2",
                "color": "Red",
                "label": None,
                "menu": {
                    "icon": "EmojiObjectsIcon",
                    "isModel": True,
                    "displayName": "GPT Image 1",
                },
                "model": {"name": model_name},
                "params": params,
                "schema": {
                    "size": {
                        "type": "enum",
                        "order": 9,
                        "title": "Resolution",
                        "default": "auto",
                        "options": cls._size_options(),
                        "description": "The size of the generated images",
                    },
                    "model": {
                        "type": "enum",
                        "order": 0,
                        "title": "Model",
                        "default": "GPT Image 2",
                        "options": cls._model_options(),
                        "description": "GPT model type",
                    },
                    "quality": {
                        "type": "enum",
                        "order": 7,
                        "title": "Quality",
                        "default": "medium",
                        "options": cls._quality_options(),
                        "description": (
                            "The quality of the image that will be generated. "
                            "'auto' will automatically select the best quality for the given model."
                        ),
                    },
                },
                "version": 3,
                "kind": {
                    "type": "wildcard",
                    "model": {
                        "type": "predefined",
                        "name": model_name,
                        "description": "Edit images with OpenAI's GPT Image 2",
                    },
                    "inputs": kind_inputs,
                    "parameters": [
                        cls._parameter(
                            "model",
                            "Model",
                            model,
                            options=cls._model_options(),
                            default="GPT Image 2",
                            description="GPT model type",
                        ),
                        cls._parameter(
                            "quality",
                            "Quality",
                            quality,
                            options=cls._quality_options(),
                            default="medium",
                            description=(
                                "The quality of the image that will be generated. "
                                "'auto' will automatically select the best quality for the given model."
                            ),
                        ),
                        cls._parameter(
                            "size",
                            "Resolution",
                            size,
                            options=cls._size_options(),
                            default="auto",
                            description="The size of the generated images",
                        ),
                    ],
                    "outputs": [
                        {
                            "id": "image",
                            "title": "image",
                            "description": "Result image",
                            "dataType": "image",
                        }
                    ],
                },
                "generations": [],
                "selectedIndex": 0,
                "cameraLocked": False,
                "result": [],
                "output": {},
                "selectedOutput": 0,
                "input": {"prompt": prompt, **{item["input_id"]: item["image"] for item in import_nodes}},
            },
            "position": {"x": 600, "y": 250},
        }

    @staticmethod
    def _image_input_id(index: int) -> str:
        return "image" if index == 0 else f"image_{index}"

    @classmethod
    def _build_image_generation_model_node(
        cls,
        *,
        node_id: str,
        prompt_node_id: str,
        prompt: str,
        model: str,
        quality: str,
        size: str,
        background: str,
        output_format: str,
    ) -> dict[str, Any]:
        params = {
            "size": size,
            "model": model,
            "quality": quality,
            "background": background,
            "output_format": output_format,
            "number_of_images": 1,
            "prompt": prompt,
        }
        return {
            "id": node_id,
            "type": "custommodelV2",
            "visibility": "private",
            "isModel": True,
            "data": {
                "handles": {
                    "input": {
                        "prompt": {
                            "id": str(uuid.uuid4()),
                            "type": "text",
                            "order": 0,
                            "format": "text",
                            "required": True,
                            "description": "Text prompt for image generation",
                        }
                    },
                    "output": {
                        "image": {
                            "id": str(uuid.uuid4()),
                            "type": "image",
                            "label": "image",
                            "order": 0,
                            "format": "uri",
                            "description": "Image result",
                        }
                    },
                },
                "name": "ChatGPT Images 2.0",
                "description": "Generate images with OpenAI's GPT Image 2",
                "color": "Red",
                "label": None,
                "menu": {
                    "icon": "EmojiObjectsIcon",
                    "isModel": True,
                    "displayName": "GPT Image 1",
                },
                "model": {"name": "gpt_image_1"},
                "params": params,
                "schema": {
                    "size": {
                        "type": "enum",
                        "order": 9,
                        "title": "Resolution",
                        "default": "auto",
                        "options": cls._size_options(),
                        "description": "The size of the generated images",
                    },
                    "model": {
                        "type": "enum",
                        "order": 0,
                        "title": "Model",
                        "default": "GPT Image 2",
                        "options": [
                            "GPT Image 1",
                            "GPT Image 1.5",
                            "GPT Image 1.5 Turbo",
                            "GPT Image 2",
                        ],
                        "required": False,
                        "description": "GPT model version",
                    },
                    "quality": {
                        "type": "enum",
                        "order": 7,
                        "title": "Quality",
                        "default": "medium",
                        "options": cls._quality_options(),
                        "description": (
                            "The quality of the image that will be generated. "
                            "'auto' will automatically select the best quality for the given model."
                        ),
                    },
                    "background": {
                        "type": "enum",
                        "order": 1,
                        "title": "Background",
                        "default": "opaque",
                        "options": ["transparent", "opaque"],
                        "description": (
                            "Set transparency for the background of the generated image(s)"
                        ),
                    },
                },
                "version": 3,
                "kind": {
                    "type": "gpt_image1",
                    "prompt": {
                        "nodeId": prompt_node_id,
                        "outputId": "prompt",
                        "string": prompt,
                    },
                    "model": cls._kind_value(model),
                    "background": cls._kind_value(background),
                    "quality": cls._kind_value(quality),
                    "size": cls._kind_value(size),
                },
                "generations": [],
                "selectedIndex": 0,
                "cameraLocked": False,
                "result": [],
                "output": {},
                "selectedOutput": 0,
                "input": {"prompt": prompt},
            },
            "position": {"x": 600, "y": 100},
        }

    @staticmethod
    def _kind_value(value: str) -> dict[str, Any]:
        return {"type": "value", "data": {"type": "string", "value": value}}

    @staticmethod
    def _parameter(
        identifier: str,
        title: str,
        value: str,
        *,
        options: list[str],
        default: str,
        description: str,
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": identifier,
                "title": title,
                "description": description,
                "constraint": {"type": "enum", "options": options},
                "defaultValue": {"type": "string", "value": default},
            },
            {"type": "value", "data": {"type": "string", "value": value}},
        ]

    @staticmethod
    def _model_options() -> list[str]:
        return ["GPT Image 1", "GPT Image 1.5", "GPT Image 2"]

    @staticmethod
    def _quality_options() -> list[str]:
        return ["auto", "high", "medium", "low"]

    @staticmethod
    def _size_options() -> list[str]:
        return [
            "auto",
            "1024x1024",
            "1536x1024",
            "1024x1536",
            "2048x2048",
            "2048x1152",
            "3840x2160",
            "2160x3840",
        ]

    @staticmethod
    def _coerce_path_list(
        value: str | os.PathLike[str] | Iterable[str | os.PathLike[str]],
    ) -> list[str | os.PathLike[str]]:
        if isinstance(value, (str, os.PathLike)):
            return [value]
        return list(value)

    @staticmethod
    def _coerce_asset_list(
        *,
        asset: WeavyAsset | None,
        assets: Iterable[WeavyAsset] | None,
    ) -> list[WeavyAsset]:
        values: list[WeavyAsset] = []
        if asset is not None:
            values.append(asset)
        if assets is not None:
            values.extend(list(assets))
        return values

    @staticmethod
    def _edge(
        source: str,
        target: str,
        source_output: str,
        target_input: str,
        source_type: str,
        target_type: str,
    ) -> dict[str, Any]:
        return {
            "id": str(uuid.uuid4()),
            "source": source,
            "target": target,
            "sourceHandle": f"{source}-output-{source_output}",
            "targetHandle": f"{target}-input-{target_input}",
            "type": "custom",
            "data": {
                "sourceHandleType": source_type,
                "targetHandleType": target_type,
            },
        }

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
            raise WeavyConfigError("No enabled Weavy account in config")
        for account in accounts:
            if isinstance(account, dict) and WeavyClient._account_matches_selector(account, label):
                return account
        raise WeavyConfigError(f"Weavy account label not found: {label}")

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
            if isinstance(account, dict) and WeavyClient._account_matches_selector(account, label):
                return account
        account = {"label": label, "enabled": True}
        accounts.append(account)
        return account

    @staticmethod
    def _account_matches_selector(account: dict[str, Any], selector: str | None) -> bool:
        selector = str(selector or "")
        if not selector:
            return False
        return selector in {
            str(account.get("label") or ""),
            str(account.get("email") or ""),
            str(account.get("uid") or ""),
        }

    @staticmethod
    def _rewind_files(files: Any | None) -> None:
        if not isinstance(files, dict):
            return
        for value in files.values():
            candidate = value
            if isinstance(value, tuple) and len(value) >= 2:
                candidate = value[1]
            seek = getattr(candidate, "seek", None)
            if callable(seek):
                seek(0)

    @classmethod
    def _parse_response(cls, response: requests.Response) -> Any:
        if response.status_code in {401, 403}:
            raise WeavyAuthError(f"Weavy authentication failed: HTTP {response.status_code}")
        if response.status_code >= 400:
            raise WeavyAPIError(
                f"Weavy API error: HTTP {response.status_code}: {cls._response_excerpt(response)}"
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    @classmethod
    def _batch_from_raw(cls, raw: Any) -> WeavyBatch:
        if not isinstance(raw, dict):
            raise WeavyAPIError(f"Unexpected batch response: {raw!r}")
        recipe_runs: list[WeavyRecipeRun] = []
        for run_raw in raw.get("recipeRuns") or []:
            if not isinstance(run_raw, dict):
                continue
            node_runs: list[WeavyNodeRun] = []
            for node_raw in run_raw.get("nodeRuns") or []:
                if not isinstance(node_raw, dict):
                    continue
                node_runs.append(
                    WeavyNodeRun(
                        node_run_id=str(node_raw.get("id") or ""),
                        node_id=node_raw.get("nodeId"),
                        status=str(node_raw.get("status") or "PENDING"),
                        progress=node_raw.get("progress"),
                        result=node_raw.get("result"),
                        output=node_raw.get("output"),
                        input=node_raw.get("input"),
                        error=node_raw.get("error"),
                        refunded_at=node_raw.get("refundedAt"),
                        raw=node_raw,
                    )
                )
            recipe_runs.append(
                WeavyRecipeRun(
                    run_id=str(run_raw.get("id") or ""),
                    status=str(run_raw.get("status") or "PENDING"),
                    node_runs=node_runs,
                    error=run_raw.get("error"),
                    start_time=run_raw.get("startTime"),
                    end_time=run_raw.get("endTime"),
                    run_index=cls._to_int(run_raw.get("runIndexInBatch")),
                    input_index=cls._to_int(run_raw.get("inputIndex")),
                    raw=run_raw,
                )
            )
        batch_id = cls._first_string(raw, ("batchId", "batch_id", "id"))
        recipe_id = cls._first_string(raw, ("recipeId", "recipe_id"))
        if not batch_id or not recipe_id:
            raise WeavyAPIError(f"Batch response is missing IDs: {raw!r}")
        return WeavyBatch(
            batch_id=batch_id,
            recipe_id=recipe_id,
            recipe_runs=recipe_runs,
            remaining_credits=cls._to_int(raw.get("remainingCredits")),
            user_remaining_credits=cls._to_int(raw.get("userRemainingCredits")),
            raw=raw,
        )

    @classmethod
    def _asset_from_raw(cls, raw: dict[str, Any], *, name: str | None = None) -> WeavyAsset:
        asset_id = cls._first_string(raw, ("id", "assetId", "asset_id"))
        url = cls._first_string(raw, ("url", "originalUrl", "viewUrl"))
        if not asset_id or not url:
            raise WeavyAPIError(f"Upload response is missing asset fields: {raw!r}")
        return WeavyAsset(
            asset_id=asset_id,
            url=url,
            public_id=cls._first_string(raw, ("publicId", "public_id")),
            type=cls._first_string(raw, ("type",)),
            width=cls._to_int(raw.get("width")),
            height=cls._to_int(raw.get("height")),
            thumbnail_url=cls._first_string(raw, ("thumbnailUrl", "thumbnail_url")),
            view_url=cls._first_string(raw, ("viewUrl", "view_url")),
            original_url=cls._first_string(raw, ("originalUrl", "original_url")),
            name=name or cls._first_string(raw, ("name",)),
            raw=raw,
        )

    @classmethod
    def _extract_credit_balance(cls, raw: Any) -> int | None:
        if isinstance(raw, list):
            for item in raw:
                value = cls._extract_credit_balance(item)
                if value is not None:
                    return value
            return None
        if not isinstance(raw, dict):
            return None
        for key in ("credits", "remainingCredits", "userRemainingCredits", "creditBalance"):
            value = cls._to_int(raw.get(key))
            if value is not None:
                return value
        subscription = raw.get("subscription")
        if isinstance(subscription, dict):
            value = cls._extract_credit_balance(subscription)
            if value is not None:
                return value
        active_workspace = raw.get("activeWorkspace")
        if isinstance(active_workspace, dict):
            value = cls._extract_credit_balance(active_workspace)
            if value is not None:
                return value
        for key in ("workspace", "user", "metadata"):
            nested = raw.get(key)
            if isinstance(nested, (dict, list)):
                value = cls._extract_credit_balance(nested)
                if value is not None:
                    return value
        return None

    @staticmethod
    def _first_string(raw: dict[str, Any], keys: Iterable[str]) -> str | None:
        for key in keys:
            value = raw.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _to_int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _response_excerpt(response: requests.Response, limit: int = 500) -> str:
        return (response.text or "")[:limit].replace("\n", " ")

    @staticmethod
    def _iso_now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
