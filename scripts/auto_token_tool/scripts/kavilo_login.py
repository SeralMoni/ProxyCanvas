from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote


TOOL_ROOT = Path(__file__).resolve().parents[1]
PROXYCANVAS_ROOT = Path(__file__).resolve().parents[3]
SRC_ROOT = TOOL_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from auto_token_tool.browser import (  # noqa: E402
    BrowserSession,
    install_blank_popup_cleanup,
    install_external_popup_guard,
)
from auto_token_tool.config import AppConfig  # noqa: E402

DEFAULT_APP_URL = "https://www.kavilocreativeai.app"
DEFAULT_PRICING_URL = f"{DEFAULT_APP_URL}/zh/pricing"
DEFAULT_CLERK_URL = "https://clerk.kavilocreativeai.app"
DEFAULT_CONVEX_URL = "https://knowing-pika-356.convex.cloud"
DEFAULT_PROFILE_ROOT = TOOL_ROOT / "runtime" / "browser-profiles" / "kavilo"
DEFAULT_PROFILE_DIR = DEFAULT_PROFILE_ROOT / "default"
DEFAULT_DATA_FILE = TOOL_ROOT / "data" / "kavilo" / "accounts.json"
DEFAULT_PROXYCANVAS_CONFIG = PROXYCANVAS_ROOT / "config" / "kavilo_accounts.json"
DEFAULT_DEBUG_LOG = TOOL_ROOT / "runtime" / "logs" / "kavilo_login_debug.jsonl"


