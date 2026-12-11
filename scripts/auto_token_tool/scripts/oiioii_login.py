from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import sys
import time
from pathlib import Path
from typing import Any


TOOL_ROOT = Path(__file__).resolve().parents[1]
PROXYCANVAS_ROOT = Path(__file__).resolve().parents[3]
SRC_ROOT = TOOL_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
if str(PROXYCANVAS_ROOT) not in sys.path:
    sys.path.insert(0, str(PROXYCANVAS_ROOT))

from auto_token_tool.browser import (  # noqa: E402
    BrowserSession,
    install_blank_popup_cleanup,
    install_external_popup_guard,
)
from auto_token_tool.config import AppConfig  # noqa: E402


DEFAULT_APP_URL = "https://www.oiioii.ai"
DEFAULT_PROFILE_ROOT = TOOL_ROOT / "runtime" / "browser-profiles" / "oiioii"
DEFAULT_PROFILE_DIR = DEFAULT_PROFILE_ROOT / "default"
DEFAULT_DATA_FILE = TOOL_ROOT / "data" / "oiioii" / "accounts.json"
DEFAULT_PROXYCANVAS_CONFIG = PROXYCANVAS_ROOT / "config" / "oiioii_accounts.json"
DEFAULT_SUPABASE_ANON_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InVndnV6ZXN0eXlwYm1jZnVycmJkIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NjEyMTU4NTEsImV4cCI6MjA3Njc5MTg1MX0."
    "Z1qdxtK0PLF5NV1yXrI9s_W2Hurdxo143DBzuUuajh0"
)
SUPABASE_STORAGE_KEY = "sb-spb-auth-token"


