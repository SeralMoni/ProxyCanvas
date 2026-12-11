from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


TOOL_ROOT = Path(__file__).resolve().parents[1]
PROXYCANVAS_ROOT = Path(__file__).resolve().parents[3]

DEFAULT_API_URL = "https://api.weavy.ai"
DEFAULT_APP_URL = "https://app.weavy.ai"
DEFAULT_APP_VERSION = "4.1.557"
DEFAULT_FIREBASE_API_KEY = os.environ.get("WEAVY_FIREBASE_API_KEY", "")
DEFAULT_MODEL_CREDITS = {"auto": 1, "low": 1, "medium": 9, "high": 37}
FIREBASE_DB_NAME = "firebaseLocalStorageDb"
FIREBASE_STORE_NAME = "firebaseLocalStorage"
FIREBASE_KEY_PREFIX = "firebase:authUser:"


DEFAULT_PROFILE_DIR = TOOL_ROOT / "runtime" / "browser-profiles" / "weavy" / "default"
DEFAULT_DATA_FILE = TOOL_ROOT / "data" / "weavy" / "accounts.json"
DEFAULT_PROXYCANVAS_CONFIG = PROXYCANVAS_ROOT / "config" / "weavy_config.json"


@dataclass
class WeavyCredentials:
    api_key: str
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: int | None = None
    uid: str | None = None
    email: str | None = None


