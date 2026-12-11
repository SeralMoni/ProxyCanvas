from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from io import BytesIO
from urllib.parse import urlencode, urlsplit

import requests

import config


OAUTH_URL = "https://api.lovart.ai/api/www/oauth"
CLIENT_ID = "codex-lovart"
_RETRY_DELAYS = (0.5, 1.0)

_OPERATIONS = {
    "initialize": "建立 MCP 会话",
    "notifications/initialized": "确认 MCP 会话",
    "create_project": "创建项目",
    "get_credits": "查询积分",
    "upload_asset": "参考图上传",
    "generate_image": "提交出图",
    "get_task": "查询原任务",
}


class LovartError(Exception):
    def __init__(self, message: str, *, status: int = 0, uncertain: bool = False, transient: bool = False):
        super().__init__(message)
        self.status = status
        self.uncertain = uncertain
        self.transient = transient


class LovartConnectTimeout(LovartError):
    """Connection establishment timed out before sending the MCP request."""


def tls_error_detail(exc: requests.exceptions.SSLError) -> tuple[str, bool]:
    # urllib3 wraps the OpenSSL reason inside MaxRetryError.
    match = re.search(r"\[SSL: ([A-Z0-9_]+)\]", str(exc))
    reason = match.group(1) if match else ""
    if reason == "UNEXPECTED_EOF_WHILE_READING":
        return "TLS 连接意外中断", True
    if reason == "CERTIFICATE_VERIFY_FAILED":
        return "TLS 证书验证失败", False
    return (f"TLS 错误：{reason}" if reason else "TLS 连接失败"), False


def _resource_url() -> str:
    value = config.PROVIDERS_SETTINGS["providers"]["lovart"]["baseUrl"]
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc != "lgw.lovart.ai"
            or not parsed.path.startswith("/v1/openapi/mcp/") or parsed.query or parsed.fragment):
        raise LovartError("Lovart MCP 地址配置无效")
    return value


