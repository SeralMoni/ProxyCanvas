from __future__ import annotations

import io
import json
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

import config
from sdk.oiioii import OiiOiiClient
from sdk.oiioii.exceptions import OiiOiiError
from services.image_files import storage_base, image_info
from services.jobs.providers.base import ProviderAdapter, ProviderError, ProviderTimeout
from services.jobs.store import JobStore
from services.oiioii_account_pool import OIIOII_ACCOUNT_POOL, OiiOiiAccountLease
from services.oiioii_pricing import estimate_credits
from services.reference_inputs import load_reference_image


VALID_NUMBERS = {1, 2, 4}
VALID_RESOLUTIONS = {"2K", "4K"}
VALID_RATIOS = {"1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16", "21:9"}


class OiiOiiAdapter(ProviderAdapter):
    name = "oiioii"

    def __init__(self, provider_config: dict[str, Any] | None = None, *, logger=None):
        self.config = dict(provider_config or {})
        self.logger = logger

    def run(self, job: dict[str, Any], store: JobStore) -> list[dict[str, Any]]:
        payload = self.normalize_payload(job)
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("OiiOii prompt is required")

        timeout_seconds = max(30, _int(self.config.get("timeoutSeconds"), config.JOB_DEFAULT_TIMEOUT_SECONDS))
        poll_interval = max(1, _int(self.config.get("pollIntervalSeconds"), config.JOB_POLL_INTERVAL_SECONDS))
        aspect_ratio = _ratio(payload.get("aspect_ratio") or payload.get("ratio"))
        resolution = _resolution(payload.get("resolution"))
        n = _num(payload.get("num") or payload.get("n") or payload.get("imageCount"))
        refs = payload.get("reference_paths") or payload.get("image_urls") or []
        required_credits = estimate_credits(self.config, resolution, n)

        saved_by_uri: dict[str, dict[str, Any]] = {}
        lease: OiiOiiAccountLease | None = None
        with tempfile.TemporaryDirectory(prefix="oiioii_refs_") as temp_dir:
            try:
                client, lease = self._client(
                    required_credits=required_credits,
                    job_id=str(job.get("id") or ""),
                    wait_timeout_seconds=timeout_seconds,
                )
                workspace_id = client.create_workspace(name=f"ProxyCanvas {time.strftime('%Y%m%d %H%M%S')}")
                store.update_job(job["id"], status="running", progress=3)
                reference_uris, last_reference_asset_id = self._upload_references(client, workspace_id, refs, temp_dir)
                self._log("参考图已上传", count=len(reference_uris), workspace=workspace_id)
                task_ids, asset_ids, submit_errors = self._submit_generation_requests(
                    client=client,
                    workspace_id=workspace_id,
                    prompt=prompt,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    reference_images=reference_uris,
                    count=n,
                    after_asset_id=last_reference_asset_id,
                )
                self._log(
                    "任务已提交",
                    refs=len(reference_uris),
                    tasks=",".join(task_ids) if task_ids else "",
                    requested=n,
                    submitted=len(asset_ids),
                    errors="; ".join(submit_errors) if submit_errors else "",
                )
                if not asset_ids:
                    raise ProviderError("; ".join(submit_errors) or "OiiOii submit failed")
                external_id = ",".join(task_ids) if task_ids else ",".join(asset_ids)
                store.update_job(job["id"], status="running", external_task_id=external_id, progress=5)
                return self._wait_for_results(
                    client=client,
                    workspace_id=workspace_id,
                    prompt=prompt,
                    resolution=resolution,
                    expected_count=n,
                    task_ids=task_ids,
                    timeout_seconds=timeout_seconds,
                    poll_interval=poll_interval,
                    job=job,
                    store=store,
                    saved_by_uri=saved_by_uri,
                    estimated_credits=required_credits,
                )
            except ProviderTimeout:
                raise
            except OiiOiiError as exc:
                raise ProviderError(str(exc)) from exc
            finally:
                if lease is not None:
                    lease.release()

    def _submit_generation_requests(
        self,
        *,
        client: OiiOiiClient,
        workspace_id: str,
        prompt: str,
        aspect_ratio: str,
        resolution: str,
        reference_images: list[str],
        count: int,
        after_asset_id: str | None,
    ) -> tuple[list[str], list[str], list[str]]:
        task_ids: list[str] = []
        asset_ids: list[str] = []
        submit_errors: list[str] = []
        previous_asset_id = after_asset_id
        for index in range(max(1, count)):
            asset_id = _uuid()
            client.add_generation_placeholder(
                workspace_id=workspace_id,
                asset_id=asset_id,
                aspect_ratio=aspect_ratio,
                after_asset_id=previous_asset_id,
            )
            try:
                submit = client.submit_image_generation(
                    workspace_id=workspace_id,
                    prompt=prompt,
                    asset_id=asset_id,
                    after_asset_id=previous_asset_id if index > 0 else None,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    reference_images=reference_images,
                )
            except Exception as exc:
                submit_errors.append(str(exc))
                previous_asset_id = asset_id
                continue
            task_ids.extend(_submit_task_ids(submit))
            asset_ids.append(asset_id)
            previous_asset_id = asset_id
        return list(dict.fromkeys(task_ids)), asset_ids, submit_errors

    def _client(
        self,
        *,
        required_credits: int,
        job_id: str | None,
        wait_timeout_seconds: int,
    ) -> tuple[OiiOiiClient, OiiOiiAccountLease | None]:
        config_path = str(getattr(config, "OIIOII_CONFIG_PATH", None) or self.config.get("configPath") or "config/oiioii_accounts.json")
        OIIOII_ACCOUNT_POOL.set_per_account_limit(_int(self.config.get("perAccountLimit"), 1))
        try:
            lease = OIIOII_ACCOUNT_POOL.acquire(
                config_path,
                required_credits=max(1, int(required_credits or 1)),
                job_id=job_id,
                timeout_seconds=wait_timeout_seconds,
            )
            return OiiOiiClient.from_config(config_path, label=lease.selector), lease
        except Exception as exc:
            raise ProviderError(f"OiiOii config unavailable: {exc}") from exc

    def _log(self, message: str, **fields: Any) -> None:
        if not self.logger:
            return
        try:
            self.logger("OIIOII", message, "INFO", **fields)
        except Exception:
            pass

    def _upload_references(self, client: OiiOiiClient, workspace_id: str, refs: Any, temp_dir: str) -> tuple[list[str], str | None]:
        uris: list[str] = []
        last_asset_id: str | None = None
        for index, item in enumerate(refs if isinstance(refs, list) else [], start=1):
            image = load_reference_image(item, timeout=30, proxies=config.HTTP_PROXIES)
            suffix = image.suffix or ".png"
            path = Path(temp_dir) / f"reference_{index:02d}{suffix}"
            path.write_bytes(image.data)
            asset = client.upload_image(path, workspace_id=workspace_id, after_asset_id=last_asset_id)
            uris.append(asset.uri)
            last_asset_id = asset.asset_id
        return uris, last_asset_id

    def _wait_for_results(
        self,
        *,
        client: OiiOiiClient,
        workspace_id: str,
        prompt: str,
        resolution: str,
        expected_count: int,
        task_ids: list[str],
        timeout_seconds: int,
        poll_interval: int,
        job: dict[str, Any],
        store: JobStore,
        saved_by_uri: dict[str, dict[str, Any]],
        estimated_credits: int,
    ) -> list[dict[str, Any]]:
        started_at = time.time()
        last_progress = -1
        last_error = ""
        while True:
            current = store.get_job(job["id"])
            if current and current.get("status") == "cancelled":
                raise ProviderError("cancelled by user")
            if time.time() - started_at > timeout_seconds:
                raise ProviderTimeout(f"OiiOii generation timeout after {timeout_seconds}s")

            tasks = client.sync_tasks(workspace_id=workspace_id)
            uris = self._result_uris_from_tasks(tasks)
            uris.extend(self._result_uris_from_workspace(client, workspace_id, prompt, resolution))
            uris = list(dict.fromkeys([uri for uri in uris if uri]))[:expected_count]

            progress = self._progress(tasks, len(uris), expected_count)
            partial = self._normalize_results(
                client,
                uris,
                saved_by_uri,
                include_download_failures=False,
                estimated_credits=estimated_credits,
                task_id=",".join(task_ids),
            )
            if progress != last_progress or partial:
                store.update_job(job["id"], status="running", progress=progress, result_json=partial)
                last_progress = progress

            if len(uris) >= expected_count:
                results = self._normalize_results(
                    client,
                    uris,
                    saved_by_uri,
                    include_download_failures=True,
                    estimated_credits=estimated_credits,
                    task_id=",".join(task_ids),
                )
                self._refresh_account_points(client, results)
                store.update_job(job["id"], status="saving", progress=95, result_json=results)
                return results

            relevant = [task for task in tasks if not task_ids or task.task_id in task_ids or self._task_matches(task, prompt, resolution)]
            failed = [task for task in relevant if task.is_failed]
            running = [task for task in relevant if not task.is_terminal]
            if failed:
                last_error = "; ".join(task.error_message or task.error_code or task.task_id for task in failed)
            if relevant and not running and len(uris) < expected_count:
                if uris:
                    results = self._normalize_results(
                        client,
                        uris,
                        saved_by_uri,
                        include_download_failures=True,
                        estimated_credits=estimated_credits,
                        task_id=",".join(task_ids),
                    )
                    if results:
                        self._refresh_account_points(client, results)
                        store.update_job(job["id"], status="saving", progress=95, result_json=results)
                        self._log(
                            "任务部分成功",
                            images=f"{len(results)}/{expected_count}",
                            error=last_error,
                        )
                        return results
                raise ProviderError(last_error or f"OiiOii generation ended with {len(uris)}/{expected_count} images")

            time.sleep(poll_interval)

    def _result_uris_from_tasks(self, tasks: list[Any]) -> list[str]:
        uris: list[str] = []
        for task in tasks:
            raw = task.raw if isinstance(getattr(task, "raw", None), dict) else {}
            if task.output_uri:
                uris.append(str(task.output_uri))
            for section in (raw, raw.get("result_payload") if isinstance(raw.get("result_payload"), dict) else {}):
                output_uris = section.get("output_uris") if isinstance(section, dict) else None
                if isinstance(output_uris, list):
                    uris.extend(str(uri) for uri in output_uris if uri)
                output_uri = section.get("output_uri") if isinstance(section, dict) else None
                if output_uri:
                    uris.append(str(output_uri))
        return uris

    def _result_uris_from_workspace(self, client: OiiOiiClient, workspace_id: str, prompt: str, resolution: str) -> list[str]:
        try:
            data = client.get_workspace(workspace_id=workspace_id)
        except Exception:
            return []
        workspace = data.get("data", {}).get("workspaceDocument", {}) if isinstance(data, dict) else {}
        assets = workspace.get("assetList") if isinstance(workspace, dict) else []
        found: list[tuple[str, str]] = []
        for item in assets if isinstance(assets, list) else []:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "")
            if not uri or item.get("status") in {"loading", "uploading"}:
                continue
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            if metadata.get("generateType") == "user_upload":
                continue
            if metadata.get("agentGen.prompt") and metadata.get("agentGen.prompt") != prompt:
                continue
            if metadata.get("agentGen.resolution") and str(metadata.get("agentGen.resolution")).upper() != resolution:
                continue
            found.append((str(metadata.get("started_at") or item.get("assetId") or ""), uri))
        found.sort(key=lambda item: item[0])
        return [uri for _, uri in found]

    def _task_matches(self, task: Any, prompt: str, resolution: str) -> bool:
        raw = task.raw if isinstance(getattr(task, "raw", None), dict) else {}
        payload = raw.get("result_payload") if isinstance(raw.get("result_payload"), dict) else {}
        args = payload.get("rawInputArgs") or payload.get("inputArgs") if isinstance(payload, dict) else {}
        if not isinstance(args, dict):
            return False
        if args.get("prompt") and args.get("prompt") != prompt:
            return False
        if args.get("resolution") and str(args.get("resolution")).upper() != resolution:
            return False
        return True

    def _progress(self, tasks: list[Any], result_count: int, expected_count: int) -> int:
        if result_count:
            return min(94, 10 + int((result_count / max(1, expected_count)) * 80))
        values = []
        for task in tasks:
            try:
                values.append(int(float(task.progress)))
            except (TypeError, ValueError):
                pass
        if values:
            return min(90, max(10, max(values)))
        return 10

    def _normalize_results(
        self,
        client: OiiOiiClient,
        uris: list[str],
        saved_by_uri: dict[str, dict[str, Any]],
        *,
        include_download_failures: bool,
        estimated_credits: int,
        task_id: str,
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, uri in enumerate(uris, start=1):
            saved = saved_by_uri.get(uri)
            if not saved:
                saved = self._save_uri(client, uri, index)
                saved_by_uri[uri] = saved
            if uri and not saved.get("saved_path") and not include_download_failures:
                continue
            normalized.append({
                "provider": "oiioii",
                "task_id": task_id or None,
                "generation_id": uri,
                "index": index,
                "url": None,
                "saved_path": saved.get("saved_path"),
                "filename": saved.get("filename"),
                "width": saved.get("width"),
                "height": saved.get("height"),
                "download_failed": bool(uri and not saved.get("saved_path")),
                "credits_remaining": None,
                "estimated_credits": estimated_credits,
            })
        return normalized

    def _save_uri(self, client: OiiOiiClient, uri: str, index: int) -> dict[str, Any]:
        root_dir = Path(getattr(config, "OIIOII_SAVE_DIR", "") or storage_base())
        root_dir.mkdir(parents=True, exist_ok=True)
        suffix = _uri_suffix(uri)
        filename = f"oiioii_{time.strftime('%Y%m%d_%H%M%S')}_{index:02d}_{secrets.token_hex(2)}{suffix}"
        path = root_dir / filename
        try:
            client.download_file(uri, path, watermark=False)
            image_bytes = path.read_bytes()
        except Exception:
            return {}
        details = image_info(image_bytes)
        width, height = details["width"], details["height"]
        return {
            "saved_path": str(path),
            "filename": filename,
            "width": width,
            "height": height,
        }

    def _refresh_account_points(self, client: OiiOiiClient, results: list[dict[str, Any]]) -> None:
        try:
            points = client.get_points()
            try:
                buckets = client.query_point_buckets(limit=50)
                if isinstance(buckets, list):
                    points.limited_buckets = buckets
            except Exception:
                pass
        except Exception:
            return
        remaining = points.available_points
        for item in results:
            item["credits_remaining"] = remaining
        try:
            from services.oiioii_accounts import OIIOII_ACCOUNT_SERVICE

            payload = OIIOII_ACCOUNT_SERVICE.read_payload()
            account = (
                OIIOII_ACCOUNT_SERVICE.find_account(client.credentials.user_id or "", payload=payload)
                or OIIOII_ACCOUNT_SERVICE.find_account(client.credentials.email or "", payload=payload)
                or OIIOII_ACCOUNT_SERVICE.find_account(client.account_label or "", payload=payload)
            )
            if not account:
                return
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
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            account.pop("last_refresh_error", None)
            OIIOII_ACCOUNT_SERVICE.write_payload(payload)
        except Exception:
            return


def _submit_task_ids(submit: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("taskIds", "task_ids"):
        raw = submit.get(key) if isinstance(submit, dict) else None
        if isinstance(raw, list):
            values.extend(str(item) for item in raw if item)
    task_id = submit.get("taskId") if isinstance(submit, dict) else None
    if task_id:
        values.append(str(task_id))
    return list(dict.fromkeys(values))


def _ratio(value: Any) -> str:
    text = str(value or "1:1").strip()
    return text if text in VALID_RATIOS else "1:1"


def _resolution(value: Any) -> str:
    text = str(value or "2K").strip().upper()
    return text if text in VALID_RESOLUTIONS else "2K"


def _num(value: Any) -> int:
    parsed = _int(value, 1)
    if parsed not in VALID_NUMBERS:
        raise ProviderError("OiiOii imageCount must be 1, 2, or 4")
    return parsed


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _uuid() -> str:
    import uuid

    return str(uuid.uuid4())


def _uri_suffix(uri: str | None) -> str:
    if not uri:
        return ".jpg"
    suffix = Path(uri.split("?", 1)[0]).suffix.lower()
    return suffix if suffix in {".png", ".jpg", ".jpeg", ".webp"} else ".jpg"
