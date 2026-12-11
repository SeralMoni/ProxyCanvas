from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SUCCESS_STATUSES = {"success", "succeeded", "complete", "completed", "done"}
FAILED_STATUSES = {"failed", "error", "canceled", "cancelled"}
TERMINAL_STATUSES = SUCCESS_STATUSES | FAILED_STATUSES


@dataclass
class OiiOiiCredentials:
    access_token: str
    refresh_token: str | None = None
    expires_at: int | None = None
    user_id: str | None = None
    email: str | None = None
    nickname: str | None = None

    def is_expiring(self, *, leeway_seconds: int = 300, now_seconds: int | None = None) -> bool:
        if not self.access_token:
            return True
        if not self.expires_at:
            return False
        if now_seconds is None:
            import time

            now_seconds = int(time.time())
        return self.expires_at <= now_seconds + leeway_seconds


@dataclass
class OiiOiiPoints:
    available_points: int | None = None
    frozen_points: int | None = None
    total_points: int | None = None
    available_limited: int | None = None
    available_perm: int | None = None
    has_signed_in_today: bool | None = None
    limited_buckets: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class OiiOiiAsset:
    asset_id: str
    uri: str
    type: str = "image"
    status: str | None = None
    hash: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class OiiOiiTask:
    task_id: str
    status: str
    progress: int | float | None = None
    output_uri: str | None = None
    asset_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status.lower() in TERMINAL_STATUSES

    @property
    def is_success(self) -> bool:
        return self.status.lower() in SUCCESS_STATUSES or bool(self.output_uri)

    @property
    def is_failed(self) -> bool:
        return self.status.lower() in FAILED_STATUSES


@dataclass
class OiiOiiGenerationResult:
    task_id: str
    asset_id: str
    uri: str | None = None
    image_record: dict[str, Any] | None = None
    download_path: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