def authorization_url(callback: str, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urlencode({
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "response_type": "code",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": _resource_url(),
    })
    return f"{OAUTH_URL}/authorize?{query}"


def exchange_token(grant_type: str, **fields: str) -> dict:
    try:
        with requests.post(
            f"{OAUTH_URL}/token",
            data={"client_id": CLIENT_ID, "resource": _resource_url(), "grant_type": grant_type, **fields},
            timeout=(8, 20), proxies=config.HTTP_PROXIES, allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise LovartError(f"Lovart 授权失败（HTTP {response.status_code}）", status=response.status_code)
            payload = response.json()
            if not isinstance(payload, dict) or not payload.get("access_token"):
                raise ValueError("missing access token")
            return payload
    except (requests.RequestException, ValueError) as exc:
        raise LovartError(f"Lovart 授权失败（{type(exc).__name__}）") from exc


class _UploadBody(BytesIO):
    """Stream a length-known JSON body and bound the time spent sending it."""

    def __init__(self, request: dict, timeout: float):
        super().__init__(json.dumps(request, allow_nan=False).encode("utf-8"))
        self.deadline = time.monotonic() + timeout

    def read(self, size: int = -1) -> bytes:
        block = super().read(size)
        if block and time.monotonic() >= self.deadline:
            raise TimeoutError("The write operation timed out")
        return block


class LovartClient:
    def __init__(self, access_token: str):
        self.url = _resource_url()
        self.session = requests.Session()
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self.request_id = 0

    def __enter__(self):
        # Restart the handshake on a new connection before any tool call is sent.
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), 1):
            try:
                self._initialize()
                return self
            except LovartError as exc:
                self.session.close()
                if not exc.transient:
                    raise
                if delay is None:
                    raise LovartError(f"{exc}，已尝试 {attempt} 次", status=exc.status, transient=True) from exc
            except BaseException:
                self.session.close()
                raise
            time.sleep(delay)
            self.session = requests.Session()
            self.request_id = 0
            self.headers.pop("Mcp-Session-Id", None)
            self.headers.pop("MCP-Protocol-Version", None)

    def _initialize(self) -> None:
        result = self._rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "ProxyCanvas", "version": "1.0"},
        })
        version = result.get("protocolVersion")
        if not isinstance(version, str) or not version:
            raise LovartError("Lovart 未返回 MCP 协议版本")
        self.headers["MCP-Protocol-Version"] = version
        self._rpc("notifications/initialized", {}, notification=True)

    def __exit__(self, *args):
        self.session.close()

    def _error_message(self, value: object) -> str:
        if not isinstance(value, str):
            return ""
        token = self.headers["Authorization"].removeprefix("Bearer ")
        if token:
            value = value.replace(token, "[已隐藏凭据]")
        value = re.sub(r'https?://[^\s<>"\']+', "[已隐藏地址]", value)
        value = re.sub(
            r"(?i)\b(Bearer\s+|(?:access_token|refresh_token|api[_-]?key|secret_key|signature|cookie)[\s\"']*[:=][\s\"']*)[^\s,;\"'<>]+",
            r"\1[已隐藏凭据]",
            value,
        )
        return value.strip()

    def get_credits(self) -> dict:
        return self._call_with_retry("get_credits", {}, retry_on=LovartConnectTimeout, timeout=30)

    def upload_asset(self, arguments: dict, *, check_active) -> dict:
        return self._call_with_retry("upload_asset", arguments, retry_on=LovartError, timeout=45,
                                     check_active=check_active)

    def get_task(self, arguments: dict, *, check_active) -> dict:
        return self._call_with_retry("get_task", arguments, retry_on=LovartError, timeout=30,
                                     check_active=check_active)

    def _call_with_retry(self, name: str, arguments: dict, *, retry_on: type[LovartError],
                         timeout: float, check_active=None) -> dict:
        for attempt, delay in enumerate((*_RETRY_DELAYS, None), 1):
            if check_active:
                check_active()
            try:
                return self.call(name, arguments, timeout=timeout)
            except retry_on as exc:
                if not exc.transient:
                    raise
                if delay is None:
                    raise type(exc)(f"{exc}，已尝试 {attempt} 次", status=exc.status, transient=True) from exc
                time.sleep(delay)

    def call(self, name: str, arguments: dict, *, timeout: float = 30, submission: bool = False) -> dict:
        operation = _OPERATIONS.get(name, name)
        response = self._rpc("tools/call", {"name": name, "arguments": arguments},
                             timeout=timeout, submission=submission, operation=operation)
        result = response.get("structuredContent")
        text_error = ""
        if not isinstance(result, dict):
            for content in response.get("content") or []:
                if not isinstance(content, dict) or content.get("type") != "text":
                    continue
                text = content.get("text")
                if not isinstance(text, str):
                    continue
                try:
                    result = json.loads(text)
                except ValueError:
                    if response.get("isError") and not text_error:
                        text_error = text
                    continue
                if isinstance(result, dict):
                    break
        error = result.get("error") if isinstance(result, dict) else None
        if not isinstance(result, dict) or (response.get("isError") and not result.get("status")):
            reason = self._error_message(
                error.get("message") if isinstance(error, dict) else text_error
            )
            suffix = f"：{reason}" if reason else "（未返回有效结果）"
            raise LovartError(f"Lovart {operation}失败{suffix}", uncertain=submission)
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            result = {**result, "error": {**error, "message": self._error_message(error["message"])}}
        return result

    def _rpc(self, method: str, params: dict, *, notification=False, timeout=25,
             submission=False, operation: str | None = None) -> dict:
        operation = operation or _OPERATIONS.get(method, method)
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            self.request_id += 1
            request["id"] = self.request_id
        try:
            if method == "tools/call" and params.get("name") == "upload_asset":
                body = {"data": _UploadBody(request, timeout)}
            else:
                body = {"json": request}
            with self.session.post(
                self.url, **body, headers=self.headers, stream=True,
                timeout=(10, timeout), proxies=config.HTTP_PROXIES, allow_redirects=False,
            ) as response:
                status = response.status_code
                if not 200 <= status < 300:
                    uncertain = submission and (status >= 500 or status == 408 or 300 <= status < 400)
                    raise LovartError(f"Lovart {operation}失败（HTTP {status}）", status=status,
                                      uncertain=uncertain, transient=status in {408, 502, 503, 504})
                if notification:
                    if response.headers.get("Content-Length") == "0":
                        # Consume the empty acknowledgement so Requests can reuse the TLS connection.
                        _ = response.content
                    return {}
                message = self._response(response, self.request_id, timeout)
                result = message.get("result")
                if not isinstance(result, dict):
                    error = message.get("error")
                    code = error.get("code") if isinstance(error, dict) else None
                    # JSON-RPC method/parameter rejections happen before the tool executes.
                    uncertain = submission and code not in {-32601, -32602}
                    reason = self._error_message(error.get("message")) if isinstance(error, dict) else ""
                    suffix = f"：{reason}" if reason else ""
                    raise LovartError(f"Lovart {operation}失败（MCP {code if isinstance(code, int) else '未知错误'}）{suffix}",
                                      uncertain=uncertain)
                if method == "initialize" and response.headers.get("Mcp-Session-Id"):
                    self.headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
                return result
        except requests.ConnectTimeout as exc:
            raise LovartConnectTimeout(f"Lovart {operation}失败（建立连接超时）", transient=True) from exc
        except requests.exceptions.SSLError as exc:
            detail, transient = tls_error_detail(exc)
            raise LovartError(f"Lovart {operation}失败（{detail}）", uncertain=submission,
                              transient=transient) from exc
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            transient = isinstance(exc, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError))
            detail = type(exc).__name__
            if transient:
                reason = str(exc).lower()
                if isinstance(exc, requests.ReadTimeout) or "read timed out" in reason:
                    detail = "等待 Lovart 回执超时" if submission else "等待响应超时"
                elif isinstance(exc, requests.Timeout) or "timed out" in reason:
                    detail = f"网络超时（{detail}）"
                elif isinstance(exc, requests.ConnectionError):
                    detail = "网络连接失败"
            raise LovartError(f"Lovart {operation}失败（{detail}）", uncertain=submission,
                              transient=transient) from exc

    @staticmethod
    def _response(response: requests.Response, request_id: int, timeout: float) -> dict:
        if "text/event-stream" not in response.headers.get("Content-Type", ""):
            message = response.json()
            if not isinstance(message, dict) or message.get("id") != request_id:
                raise ValueError("unexpected MCP reply")
            return message
        response.encoding = "utf-8"
        data = []
        deadline = time.monotonic() + timeout
        for line in response.iter_lines(decode_unicode=True):
            if time.monotonic() >= deadline:
                raise requests.ReadTimeout("MCP result timed out")
            if line and line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif not line and data:
                message = json.loads("\n".join(data))
                if isinstance(message, dict) and message.get("id") == request_id:
                    return message
                data.clear()
        raise ValueError("missing MCP result")
