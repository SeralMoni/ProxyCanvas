from __future__ import annotations

import base64
import copy
import hashlib
import io
import math
import secrets
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import requests
from PIL import Image

import config
from services.image_files import prepare_mask_png, image_info, save_generated_image
from services.jobs.payloads.common import int_value, lookup_model_config
from services.jobs.providers.base import ProviderAdapter, ProviderError, ProviderTimeout, ProviderCancelled
from services.jobs.store import JobStore
from services.public_uploader import MAX_PUBLIC_UPLOAD_BYTES, PublicUploadResult, _prepare_public_image
from services import reference_library
from services.account_activity import refresh_accounts_async
from services.reference_inputs import load_reference_image
from services.wavespeed_accounts import refresh_balances
from services.api_key_pool import ApiKeyAccountPool, AccountPoolError, configured_keys, key_id, provider_key_pool


class WaveSpeedKeyRejected(ProviderError):
    def __init__(self, message: str, *, status: int, retry_after: float = 0):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class WaveSpeedMediaTransportError(ProviderError):
    pass


class WaveSpeedInsufficientBalance(ProviderError):
    pass


class WaveSpeedAdapter(ProviderAdapter):
    """WaveSpeed's asynchronous protocol; all model routes and inputs live in JSON."""

    def __init__(self, provider_id: str, provider_config: dict[str, Any], *, logger=None, key_pool: ApiKeyAccountPool | None = None):
        self.name = provider_id
        self.config = dict(provider_config)
        self.logger = logger
        self.key_pool = key_pool or provider_key_pool(provider_id, str(self.config.get("baseUrl") or ""), self.config.get("configPath"))
        self.key_pool.configure(configured_keys(self.config))

    def run(self, job: dict[str, Any], store: JobStore) -> list[dict[str, Any]]:
        keys = configured_keys(self.config)
        context = (job.get("params") or {}).get("_provider_context") or {}
        preferred = str(context.get("credential_id") or "") if job.get("external_task_id") else ""
        if job.get("external_task_id") and not preferred:
            if len(keys) == 1:
                preferred = key_id(keys[0])
            elif keys:
                raise ProviderError("原任务缺少账号绑定信息")
        prepared = None
        if not job.get("external_task_id"):
            refresh_balances(self.name, self.config, pool=self.key_pool,
                             check_cancel=lambda: self._ensure_active(job, store))
            route, body, refs, mask = self._prepare(job)
            prepared = {"route": route, "body": body, "refs": refs, "mask": mask,
                        "feather": body.pop("_feather", 0), "uploaded": False}
        excluded: set[str] = set()
        last_error: ProviderError | None = None
        while True:
            try:
                lease = self.key_pool.acquire(
                    keys, preferred=preferred, excluded=excluded,
                    per_key_limit=int(self.config.get("perAccountLimit") or self.config.get("perKeyLimit") or 1),
                    timeout=int(self.config.get("timeoutSeconds") or config.JOB_DEFAULT_TIMEOUT_SECONDS),
                    check_cancel=lambda: self._ensure_active(job, store),
                )
            except AccountPoolError as exc:
                raise ProviderError(f"{exc}；{last_error}" if last_error else str(exc)) from exc
            try:
                store.set_provider_context(job["id"], credential_id=lease.credential_id)
                # A job-local copy prevents concurrent jobs from overwriting each other's key.
                runner = copy.copy(self)
                runner.config = dict(self.config)
                runner._selected_key = lease.api_key
                runner._lease = lease
                runner._prepared = prepared
                return runner._run_with_key(job, store)
            except WaveSpeedInsufficientBalance as exc:
                excluded.add(lease.credential_id)
                last_error = exc
                self._log("余额不足，跳过本次提交", job=job["id"][:12], key=keys.index(lease.api_key) + 1)
            except WaveSpeedKeyRejected as exc:
                self.key_pool.reject(lease.credential_id, status=exc.status, seconds=max(exc.retry_after, 60),
                                     message=self._redact(str(exc)))
                current = store.get_job(job["id"])
                if (current or {}).get("external_task_id"):
                    raise  # Never change credentials for an already-created prediction.
                excluded.add(lease.credential_id)
                last_error = exc
                self._log("账号被拒绝，尝试其他可用账号", job=job["id"][:12], status=exc.status)
            finally:
                lease.release()
                if (store.get_job(job["id"]) or {}).get("external_task_id"):
                    refresh_accounts_async(self.name,
                        lambda key=lease.api_key: refresh_balances(self.name, self.config, pool=self.key_pool, keys=[key]),
                        reason="task-finished", account_id=lease.credential_id, logger=self.logger)

    def _run_with_key(self, job: dict[str, Any], store: JobStore) -> list[dict[str, Any]]:
        self._headers()  # Fail before loading/uploading inputs if the key is missing.
        self._ensure_active(job, store)
        task_id = str(job.get("external_task_id") or "")
        initial = None
        if not task_id:
            prepared = self._prepared
            route, body = prepared["route"], prepared["body"]
            if not prepared["uploaded"]:
                inputs = [(ref, False, 0) for ref in prepared["refs"]]
                if prepared["mask"]:
                    inputs.append((prepared["mask"], True, prepared["feather"]))
                urls = reference_library.parallel_reference_uploads(
                    inputs, lambda item: self._upload_reference(item[0], is_mask=item[1], feather=item[2], job=job, store=store),
                    provider=f"{self.name}:{self.config.get('baseUrl')}",
                    workers=int(self.config.get("uploadConcurrency") or 4),
                    check_cancel=lambda: self._ensure_active(job, store),
                )
                if prepared["refs"]:
                    body["images"] = urls[:len(prepared["refs"])]
                if prepared["mask"]:
                    body["mask_image"] = urls[-1]
                prepared["uploaded"] = True
            price = self._quote_price(route, body)
            if not self.key_pool.reserve(self._lease, price):
                raise WaveSpeedInsufficientBalance(f"WaveSpeed 余额不足以支付本次任务（报价 ${price:.4f}）")
            self._ensure_active(job, store)
            response = self._submit_prediction(route, body, job, store)
            raw = None
            try:
                raw = response.json()
                candidate = raw.get("data", raw) if isinstance(raw, dict) else None
            except ValueError:
                candidate = None
            if isinstance(candidate, dict) and candidate.get("id"):
                initial = candidate
            else:
                if response.status_code >= 500 or 300 <= response.status_code < 400:
                    detail = (raw.get("message") or raw.get("error")) if isinstance(raw, dict) else None
                    reason = f"HTTP {response.status_code}" + (f": {self._redact(str(detail))[:300]}" if detail else "")
                    raise ProviderError(self._uncertain_submission(reason))
                try:
                    initial = self._data(response)
                except WaveSpeedKeyRejected:
                    raise
                except ProviderError as exc:
                    declared_error = any(isinstance(envelope, dict) and (envelope.get("error") or int_value(envelope.get("code")) >= 400)
                                         for envelope in (raw, candidate))
                    if response.status_code >= 400 or declared_error:
                        raise
                    raise ProviderError(self._uncertain_submission(str(exc))) from exc
            task_id = str(initial.get("id") or "")
            if not task_id:
                raise ProviderError(self._uncertain_submission(f"HTTP {response.status_code} 响应缺少 id 字段"))
            # Persist the ID before polling, downloading or any other fallible work.
            store.update_job(job["id"], external_task_id=task_id)
            self.key_pool.submitted(self._lease)
            self._log("任务已提交", job=job["id"][:12], task=task_id)
        else:
            self._log("继续查询原任务", job=job["id"][:12], task=task_id)
        self._ensure_active(job, store)
        store.update_job(job["id"], status="running", progress=10)
        outputs = self._poll(task_id, job, store, initial)
        results = list(job.get("result") or [])
        for index, output in enumerate(outputs, 1):
            self._ensure_active(job, store)
            existing = next((r for r in results if r.get("index") == index and Path(r.get("saved_path") or "").is_file()), None)
            if not existing:
                result = self._save_output(output, index, job=job, store=store)
                results = [r for r in results if r.get("index") != index] + [result]
            store.update_job(job["id"], status="saving", progress=95, result_json=results)
        return sorted(results, key=lambda r: r["index"])

    def _submit_prediction(self, route: str, body: dict[str, Any], job: dict[str, Any], store: JobStore) -> requests.Response:
        url = self._url(route)
        for attempt in range(1, 4):
            self._ensure_active(job, store)
            try:
                return requests.post(url, headers=self._headers(), json=body,
                                     timeout=(20, 60), proxies=config.HTTP_PROXIES, allow_redirects=False)
            except requests.ConnectTimeout as exc:
                # Requests defines ConnectTimeout as safe to retry: the request was not sent.
                if attempt == 3:
                    raise ProviderError(f"WaveSpeed 连接超时（{urlsplit(url).hostname}，ConnectTimeout，尝试3次），出图请求未发出") from exc
                delay = 2 ** (attempt - 1)
                self._log("提交出图前连接超时，稍后重试", job=job["id"][:12], route=urlsplit(url).hostname,
                          attempt=f"{attempt}/3", error="ConnectTimeout")
                self._pause(delay, job, store)
            except requests.RequestException as exc:
                raise ProviderError(self._uncertain_submission(type(exc).__name__)) from exc
        raise AssertionError("connection attempt limit exceeded")

    def _prepare(self, job: dict[str, Any]) -> tuple[str, dict[str, Any], list[Any], str]:
        try:
            body = self.normalize_payload(job, provider_config=self.config)
        except ValueError as exc:
            raise ProviderError(str(exc)) from exc
        model_id = body.pop("model")
        model = lookup_model_config(self.name, model_id, provider_config=self.config)
        refs = body.pop("image_urls")
        mask = body.pop("mask_data")
        feather = body.pop("feather", None)
        routes = model.get("routes") or {}
        route = routes.get("edit" if refs else "generate")
        if not isinstance(route, str) or not route.strip():
            raise ProviderError("模型配置缺少生成/编辑接口路径")

        # These controls are processed by WaveSpeed before its model-field whitelist.
        for key, value in (self.config.get("requestDefaults") or {}).items():
            if key not in {"enable_content_filter", "enable_sync_mode", "enable_base64_output"}:
                raise ProviderError(f"未知 WaveSpeed 全局参数：{key}")
            if not isinstance(value, bool):
                raise ProviderError(f"{key} 必须是布尔值")
            body[key] = value
        if mask:
            try:
                body["_feather"] = max(0, min(100, float(feather or 0)))
            except (TypeError, ValueError) as exc:
                raise ProviderError("蒙版羽化参数无效") from exc
        return route, body, refs, mask

    def _upload_reference(self, ref: Any, *, is_mask: bool = False, feather: float = 0,
                          job: dict[str, Any] | None = None, store: JobStore | None = None) -> str:
        started = time.monotonic()
        ref_id = (ref.get("ref_id") or reference_library.ref_id_from_url(str(ref.get("url") or ""))) if isinstance(ref, dict) else reference_library.ref_id_from_url(str(ref))
        uploaded = [False]
        def upload(_asset=None):
            uploaded[0] = True
            return self._upload_reference_uncached(ref, is_mask=is_mask, feather=feather, job=job, store=store)
        if ref_id:
            base = hashlib.sha256(str(self.config.get("baseUrl") or "").rstrip("/").encode()).hexdigest()[:16]
            variant = f"mask:{float(feather):g}" if is_mask or feather else "reference:webp-v1"
            url = reference_library.ensure_public_url(
                {"ref_id": ref_id}, provider=f"{self.name}:{base}:{variant}", uploader=upload,
                check_cancel=(lambda: self._ensure_active(job, store)) if job is not None and store is not None else None,
            )
        else:
            url = upload().url
        self._log("参考图已就绪", cached=not uploaded[0], seconds=round(time.monotonic() - started, 2),
                  **({"job": job["id"][:12]} if job else {}))
        return url

    def _quote_price(self, route: str, body: dict[str, Any]) -> float | None:
        try:
            response = requests.post(self._url("model/price"), headers=self._headers(),
                                     json={"model_id": route, "input": body}, timeout=(10, 30),
                                     proxies=config.HTTP_PROXIES, allow_redirects=False)
            if response.status_code >= 500 or response.status_code == 404:
                self._log("报价暂不可用", status=response.status_code)
                return None
            data = self._data(response)
        except requests.RequestException as exc:
            self._log("报价暂不可用", error=type(exc).__name__)
            return None
        try:
            price = float(data.get("discounted_price", data.get("price")))
        except (TypeError, ValueError) as exc:
            raise ProviderError("WaveSpeed 报价未返回有效金额") from exc
        if not math.isfinite(price) or price < 0 or data.get("currency", "USD") != "USD":
            raise ProviderError("WaveSpeed 报价金额或币种无效")
        return price

    def _upload_reference_uncached(self, ref: Any, *, is_mask: bool = False, feather: float = 0,
                                  job: dict[str, Any] | None = None, store: JobStore | None = None) -> PublicUploadResult:
        image = load_reference_image(ref, timeout=30, proxies=config.HTTP_PROXIES)
        data, content_type, suffix = image.data, image.content_type, image.suffix
        file_name = f"reference{suffix}"
        compressed = False
        if is_mask or feather:
            data = prepare_mask_png(data, feather=feather, logger=self.logger)
            content_type, file_name = "image/png", "reference.png"
        else:
            original_size = len(data)
            data, file_name, content_type, compressed = _prepare_public_image(data, file_name, content_type)
            if compressed:
                self._log("参考图压缩 WebP", original=f"{original_size / 1024 ** 2:.2f}MiB",
                          final=f"{len(data) / 1024 ** 2:.2f}MiB", **({"job": job["id"][:12]} if job else {}))
            elif original_size > MAX_PUBLIC_UPLOAD_BYTES:
                self._log("参考图压缩失败，上传原图", bytes=original_size, **({"job": job["id"][:12]} if job else {}))
        ticket = self._data(self._media_request(
            requests.post, self._url("media/uploads"), stage="申请上传地址", job=job, store=store,
            headers=self._headers(), json={"filename": file_name, "size": len(data), "content_type": content_type},
            timeout=(20, 30), proxies=config.HTTP_PROXIES, allow_redirects=False,
        ))
        upload = ticket.get("upload") or {}
        if str(upload.get("method") or "PUT").upper() != "PUT" or not upload.get("url") or not ticket.get("download_url"):
            raise ProviderError("WaveSpeed 上传凭据不完整")
        upload_seconds = max(30, min(300, int(self.config.get("timeoutSeconds") or config.JOB_DEFAULT_TIMEOUT_SECONDS)))
        upload_timeout = (min(60, upload_seconds), upload_seconds)
        # Only the returned storage headers go to the signed URL, never our API key.
        try:
            with io.BytesIO(data) as stream:
                response = self._media_request(
                    requests.put, upload["url"], stage="发送图片至存储", job=job, store=store,
                    headers=upload.get("headers") or {}, data=stream,
                    timeout=upload_timeout, proxies=config.HTTP_PROXIES, allow_redirects=False,
                )
        except WaveSpeedMediaTransportError as exc:
            if len(data) > 100 * 1024 * 1024:
                raise  # The documented compatibility endpoint is limited to 100 MB.
            self._log("存储直传失败，改用 API 上传", error=str(exc), bytes=len(data),
                      **({"job": job["id"][:12]} if job else {}))
            with io.BytesIO(data) as stream:
                fallback = self._data(self._media_request(
                    requests.post, self._url("media/upload/binary"), stage="经 API 上传图片", job=job, store=store, attempts=1,
                    headers={**self._headers(), "Content-Type": content_type, "file": file_name},
                    data=stream, timeout=upload_timeout, proxies=config.HTTP_PROXIES, allow_redirects=False,
                ))
            if not fallback.get("download_url"):
                raise ProviderError("WaveSpeed API 上传未返回图片地址")
            return PublicUploadResult(str(fallback["download_url"]), content_type, len(data), compressed, self.name)
        if not 200 <= response.status_code < 300:
            raise ProviderError(f"参考图上传失败（发送图片至存储，{urlsplit(upload['url']).hostname}）：HTTP {response.status_code}")
        return PublicUploadResult(str(ticket["download_url"]), content_type, len(data), compressed, self.name)

    def _media_request(self, request: Callable[..., requests.Response], url: str, *, stage: str,
                       job: dict[str, Any] | None = None, store: JobStore | None = None, attempts: int = 3,
                       operation: str = "参考图上传", deadline: float | None = None,
                       retry_statuses: set[int] | None = None, **kwargs: Any) -> requests.Response:
        # Safe media transfers share retries and cancellation; prediction submissions do not use this helper.
        host = urlsplit(url).hostname or "未知主机"
        if retry_statuses is None:
            retry_statuses = {408, 500, 502, 503, 504}
        body = kwargs.get("data")
        position = body.tell() if hasattr(body, "tell") and hasattr(body, "seek") else None
        for attempt in range(1, attempts + 1):
            if job is not None and store is not None:
                self._ensure_active(job, store)
            if position is not None:
                body.seek(position)
            request_kwargs = kwargs
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WaveSpeedMediaTransportError(f"{operation}超时（{host}）：已达到渠道配置的超时限制")
                request_kwargs = {**kwargs, "timeout": min(float(kwargs["timeout"]), remaining)}
            retry_after = 0.0
            cause = None
            try:
                response = request(url, **request_kwargs)
                if response.status_code not in retry_statuses:
                    return response  # Leave provider rejections to the caller.
                reason = f"HTTP {response.status_code}"
                retry_after = _retry_after(response.headers.get("Retry-After"))
                response.close()
            except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
                    requests.exceptions.ContentDecodingError) as exc:
                reason = _request_error_reason(exc)
                cause = exc
            except requests.RequestException as exc:
                raise ProviderError(f"{operation}失败（{stage}，{host}，尝试{attempt}次）：{type(exc).__name__}") from exc
            if attempt == attempts:
                raise WaveSpeedMediaTransportError(f"{operation}失败（{stage}，{host}，尝试{attempts}次）：{reason}") from cause
            delay = max(2 ** (attempt - 1), retry_after)
            if deadline is None and delay > 30:
                raise ProviderError(f"{operation}失败（{stage}，{host}）：{reason}，上游要求等待 {delay:g} 秒")
            if deadline is not None:
                delay = min(delay, max(0, deadline - time.monotonic()))
            self._log(f"{stage}暂时失败，{delay:g} 秒后重试", route=host, attempt=f"{attempt}/{attempts}", error=reason,
                      **({"job": job["id"][:12]} if job else {}))
            if job is not None and store is not None:
                self._pause(delay, job, store)
            else:
                time.sleep(delay)
        raise AssertionError("media attempt limit exceeded")

    def _poll(self, task_id: str, job: dict[str, Any], store: JobStore, initial: dict[str, Any] | None) -> list[Any]:
        deadline = time.monotonic() + max(30, int(self.config.get("timeoutSeconds") or config.JOB_DEFAULT_TIMEOUT_SECONDS))
        interval = max(2, float(config.JOB_POLL_INTERVAL_SECONDS))
        failures = 0
        data = initial
        url = self._url(f"predictions/{quote(task_id, safe='')}/result")
        while time.monotonic() < deadline:
            self._ensure_active(job, store)
            if data is not None:
                status = str(data.get("status") or "").lower()
                if status == "completed":
                    outputs = data.get("outputs")
                    if not isinstance(outputs, list) or not outputs:
                        raise ProviderError("WaveSpeed 任务已完成但未返回图片")
                    return outputs
                if status in {"failed", "cancelled", "timeout", "deleted"}:
                    if _insufficient_credits(data):
                        raise WaveSpeedKeyRejected(self._redact(f"WaveSpeed failed: {data.get('error') or 'insufficient_credits'}"), status=402)
                    raise ProviderError(self._redact(f"WaveSpeed {status}: {data.get('error') or status}"))
                self._pause(min(interval, max(0, deadline - time.monotonic())), job, store)
            if time.monotonic() >= deadline:
                break
            try:
                response = requests.get(url, headers=self._headers(), timeout=(10, 30), proxies=config.HTTP_PROXIES)
                if response.status_code in {429, 500, 502, 503, 504}:
                    failures += 1
                    delay = max(interval, min(30, 2 ** min(failures, 5)), _retry_after(response.headers.get("Retry-After")))
                    self._pause(min(delay, max(0, deadline - time.monotonic())), job, store)
                    data = None
                    continue
                data = self._data(response)
                failures = 0
            except requests.RequestException:
                failures += 1
                self._pause(min(max(interval, min(30, 2 ** min(failures, 5))), max(0, deadline - time.monotonic())), job, store)
                data = None
        raise ProviderTimeout("WaveSpeed 查询超时，上游任务 ID 已保留")

    def _save_output(self, output: Any, index: int, *, job: dict[str, Any] | None = None, store: JobStore | None = None) -> dict[str, Any]:
        url = str(output.get("url") or "") if isinstance(output, dict) else str(output)
        encoded = output.get("b64_json") if isinstance(output, dict) else None
        try:
            if url.startswith(("https://", "http://")):
                timeout = int(self.config.get("timeoutSeconds") or config.JOB_DEFAULT_TIMEOUT_SECONDS)
                response = self._media_request(
                    requests.get, url, operation="结果下载", stage="下载生成图片", job=job, store=store,
                    timeout=timeout, deadline=time.monotonic() + timeout,
                    retry_statuses={408, 429, 500, 502, 503, 504}, proxies=config.HTTP_PROXIES,
                )
                try:
                    response.raise_for_status()
                    data = response.content
                finally:
                    response.close()
            else:
                encoded = encoded or url
                data = base64.b64decode(str(encoded).split(",", 1)[-1], validate=True)
            details = image_info(data, verify=True)
        except WaveSpeedMediaTransportError as exc:
            raise ProviderError(f"WaveSpeed {exc}") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "未知"
            raise ProviderError(f"WaveSpeed 结果下载失败：HTTP {status}") from exc
        except requests.RequestException as exc:
            raise ProviderError(f"WaveSpeed 结果下载失败：{_request_error_reason(exc)}") from exc
        except (ValueError, OSError) as exc:
            raise ProviderError(f"WaveSpeed 结果解码失败：{type(exc).__name__}") from exc
        result = save_generated_image(data, prefix=self.name, index=index, extension=details["suffix"],
                                      random_bytes=4, details=details)
        return {**result, "provider": self.name, "index": index, "url": url if url.startswith("http") else None}


    def _headers(self) -> dict[str, str]:
        key = str(getattr(self, "_selected_key", "") or self.config.get("apiKey") or "").strip()
        if not key:
            raise ProviderError("请先在账号池添加 WaveSpeed 账号")
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def _url(self, path: str) -> str:
        base = str(self.config.get("baseUrl") or "").rstrip("/")
        if not base:
            raise ProviderError("WaveSpeed Base URL 未配置")
        return f"{base}/{path.lstrip('/')}"

    def _data(self, response: requests.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            if response.status_code in {401, 402, 403, 429}:
                raise WaveSpeedKeyRejected(f"WaveSpeed HTTP {response.status_code}", status=response.status_code,
                                           retry_after=_retry_after(response.headers.get("Retry-After"))) from exc
            raise ProviderError(f"WaveSpeed HTTP {response.status_code}：返回数据不是 JSON") from exc
        if not isinstance(body, dict):
            raise ProviderError("WaveSpeed 返回数据格式错误")
        data = body.get("data", body)
        code = int_value(body.get("code")) or response.status_code
        if code < 400 and isinstance(data, dict) and int_value(data.get("code")) >= 400:
            code = int_value(data["code"])
        if 200 <= response.status_code < 300 and isinstance(data, dict) and data.get("id"):
            return data
        if _insufficient_credits(body) or (isinstance(data, dict) and _insufficient_credits(data)):
            message = body.get("message") or body.get("error") or (data.get("error") if isinstance(data, dict) else None) or "insufficient_credits"
            raise WaveSpeedKeyRejected(self._redact(f"WaveSpeed 余额不足：{str(message)[:500]}"), status=402)
        error = body.get("error") or (data.get("error") if isinstance(data, dict) else None)
        if not 200 <= response.status_code < 300 or code >= 400 or error:
            message = body.get("message") or error or "请求失败"
            status_detail = f"HTTP {response.status_code}" + (f" / code {code}" if code != response.status_code else "")
            message = self._redact(f"WaveSpeed {status_detail}: {str(message)[:500]}")
            status = code if code >= 400 else response.status_code
            if status in {401, 402, 403, 429}:
                raise WaveSpeedKeyRejected(message, status=status, retry_after=_retry_after(response.headers.get("Retry-After")))
            raise ProviderError(message)
        if not isinstance(data, dict):
            raise ProviderError("WaveSpeed 返回数据格式错误")
        return data

    def _redact(self, text: str) -> str:
        keys = configured_keys(self.config) + [str(getattr(self, "_selected_key", "") or self.config.get("apiKey") or "")]
        for key in sorted(set(keys), key=len, reverse=True):
            if key:
                text = text.replace(key, "<redacted>")
        return text

    def _log(self, message: str, **fields: Any) -> None:
        if self.logger:
            try:
                self.logger("WAVESPEED", message, "INFO", **fields)
            except Exception:
                pass

    @staticmethod
    def _uncertain_submission(reason: str = "响应缺少任务 ID") -> str:
        return f"WaveSpeed 提交未确认（{reason}），未取得任务 ID，未自动重发"

    @staticmethod
    def _ensure_active(job: dict[str, Any], store: JobStore) -> None:
        current = store.get_job(job["id"])
        if not current or current.get("status") == "cancelled":
            raise ProviderCancelled("已停止本地任务查询")

    def _pause(self, seconds: float, job: dict[str, Any], store: JobStore) -> None:
        while seconds > 0:
            self._ensure_active(job, store)
            step = min(seconds, 1)
            time.sleep(step)
            seconds -= step


def _insufficient_credits(data: dict[str, Any]) -> bool:
    error = data.get("error")
    codes = [data.get("code")]
    if isinstance(error, dict):
        codes.append(error.get("code"))
    if any(str(code).lower() in {"1407", "insufficient_credits", "insufficient_balance"} for code in codes):
        return True
    messages = [data.get("message"), data.get("detail"), error]
    if isinstance(error, dict):
        messages.extend([error.get("message"), error.get("detail")])
    return any(phrase in message.lower().replace("_", " ")
               for message in messages if isinstance(message, str)
               for phrase in ("insufficient credits", "insufficient balance", "not enough credits", "余额不足"))


def _request_error_reason(error: requests.RequestException) -> str:
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending and len(seen) < 12:
        nested = pending.pop(0)
        if id(nested) in seen:
            continue
        seen.add(id(nested))
        if isinstance(nested, TimeoutError):
            return f"{type(error).__name__}（底层传输超时）"
        if isinstance(nested, ConnectionResetError):
            return f"{type(error).__name__}（连接被重置）"
        pending.extend(item for item in nested.args if isinstance(item, BaseException))
        pending.extend(item for item in (nested.__cause__, nested.__context__) if isinstance(item, BaseException))
    return type(error).__name__


def _retry_after(value: Any) -> float:
    try:
        return max(0, float(value))
    except (TypeError, ValueError):
        try:
            return max(0, (parsedate_to_datetime(str(value)) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0