@dataclass
class KaviloCredentials:
    client_token: str
    session_id: str
    project_id: str | None = None
    user_id: str | None = None
    email: str | None = None
    session_token: str | None = None
    session_expires_at: int | None = None
    referral_code: str | None = None
    referral_path: str | None = None
    referral_signup_bonus_credits: int | None = None
    first_purchase_rebate_percent: int | None = None
    remaining_credits: int | None = None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Log in to Kavilo, import Clerk credentials, and sync them to ProxyCanvas.",
    )
    parser.add_argument("--label", default="default", help="Account label saved in accounts[].")
    parser.add_argument("--profile-dir", type=Path, default=None, help="Browser profile directory. Defaults to a fresh isolated profile for each run.")
    parser.add_argument("--data-file", type=Path, default=DEFAULT_DATA_FILE, help="auto-token-tool owned Kavilo credential store.")
    parser.add_argument("--proxycanvas-config", type=Path, default=DEFAULT_PROXYCANVAS_CONFIG, help="ProxyCanvas config/kavilo_accounts.json sync target.")
    parser.add_argument("--channel", default="msedge", choices=("msedge", "chrome", "chromium"), help="Browser channel for visible login.")
    parser.add_argument("--reuse-profile", action="store_true", help=f"Reuse the shared Kavilo browser profile at {DEFAULT_PROFILE_DIR}.")
    parser.add_argument("--timeout-seconds", type=int, default=300, help="How long to wait for Clerk cookies.")
    parser.add_argument("--keep-open", action="store_true", help="Keep browser open after credentials are imported. This is the default for Kavilo.")
    parser.add_argument("--close-on-success", action="store_true", help="Close the browser automatically after credentials are saved.")
    parser.add_argument("--no-sync-config", action="store_true", help="Only save scripts/auto_token_tool/data/kavilo/accounts.json.")
    parser.add_argument("--no-refresh", action="store_true", help="Do not immediately refresh the short-lived Clerk session token.")
    parser.add_argument("--start-url", default="", help="Override the Kavilo page opened for login/import.")
    parser.add_argument("--referral-code", default="", help="Open signup with this referral code.")
    parser.add_argument("--chain", action="store_true", help="Use the latest saved Kavilo account referral code for the next signup.")
    parser.add_argument("--no-ensure-welcome", action="store_true", help="Do not call Kavilo welcome-credit/referral mutation after import.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    referral_code = resolve_referral_code(args)
    start_url = resolve_start_url(args, referral_code=referral_code)
    browser_session = create_browser_session(args)

    print(f"Opening {start_url}")
    print(f"Browser profile: {browser_session.profile_dir}")
    if referral_code:
        print(f"Using referral code for this login/registration: {referral_code}")
    print("Please complete Kavilo login or registration in the browser window. I will wait for Clerk credentials...")

    credentials: KaviloCredentials | None = None
    page = None
    browser_session.__enter__()
    try:
        page = browser_session.page
        if page is None:
            raise RuntimeError("Browser page was not created.")
        open_start_page(page, start_url)
        credentials = wait_for_credentials(
            page.context,
            timeout_seconds=args.timeout_seconds,
            validate=not args.no_refresh,
        )
    except Exception:
        if page is not None:
            print("Kavilo credentials were not imported yet. I am leaving the browser open so the login/registration is not lost.")
            keep_browser_open_until_interrupt(page)
        browser_session.close(remove_profile=True)
        raise

    if credentials is None:
        if page is not None:
            print("Timed out before Kavilo Clerk credentials were found. Browser is staying open for manual recovery.", file=sys.stderr)
            keep_browser_open_until_interrupt(page)
        browser_session.close(remove_profile=True)
        print("Timed out before Kavilo Clerk credentials were found.", file=sys.stderr)
        return 1

    try:
        if not args.no_refresh:
            credentials = enrich_credentials(
                credentials,
                referral_code=referral_code,
                ensure_welcome=not args.no_ensure_welcome,
                context=page.context if page is not None else None,
            )

        save_credentials(args.data_file, credentials, label=args.label)
        print(f"Saved auto-token-tool Kavilo credentials: {args.data_file}")

        if not args.no_sync_config:
            sync_proxycanvas_config(args.proxycanvas_config, credentials, label=args.label)
            print(f"Merged ProxyCanvas Kavilo config: {args.proxycanvas_config}")

        print_safe_summary(credentials, label=args.label)
        should_close_now = bool(args.close_on_success and not args.keep_open)
        if should_close_now:
            browser_session.close(remove_profile=True)
        elif page is not None:
            print("Credentials saved. Browser is staying open.")
            keep_browser_open_until_interrupt(page)
            browser_session.close(remove_profile=True)
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        if page is not None:
            print("Save/sync failed. Browser is staying open so the login/registration is not lost.", file=sys.stderr)
            keep_browser_open_until_interrupt(page)
        browser_session.close(remove_profile=True)
        return 1


def create_browser_session(args: argparse.Namespace) -> BrowserSession:
    config = AppConfig(root_dir=TOOL_ROOT)
    config.browser.channel = args.channel
    config.browser.headless = False
    config.browser.keep_open = True
    config.browser.profile_root = str(DEFAULT_PROFILE_ROOT)
    session = BrowserSession(config, "login-001", keep_open=True)
    if args.profile_dir:
        session.profile_dir = Path(args.profile_dir)
    elif args.reuse_profile:
        session.profile_dir = DEFAULT_PROFILE_DIR
    return session


def open_start_page(page: Any, start_url: str) -> Any:
    install_external_popup_guard(page)
    install_blank_popup_cleanup(page)
    page.bring_to_front()
    try:
        page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)
        page.bring_to_front()
        print(f"Browser page opened: {page.url}")
    except Exception as exc:
        print(f"Warning: could not open Kavilo start URL automatically: {exc}", file=sys.stderr)
        print(f"Please navigate the opened browser to: {start_url}")
    for existing in list(getattr(page.context, "pages", []) or []):
        if existing is page:
            continue
        try:
            if existing.url == "about:blank":
                existing.close()
        except Exception:
            pass
    return page


def keep_browser_open_until_interrupt(page: Any) -> None:
    print("浏览器会保持打开。需要结束脚本时，在这个命令行窗口按 Ctrl+C。")
    try:
        while True:
            page.wait_for_timeout(1000)
    except KeyboardInterrupt:
        print("\n收到退出信号，正在关闭浏览器。")
    except Exception:
        print("检测到浏览器已关闭，正在结束脚本。")


