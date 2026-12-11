from __future__ import annotations

import io
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image

import config
from sdk.kavilo import KaviloBatch, KaviloClient, KaviloGeneration
from sdk.kavilo.exceptions import KaviloError
from services.image_files import storage_base, save_generated_image
from services.jobs.providers.base import ProviderAdapter, ProviderError, ProviderTimeout
from services.jobs.store import JobStore
from services.kavilo_account_pool import KAVILO_ACCOUNT_POOL, KaviloAccountLease
from services.kavilo_pricing import estimate_credits
from services.reference_inputs import load_reference_image


class KaviloAdapter(ProviderAdapter):
    name = "kavilo"

    def __init__(self, provider_config: dict[str, Any] | None = None, *, logger=None):
        self.config = dict(provider_config or {})
        self.logger = logger

    def run(self, job: dict[str, Any], store: JobStore) -> list[dict[str, Any]]:
        payload = self.normalize_payload(job)
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("Kavilo prompt is required")

        timeout_seconds = max(30, _int(self.config.get("timeoutSeconds"), config.JOB_DEFAULT_TIMEOUT_SECONDS))
        poll_interval = max(1, _int(self.config.get("pollIntervalSeconds"), config.JOB_POLL_INTERVAL_SECONDS))
        aspect_ratio = str(payload.get("aspect_ratio") or payload.get("ratio") or payload.get("size") or "1:1").strip()
        ratio_mapping = {
            "3:2": "4:3",
            "2:3": "3:4",
            "21:9": "16:9",
        }
        if aspect_ratio in ratio_mapping:
            aspect_ratio = ratio_mapping[aspect_ratio]
        elif aspect_ratio not in {"1:1", "4:3", "3:4", "16:9", "9:16"}:
            aspect_ratio = "1:1"
        quality = str(payload.get("quality") or "medium").strip().lower()
        resolution = str(payload.get("resolution") or "2k").strip().lower()
        output_format = str(payload.get("output_format") or payload.get("outputFormat") or "png").strip().lower()
        n = max(1, _int(payload.get("num") or payload.get("n") or payload.get("imageCount"), 1))
        refs = payload.get("reference_paths") or payload.get("image_urls") or []
        required_credits = self._estimate_credits(quality, resolution, n)

        saved_by_url: dict[str, dict[str, Any]] = {}
        lease: KaviloAccountLease | None = None
        with tempfile.TemporaryDirectory(prefix="kavilo_refs_") as temp_dir:
            try:
                client, lease = self._client(
                    required_credits=required_credits,
                    job_id=str(job.get("id") or ""),
                    wait_timeout_seconds=timeout_seconds,
                )
                ref_paths = self._reference_paths(refs, temp_dir) if refs else []
                store.update_job(job["id"], status="running", progress=3)
                batch = client.generate_images(
                    prompt,
                    reference_paths=ref_paths,
                    aspect_ratio=aspect_ratio,
                    quality=quality,
                    resolution=resolution,
                    output_format=output_format,
                    num=n,
                    wait=False,
                    independent_requests=True,
                )
                generation_ids = batch.generation_ids
                store.update_job(
                    job["id"],
                    status="running",
                    external_task_id=",".join(generation_ids),
                    progress=5,
                )
                return self._wait_for_results(
                    client=client,
                    generation_ids=generation_ids,
                    timeout_seconds=timeout_seconds,
                    poll_interval=poll_interval,
                    job=job,
                    store=store,
                    saved_by_url=saved_by_url,
                    estimated_credits=required_credits,
                )
            except ProviderTimeout:
                raise
            except KaviloError as exc:
                raise ProviderError(str(exc)) from exc
            finally:
                if lease is not None:
                    lease.release()

    def _client(
        self,
        *,
        required_credits: int,
        job_id: str | None,
        wait_timeout_seconds: int,
    ) -> tuple[KaviloClient, KaviloAccountLease | None]:
        config_path = str(getattr(config, "KAVILO_CONFIG_PATH", None) or self.config.get("configPath") or "config/kavilo_accounts.json")
        try:
            lease = KAVILO_ACCOUNT_POOL.acquire(
                config_path,
                required_credits=max(1, int(required_credits or 1)),
                job_id=job_id,
                timeout_seconds=wait_timeout_seconds,
            )
            return KaviloClient.from_config(config_path, label=lease.selector), lease
        except Exception as exc:
            raise ProviderError(f"Kavilo config unavailable: {exc}") from exc

    def _wait_for_results(
        self,
        *,
        client: KaviloClient,
        generation_ids: list[str],
        timeout_seconds: int,
        poll_interval: int,
        job: dict[str, Any],
        store: JobStore,
        saved_by_url: dict[str, dict[str, Any]],
        estimated_credits: int | None,
    ) -> list[dict[str, Any]]:
        started_at = time.time()
        latest: dict[str, KaviloGeneration] = {}
        last_progress = -1
        ids = list(dict.fromkeys(generation_ids))
        while True:
            current = store.get_job(job["id"])
            if current and current.get("status") == "cancelled":
                raise ProviderError("cancelled by user")
            if time.time() - started_at > timeout_seconds:
                raise ProviderTimeout(f"Kavilo generation timeout after {timeout_seconds}s")

            latest.update(client.get_generations(ids))
            batch = self._batch_from_latest(ids, latest)
            progress = self._batch_progress(batch)
            partial = self._normalize_results(
                batch.results(),
                ids,
                saved_by_url,
                include_download_failures=False,
                estimated_credits=estimated_credits,
            )
            if progress != last_progress or partial:
                store.update_job(job["id"], status="running", progress=progress, result_json=partial)
                last_progress = progress

            if batch.is_terminal:
                results = self._normalize_results(
                    batch.results(),
                    ids,
                    saved_by_url,
                    include_download_failures=True,
                    estimated_credits=estimated_credits,
                )
                if results:
                    store.update_job(job["id"], status="saving", progress=95, result_json=results)
                    return results
                message = "; ".join(batch.errors()) or f"Kavilo generation ended with status {batch.status}"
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
        results: list[KaviloGeneration],
        generation_ids: list[str],
        saved_by_url: dict[str, dict[str, Any]],
        *,
        include_download_failures: bool,
        estimated_credits: int | None,
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(results, start=1):
            url = item.output_url or item.thumbnail_url or ""
            identity = item.generation_id or url
            saved = saved_by_url.get(identity)
            if not saved:
                saved = self._save_remote_image(url, index) if url else {}
                saved_by_url[identity] = saved
            if url and not saved.get("saved_path") and not include_download_failures:
                continue
            normalized.append({
                "provider": "kavilo",
                "task_id": ",".join(generation_ids),
                "generation_id": item.generation_id,
                "index": index,
                "url": url or None,
                "thumbnail_url": item.thumbnail_url,
                "saved_path": saved.get("saved_path"),
                "filename": saved.get("filename"),
                "width": saved.get("width"),
                "height": saved.get("height"),
                "download_failed": bool(url and not saved.get("saved_path")),
                "credits_remaining": None,
                "estimated_credits": estimated_credits,
                "credit_cost": item.credit_cost,
                "refunded": item.was_refunded,
            })
        return normalized

    def _save_remote_image(self, url: str, index: int) -> dict[str, Any]:
        try:
            response = requests.get(url, timeout=120, proxies=config.HTTP_PROXIES)
            response.raise_for_status()
            image_bytes = response.content
        except Exception:
            return {}

        root_dir = Path(getattr(config, "KAVILO_SAVE_DIR", "") or storage_base())
        root_dir.mkdir(parents=True, exist_ok=True)
        suffix = _url_suffix(url)
        filename = f"kavilo_{time.strftime('%Y%m%d_%H%M%S')}_{index:02d}_{secrets.token_hex(2)}{suffix}"
        path = root_dir / filename
        saved = save_generated_image(image_bytes, filename=filename, root=root_dir)
        width, height = saved["width"], saved["height"]

        return {
            "saved_path": str(path),
            "filename": filename,
            "width": width,
            "height": height,
        }

    def _batch_from_latest(self, ids: list[str], latest: dict[str, KaviloGeneration]) -> KaviloBatch:
        return KaviloBatch([latest.get(item) or KaviloGeneration(generation_id=item, status="pending") for item in ids])

    def _batch_progress(self, batch: KaviloBatch) -> int:
        if batch.is_terminal:
            return 95
        total = max(1, len(batch.generations))
        terminal = sum(item.is_terminal for item in batch.generations)
        if terminal:
            return min(90, 10 + int((terminal / total) * 80))
        return 10

    def _estimate_credits(self, quality: str, resolution: str, n: int) -> int:
        return estimate_credits(self.config, quality, resolution, n)


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _url_suffix(url: str | None) -> str:
    if not url:
        return ".png"
    suffix = Path(url.split("?", 1)[0]).suffix.lower()
    return suffix if suffix in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
