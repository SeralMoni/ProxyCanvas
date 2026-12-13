"""Windows portable entry point. No dependency on the current working directory."""
import ctypes
import msvcrt
import os
from pathlib import Path
import socket
import sys
import threading
import time
import traceback
import webbrowser

ROOT = Path(sys.executable).parent
LOG = ROOT / "logs" / "ProxyCanvas.log"
PORT = ROOT / "runtime" / "port"
HEADLESS = "--no-browser" in sys.argv


def open_ui(port):
    if not HEADLESS:
        webbrowser.open(f"http://127.0.0.1:{port}/")


def claim_instance(lock):
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        for _ in range(150):
            try:
                port = int(PORT.read_text(encoding="ascii"))
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    pass
            except (OSError, ValueError):
                time.sleep(0.1)
                continue
            open_ui(port)
            return False
        raise RuntimeError("已有实例尚未就绪，请检查日志。")
    PORT.unlink(missing_ok=True)
    return True


def mount_ui(app, web):
    from flask import abort, request, send_from_directory

    @app.before_request
    def local_requests_only():
        port = request.environ["SERVER_PORT"]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if request.host not in hosts:
            abort(403)
        origin = request.headers.get("Origin")
        if origin and origin not in {f"http://{host}" for host in hosts}:
            abort(403)
        if request.headers.get("Sec-Fetch-Site") == "cross-site" and request.path.startswith("/api/"):
            if not request.path.endswith("/oauth/callback"):
                abort(403)

    @app.get("/<path:path>")
    def frontend(path=""):
        if path == "api" or path.startswith("api/"):
            abort(404)
        if path.startswith("assets/") or path in ("proxycanvas.svg", "vite.svg"):
            return send_from_directory(web, path)
        return send_from_directory(web, "index.html", max_age=0)

    # The development backend has its own API documentation at /.
    app.view_functions["index"] = frontend


def run_tray(port, backend):
    import pystray
    from PIL import Image

    def quit_app(icon):
        if backend._JOB_STORE.list_jobs(active=True, limit=1):
            ctypes.windll.user32.MessageBoxW(0, "还有任务在处理中，请等任务结束后再退出。", "ProxyCanvas", 0x40)
            return
        icon.stop()

    def show(icon):
        icon.visible = True
        open_ui(port)

    def open_gallery():
        folder = Path(backend.config.OPENAI_SAVE_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    menu = pystray.Menu(
        pystray.MenuItem("打开工作台", lambda: open_ui(port), default=True),
        pystray.MenuItem("打开图片目录", open_gallery),
        pystray.MenuItem("查看运行日志", lambda: os.startfile(str(LOG))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出", quit_app),
    )
    icon = Image.open(Path(sys._MEIPASS) / "ProxyCanvas.ico")
    pystray.Icon("ProxyCanvas", icon, "ProxyCanvas", menu).run(setup=show)


def serve():
    from waitress import create_server
    import app as backend

    mount_ui(backend.app, Path(sys._MEIPASS) / "web")
    with socket.socket() as sock:
        preferred = backend.config.SERVER_PORT
        for port in range(preferred, min(65536, preferred + 100)):
            try:
                sock.bind(("127.0.0.1", port))
                break
            except OSError:
                continue
        else:
            sock.bind(("127.0.0.1", 0))
        server = create_server(backend.app, sockets=[sock], threads=12, channel_timeout=1200)
        port = int(server.effective_port)
        try:
            backend.start_background_services()
            threading.Thread(target=server.run, daemon=True, name="proxycanvas-http").start()
            print(f"ProxyCanvas http://127.0.0.1:{port}/", flush=True)
            PORT.write_text(str(port), encoding="ascii")
            run_tray(port, backend)
        finally:
            PORT.unlink(missing_ok=True)
            server.close()
            server.task_dispatcher.shutdown()
            backend._JOB_WORKER.stop()


def main():
    os.chdir(ROOT)
    PORT.parent.mkdir(exist_ok=True)
    with (PORT.parent / "instance.lock").open("a+b") as lock:
        if not claim_instance(lock):
            return
        (ROOT / "gallery").mkdir(exist_ok=True)
        LOG.parent.mkdir(exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 5_000_000:
            LOG.replace(LOG.with_suffix(".previous.log"))
        sys.stdout = sys.stderr = LOG.open("a", encoding="utf-8", buffering=1)
        serve()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if sys.stderr:
            traceback.print_exc()
        if not HEADLESS:
            ctypes.windll.user32.MessageBoxW(0, f"启动失败，请确认已完整解压到可写目录。\n{exc}\n日志位置 {LOG}", "ProxyCanvas", 0x10)
        sys.exit(1)