def wait_for_credentials(context: Any, *, timeout_seconds: int, validate: bool) -> KaviloCredentials | None:
    deadline = time.time() + timeout_seconds
    last_error = ""
    urls = [DEFAULT_APP_URL, DEFAULT_CLERK_URL]
    last_candidate_key = ""
    last_status_at = 0.0
    last_validation_error = ""
    first_clerk_token_at: float | None = None
    clerk_fallback_after_seconds = 12

    # Network request interception to capture session IDs
    captured_sessions = set()
    def handle_request(request):
        try:
            url = request.url
            if "clerk.kavilocreativeai.app" in url and "/sessions/sess_" in url:
                match = re.search(r"/sessions/(sess_[A-Za-z0-9_-]+)", url)
                if match:
                    captured_sessions.add(match.group(1))
        except Exception:
            pass

    try:
        context.on("request", handle_request)
    except Exception as exc:
        print(f"Warning: Failed to register network request listener: {exc}", file=sys.stderr)

    try:
        while time.time() < deadline:
            try:
                now = time.time()
                clerk_credentials = credentials_from_clerk_js(context)
                if clerk_credentials and clerk_credentials.session_token and first_clerk_token_at is None:
                    first_clerk_token_at = now
                candidates = credentials_candidates_from_browser_state(context, urls=urls)

                # Merge any session IDs captured from network requests
                client_token = ""
                for item in candidates:
                    if item.client_token:
                        client_token = item.client_token
                        break

                if not client_token:
                    try:
                        all_cookies = []
                        try:
                            all_cookies.extend(context.cookies())
                        except Exception:
                            pass
                        all_cookies.extend(cdp_all_cookies(context))
                        for cookie in all_cookies:
                            name = cookie.get("name", "")
                            if name == "__client" or name.endswith(":__client"):
                                client_token = cookie.get("value", "")
                                break
                    except Exception:
                        pass

                if client_token and captured_sessions:
                    existing_session_ids = {item.session_id for item in candidates}
                    for sess_id in captured_sessions:
                        if sess_id not in existing_session_ids:
                            candidates.append(KaviloCredentials(client_token=client_token, session_id=sess_id))

                if now - last_status_at >= 5:
                    diagnostics = collect_browser_diagnostics(
                        context,
                        candidates=candidates,
                        clerk_credentials=clerk_credentials,
                    )
                    append_debug_log(diagnostics)
                    print_wait_status(
                        context,
                        candidates=candidates,
                        last_validation_error=last_validation_error,
                        seconds_left=max(0, int(deadline - now)),
                        diagnostics=diagnostics,
                    )
                    last_status_at = now
                if candidates:
                    if not validate:
                        return candidates[0]
                    candidate_key = ",".join(f"{item.session_id}:{item.client_token[:12]}" for item in candidates)
                    for credentials in candidates:
                        validated, error = validate_credentials_with_error(credentials, context=context)
                        if validated:
                            print(f"Kavilo Clerk session validated: {validated.email or validated.user_id or validated.session_id}")
                            return validated
                        last_validation_error = error
                    if candidate_key and candidate_key != last_candidate_key:
                        print(f"Found Clerk cookies, but no active session token yet. Last validation error: {last_validation_error or 'unknown'}")
                        last_candidate_key = candidate_key
                if clerk_credentials and clerk_credentials.session_token:
                    waited = now - (first_clerk_token_at or now)
                    if waited >= clerk_fallback_after_seconds:
                        print(
                            "Kavilo Clerk JS token captured, but long-term __client cookie was not visible. "
                            "Saving short-lived session token as fallback."
                        )
                        return clerk_credentials
            except Exception as exc:
                last_error = str(exc)
            time.sleep(1)
    finally:
        try:
            context.remove_listener("request", handle_request)
        except Exception:
            pass

    if last_error:
        print(f"Last cookie read error: {last_error}", file=sys.stderr)
    return None


def print_wait_status(
    context: Any,
    *,
    candidates: list[KaviloCredentials],
    last_validation_error: str,
    seconds_left: int,
    diagnostics: dict[str, Any] | None = None,
) -> None:
    page_urls: list[str] = []
    try:
        for page in list(getattr(context, "pages", []) or []):
            try:
                page_urls.append(str(page.url))
            except Exception:
                pass
    except Exception:
        pass
    current_url = page_urls[-1] if page_urls else "<no page>"
    token_seen = "yes" if candidates else "no"
    session_count = len({item.session_id for item in candidates})
    suffix = f" last_error={last_validation_error}" if last_validation_error else ""
    cookie_names = ",".join((diagnostics or {}).get("cookie_names", [])[:12])
    storage_keys = ",".join((diagnostics or {}).get("storage_keys", [])[:12])
    clerk = (diagnostics or {}).get("clerk", {})
    clerk_text = (
        f" clerk_loaded={clerk.get('loaded')} clerk_session={clerk.get('session_id') or '-'}"
        f" clerk_user={clerk.get('user_id') or '-'}"
        f" clerk_jwt={clerk.get('jwt_available') or 'no'}"
        f" client_cookie={(diagnostics or {}).get('client_cookie') or 'no'}"
    )
    print(
        f"Waiting Kavilo login... seconds_left={seconds_left} url={current_url} "
        f"__client+session={token_seen} sessions={session_count}{clerk_text} "
        f"cookies=[{cookie_names}] storage=[{storage_keys}]{suffix}"
    )


