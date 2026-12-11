from __future__ import annotations

from html import escape

from flask import Blueprint, current_app, jsonify, request

import config

from services.kavilo_accounts import KAVILO_ACCOUNT_SERVICE
from services.lovart_accounts import LOVART_ACCOUNTS
from services.lovart_mcp import LovartError
from services.oiioii_accounts import OIIOII_ACCOUNT_SERVICE
from services.wavespeed_accounts import WAVESPEED_ACCOUNT_SERVICE


provider_accounts_bp = Blueprint("provider_accounts", __name__)


def _logger():
    return current_app.config.get("APIMART_LOG_EVENT")


ACCOUNT_SERVICES = {
    "kavilo": KAVILO_ACCOUNT_SERVICE,
    "lovart": LOVART_ACCOUNTS,
    "oiioii": OIIOII_ACCOUNT_SERVICE,
    "wavespeed": WAVESPEED_ACCOUNT_SERVICE,
}


def _account_operation(provider, action):
    service = ACCOUNT_SERVICES.get(provider)
    if service is None:
        return jsonify({"success": False, "error": {"message": "账号渠道不存在"}}), 404
    try:
        result = action(service)
        if result is None:
            return jsonify({"success": False, "error": {"message": "账号不存在"}}), 404
        return jsonify(result)
    except ValueError as exc:
        status = 409 if request.method == "DELETE" or request.method == "PATCH" else 400
        return jsonify({"success": False, "error": {"message": str(exc)}}), status
    except Exception as exc:
        logger = _logger()
        if logger:
            logger(provider.upper(), "账号操作失败", "ERROR", error=type(exc).__name__)
        return jsonify({"success": False, "error": {"message": "账号操作失败"}}), 500


@provider_accounts_bp.route('/api/provider-accounts/<provider>/tokens', methods=['POST'])
def add_provider_accounts(provider):
    data = request.get_json(silent=True) or {}
    raw = data.get("tokens") or data.get("token") or data.get("accounts") or data.get("keys") or ""
    def add(service):
        if not callable(getattr(service, "add_accounts", None)):
            raise ValueError("请通过授权添加账号")
        return service.add_accounts(raw, logger=_logger())
    return _account_operation(provider, add)


@provider_accounts_bp.route('/api/provider-accounts/<provider>/oauth', methods=['POST'])
def begin_provider_oauth(provider):
    port = int(request.environ["SERVER_PORT"])
    allowed_origins = {f"http://{host}:{value}" for host in ("127.0.0.1", "localhost")
                       for value in (port, config.FRONTEND_PORT)}
    origin = request.headers.get("Origin")
    if request.remote_addr not in {"127.0.0.1", "::1"} or (origin and origin not in allowed_origins):
        return jsonify({"success": False, "error": {"message": "账号授权仅支持本机访问"}}), 403
    service = ACCOUNT_SERVICES.get(provider)
    if not callable(getattr(service, "begin_oauth", None)):
        return jsonify({"success": False, "error": {"message": "账号渠道不支持此授权方式"}}), 404
    callback = f"http://127.0.0.1:{port}/api/provider-accounts/{provider}/oauth/callback"
    return _account_operation(provider, lambda service: {
        "success": True, "authorization_url": service.begin_oauth(callback),
    })


@provider_accounts_bp.route('/api/provider-accounts/<provider>/oauth/callback', methods=['GET'])
def finish_provider_oauth(provider):
    if request.remote_addr not in {"127.0.0.1", "::1"}:
        return "", 403
    service = ACCOUNT_SERVICES.get(provider)
    if not callable(getattr(service, "finish_oauth", None)):
        return "", 404
    try:
        service.finish_oauth(request.args.get("state", ""), request.args.get("code", ""))
        message = "授权成功，可以关闭此页并返回账号池。"
        status = 200
    except (ValueError, LovartError) as exc:
        message, status = str(exc), 400
    except Exception:
        logger = _logger()
        if logger:
            logger(provider.upper(), "保存授权账号失败", "ERROR")
        message, status = "保存授权账号失败，请返回账号池重试。", 500
    script = '<script>history.replaceState(null,"",location.pathname);'
    if status == 200:
        script += 'window.close();'
    return (
        '<!doctype html><meta charset="utf-8"><title>账号授权</title>'
        f'<p>{escape(message)}</p>{script}</script>',
        status,
        {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@provider_accounts_bp.route('/api/provider-accounts/<provider>/<path:account_id>/refresh', methods=['POST'])
def refresh_provider_account(provider, account_id):
    return _account_operation(provider, lambda service: service.refresh_account(account_id, logger=_logger()))


@provider_accounts_bp.route('/api/provider-accounts/<provider>/<path:account_id>', methods=['PATCH', 'DELETE'])
def update_provider_account(provider, account_id):
    if request.method == 'DELETE':
        return _account_operation(provider, lambda service: service.delete_account(account_id, logger=_logger()))
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("disabled"), bool):
        return jsonify({"success": False, "error": {"message": "disabled 必须是布尔值"}}), 400
    return _account_operation(provider, lambda service: service.update_account(account_id, disabled=data["disabled"], logger=_logger()))


@provider_accounts_bp.route('/api/provider-accounts/oiioii/<path:account_id>/signin', methods=['POST'])
def open_oiioii_manual_sign_in(account_id):
    """Open an isolated browser profile so the user can finish OiiOii sign-in/sign-in reward manually."""
    logger = _logger()
    try:
        result = OIIOII_ACCOUNT_SERVICE.open_manual_sign_in(account_id, logger=logger)
        if not result:
            return jsonify({"success": False, "error": {"message": "account not found"}}), 404
        return jsonify(result)
    except Exception as exc:
        if logger:
            logger("OIIOII", "打开手动签到浏览器失败", "ERROR", account=account_id[:20], error=exc)
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500
