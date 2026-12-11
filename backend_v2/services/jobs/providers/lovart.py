from __future__ import annotations

import base64
import math
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
from pathlib import Path
from threading import BoundedSemaphore, Event
from urllib.parse import urljoin, urlsplit

import requests

import config
from services import reference_library
from services.account_activity import refresh_accounts_async
from services.image_files import image_info, save_generated_image
from services.jobs.payloads.common import apply_payload_mapping, constraints, flatten_payload, has_control, image_count, lookup_model_config, size_for_model
from services.jobs.providers.base import ProviderAdapter, ProviderCancelled, ProviderError, ProviderTimeout
from services.lovart_accounts import LOVART_ACCOUNTS
from services.lovart_mcp import LovartConnectTimeout, LovartError, tls_error_detail
from services.public_uploader import PublicUploadResult, _prepare_public_image
from services.reference_inputs import load_reference_image


# Base64 expands binary data. Stay below the gateway limit observed with large uploads.
MAX_UPLOAD_BYTES = 2_500_000
RETRY_UPLOAD_BYTES = 1_250_000
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_EXTRA_DOWNLOAD_STREAMS = 3
_DOWNLOAD_SLOTS = BoundedSemaphore(_EXTRA_DOWNLOAD_STREAMS)
_DOWNLOAD_POOL = ThreadPoolExecutor(max_workers=_EXTRA_DOWNLOAD_STREAMS, thread_name_prefix="lovart-download")
SAVED_RESULT_PREFIX = "lovart-result:"


class InsufficientCredits(ProviderError):
    pass


class RecoverableDownloadError(ProviderError):
    """The output can be fetched again using the original upstream task."""