def collect_browser_diagnostics(
    context: Any,
    *,
    candidates: list[KaviloCredentials],
    clerk_credentials: KaviloCredentials | None = None,
) -> dict[str, Any]:
    diagnostics: dict[str, Any] = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "pages": [],
        "cookies": [],
        "cookie_names": [],
        "storage_keys": [],
        "clerk": {},
        "candidate_sessions": [mask_value(item.session_id) for item in candidates],
        "has_client_token": bool(candidates),
        "has_clerk_js_token": bool(clerk_credentials and clerk_credentials.session_token),
        "client_cookie": "no",
    }
    cookies: list[dict[str, Any]] = []
    for source_urls in (None, [DEFAULT_APP_URL, DEFAULT_CLERK_URL]):
        try:
            cookies.extend(context.cookies() if source_urls is None else context.cookies(source_urls))
        except Exception as exc:
            diagnostics.setdefault("cookie_errors", []).append(str(exc))
    cookies.extend(cdp_all_cookies(context))
    seen_cookie_keys = set()
    cookie_names = []
    for item in cookies:
        name = str(item.get("name") or "")
        domain = str(item.get("domain") or "")
        key = (name, domain, str(item.get("path") or ""))
        if key in seen_cookie_keys:
            continue
        seen_cookie_keys.add(key)
        value = str(item.get("value") or "")
        cookie_names.append(name)
        if name == "__client" or name.endswith(":__client"):
            diagnostics["client_cookie"] = "yes"
        diagnostics["cookies"].append(
            {
                "name": name,
                "domain": domain,
                "path": item.get("path"),
                "expires": item.get("expires"),
                "value_len": len(value),
                "value_mask": mask_value(value),
            }
        )
    diagnostics["cookie_names"] = sorted(set(cookie_names))

    for page in list(getattr(context, "pages", []) or []):
        page_diag: dict[str, Any] = {}
        try:
            page_diag["url"] = str(page.url)
            page_diag["title"] = page.title()
        except Exception as exc:
            page_diag["error"] = str(exc)
        try:
            state = page.evaluate(
                """async () => {
                    const localKeys = [];
                    const sessionKeys = [];
                    try {
                        for (let i = 0; i < localStorage.length; i += 1) localKeys.push(localStorage.key(i));
                    } catch {}
                    try {
                        for (let i = 0; i < sessionStorage.length; i += 1) sessionKeys.push(sessionStorage.key(i));
                    } catch {}
                    let clerk = { loaded: false, session_id: null, user_id: null, sessions: [], jwt_available: "no" };
                    try {
                        clerk.loaded = Boolean(window.Clerk);
                        clerk.session_id = window.Clerk?.session?.id || null;
                        clerk.user_id = window.Clerk?.user?.id || null;
                        try {
                            const jwt = await window.Clerk?.session?.getToken?.({ template: "convex" });
                            if (jwt) clerk.jwt_available = "yes";
                        } catch (error) {
                            clerk.jwt_available = `error:${String(error).slice(0, 120)}`;
                        }
                        clerk.sessions = (window.Clerk?.client?.sessions || []).map((s) => ({
                            id: s?.id || null,
                            status: s?.status || null,
                            user_id: s?.user?.id || null,
                        }));
                    } catch (error) {
                        clerk.error = String(error);
                    }
                    return { localKeys, sessionKeys, clerk };
                }"""
            )
            if isinstance(state, dict):
                page_diag.update(state)
                diagnostics["storage_keys"].extend(
                    [str(key) for key in (state.get("localKeys") or [])]
                    + [f"session:{key}" for key in (state.get("sessionKeys") or [])]
                )
                clerk = state.get("clerk") if isinstance(state.get("clerk"), dict) else {}
                if clerk.get("loaded"):
                    diagnostics["clerk"] = {
                        "loaded": clerk.get("loaded"),
                        "session_id": mask_value(clerk.get("session_id")),
                        "user_id": mask_value(clerk.get("user_id")),
                        "jwt_available": clerk.get("jwt_available") or "no",
                        "sessions": [
                            {
                                "id": mask_value(item.get("id")) if isinstance(item, dict) else None,
                                "status": item.get("status") if isinstance(item, dict) else None,
                                "user_id": mask_value(item.get("user_id")) if isinstance(item, dict) else None,
                            }
                            for item in (clerk.get("sessions") or [])
                        ],
                    }
        except Exception as exc:
            page_diag["evaluate_error"] = str(exc)
        diagnostics["pages"].append(page_diag)
    diagnostics["storage_keys"] = sorted(set(str(key) for key in diagnostics["storage_keys"] if key))
    return diagnostics


