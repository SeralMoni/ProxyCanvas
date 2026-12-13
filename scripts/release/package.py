"""Build only in the disposable Git export prepared by build.py."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageDraw


def make_icon(path):
    # Mirror the application's 42 x 42 mark from public/proxycanvas.svg.
    image = Image.new("RGBA", (420, 420))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 419, 419), radius=160, fill="white")
    draw.line([(130, 110), (310, 110), (140, 310), (320, 310)], fill="#2563eb", width=40, joint="curve")
    for x, y, r, color in [(130, 110, 20, "#2563eb"), (320, 310, 20, "#2563eb"),
                            (300, 120, 35, "#38bdf8"), (130, 300, 35, "#2563eb")]:
        draw.ellipse((x-r, y-r, x+r, y+r), fill=color)
    image.resize((256, 256), Image.Resampling.LANCZOS).save(path)


def freeze():
    make_icon("ProxyCanvas.ico")
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", "ProxyCanvas", "--icon", "ProxyCanvas.ico", "--paths", "backend_v2",
        "--paths", ".", "--add-data", "ProxyCanvas.ico:.", "--add-data", "frontend_v2/dist:web",
        "--add-data", "config/provider_catalog.json:config",
        "--add-data", "config/defaults:config/defaults",
        "--add-data", "config/provider_presets:config/provider_presets",
        # Only the standalone SDK import helpers use browser automation.
        "--exclude-module", "playwright", "--hidden-import", "pystray._win32",
        "scripts/release/portable.py",
    ]
    subprocess.run(command, check=True)
    folder = Path("dist/ProxyCanvas")
    shutil.copy2("LICENSE", folder)
    shutil.copy2("scripts/release/使用说明.txt", folder)
    return folder


def verify(folder):
    # Start a copy, never the directory that will go into the archive.
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as busy:
        root = Path(tmp) / "免安装 测试" / "ProxyCanvas"
        shutil.copytree(folder, root)
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        preferred = busy.getsockname()[1]
        cfg = root / "config/app_settings.json"
        cfg.parent.mkdir()
        settings = {"server": {"backendPort": preferred}, "ui": {"theme": "dark"}}
        cfg.write_text(json.dumps(settings), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "TEMP", "TMP", "WINDIR", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        }}
        env["PATH"] = os.path.join(os.environ["SYSTEMROOT"], "System32")
        cmd = [str(root / "ProxyCanvas.exe"), "--no-browser"]
        proc = subprocess.Popen(cmd, cwd=tmp, env=env)
        try:
            for _ in range(450):
                if proc.poll() is not None:
                    raise RuntimeError(f"ProxyCanvas exited with code {proc.returncode}")
                try:
                    port = int((root / "runtime/port").read_text(encoding="ascii"))
                    break
                except (OSError, ValueError):
                    time.sleep(0.1)
            else:
                raise TimeoutError("ProxyCanvas startup timed out")
            assert port != preferred

            def request(path, method="GET", origin=None, expected=200):
                with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
                    conn.request(method, path, headers={"Origin": origin} if origin else {})
                    response = conn.getresponse()
                    assert response.status == expected, (path, response.status)
                    return response.read()

            page = request("/")
            assert b"<title>ProxyCanvas</title>" in page and request("/ops/accounts") == page
            assets = re.findall(rb'(/assets/[^"]+)', page)
            assert assets and all(len(request(asset.decode())) > 1000 for asset in assets)
            for path in ("capabilities", "providers", "jobs", "settings", "gallery"):
                data = json.loads(request("/api/" + path))
                assert data.get("success", True), path
                if path == "providers":
                    assert "lovart" in str(data) and "wavespeed" in str(data)
            request("/api/no-such-path", expected=404)
            path = "/api/provider-accounts/lovart/oauth"
            request(path, "POST", "https://example.org", 403)
            result = json.loads(request(path, "POST", f"http://127.0.0.1:{port}"))
            query = parse_qs(urlsplit(result["authorization_url"]).query)
            assert query["redirect_uri"] == [f"http://127.0.0.1:{port}{path}/callback"]
            assert json.loads(cfg.read_text(encoding="utf-8")) == settings
            assert (root / "config/providers.json").is_file()
            subprocess.run(cmd, cwd=tmp, env=env, check=True, timeout=20)
            assert proc.poll() is None and request("/") == page
            print("Portable verification passed")
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(10)


if __name__ == "__main__":
    verify(freeze())
