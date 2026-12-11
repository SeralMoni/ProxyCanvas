from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


TERMINAL_STATUSES = {"ready", "failed"}


@dataclass
class KaviloCredentials:
    client_token: str
    session_id: str
    user_id: str | None = None
    email: str | None = None
    session_token: str | None = None
    session_expires_at: int | None = None

    def session_is_expiring(
        self,
        *,
        leeway_seconds: int = 15,
        now_seconds: int | None = None,
    ) -> bool:
        if not self.session_token or not self.session_expires_at:
            return True
        if now_seconds is None:
            import time

            now_seconds = int(time.time())
        return self.session_expires_at <= now_seconds + leeway_seconds


@dataclass
class KaviloAsset:
    asset_id: str
    url: str
    file_name: str
    content_type: str
    size: int
    width: int
    height: int
    review_status: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class KaviloGeneration:
    generation_id: str
    status: str
    task_stage: str | None = None
    project_id: str | None = None
    prompt: str | None = None
    model_label: str | None = None
    output_url: str | None = None
    thumbnail_url: str | None = None
    error_message: str | None = None
    credit_cost: float | None = None
    credit_charged_at: float | None = None
    credit_refunded_at: float | None = None
    created_at: float | None = None
    completed_at: float | None = None
    failed_at: float | None = None
    provider_params: dict[str, Any] = field(default_factory=dict)
    reference_assets: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status.lower() in TERMINAL_STATUSES

    @property
    def is_ready(self) -> bool:
        return self.status.lower() == "ready"

    @property
    def is_failed(self) -> bool:
        return self.status.lower() == "failed"

    @property
    def was_refunded(self) -> bool:
        return self.credit_refunded_at is not None


@dataclass
class KaviloBatch:
    generations: list[KaviloGeneration]

    @property
    def generation_ids(self) -> list[str]:
        return [item.generation_id for item in self.generations]

    @property
    def status(self) -> str:
        if not self.generations or not all(item.is_terminal for item in self.generations):
            return "RUNNING"
        ready = sum(item.is_ready for item in self.generations)
        if ready == len(self.generations):
            return "COMPLETED"
        if ready == 0:
            return "FAILED"
        return "PARTIALLY_COMPLETED"

    @property
    def is_terminal(self) -> bool:
        return bool(self.generations) and all(item.is_terminal for item in self.generations)

    @property
    def refunded_count(self) -> int:
        return sum(item.was_refunded for item in self.generations)

    def results(self) -> list[KaviloGeneration]:
        return [item for item in self.generations if item.is_ready and item.output_url]

    def errors(self) -> list[str]:
        values: list[str] = []
        for item in self.generations:
            if item.error_message and item.error_message not in values:
                values.append(item.error_message)
        return values