def append_debug_log(event: dict[str, Any]) -> None:
    try:
        DEFAULT_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DEFAULT_DEBUG_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        pass


def mask_value(value: Any) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 10:
        return text
    return f"{text[:6]}...{text[-4:]}"


def credentials_from_browser_state(context: Any, *, urls: list[str]) -> KaviloCredentials | None:
    candidates = credentials_candidates_from_browser_state(context, urls=urls)
    return candidates[0] if candidates else None


def credentials_from_clerk_js(context: Any) -> KaviloCredentials | None:
    for page in list(getattr(context, "pages", []) or []):
        try:
            state = page.evaluate(
                """async () => {
                    const clerk = window.Clerk;
                    if (!clerk?.session) return null;
                    let token = null;
                    let tokenError = null;
                    try {
                        token = await clerk.session.getToken({ template: "convex" });
                    } catch (error) {
                        tokenError = String(error);
                    }
                    if (!token) {
                        try {
                            token = await clerk.session.getToken();
                        } catch (error) {
                            tokenError = tokenError || String(error);
                        }
                    }
                    const user = clerk.user || clerk.session?.user || null;
                    const email =
                        user?.primaryEmailAddress?.emailAddress ||
                        user?.emailAddresses?.[0]?.emailAddress ||
                        user?.publicMetadata?.email ||
                        null;
                    return {
                        session_id: clerk.session?.id || null,
                        user_id: user?.id || clerk.session?.user?.id || null,
                        email,
                        session_token: token || null,
                        token_error: tokenError,
                    };
                }"""
            )
        except Exception:
            continue
        if not isinstance(state, dict):
            continue
        session_token = str(state.get("session_token") or "")
        if not session_token or session_token.count(".") != 2:
            continue
        payload = decode_jwt_payload(session_token)
        session_id = str(state.get("session_id") or payload.get("sid") or "")
        if not session_id:
            continue
        return KaviloCredentials(
            client_token="",
            session_id=session_id,
            user_id=str(state.get("user_id") or payload.get("sub") or "") or None,
            email=str(state.get("email") or payload.get("email") or "") or None,
            session_token=session_token,
            session_expires_at=coerce_int(payload.get("exp")),
        )
    return None


