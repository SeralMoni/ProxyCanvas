from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    """Replace a file completely; tolerate brief Windows reader/scanner locks."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
        for attempt in range(7):
            try:
                os.replace(temporary, target)
                break
            except PermissionError as exc:
                if attempt == 6 or getattr(exc, "winerror", None) not in {5, 32, 33}:
                    raise
                time.sleep(0.005 * 2 ** attempt)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