def _read_range(url, start, end, size, etag, stopped):
    """Read [start, end) of the same object. An unsupported range leaves the main GET in charge."""
    data = bytearray()
    for attempt in range(2):
        if stopped():
            return None
        offset = start + len(data)
        headers = {"Range": f"bytes={offset}-{end - 1}", "If-Range": etag, "Accept-Encoding": "identity"}
        try:
            with requests.get(url, headers=headers, timeout=(8, 12), stream=True,
                              proxies=config.HTTP_PROXIES, allow_redirects=False) as part:
                if (part.status_code != 206 or part.headers.get("ETag") != etag
                        or part.headers.get("Content-Range") != f"bytes {offset}-{end - 1}/{size}"
                        or part.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    return None
                for chunk in part.iter_content(65536):
                    if stopped() or len(data) + len(chunk) > end - start:
                        return None
                    data.extend(chunk)
                if start + len(data) == end:
                    return data
        except requests.RequestException as exc:
            if isinstance(exc, requests.exceptions.SSLError) and not tls_error_detail(exc)[1]:
                return None
            if attempt or start + len(data) == end:
                return None
    return None


def _finish_interrupted_image(response, data, parts, size, etag, check_active):
    def stopped():
        check_active()
        return False

    def fill_to(end):
        if len(data) < end:
            missing = _read_range(response.url, len(data), end, size, etag, stopped)
            if missing is None:
                return False
            data.extend(missing)
        return True

    for start, end, future in reversed(parts):
        if not fill_to(start):
            return False
        if len(data) >= end:
            continue
        while not future.done():
            check_active()
            wait([future], timeout=0.5)
        part = future.result()
        if part is not None:
            data.extend(part[len(data) - start:])
        elif not fill_to(end):
            return False
    return fill_to(size)


def _read_image_body(response, check_active):
    size_header = response.headers.get("Content-Length", "")
    size = int(size_header) if size_header.isdecimal() else 0
    identity = response.headers.get("Content-Encoding", "identity").lower() == "identity"
    if identity and size > MAX_DOWNLOAD_BYTES:
        raise ProviderError("Lovart 结果下载失败（图片超过 64 MiB）")
    etag = response.headers.get("ETag", "")
    ranged = (size >= 2 * 1024 * 1024 and identity and etag.startswith('"') and etag.endswith('"')
              and response.headers.get("Accept-Ranges", "").lower() == "bytes")
    parts = []
    stop = Event()
    data = bytearray()
    try:
        if ranged:
            # Fetch the tail first so even one spare connection can shorten a busy download.
            count = min(1 + _EXTRA_DOWNLOAD_STREAMS, size // (1024 * 1024))
            for i in range(count - 1, 0, -1):
                if not _DOWNLOAD_SLOTS.acquire(blocking=False):
                    break
                start, end = size * i // count, size * (i + 1) // count
                try:
                    future = _DOWNLOAD_POOL.submit(_read_range, response.url, start, end, size, etag, stop.is_set)
                except RuntimeError:
                    _DOWNLOAD_SLOTS.release()
                    break
                future.add_done_callback(lambda _: _DOWNLOAD_SLOTS.release())
                parts.append((start, end, future))
        suffix = []
        boundary = size
        try:
            for chunk in response.iter_content(65536):
                check_active()
                data.extend(chunk)
                if len(data) > MAX_DOWNLOAD_BYTES:
                    raise ProviderError("Lovart 结果下载失败（图片超过 64 MiB）")
                while len(suffix) < len(parts):
                    start, _, future = parts[len(suffix)]
                    if not future.done() or (part := future.result()) is None:
                        break
                    suffix.append(part)
                    boundary = start
                if suffix and len(data) >= boundary:
                    del data[boundary:]
                    for part in reversed(suffix):
                        data.extend(part)
                    return data
            if identity and size and len(data) != size:
                raise requests.exceptions.ChunkedEncodingError("Incomplete image")
        except requests.RequestException as exc:
            if not ranged or (isinstance(exc, requests.exceptions.SSLError) and not tls_error_detail(exc)[1]):
                raise
            # Keep the primary prefix and completed ranges. Fill only the remaining gaps.
            if not _finish_interrupted_image(response, data, parts, size, etag, check_active):
                raise
        return data
    finally:
        stop.set()
        for _, _, future in parts:
            future.cancel()


def _with_account(message: str, label: str) -> str:
    if not label:
        return message
    title, newline, detail = message.partition("\n")
    return f"{title} · {label}{newline}{detail}"


def _is_style_reference(item) -> bool:
    return isinstance(item, dict) and item.get("role") == "style"


def display_lovart_error(error: str) -> str:
    """Expose the original cause in older job records without rewriting the history."""
    if error.startswith("没拿到 Lovart 的任务 ID，无法确认 Lovart 是否接单。"):
        title, *lines = error.splitlines()
        label = title.partition(" · ")[2]
        detail = "\n".join(lines[1:]).strip() or "Lovart 提交出图失败（未收到任务编号）"
        error = _with_account(detail, label)
    title, newline, detail = error.partition("\n")
    title = title.replace("失败（ConnectionError）", "失败（网络连接失败）").replace("失败（SSLError）", "失败（TLS 连接失败）")
    return title + newline + detail


class LovartAdapter(ProviderAdapter):
    def __init__(self, provider_id: str, provider_config: dict, *, logger=None, accounts=LOVART_ACCOUNTS):
        self.name = provider_id
        self.config = provider_config
        self.logger = logger
        self.accounts = accounts

    def _arguments(self, job: dict) -> dict:
        source = flatten_payload(job.get("params") or {})
        model_id = str(source.get("model") or self.config["defaultModel"])
        model = lookup_model_config(self.name, model_id, provider_config=self.config)
        if not model:
            raise ProviderError("Lovart 模型不存在")
        settings = constraints(model)
        references = job.get("input_images") or []
        style_count = sum(_is_style_reference(item) for item in references)
        if style_count and not has_control(model, "styleReference"):
            raise ProviderError("此 Lovart 模型不支持风格参考图")
        if style_count > 1:
            raise ProviderError("最多选择一张风格参考图")
        ordinary_count = len(references) - style_count
        if ordinary_count > settings.get("maxReferenceImages", 0):
            raise ProviderError(f"此模型最多支持 {settings.get('maxReferenceImages', 0)} 张参考图")
        if source.get("mask_data"):
            raise ProviderError("此 Lovart 模型不支持蒙版")
        values = {**model.get("defaults", {}), **{key: value for key, value in source.items() if value is not None}}
        count = image_count(values, model)
        if not 1 <= count <= settings.get("maxImageCount", 1):
            raise ProviderError("Lovart 出图数量超出范围")
        for control in model.get("controls", []):
            key = control["key"]
            if control.get("requiresReferenceImage") and not ordinary_count:
                values.pop(key, None)
            if key in values and control.get("type") == "number":
                value = values[key]
                if (type(value) not in (int, float)
                        or not control.get("min", -math.inf) <= value <= control.get("max", math.inf)
                        or (control.get("step") == 1 and value != int(value))):
                    raise ProviderError(f"Lovart {control['label']}参数无效")
                if control.get("step") == 1:
                    values[key] = int(value)
            if key == "imageCount" or key not in values or not control.get("options"):
                continue
            options = [item["value"] if isinstance(item, dict) else item for item in control["options"]]
            if values[key] not in options:
                raise ProviderError(f"Lovart {control['label']}参数无效")
        params: dict = {}
        apply_payload_mapping(params, values, model)
        upstream_count = settings.get("upstreamImageCount", count)
        if (version := settings.get("upstreamModelVersion")):
            params["model"] = version
        upstream_model = settings.get("upstreamModel") or model_id
        body = {"model": upstream_model, "prompt": job["prompt"], "n": upstream_count}
        if "aspect_ratio" in params:
            body["aspect_ratio"] = params.pop("aspect_ratio")
        if (model.get("payload") or {}).get("size") == "pixelSizeMap":
            size = size_for_model(model, str(values.get("ratio", "")), str(values.get("resolution", "")), fallback="")
            if not size:
                raise ProviderError("Lovart 不支持这个比例和分辨率组合")
            params["size"] = size
        if params:
            body["params"] = params
        return body

    def run(self, job, store):
        job_id = job["id"]
        task = str(job.get("external_task_id") or "")
        context = (job.get("params") or {}).get("_provider_context") or {}
        preferred = str(context.get("credential_id") or "") if task else ""
        bound_label = str(context.get("account_label") or "")
        if task and not preferred:
            raise ProviderError("原 Lovart 任务缺少账号绑定信息")
        if not task and context.get("lovart_submission_started"):
            raise ProviderError(_with_account("Lovart 提交出图失败（未收到任务编号）", bound_label))

        deadline = time.monotonic() + int(self.config.get("timeoutSeconds") or 1200)

        def check_active():
            current = store.get_job(job_id)
            if not current or current["status"] == "cancelled":
                raise ProviderCancelled("Lovart 任务已停止")
            if time.monotonic() >= deadline:
                raise ProviderTimeout("Lovart 任务超时")

        arguments = self._arguments(job) if not task else {}
        excluded: set[str] = set()
        while True:
            try:
                account, label = self.accounts.reserve(
                    job_id, preferred=preferred, excluded=excluded, check_active=check_active,
                )
            except LovartError as exc:
                if excluded:
                    raise ProviderError("Lovart 账号池积分不足以支付本次任务。") from exc
                raise ProviderError(_with_account(str(exc), bound_label if preferred else "")) from exc
            except ProviderTimeout as exc:
                if preferred and bound_label:
                    raise ProviderTimeout(_with_account(str(exc), bound_label)) from exc
                raise
            try:
                store.set_provider_context(job_id, credential_id=account, account_label=label)
                try:
                    return self._run_account(job, store, account, task, context, dict(arguments), check_active)
                except RecoverableDownloadError:
                    check_active()
                    current = store.get_job(job_id)
                    original = str((current or {}).get("external_task_id") or "")
                    binding = ((current or {}).get("params") or {}).get("_provider_context") or {}
                    if not original or original.startswith(SAVED_RESULT_PREFIX) or binding.get("credential_id") != account:
                        raise
                    # One read-only recovery, retaining the lease and any outputs already saved.
                    return self._run_account(current, store, account, original, binding, {}, check_active)
            except InsufficientCredits:
                excluded.add(account)
            except ProviderCancelled:
                raise
            except ProviderTimeout as exc:
                raise ProviderTimeout(_with_account(str(exc), label)) from exc
            except Exception as exc:
                raise ProviderError(_with_account(str(exc) or type(exc).__name__, label)) from exc
            finally:
                self.accounts.release_job(account, job_id)
                refresh_accounts_async(self.name, lambda account=account: self.accounts.refresh_account(account),
                                       reason="task-finished", account_id=account, logger=self.logger)

    def _run_account(self, job, store, account, task, context, arguments, check_active):
        job_id = job["id"]
        project_id = context.get("lovart_project_id") if task else None
        task_ids = (context.get("lovart_task_ids") or [task]) if task else []
        saved_only = task.startswith(SAVED_RESULT_PREFIX)
        artifacts = context.get("lovart_artifacts") if saved_only else None
        if saved_only and not artifacts:
            saved = job.get("result") or []
            if saved and all(Path(item.get("saved_path") or "").is_file() for item in saved):
                return saved
            raise ProviderError("Lovart 原结果地址已不可用")
        if not artifacts:
            with self.accounts.client(account) as client:
                if not task:
                    check_active()
                    project_id = self.accounts.project_for(account, client)
                    references = job.get("input_images") or []
                    if references:
                        # Only one upload can borrow this session while the caller waits.
                        upload_client = client if len(references) == 1 else None
                        try:
                            uploaded = reference_library.parallel_reference_uploads(
                                references,
                                lambda item: self._upload_reference(item, account, project_id, check_active, upload_client),
                                provider=f"{self.name}:{account}:{project_id}",
                                workers=4, check_cancel=check_active,
                            )
                        except FileNotFoundError as exc:
                            raise ProviderError("参考图文件找不到，请重新添加参考图。") from exc
                        ordinary_urls = []
                        for reference, url in zip(references, uploaded):
                            if _is_style_reference(reference):
                                arguments.setdefault("params", {})["sref"] = url
                            else:
                                ordinary_urls.append(url)
                        if ordinary_urls:
                            arguments["ref_images"] = ordinary_urls
                    arguments["project_id"] = project_id
                    result = self._submit_image(client, arguments, job_id, store, check_active)
                    status = result.get("status")
                    error = result.get("error")
                    if status == "failed" and isinstance(error, dict) and error.get("code") == "INSUFFICIENT_CREDITS":
                        store.set_provider_context(job_id, lovart_submission_started=False)
                        raise InsufficientCredits
                    if status in {"failed", "moderated", "not_found", "cancelled"}:
                        store.set_provider_context(job_id, lovart_submission_started=False)
                        self._check_result(result)
                    ids = result.get("task_ids")
                    task_ids = [value for value in ids if isinstance(value, str) and value] if isinstance(ids, list) else []
                    if not task_ids and isinstance(result.get("task_id"), str) and result["task_id"]:
                        task_ids = [result["task_id"]]
                    if task_ids:
                        task = task_ids[0]
                        store.set_provider_context(job_id, external_task_id=task, lovart_task_ids=task_ids,
                                                   lovart_project_id=project_id, lovart_submission_started=False)
                        if status not in {"pending", "completed"}:
                            result = self._query(client, task_ids, project_id, check_active)
                    elif status != "completed":
                        raise ProviderError("Lovart 提交出图失败（未收到任务编号）")
                else:
                    result = self._query(client, task_ids, project_id, check_active)
                store.update_job(job_id, status="running", progress=10)
                while result.get("status") == "pending":
                    try:
                        delay = max(1, min(60, float(result.get("poll_after_seconds") or 5)))
                    except (ValueError, TypeError):
                        delay = 5
                    until = time.monotonic() + delay
                    while time.monotonic() < until:
                        check_active()
                        time.sleep(min(0.5, max(0, until - time.monotonic())))
                    check_active()
                    result = self._query(client, task_ids, project_id, check_active)
                self._check_result(result)
                artifacts = [item["url"] for item in result.get("artifacts") or []
                             if isinstance(item, dict) and item.get("type") == "image"
                             and isinstance(item.get("url"), str) and urlsplit(item["url"]).scheme == "https"]
                if not artifacts:
                    raise ProviderError("Lovart 完成任务后未返回图片")
                # Some completed replies have URLs but no task ID. Keep them for download recovery.
                store.set_provider_context(job_id, external_task_id=task or f"{SAVED_RESULT_PREFIX}{job_id}",
                                           lovart_artifacts=artifacts, lovart_submission_started=False)
        store.update_job(job_id, status="saving", progress=90)
        saved = list(job.get("result") or [])
        for index, url in enumerate(artifacts, 1):
            check_active()
            if any(item.get("index") == index and Path(item.get("saved_path") or "").is_file() for item in saved):
                continue
            output = self._save(url, index, check_active)
            saved = [item for item in saved if item.get("index") != index] + [output]
            store.update_job(job_id, result_json=saved)
        # Once the files are on disk, the private upstream URLs are no longer needed.
        store.set_provider_context(job_id, lovart_artifacts=[])
        return sorted(saved, key=lambda item: item["index"])

    @staticmethod
    def _submit_image(client, arguments, job_id, store, check_active):
        for attempt, delay in enumerate((1, 2, None), 1):
            check_active()
            store.set_provider_context(job_id, lovart_submission_started=True)
            try:
                return client.call("generate_image", arguments, timeout=100, submission=True)
            except LovartConnectTimeout as exc:
                store.set_provider_context(job_id, lovart_submission_started=False)
                if delay is None:
                    raise ProviderError(f"连接 Lovart 超时，已尝试 {attempt} 次，出图请求未发出。") from exc
            except LovartError as exc:
                if not exc.uncertain:
                    store.set_provider_context(job_id, lovart_submission_started=False)
                raise
            time.sleep(delay)

    @staticmethod
    def _check_result(result):
        status = result.get("status")
        if status in {"pending", "completed"}:
            return
        if status in {"failed", "moderated", "not_found", "cancelled"}:
            error = result.get("error")
            code = str((error.get("code") if isinstance(error, dict) else None) or status)
            detail = code if code.replace("_", "").isalnum() and len(code) <= 60 else status
            reason = error.get("message") if isinstance(error, dict) else None
            message = f"Lovart 任务失败（{detail}）"
            if isinstance(reason, str) and reason.strip():
                if "API_OUTPUT_POLICY_VIOLATION" in reason and "copyright restrictions" in reason.lower():
                    message += "：输出图片可能涉及版权限制。"
                message += f"\n{reason.strip()}"
            raise ProviderError(message)
        raise ProviderError("Lovart 未返回可识别的任务状态")

    @staticmethod
    def _query(client, task_ids, project_id, check_active):
        arguments = {"task_id": task_ids[0]} if len(task_ids) == 1 else {"task_ids": task_ids}
        if project_id:
            arguments["project_id"] = project_id
        return client.get_task(arguments, check_active=check_active)

    def _upload_reference(self, item, account, project, check_active, upload_client=None):
        def upload(asset=None):
            if asset is None:
                source = load_reference_image(item, proxies=config.HTTP_PROXIES)
                data, filename, content_type = source.data, f"reference{source.suffix}", source.content_type
            else:
                data, filename, content_type = asset.path.read_bytes(), asset.name or f"reference{asset.suffix}", asset.content_type
            return self._send_reference(data, filename, content_type, account, project, check_active, upload_client)

        ref_id = item.get("ref_id") if isinstance(item, dict) else None
        url = str(item.get("url") or "") if isinstance(item, dict) else str(item)
        ref_id = ref_id or reference_library.ref_id_from_url(url)
        if ref_id:
            return reference_library.ensure_public_url(
                {"ref_id": ref_id}, provider=f"{self.name}:{account}:{project}", uploader=upload,
                check_cancel=check_active,
            )
        hostname = urlsplit(url).hostname or ""
        if url.startswith("https://") and (hostname == "lovart.ai" or hostname.endswith(".lovart.ai")):
            return url
        return upload().url

    def _send_reference(self, data, filename, content_type, account, project, check_active, upload_client=None):
        for limit in (MAX_UPLOAD_BYTES, RETRY_UPLOAD_BYTES):
            image, name, mime, compressed = _prepare_public_image(
                data, filename, content_type, max_bytes=limit,
            )
            if len(image) > limit:
                raise ProviderError("Lovart 参考图压缩后仍超过上传限制")
            check_active()
            try:
                with (nullcontext(upload_client) if upload_client is not None else self.accounts.client(account)) as client:
                    result = client.upload_asset({
                        "data_base64": base64.b64encode(image).decode("ascii"),
                        "filename": name,
                        "project_id": project,
                    }, check_active=check_active)
            except LovartError as exc:
                if exc.status == 413 and limit == MAX_UPLOAD_BYTES and len(image) > RETRY_UPLOAD_BYTES:
                    continue
                raise
            url = result.get("url")
            if not isinstance(url, str) or urlsplit(url).scheme != "https":
                raise ProviderError("Lovart 参考图上传未返回图片地址")
            return PublicUploadResult(url, mime, len(image), compressed, self.name)

    def _save(self, url, index, check_active):
        for attempt in range(3):
            check_active()
            try:
                data = bytes(self._download(url, check_active))
                details = image_info(data, verify=True)
                break
            except (requests.RequestException, ValueError, OSError, SyntaxError) as exc:
                if isinstance(exc, requests.exceptions.SSLError):
                    reason, transient = tls_error_detail(exc)
                    if not transient:
                        raise ProviderError(f"Lovart 结果下载失败（{reason}）") from exc
                elif isinstance(exc, requests.HTTPError) and exc.response is not None:
                    reason = f"HTTP {exc.response.status_code}"
                elif isinstance(exc, requests.Timeout):
                    reason = "网络超时"
                elif isinstance(exc, requests.RequestException):
                    reason = f"网络传输失败，{type(exc).__name__}"
                else:
                    reason = f"图片校验失败，{type(exc).__name__}"
                if attempt == 2:
                    raise RecoverableDownloadError(f"Lovart 结果下载失败（{reason}）") from exc
                time.sleep(attempt + 1)
        check_active()
        try:
            result = save_generated_image(data, prefix=self.name, index=index, details=details,
                                          extension=details["suffix"], random_bytes=4)
        except (OSError, ValueError) as exc:
            reason = getattr(exc, "strerror", None) or type(exc).__name__
            raise ProviderError(f"Lovart 图片保存到本地失败（{reason}）") from exc
        return {**result, "provider": self.name, "index": index}

    @staticmethod
    def _download(url, check_active):
        for _ in range(4):
            check_active()
            if urlsplit(url).scheme != "https":
                raise ProviderError("Lovart 结果下载失败（图片地址无效）")
            with requests.get(url, headers={"Accept-Encoding": "identity"}, stream=True, timeout=(10, 30), proxies=config.HTTP_PROXIES,
                              allow_redirects=False) as response:
                if response.status_code in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status_code != 200:
                    status = response.status_code
                    if status in {401, 403, 404, 410}:
                        raise RecoverableDownloadError(f"Lovart 结果下载失败（HTTP {status}）")
                    if status in {408, 429} or status >= 500:
                        raise requests.HTTPError(f"HTTP {status}", response=response)
                    raise ProviderError(f"Lovart 结果下载失败（HTTP {status}）")
                return _read_image_body(response, check_active)
        raise ProviderError("Lovart 结果下载失败（图片地址重定向次数过多）")