def credentials_candidates_from_browser_state(context: Any, *, urls: list[str]) -> list[KaviloCredentials]:
    cookies: list[dict[str, Any]] = []
    for source_urls in (None, urls):
        try:
            if source_urls is None:
                cookies.extend(context.cookies())
            else:
                cookies.extend(context.cookies(source_urls))
        except Exception:
            pass
    cookies.extend(cdp_all_cookies(context))

    for page in list(getattr(context, "pages", []) or []):
        try:
            state = page.evaluate(
                """async () => {
                    const rows = [];
                    try {
                        for (const part of document.cookie.split(";")) {
                            const trimmed = part.trim();
                            if (!trimmed) continue;
                            const index = trimmed.indexOf("=");
                            rows.push({
                                name: index >= 0 ? trimmed.slice(0, index) : trimmed,
                                value: index >= 0 ? trimmed.slice(index + 1) : "",
                            });
                        }
                    } catch {}
                    for (const storageName of ["localStorage", "sessionStorage"]) {
                        try {
                            const storage = window[storageName];
                            for (let index = 0; index < storage.length; index += 1) {
                                const key = storage.key(index);
                                rows.push({ name: `${storageName}:${key}`, value: storage.getItem(key) || "" });
                            }
                        } catch {}
                    }
                    try {
                        if (window.Clerk?.session?.id) {
                            rows.push({ name: "window.Clerk.session.id", value: window.Clerk.session.id });
                        }
                        for (const session of window.Clerk?.client?.sessions || []) {
                            if (session?.id) rows.push({ name: "window.Clerk.client.session.id", value: session.id });
                        }
                    } catch {}
                    return rows;
                }"""
            )
            if isinstance(state, list):
                cookies.extend(item for item in state if isinstance(item, dict))
        except Exception:
            pass

    return credentials_candidates_from_cookies(cookies)


def cdp_all_cookies(context: Any) -> list[dict[str, Any]]:
    cookies: list[dict[str, Any]] = []
    seen = set()
    for page in list(getattr(context, "pages", []) or []):
        try:
            session = context.new_cdp_session(page)
            try:
                payload = session.send("Network.getAllCookies")
            finally:
                try:
                    session.detach()
                except Exception:
                    pass
            for item in payload.get("cookies", []) if isinstance(payload, dict) else []:
                if not isinstance(item, dict):
                    continue
                key = (item.get("name"), item.get("domain"), item.get("path"), item.get("value"))
                if key in seen:
                    continue
                seen.add(key)
                cookies.append(item)
        except Exception:
            continue
    return cookies


def credentials_from_cookies(cookies: list[dict[str, Any]]) -> KaviloCredentials | None:
    candidates = credentials_candidates_from_cookies(cookies)
    return candidates[0] if candidates else None


def credentials_candidates_from_cookies(cookies: list[dict[str, Any]]) -> list[KaviloCredentials]:
    cookie_map = {str(item.get("name") or ""): str(item.get("value") or "") for item in cookies}
    client_token = cookie_map.get("__client")
    if not client_token:
        for name, value in cookie_map.items():
            if name == "__client" or name.endswith(":__client"):
                client_token = value
                break
    active_context = cookie_map.get("clerk_active_context", "")
    session_ids: list[str] = []
    if active_context.startswith("sess_"):
        session_ids.append(active_context.split(":", 1)[0])
    for value in cookie_map.values():
        for match in re.finditer(r"(sess_[A-Za-z0-9_-]+)", value):
            session_ids.append(match.group(1))
    session_ids = list(dict.fromkeys(session_ids))
    if not client_token or not session_ids:
        return []
    return [KaviloCredentials(client_token=client_token, session_id=session_id) for session_id in session_ids]


def validate_credentials(credentials: KaviloCredentials) -> KaviloCredentials | None:
    validated, _ = validate_credentials_with_error(credentials)
    return validated


def validate_credentials_with_error(credentials: KaviloCredentials, context: Any = None) -> tuple[KaviloCredentials | None, str]:
    try:
        from sdk.kavilo import KaviloClient
        import requests

        session = requests.Session()
        if context is not None:
            try:
                playwright_cookies = []
                try:
                    playwright_cookies.extend(context.cookies())
                except Exception:
                    pass
                playwright_cookies.extend(cdp_all_cookies(context))
                for cookie in playwright_cookies:
                    session.cookies.set(
                        cookie["name"],
                        cookie["value"],
                        domain=cookie.get("domain", ""),
                        path=cookie.get("path", "/"),
                    )
            except Exception as exc:
                print(f"Warning: Failed to copy browser cookies to session: {exc}", file=sys.stderr)

        client = KaviloClient(
            client_token=credentials.client_token,
            session_id=credentials.session_id,
            project_id=credentials.project_id,
            config_path=None,
            session=session,
        )
        client.refresh_session_token()
        return KaviloCredentials(
            client_token=client.credentials.client_token,
            session_id=client.credentials.session_id,
            project_id=client.project_id or credentials.project_id,
            user_id=client.credentials.user_id,
            email=client.credentials.email,
            session_token=client.credentials.session_token,
            session_expires_at=client.credentials.session_expires_at,
        ), ""
    except Exception as exc:
        return None, str(exc)