READ_FIREBASE_AUTH_JS = """async ({dbName, storeName, keyPrefix}) => {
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
}"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Log in to app.weavy.ai, import Firebase credentials, and sync them to ProxyCanvas.",
    )
    parser.add_argument("--label", default="default", help="Account label saved in accounts[].")
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=DEFAULT_PROFILE_DIR,
        help="Persistent browser profile used for Weavy login.",
    )
    parser.add_argument(
        "--data-file",
        type=Path,
        default=DEFAULT_DATA_FILE,
        help="auto-token-tool owned Weavy credential store.",
    )
    parser.add_argument(
        "--proxycanvas-config",
        type=Path,
        default=DEFAULT_PROXYCANVAS_CONFIG,
        help="ProxyCanvas config/weavy_config.json sync target.",
    )
    parser.add_argument(
        "--channel",
        default="msedge",
        choices=("msedge", "chrome", "chromium"),
        help="Browser channel for visible login.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=300,
        help="How long to wait for login credentials.",
    )
    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="Keep browser open after credentials are imported.",
    )
    parser.add_argument(
        "--no-sync-config",
        action="store_true",
        help="Only save scripts/auto_token_tool/data/weavy/accounts.json.",
    )
    parser.add_argument(
        "--no-refresh",
        action="store_true",
        help="Do not immediately refresh the short-lived Firebase ID token.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is required. Install it in this Python environment first.", file=sys.stderr)
        return 1

    args.profile_dir.mkdir(parents=True, exist_ok=True)

    print(f"Opening {DEFAULT_APP_URL}")
    print("Please complete Weavy login in the browser window. I will wait for Firebase credentials...")

    credentials: WeavyCredentials | None = None
    with sync_playwright() as playwright:
        context, browser, process = open_browser_context(
            playwright,
            channel=args.channel,
            profile_dir=args.profile_dir,
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(DEFAULT_APP_URL, wait_until="domcontentloaded", timeout=60_000)
            credentials = wait_for_credentials(page, timeout_seconds=args.timeout_seconds)
        finally:
            if args.keep_open and credentials is not None:
                print("Credentials imported. Browser is staying open because --keep-open was set.")
                input("Press ENTER here when you want to close the browser...")
            close_browser(context, browser, process)

    if credentials is None:
        print("Timed out before Weavy Firebase credentials were found.", file=sys.stderr)
        return 1

    if not args.no_refresh and credentials.refresh_token:
        credentials = refresh_credentials(credentials)

    save_credentials(args.data_file, credentials, label=args.label)
    print(f"Saved auto-token-tool Weavy credentials: {args.data_file}")

    if not args.no_sync_config:
        sync_proxycanvas_config(args.proxycanvas_config, credentials, label=args.label)
        print(f"Merged ProxyCanvas Weavy config: {args.proxycanvas_config}")

    print_safe_summary(credentials, label=args.label)
    return 0


def open_browser_context(playwright: Any, *, channel: str, profile_dir: Path) -> tuple[Any, Any, Any]:
    if channel == "chromium":
        context = playwright.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            args=["--no-first-run", "--no-default-browser-check"],
        )
        return context, None, None

    browser_exe = find_browser_exe(channel)
    port = find_free_port()
    private_flag = "--inprivate" if channel == "msedge" else "--incognito"
    args = [
        browser_exe,
        private_flag,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-popup-blocking",
        "--disable-session-crashed-bubble",
        "--start-maximized",
        "--window-position=0,0",
        "about:blank",
    ]
    if channel == "msedge":
        args.extend(
            [
                "--disable-features=msEdgeSignIn,EdgeSigninIntercept,msSingleSignOnOSForPrimaryAccount,msAADWebSSO",
            ]
        )

    if sys.platform == "win32":
        process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    else:
        process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    endpoint = f"http://127.0.0.1:{port}"
    last_error: Exception | None = None
    browser = None
    for _ in range(80):
        try:
            browser = playwright.chromium.connect_over_cdp(endpoint)
            break
        except Exception as exc:
            last_error = exc
            time.sleep(0.25)
    if browser is None:
        raise RuntimeError(f"Could not connect to real browser over CDP: {last_error}")
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    return context, browser, process


def close_browser(context: Any, browser: Any, process: Any) -> None:
    try:
        if browser is not None:
            browser.close()
        else:
            context.close()
    except Exception:
        pass
    if process is not None and process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception:
            try:
                process.kill()
                process.wait(timeout=2)
            except Exception:
                pass


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def find_browser_exe(channel: str) -> str:
    candidates: list[str]
    if channel == "msedge":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    elif channel == "chrome":
        candidates = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    else:
        raise RuntimeError(f"Real browser mode does not support channel: {channel}")

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    raise RuntimeError(f"Cannot find browser executable for channel={channel}. Try --channel chromium.")


def wait_for_credentials(page: Any, *, timeout_seconds: int) -> WeavyCredentials | None:
    deadline = time.time() + timeout_seconds
    last_error = ""

    while time.time() < deadline:
        try:
            raw = page.evaluate(
                READ_FIREBASE_AUTH_JS,
                {
                    "dbName": FIREBASE_DB_NAME,
                    "storeName": FIREBASE_STORE_NAME,
                    "keyPrefix": FIREBASE_KEY_PREFIX,
                },
            )
            credentials = credentials_from_indexeddb_row(raw)
            if credentials and (credentials.refresh_token or credentials.id_token):
                return credentials
        except Exception as exc:
            last_error = str(exc)

        page.wait_for_timeout(1000)

    if last_error:
        print(f"Last IndexedDB read error: {last_error}", file=sys.stderr)
    return None


def credentials_from_indexeddb_row(raw: Any) -> WeavyCredentials | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get("value") if isinstance(raw.get("value"), dict) else raw
    manager = value.get("stsTokenManager") if isinstance(value.get("stsTokenManager"), dict) else {}
    return WeavyCredentials(
        api_key=str(value.get("apiKey") or DEFAULT_FIREBASE_API_KEY),
        refresh_token=manager.get("refreshToken"),
        id_token=manager.get("accessToken"),
        expires_at=to_int(manager.get("expirationTime")),
        uid=value.get("uid"),
        email=value.get("email"),
    )


def refresh_credentials(credentials: WeavyCredentials) -> WeavyCredentials:
    api_key = credentials.api_key or DEFAULT_FIREBASE_API_KEY
    if not api_key:
        print("Warning: set WEAVY_FIREBASE_API_KEY to refresh this Weavy account", file=sys.stderr)
        return credentials
    try:
        import requests

        response = requests.post(
            f"https://securetoken.googleapis.com/v1/token?key={api_key}",
            data={"grant_type": "refresh_token", "refresh_token": credentials.refresh_token},
            headers={"content-type": "application/x-www-form-urlencoded"},
            timeout=60,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}")
        data = response.json()
        id_token = data.get("id_token") or data.get("access_token")
        if not id_token:
            raise RuntimeError("Firebase refresh response has no id_token")
        expires_in = to_int(data.get("expires_in")) or 3600
        return WeavyCredentials(
            api_key=api_key,
            refresh_token=data.get("refresh_token") or credentials.refresh_token,
            id_token=id_token,
            expires_at=int(time.time() * 1000) + expires_in * 1000,
            uid=data.get("user_id") or credentials.uid,
            email=credentials.email,
        )
    except Exception as exc:
        print(f"Warning: token import succeeded, but immediate refresh failed: {type(exc).__name__}", file=sys.stderr)
        return credentials


def save_credentials(path: Path, credentials: WeavyCredentials, *, label: str) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label)
    write_config(path, data)


def sync_proxycanvas_config(path: Path, credentials: WeavyCredentials, *, label: str) -> None:
    path = path.resolve()
    data = load_existing_config(path)
    merge_credentials(data, credentials, label=label)
    write_config(path, data)


def merge_credentials(data: dict[str, Any], credentials: WeavyCredentials, *, label: str) -> None:
    data.setdefault("api_url", DEFAULT_API_URL)
    data.setdefault("app_url", DEFAULT_APP_URL)
    data.setdefault("app_version", DEFAULT_APP_VERSION)
    if not data.get("api_key"):
        data["api_key"] = credentials.api_key or DEFAULT_FIREBASE_API_KEY
    data.setdefault("timeout", 60)
    data.setdefault("generation_timeout", 1200)
    data.setdefault("poll_interval", 3)
    data.setdefault("token_leeway_seconds", 300)
    data.setdefault("model_credits", DEFAULT_MODEL_CREDITS.copy())

    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        accounts = []

    effective_label = label
    if not effective_label or effective_label == "default":
        effective_label = credentials.email or credentials.uid or label or "default"

    record = {
        "label": effective_label,
        "email": credentials.email or "",
        "uid": credentials.uid or "",
        "api_key": credentials.api_key or DEFAULT_FIREBASE_API_KEY,
        "refresh_token": credentials.refresh_token or "",
        "id_token": credentials.id_token or "",
        "expires_at": credentials.expires_at or 0,
    }

    replaced = False
    for index, account in enumerate(accounts):
        if not isinstance(account, dict):
            continue
        if (
            credentials.refresh_token and account.get("refresh_token") == credentials.refresh_token
        ) or (
            credentials.id_token and account.get("id_token") == credentials.id_token
        ) or (
            credentials.uid and account.get("uid") == credentials.uid
        ) or (
            credentials.email and account.get("email") == credentials.email
        ):
            merged = {**account, **record}
            accounts[index] = merged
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


def to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def print_safe_summary(credentials: WeavyCredentials, *, label: str) -> None:
    email = credentials.email or "<unknown>"
    uid = credentials.uid or "<unknown>"
    expires_at = credentials.expires_at or 0
    print("Done.")
    print(f"  label: {label}")
    print(f"  email: {email}")
    print(f"  uid: {uid}")
    print(f"  has_refresh_token: {bool(credentials.refresh_token)}")
    print(f"  has_id_token: {bool(credentials.id_token)}")
    print(f"  expires_at: {expires_at}")


if __name__ == "__main__":
    raise SystemExit(main())
