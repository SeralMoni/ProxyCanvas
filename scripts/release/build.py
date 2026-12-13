"""Run on Windows x64 with Python 3.11 and Node 22+. Package committed files only."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
NAME = "ProxyCanvas-Windows-x64"
SOURCES = [
    "backend_v2", "sdk", "frontend_v2", "config/defaults", "config/provider_catalog.json",
    "config/provider_presets", "scripts/release", "LICENSE",
]


def build():
    if sys.platform != "win32" or sys.maxsize <= 2**32 or sys.version_info[:2] != (3, 11):
        raise SystemExit("Use Windows x64 and 64-bit Python 3.11.")
    # Vite compares absolute paths. Expand Windows 8.3 aliases (RUNNER~1)
    # before starting npm so Rollup sees the same root as the HTML entry.
    with tempfile.TemporaryDirectory(prefix="pc-build-", dir=os.getenv("RUNNER_TEMP")) as directory:
        tmp = Path(directory).resolve()
        src = tmp / "source"
        subprocess.run(["git", "archive", "-o", tmp / "src.zip", "HEAD", "--", *SOURCES],
                       cwd=ROOT, check=True)
        with zipfile.ZipFile(tmp / "src.zip") as source:
            source.extractall(src)
        npm = shutil.which("npm.cmd")
        if not npm:
            raise SystemExit("Node.js and npm are required to build ProxyCanvas.")
        frontend = src / "frontend_v2"
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=frontend, check=True)
        subprocess.run([npm, "run", "build"], cwd=frontend, check=True)
        subprocess.run([sys.executable, "-m", "venv", tmp / "venv"], check=True)
        python = tmp / "venv/Scripts/python.exe"
        env = {**os.environ, "PYTHONUTF8": "1"}
        conda_dlls = Path(sys.base_prefix) / "Library/bin"
        if conda_dlls.is_dir():
            env["PATH"] = str(conda_dlls) + os.pathsep + env["PATH"]
        subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check",
                        "-r", "backend_v2/requirements.txt", "pyinstaller==6.16.0",
                        "backports.tarfile==1.2.0", "pystray==0.19.5", "waitress==3.0.2"],
                       cwd=src, env=env, check=True)
        subprocess.run([python, "scripts/release/package.py"], cwd=src, env=env, check=True)
        output = ROOT / "dist"
        output.mkdir(exist_ok=True)
        archive = Path(shutil.make_archive(str(output / NAME), "zip", src / "dist", "ProxyCanvas"))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        print(f"{archive}  SHA256 {digest}")


if __name__ == "__main__":
    build()