def enrich_credentials(
    credentials: KaviloCredentials,
    *,
    referral_code: str | None,
    ensure_welcome: bool,
    context: Any = None,
) -> KaviloCredentials:
    try:
        from sdk.kavilo import KaviloClient
        import requests

        session = requests.Session()
        if context is not None:
            try:
                playwright_cookies = []
                try:
                    playwright_cookies.extend(context.cookies())
                except Exception:
                    pass
                playwright_cookies.extend(cdp_all_cookies(context))
                for cookie in playwright_cookies:
                    session.cookies.set(
                        cookie["name"],
                        cookie["value"],
                        domain=cookie.get("domain", ""),
                        path=cookie.get("path", "/"),
                    )
            except Exception as exc:
                print(f"Warning: Failed to copy browser cookies to session: {exc}", file=sys.stderr)

        client = KaviloClient(
            client_token=credentials.client_token,
            session_id=credentials.session_id,
            project_id=credentials.project_id,
            user_id=credentials.user_id,
            email=credentials.email,
            session_token=credentials.session_token,
            session_expires_at=credentials.session_expires_at,
            config_path=None,
            session=session,
        )
        if client.credentials.session_is_expiring():
            client.refresh_session_token()
        remaining_credits = None
        if ensure_welcome:
            try:
                welcome = client.ensure_welcome_credits(referral_code=referral_code)
                if isinstance(welcome, dict):
                    remaining_credits = coerce_int(
                        welcome.get("remainingCredits")
                        or welcome.get("userRemainingCredits")
                        or welcome.get("credits")
                        or welcome.get("balance")
                    )
            except Exception as exc:
                print(f"Warning: welcome/referral credit sync failed: {exc}", file=sys.stderr)

        if remaining_credits is None:
            try:
                remaining_credits = coerce_int(client.get_remaining_credits())
            except Exception:
                pass
        try:
            client.discover_project_id(persist=False)
        except Exception:
            pass
        referral_status: dict[str, Any] = {}
        try:
            referral_status = client.get_referral_program_status()
        except Exception as exc:
            print(f"Warning: referral status lookup failed: {exc}", file=sys.stderr)
        return KaviloCredentials(
            client_token=client.credentials.client_token,
            session_id=client.credentials.session_id,
            project_id=client.project_id or credentials.project_id,
            user_id=client.credentials.user_id,
            email=client.credentials.email,
            session_token=client.credentials.session_token,
            session_expires_at=client.credentials.session_expires_at,
            referral_code=referral_status.get("referralCode") or extract_referral_code(referral_status.get("referralPath")),
            referral_path=referral_status.get("referralPath"),
            referral_signup_bonus_credits=coerce_int(referral_status.get("referralSignupBonusCredits")),
            first_purchase_rebate_percent=coerce_int(referral_status.get("firstPurchaseRebatePercent")),
            remaining_credits=remaining_credits,
        )
    except Exception as exc:
        raise RuntimeError(f"Kavilo credential validation/enrichment failed: {exc}") from exc


def save_credentials(path: Path, credentials: KaviloCredentials, *, label: str) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label)
    write_config(path, data)


def sync_proxycanvas_config(path: Path, credentials: KaviloCredentials, *, label: str) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label)
    write_config(path, data)


