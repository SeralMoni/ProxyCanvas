from __future__ import annotations

import base64
import io
import mimetypes
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import config
from services.file_io import atomic_write_bytes


ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff", ".tif"}
_storage_base_cache: Path | None = None
_storage_base_raw: str | None = None


def image_info(data: bytes, *, verify: bool = False) -> dict[str, Any]:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}.get(image.format or "")
            if verify:
                image.verify()
                if not suffix:
                    raise ValueError("unsupported image format")
            return {"width": width, "height": height, "suffix": suffix}
    except (ValueError, OSError):
        if verify:
            raise
        return {"width": None, "height": None, "suffix": None}


def save_generated_image(data: bytes, *, filename: str | None = None, prefix: str = "image", index: int = 1,
                         root: Path | str | None = None, extension: str = ".png", random_bytes: int = 2,
                         details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Shared original-byte persistence and result metadata for provider adapters."""
    details = details if details is not None else image_info(data)
    if filename is None:
        prefix = re.sub(r'[^\w.-]+', '_', prefix).strip('._') or "image"
        filename = f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{index:02d}_{secrets.token_hex(random_bytes)}{extension}"
    if Path(filename).name != filename:
        raise ValueError("invalid image filename")
    target = Path(root) if root is not None else storage_base()
    target.mkdir(parents=True, exist_ok=True)
    path = target / filename
    atomic_write_bytes(path, data)
    return {"saved_path": str(path), "filename": filename, "width": details["width"], "height": details["height"]}


def allowed_roots() -> list[Path]:
    return [storage_base()]


def storage_base() -> Path:
    global _storage_base_cache, _storage_base_raw

    raw = str(config.OPENAI_SAVE_DIR)
    if _storage_base_cache is None or _storage_base_raw != raw:
        _storage_base_cache = Path(raw).resolve()
        _storage_base_raw = raw
    return _storage_base_cache


def absolute_path_for_relative_path(relative_path: str | os.PathLike[str] | None) -> Path | None:
    if relative_path is None:
        return None
    rel = Path(str(relative_path))
    if rel.is_absolute() or rel.drive or rel.root or ".." in rel.parts:
        return None
    return storage_base() / rel


def resolve_storage_path(relative_path: str | os.PathLike[str] | None) -> Path | None:
    root = storage_base()
    path = absolute_path_for_relative_path(relative_path)
    if path is None:
        return None
    path = path.resolve()
    try:
        path.relative_to(root)
        return path
    except ValueError:
        return None


def path_to_relative_path(raw_path: str | os.PathLike[str] | None) -> str | None:
    if not raw_path:
        return None
    path = Path(raw_path).resolve()
    try:
        return path.relative_to(storage_base()).as_posix()
    except ValueError:
        return None
    return None


def resolve_allowed_path(
    raw_path: str | os.PathLike[str] | None = None,
    *,
    relative_path: str | os.PathLike[str] | None = None,
) -> Path | None:
    ref_path = resolve_storage_path(relative_path)
    if ref_path is not None:
        return ref_path
    if raw_path is None:
        return None
    raw = Path(str(raw_path))
    if not raw.is_absolute():
        return resolve_storage_path(raw_path)
    path = Path(raw_path).resolve()
    try:
        path.relative_to(storage_base())
        return path
    except ValueError:
        pass
    return None


def is_allowed_image_filename(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_IMAGE_EXTENSIONS


def guess_mimetype(path: str | os.PathLike[str]) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def serve_url_for_path(path: str | os.PathLike[str]) -> str:
    relative = path_to_relative_path(path)
    if relative:
        return f"/api/serve-image?path={quote(relative, safe='')}"
    return f"/api/serve-image?path={quote(str(path), safe='')}"


def import_dir() -> Path:
    path = Path(config.OPENAI_SAVE_DIR) / "imports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def prepare_mask_png(data: bytes | str, *, feather: float = 0, target_size: tuple[int, int] | None = None, logger=None) -> bytes:
    """Decode, resize and feather a mask without changing its RGB channels."""
    from PIL import Image, ImageFilter

    if isinstance(data, str):
        data = base64.b64decode(data.split(",", 1)[-1] if data.startswith("data:") else data)
    with Image.open(io.BytesIO(data)) as source:
        mask = source.convert("RGBA")
    if target_size and mask.size != target_size:
        mask = mask.resize(target_size, Image.Resampling.LANCZOS)
        if logger:
            logger("MASK", "遮罩缩放", target=f"{target_size[0]}x{target_size[1]}")
    if feather > 0:
        mask.putalpha(mask.getchannel("A").filter(ImageFilter.GaussianBlur(radius=feather)))
        if logger:
            logger("MASK", "遮罩羽化", radius=feather)
    buffer = io.BytesIO()
    mask.save(buffer, format="PNG")
    result = buffer.getvalue()
    if logger:
        logger("MASK", "遮罩已解析", size=f"{mask.width}x{mask.height}", bytes=len(result))
    return result