@dataclass
class OiiOiiCredentials:
    access_token: str
    refresh_token: str | None = None
    expires_at: int | None = None
    user_id: str | None = None
    email: str | None = None
    nickname: str | None = None
    available_points: int | None = None
    frozen_points: int | None = None
    total_points: int | None = None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Log in to OiiOii, import Supabase credentials, and sync them to ProxyCanvas.",
    )
    parser.add_argument("--label", default="default", help="Account label saved in accounts[].")
    parser.add_argument("--profile-dir", type=Path, default=None, help="Browser profile directory. Defaults to a fresh isolated profile for each run.")
    parser.add_argument("--data-file", type=Path, default=DEFAULT_DATA_FILE, help="auto-token-tool owned OiiOii credential store.")
    parser.add_argument("--proxycanvas-config", type=Path, default=DEFAULT_PROXYCANVAS_CONFIG, help="ProxyCanvas config/oiioii_accounts.json sync target.")
    parser.add_argument("--channel", default="msedge", choices=("msedge", "chrome", "chromium"), help="Browser channel for visible login.")
    parser.add_argument("--reuse-profile", action="store_true", help=f"Reuse the shared OiiOii browser profile at {DEFAULT_PROFILE_DIR}.")
    parser.add_argument("--timeout-seconds", type=int, default=300, help="How long to wait for Supabase localStorage.")
    parser.add_argument("--keep-open", action="store_true", help="Keep browser open after credentials are imported. This is the default for OiiOii.")
    parser.add_argument("--close-on-success", action="store_true", help="Close the browser automatically after credentials are saved.")
    parser.add_argument("--no-sync-config", action="store_true", help="Only save scripts/auto_token_tool/data/oiioii/accounts.json.")
    parser.add_argument("--no-refresh", action="store_true", help="Do not refresh/enrich account points after import.")
    parser.add_argument("--start-url", default=DEFAULT_APP_URL, help="Override the OiiOii page opened for login/import.")
    parser.add_argument("--anon-key", default=DEFAULT_SUPABASE_ANON_KEY, help="Supabase anon key used for refresh.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    browser_session = create_browser_session(args)

    print(f"Opening {args.start_url}")
    print(f"Browser profile: {browser_session.profile_dir}")
    print("Please complete OiiOii login in the browser window. I will wait for Supabase credentials...")

    credentials: OiiOiiCredentials | None = None
    page = None
    browser_session.__enter__()
    try:
        page = browser_session.page
        if page is None:
            raise RuntimeError("Browser page was not created.")
        open_start_page(page, args.start_url)
        credentials = wait_for_credentials(page.context, timeout_seconds=args.timeout_seconds)
    except Exception:
        if page is not None:
            print("OiiOii credentials were not imported yet. I am leaving the browser open so the login is not lost.")
            keep_browser_open_until_interrupt(page)
        close_browser_preserving_profile(browser_session)
        raise

    if credentials is None:
        if page is not None:
            print("Timed out before OiiOii Supabase credentials were found. Browser is staying open for manual recovery.", file=sys.stderr)
            keep_browser_open_until_interrupt(page)
        close_browser_preserving_profile(browser_session)
        print("Timed out before OiiOii Supabase credentials were found.", file=sys.stderr)
        return 1

    try:
        if not args.no_refresh:
            credentials = enrich_credentials(credentials, anon_key=args.anon_key)

        save_credentials(args.data_file, credentials, label=args.label, anon_key=args.anon_key, profile_dir=browser_session.profile_dir)
        print(f"Saved auto-token-tool OiiOii credentials: {args.data_file}")

        if not args.no_sync_config:
            sync_proxycanvas_config(args.proxycanvas_config, credentials, label=args.label, anon_key=args.anon_key, profile_dir=browser_session.profile_dir)
            print(f"Merged ProxyCanvas OiiOii config: {args.proxycanvas_config}")

        print_safe_summary(credentials, label=args.label)
        should_close_now = bool(args.close_on_success and not args.keep_open)
        if should_close_now:
            close_browser_preserving_profile(browser_session)
        elif page is not None:
            print("Credentials saved. Browser is staying open.")
            keep_browser_open_until_interrupt(page)
            close_browser_preserving_profile(browser_session)
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        if page is not None:
            print("Save/sync failed. Browser is staying open so the login is not lost.", file=sys.stderr)
            keep_browser_open_until_interrupt(page)
        close_browser_preserving_profile(browser_session)
        return 1


def create_browser_session(args: argparse.Namespace) -> BrowserSession:
    config = AppConfig(root_dir=TOOL_ROOT)
    config.browser.channel = args.channel
    config.browser.headless = False
    config.browser.keep_open = True
    config.browser.profile_root = str(DEFAULT_PROFILE_ROOT)
    session = BrowserSession(config, "login-001", keep_open=True, private_mode=False)
    if args.profile_dir:
        session.profile_dir = Path(args.profile_dir)
    elif args.reuse_profile:
        session.profile_dir = DEFAULT_PROFILE_DIR
    return session


def close_browser_preserving_profile(browser_session: BrowserSession) -> None:
    browser_session.close(remove_profile=False, close_browser=True)


def open_start_page(page: Any, start_url: str) -> None:
    install_external_popup_guard(page)
    install_blank_popup_cleanup(page)
    page.bring_to_front()
    try:
        page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)
        page.bring_to_front()
        print(f"Browser page opened: {page.url}")
    except Exception as exc:
        print(f"Warning: could not open OiiOii start URL automatically: {exc}", file=sys.stderr)
        print(f"Please navigate the opened browser to: {start_url}")
    for existing in list(getattr(page.context, "pages", []) or []):
        if existing is page:
            continue
        try:
            if existing.url == "about:blank":
                existing.close()
        except Exception:
            pass


def keep_browser_open_until_interrupt(page: Any) -> None:
    print("浏览器会保持打开。需要结束脚本时，在这个命令行窗口按 Ctrl+C。")
    try:
        while True:
            page.wait_for_timeout(1000)
    except KeyboardInterrupt:
        print("\n收到退出信号，正在关闭浏览器。")
    except Exception:
        print("检测到浏览器已关闭，正在结束脚本。")


def wait_for_credentials(context: Any, *, timeout_seconds: int) -> OiiOiiCredentials | None:
    deadline = time.time() + timeout_seconds
    last_status_at = 0.0
    last_error = ""
    while time.time() < deadline:
        try:
            credentials = credentials_from_browser_state(context)
            now = time.time()
            if now - last_status_at >= 5:
                print_wait_status(context, credentials=credentials, seconds_left=max(0, int(deadline - now)))
                last_status_at = now
            if credentials:
                return credentials
        except Exception as exc:
            last_error = str(exc)
        time.sleep(1)
    if last_error:
        print(f"Last localStorage read error: {last_error}", file=sys.stderr)
    return None