def merge_credentials(data: dict[str, Any], credentials: KaviloCredentials, *, label: str) -> None:
    data.setdefault("app_url", DEFAULT_APP_URL)
    data.setdefault("clerk_url", DEFAULT_CLERK_URL)
    data.setdefault("convex_url", DEFAULT_CONVEX_URL)
    data.setdefault("clerk_api_version", "2026-05-12")
    data.setdefault("clerk_js_version", "6.20.0")
    data.setdefault("timeout", 60)
    data.setdefault("generation_timeout", 1200)
    data.setdefault("poll_interval", 3)

    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        accounts = []

    effective_label = label
    if not effective_label or effective_label == "default":
        effective_label = credentials.email or credentials.user_id or credentials.session_id or label or "default"

    record = {
        "label": effective_label,
        "email": credentials.email or "",
        "user_id": credentials.user_id or "",
        "session_id": credentials.session_id,
        "client_token": credentials.client_token,
        "project_id": credentials.project_id or "",
        "session_token": credentials.session_token or "",
        "session_expires_at": credentials.session_expires_at or 0,
        "referral_code": credentials.referral_code or "",
        "referral_path": credentials.referral_path or "",
        "referral_signup_bonus_credits": credentials.referral_signup_bonus_credits,
        "first_purchase_rebate_percent": credentials.first_purchase_rebate_percent,
    }
    if credentials.remaining_credits is not None:
        record["remaining_credits"] = credentials.remaining_credits
        record["credits"] = credentials.remaining_credits

    replaced = False
    for index, account in enumerate(accounts):
        if not isinstance(account, dict):
            continue
        if (
            credentials.session_id and account.get("session_id") == credentials.session_id
        ) or (
            credentials.user_id and account.get("user_id") == credentials.user_id
        ) or (
            credentials.email and account.get("email") == credentials.email
        ) or (
            credentials.client_token and account.get("client_token") == credentials.client_token
        ):
            accounts[index] = {**account, **record}
            replaced = True
            break
    if not replaced:
        record["enabled"] = True
        accounts.append(record)

    data["accounts"] = accounts


def resolve_referral_code(args: argparse.Namespace) -> str | None:
    explicit = parse_referral_input(args.referral_code)
    if explicit:
        return explicit
    if not args.chain:
        return None
    for path in (args.data_file, args.proxycanvas_config):
        code = latest_saved_referral_code(path)
        if code:
            return code
    print("Warning: --chain was set, but no saved Kavilo referral code was found.", file=sys.stderr)
    try:
        manual = input("Enter Kavilo referral code for this signup, or press ENTER to continue without one: ").strip()
    except EOFError:
        manual = ""
    if manual:
        return parse_referral_input(manual)
    return None


def resolve_start_url(args: argparse.Namespace, *, referral_code: str | None) -> str:
    if args.start_url:
        return args.start_url
    if referral_code:
        return f"{DEFAULT_APP_URL}/zh/sign-up?ref={quote(referral_code)}"
    return DEFAULT_PRICING_URL


def latest_saved_referral_code(path: Path) -> str | None:
    try:
        data = load_existing_config(path)
    except Exception:
        return None
    accounts = data.get("accounts") if isinstance(data.get("accounts"), list) else []
    for account in reversed(accounts):
        if not isinstance(account, dict) or not account.get("enabled", True):
            continue
        code = normalize_referral_code(account.get("referral_code") or extract_referral_code(account.get("referral_path")))
        if code:
            return code
    return None


def normalize_referral_code(value: Any) -> str | None:
    code = re.sub(r"[^A-Za-z0-9]", "", str(value or "").strip()).upper()
    return code or None


def parse_referral_input(value: Any) -> str | None:
    return extract_referral_code(value) or normalize_referral_code(value)


def extract_referral_code(path_or_url: Any) -> str | None:
    text = str(path_or_url or "")
    match = re.search(r"(?:[?&]ref=)([A-Za-z0-9_-]+)", text)
    return normalize_referral_code(match.group(1) if match else None)


def coerce_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def decode_jwt_payload(token: str) -> dict[str, Any]:
    try:
        encoded = token.split(".")[1]
        encoded += "=" * ((4 - len(encoded) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_existing_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise RuntimeError(f"Refusing to overwrite unreadable JSON config: {path} ({exc})") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Refusing to overwrite non-object JSON config: {path}")
    return data


def print_safe_summary(credentials: KaviloCredentials, *, label: str) -> None:
    print("Done.")
    print(f"  label: {label}")
    print(f"  email: {credentials.email or '<unknown>'}")
    print(f"  user_id: {credentials.user_id or '<unknown>'}")
    print(f"  session_id: {credentials.session_id}")
    print(f"  project_id: {credentials.project_id or '<unknown>'}")
    print(f"  referral_code: {credentials.referral_code or '<unknown>'}")
    print(f"  has_client_token: {bool(credentials.client_token)}")
    print(f"  has_session_token: {bool(credentials.session_token)}")
    print(f"  session_expires_at: {credentials.session_expires_at or 0}")


if __name__ == "__main__":
    raise SystemExit(main())
