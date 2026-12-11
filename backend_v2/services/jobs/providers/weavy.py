from __future__ import annotations

import io
import json
import secrets
import threading
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image

import config
from sdk.weavy import WeavyBatch, WeavyClient
from sdk.weavy.exceptions import WeavyError
from services.weavy_account_pool import WEAVY_ACCOUNT_POOL, WeavyAccountLease
from services.image_files import storage_base, save_generated_image
from services.jobs.providers.base import ProviderAdapter, ProviderError, ProviderTimeout
from services.jobs.store import JobStore
from services.reference_inputs import load_reference_image


_CONFIG_WRITE_LOCK = threading.RLock()


class WeavyAdapter(ProviderAdapter):
    name = "weavy"

    def __init__(self, provider_config: dict[str, Any] | None = None, *, logger=None):
        self.config = dict(provider_config or {})
        self.logger = logger

    def run(self, job: dict[str, Any], store: JobStore) -> list[dict[str, Any]]:
        payload = self.normalize_payload(job)
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("Weavy prompt is required")

        timeout_seconds = max(30, _int(self.config.get("timeoutSeconds"), config.JOB_DEFAULT_TIMEOUT_SECONDS))
        poll_interval = max(1, _int(self.config.get("pollIntervalSeconds"), config.JOB_POLL_INTERVAL_SECONDS))
        size = str(payload.get("size") or "1024x1024")
        quality = str(payload.get("quality") or "medium")
        n = max(1, _int(payload.get("n"), 1))
        refs = payload.get("image_urls") or []
        estimated_credits = self._estimate_credits(quality, n)

        saved_by_url: dict[str, dict[str, Any]] = {}
        lease: WeavyAccountLease | None = None
        with tempfile.TemporaryDirectory(prefix="weavy_refs_") as temp_dir:
            try:
                client, lease = self._client(
                    required_credits=estimated_credits,
                    job_id=str(job.get("id") or ""),
                    wait_timeout_seconds=timeout_seconds,
                )
                starting_credits = self._account_credit_snapshot(client)
                recipe = client.create_recipe()
                recipe_id = recipe.recipe_id
                store.update_job(job["id"], status="running", external_task_id=recipe_id, progress=3)

                if refs:
                    ref_paths = self._reference_paths(refs, temp_dir)
                    assets = [client.upload_asset(path, recipe_id=recipe_id) for path in ref_paths]
                    nodes, edges, model_node = client.build_image_edit_graph(
                        prompt=prompt,
                        assets=assets,
                        model="GPT Image 2",
                        quality=quality,
                        size=size,
                    )
                else:
                    nodes, edges, model_node = client.build_image_generation_graph(
                        prompt=prompt,
                        model="GPT Image 2",
                        quality=quality,
                        size=size,
                    )

                client.save_recipe(recipe_id, nodes=nodes, edges=edges)
                batch = client.execute_recipe(
                    recipe_id,
                    nodes=[model_node],
                    edges=edges,
                    number_of_runs=n,
                )
                store.update_job(job["id"], status="running", external_task_id=batch.batch_id, progress=5)
                return self._wait_for_results(
                    client=client,
                    recipe_id=recipe_id,
                    batch_id=batch.batch_id,
                    timeout_seconds=timeout_seconds,
                    poll_interval=poll_interval,
                    job=job,
                    store=store,
                    saved_by_url=saved_by_url,
                    starting_credits=starting_credits,
                    configured_credits=estimated_credits,
                )
            except ProviderTimeout:
                raise
            except WeavyError as exc:
                raise ProviderError(str(exc)) from exc
            finally:
                if lease is not None:
                    lease.release()

    def _client(
        self,
        *,
        required_credits: int | None = None,
        job_id: str | None = None,
        wait_timeout_seconds: int = 300,
    ) -> tuple[WeavyClient, WeavyAccountLease | None]:
        config_path = str(getattr(config, "WEAVY_CONFIG_PATH", None) or self.config.get("configPath") or "config/weavy_config.json")
        try:
            lease = WEAVY_ACCOUNT_POOL.acquire(
                config_path,
                required_credits=max(1, int(required_credits or 1)),
                job_id=job_id,
                timeout_seconds=wait_timeout_seconds,
            )
            return WeavyClient.from_config(config_path, label=lease.selector), lease
        except Exception as exc:
            raise ProviderError(f"Weavy config unavailable: {exc}") from exc

    def _wait_for_results(
        self,
        *,
        client: WeavyClient,
        recipe_id: str,
        batch_id: str,
        timeout_seconds: int,
        poll_interval: int,
        job: dict[str, Any],
        store: JobStore,
        saved_by_url: dict[str, dict[str, Any]],
        starting_credits: float | None,
        configured_credits: int | None,
    ) -> list[dict[str, Any]]:
        started_at = time.time()
        last_progress = -1
        while True:
            current = store.get_job(job["id"])
            if current and current.get("status") == "cancelled":
                raise ProviderError("cancelled by user")
            if time.time() - started_at > timeout_seconds:
                raise ProviderTimeout(f"Weavy batch timeout after {timeout_seconds}s")

            batch = client.get_batch_status(recipe_id, batch_id)
            credits_remaining = batch.credits
            self._update_account_credits(client, credits_remaining)
            estimated_credits = configured_credits if configured_credits is not None else _credit_delta(starting_credits, credits_remaining)
            progress = self._batch_progress(batch)
            partial = self._normalize_results(
                batch.results(),
                batch_id,
                saved_by_url,
                include_download_failures=False,
                credits_remaining=credits_remaining,
                estimated_credits=estimated_credits,
            )
            if progress != last_progress or partial:
                store.update_job(job["id"], status="running", progress=progress, result_json=partial)
                last_progress = progress

            if batch.is_terminal:
                results = self._normalize_results(
                    batch.results(),
                    batch_id,
                    saved_by_url,
                    include_download_failures=True,
                    credits_remaining=credits_remaining,
                    estimated_credits=estimated_credits,
                )
                if results:
                    store.update_job(job["id"], status="saving", progress=95, result_json=results)
                    return results
                message = "; ".join(batch.errors()) or f"Weavy batch ended with status {batch.status}"
                raise ProviderError(message)

            time.sleep(poll_interval)

    def _reference_paths(self, refs: Any, temp_dir: str) -> list[str]:
        paths: list[str] = []
        for index, item in enumerate(refs if isinstance(refs, list) else [], start=1):
            image = load_reference_image(item, timeout=30, proxies=config.HTTP_PROXIES)
            suffix = image.suffix or ".png"
            path = Path(temp_dir) / f"reference_{index:02d}{suffix}"
            path.write_bytes(image.data)
            paths.append(str(path))
        return paths

    def _normalize_results(
        self,
        results: list[dict[str, Any]],
        batch_id: str,
        saved_by_url: dict[str, dict[str, Any]],
        *,
        include_download_failures: bool,
        credits_remaining: int | None,
        estimated_credits: float | None,
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for index, item in enumerate(results, start=1):
            url = _first_string(item, ("url", "originalUrl", "viewUrl"))
            identity = url or str(item.get("id") or item.get("publicId") or "")
            if identity and identity in seen:
                continue
            if identity:
                seen.add(identity)
            saved = saved_by_url.get(identity)
            if not saved:
                saved = self._save_remote_image(url, index) if url else {}
                if identity:
                    saved_by_url[identity] = saved
            if url and not saved.get("saved_path") and not include_download_failures:
                continue
            normalized.append({
                "provider": "weavy",
                "task_id": batch_id,
                "index": index,
                "url": url or None,
                "saved_path": saved.get("saved_path"),
                "filename": saved.get("filename"),
                "width": saved.get("width") or item.get("width"),
                "height": saved.get("height") or item.get("height"),
                "download_failed": bool(url and not saved.get("saved_path")),
                "credits_remaining": credits_remaining,
                "estimated_credits": estimated_credits,
            })
        return normalized

    def _account_credit_snapshot(self, client: WeavyClient) -> float | None:
        account = self._selected_account(client)
        if not account:
            return None
        value = account.get("remaining_credits", account.get("credits", account.get("total_credit", 150)))
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _estimate_credits(self, quality: str, n: int) -> int:
        config_path = str(getattr(config, "WEAVY_CONFIG_PATH", None) or self.config.get("configPath") or "config/weavy_config.json")
        quality_key = str(quality or "medium").strip().lower()
        model_credits = {}
        try:
            path = Path(config_path)
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data.get("model_credits"), dict):
                    model_credits = data["model_credits"]
        except Exception:
            model_credits = {}
        defaults = {"auto": 1, "low": 1, "medium": 9, "high": 37}
        per_image = _int(model_credits.get(quality_key), defaults.get(quality_key, 9))
        return max(1, per_image) * max(1, int(n or 1))

    def _update_account_credits(self, client: WeavyClient, credits: int | None) -> None:
        if credits is None or not client.config_path:
            return
        path = Path(client.config_path)
        try:
            with _CONFIG_WRITE_LOCK:
                data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
                account = self._selected_account(client, data=data)
                if not account:
                    return
                account["credits"] = credits
                account["remaining_credits"] = credits
                account["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                tmp_path = path.with_suffix(path.suffix + ".tmp")
                tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp_path.replace(path)
        except Exception:
            pass

    def _selected_account(self, client: WeavyClient, *, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if data is None:
            if not client.config_path:
                return None
            path = Path(client.config_path)
            if not path.exists():
                return None
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                return None
        accounts = data.get("accounts") if isinstance(data.get("accounts"), list) else []
        if client.account_label:
            for account in accounts:
                if isinstance(account, dict) and account.get("label") == client.account_label:
                    return account
        for account in accounts:
            if not isinstance(account, dict):
                continue
            if client.credentials.uid and account.get("uid") == client.credentials.uid:
                return account
            if client.credentials.email and account.get("email") == client.credentials.email:
                return account
            if client.credentials.refresh_token and account.get("refresh_token") == client.credentials.refresh_token:
                return account
        for account in accounts:
            if isinstance(account, dict) and account.get("enabled", True):
                return account
        return None

    def _save_remote_image(self, url: str, index: int) -> dict[str, Any]:
        try:
            response = requests.get(url, timeout=120, proxies=config.HTTP_PROXIES)
            response.raise_for_status()
            image_bytes = response.content
        except Exception:
            return {}

        root_dir = Path(getattr(config, "WEAVY_SAVE_DIR", "") or storage_base())
        root_dir.mkdir(parents=True, exist_ok=True)
        filename = f"weavy_{time.strftime('%Y%m%d_%H%M%S')}_{index:02d}_{secrets.token_hex(2)}.png"
        path = root_dir / filename
        saved = save_generated_image(image_bytes, filename=filename, root=root_dir)
        width, height = saved["width"], saved["height"]

        return {
            "saved_path": str(path),
            "filename": filename,
            "width": width,
            "height": height,
        }

    def _batch_progress(self, batch: WeavyBatch) -> int:
        progresses: list[int] = []
        for run in batch.recipe_runs:
            for node_run in run.node_runs:
                if node_run.progress is not None:
                    progresses.append(max(0, min(99, _int(node_run.progress, 0))))
        if progresses:
            return max(progresses)
        if batch.is_terminal:
            return 95
        return 10


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _credit_delta(before: float | None, after: int | None) -> float | None:
    if before is None or after is None:
        return None
    try:
        return max(0.0, float(before) - float(after))
    except (TypeError, ValueError):
        return None


def _first_string(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value:
            return value
    return ""