def credentials_from_browser_state(context: Any) -> OiiOiiCredentials | None:
    candidates: list[str] = []
    for page in list(getattr(context, "pages", []) or []):
        try:
            state = page.evaluate(
                """(storageKey) => {
                    const values = [];
                    for (const storageName of ["localStorage", "sessionStorage"]) {
                        try {
                            const storage = window[storageName];
                            const direct = storage.getItem(storageKey);
                            if (direct) values.push(direct);
                            for (let index = 0; index < storage.length; index += 1) {
                                const key = storage.key(index);
                                const value = storage.getItem(key);
                                if (key && key.includes(storageKey) && value) values.push(value);
                            }
                        } catch {}
                    }
                    return values;
                }""",
                SUPABASE_STORAGE_KEY,
            )
            if isinstance(state, list):
                candidates.extend(str(item) for item in state if item)
        except Exception:
            continue

    for raw in candidates:
        credentials = credentials_from_storage_value(raw)
        if credentials:
            return credentials
    return None


def credentials_from_storage_value(raw: str) -> OiiOiiCredentials | None:
    try:
        from sdk.oiioii import OiiOiiClient

        parsed = OiiOiiClient.parse_local_storage(raw)
        access_token = str(parsed.get("access_token") or "")
        if not access_token:
            return None
        return OiiOiiCredentials(
            access_token=access_token,
            refresh_token=parsed.get("refresh_token"),
            expires_at=coerce_int(parsed.get("expires_at")),
            user_id=parsed.get("user_id"),
            email=parsed.get("email"),
            nickname=parsed.get("nickname"),
        )
    except Exception:
        return None


def print_wait_status(context: Any, *, credentials: OiiOiiCredentials | None, seconds_left: int) -> None:
    page_url = "-"
    storage_keys: list[str] = []
    for page in list(getattr(context, "pages", []) or []):
        try:
            if page.url and page.url != "about:blank":
                page_url = page.url
                break
        except Exception:
            pass
    for page in list(getattr(context, "pages", []) or []):
        try:
            keys = page.evaluate(
                """() => {
                    const values = [];
                    for (const storageName of ["localStorage", "sessionStorage"]) {
                        try {
                            const storage = window[storageName];
                            for (let index = 0; index < storage.length; index += 1) {
                                values.push(`${storageName}:${storage.key(index)}`);
                            }
                        } catch {}
                    }
                    return values;
                }"""
            )
            if isinstance(keys, list):
                storage_keys.extend(str(item) for item in keys[:12])
        except Exception:
            pass
    storage_preview = ",".join(storage_keys[:8]) or "-"
    account = credentials.email or credentials.user_id if credentials else "-"
    print(
        "Waiting OiiOii login... "
        f"seconds_left={seconds_left} url={page_url} "
        f"credentials={'yes' if credentials else 'no'} account={account} "
        f"storage=[{storage_preview}]"
    )


def enrich_credentials(credentials: OiiOiiCredentials, *, anon_key: str | None) -> OiiOiiCredentials:
    try:
        from sdk.oiioii import OiiOiiClient

        client = OiiOiiClient(
            access_token=credentials.access_token,
            refresh_token=credentials.refresh_token,
            expires_at=credentials.expires_at,
            user_id=credentials.user_id,
            email=credentials.email,
            nickname=credentials.nickname,
            anon_key=anon_key,
        )
        if client.credentials.is_expiring() and credentials.refresh_token and anon_key:
            client.refresh_access_token()
        try:
            points = client.get_points()
        except Exception as exc:
            print(f"Warning: OiiOii points lookup failed: {exc}", file=sys.stderr)
            points = None
        return OiiOiiCredentials(
            access_token=client.credentials.access_token,
            refresh_token=client.credentials.refresh_token,
            expires_at=client.credentials.expires_at,
            user_id=client.credentials.user_id,
            email=client.credentials.email,
            nickname=client.credentials.nickname,
            available_points=points.available_points if points else credentials.available_points,
            frozen_points=points.frozen_points if points else credentials.frozen_points,
            total_points=points.total_points if points else credentials.total_points,
        )
    except Exception as exc:
        print(f"Warning: OiiOii credential enrichment failed: {exc}", file=sys.stderr)
        return credentials


def save_credentials(path: Path, credentials: OiiOiiCredentials, *, label: str, anon_key: str | None, profile_dir: Path | None = None) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label, anon_key=anon_key, profile_dir=profile_dir)
    write_config(path, data)


def sync_proxycanvas_config(path: Path, credentials: OiiOiiCredentials, *, label: str, anon_key: str | None, profile_dir: Path | None = None) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label, anon_key=anon_key, profile_dir=profile_dir)
    write_config(path, data)


def merge_credentials(data: dict[str, Any], credentials: OiiOiiCredentials, *, label: str, anon_key: str | None, profile_dir: Path | None = None) -> None:
    data.setdefault("api_url", "https://api.oiioii.ai")
    data.setdefault("app_url", DEFAULT_APP_URL)
    data.setdefault("auth_url", "https://spb.oiioii.ai/auth/v1")
    data.setdefault("timeout", 60)
    data.setdefault("generation_timeout", 1200)
    data.setdefault("poll_interval", 3)
    if anon_key:
        data.setdefault("anon_key", anon_key)

    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        accounts = []

    effective_label = label
    if not effective_label or effective_label == "default":
        effective_label = credentials.email or credentials.user_id or label or "default"

    record: dict[str, Any] = {
        "label": effective_label,
        "email": credentials.email or "",
        "nickname": credentials.nickname or "",
        "user_id": credentials.user_id or "",
        "access_token": credentials.access_token,
        "refresh_token": credentials.refresh_token or "",
        "expires_at": credentials.expires_at or 0,
    }
    if credentials.available_points is not None:
        record["available_points"] = credentials.available_points
        record["credits"] = credentials.available_points
        record["remaining_credits"] = credentials.available_points
    if credentials.frozen_points is not None:
        record["frozen_points"] = credentials.frozen_points
    if credentials.total_points is not None:
        record["total_points"] = credentials.total_points
    if anon_key:
        record["anon_key"] = anon_key
    if profile_dir:
        record["profile_dir"] = str(Path(profile_dir).resolve())

    replaced = False
    for index, account in enumerate(accounts):
        if not isinstance(account, dict):
            continue
        if (
            credentials.user_id and account.get("user_id") == credentials.user_id
        ) or (
            credentials.email and account.get("email") == credentials.email
        ) or (
            credentials.refresh_token and account.get("refresh_token") == credentials.refresh_token
        ) or (
            credentials.access_token and account.get("access_token") == credentials.access_token
        ):
            accounts[index] = {**account, **record}
            replaced = True
            break
    if not replaced:
        record["enabled"] = True
        accounts.append(record)

    data["accounts"] = accounts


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


def coerce_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def mask(value: str | None, *, head: int = 6, tail: int = 6) -> str:
    text = str(value or "")
    if not text:
        return "<empty>"
    if len(text) <= head + tail:
        return text
    return f"{text[:head]}...{text[-tail:]}"


def print_safe_summary(credentials: OiiOiiCredentials, *, label: str) -> None:
    print("Done.")
    print(f"  label: {label}")
    print(f"  email: {credentials.email or '<unknown>'}")
    print(f"  nickname: {credentials.nickname or '<unknown>'}")
    print(f"  user_id: {credentials.user_id or '<unknown>'}")
    print(f"  available_points: {credentials.available_points if credentials.available_points is not None else '<unknown>'}")
    print(f"  frozen_points: {credentials.frozen_points if credentials.frozen_points is not None else '<unknown>'}")
    print(f"  has_access_token: {bool(credentials.access_token)} ({mask(credentials.access_token)})")
    print(f"  has_refresh_token: {bool(credentials.refresh_token)} ({mask(credentials.refresh_token)})")
    print(f"  expires_at: {credentials.expires_at or 0}")


if __name__ == "__main__":
    raise SystemExit(main())
