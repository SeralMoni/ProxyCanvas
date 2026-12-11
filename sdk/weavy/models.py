from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SUCCESS_STATUSES = {"COMPLETED", "SUCCESS", "SUCCEEDED", "DONE"}
FAILED_STATUSES = {"FAILED", "ERROR", "CANCELED", "CANCELLED"}
TERMINAL_STATUSES = SUCCESS_STATUSES | FAILED_STATUSES


@dataclass
class WeavyCredentials:
    api_key: str
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: int | None = None
    uid: str | None = None
    email: str | None = None

    def is_expiring(self, *, leeway_seconds: int = 300, now_ms: int | None = None) -> bool:
        if not self.id_token:
            return True
        if not self.expires_at:
            return False
        if now_ms is None:
            import time

            now_ms = int(time.time() * 1000)
        return self.expires_at <= now_ms + leeway_seconds * 1000


@dataclass
class WeavyRecipe:
    recipe_id: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class WeavyAsset:
    asset_id: str
    url: str
    public_id: str | None = None
    type: str | None = None
    width: int | None = None
    height: int | None = None
    thumbnail_url: str | None = None
    view_url: str | None = None
    original_url: str | None = None
    name: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def as_node_file(self, *, insertion_order: int | None = None) -> dict[str, Any]:
        value = {
            "type": self.type or "image",
            "url": self.url,
            "width": self.width,
            "height": self.height,
            "thumbnailUrl": self.thumbnail_url,
            "publicId": self.public_id,
            "id": self.asset_id,
            "name": self.name,
        }
        if insertion_order is not None:
            value["insertionOrder"] = insertion_order
        return {key: item for key, item in value.items() if item is not None}


@dataclass
class WeavyNodeRun:
    node_run_id: str
    node_id: str | None
    status: str
    progress: int | float | None = None
    result: Any = None
    output: Any = None
    input: Any = None
    error: str | None = None
    refunded_at: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status.upper() in TERMINAL_STATUSES

    @property
    def is_success(self) -> bool:
        return self.status.upper() in SUCCESS_STATUSES

    @property
    def is_failed(self) -> bool:
        return self.status.upper() in FAILED_STATUSES

    @property
    def was_refunded(self) -> bool:
        return bool(self.refunded_at)

    def result_items(self) -> list[dict[str, Any]]:
        if isinstance(self.result, list):
            return [item for item in self.result if isinstance(item, dict)]
        if isinstance(self.result, dict):
            return [self.result]
        if isinstance(self.output, dict):
            image = self.output.get("image")
            if isinstance(image, dict):
                return [image]
        return []

    @property
    def input_images(self) -> list[str]:
        if not isinstance(self.input, dict):
            return []
        images = self.input.get("images")
        if isinstance(images, list):
            return [item for item in images if isinstance(item, str)]
        values: list[str] = []
        index = 0
        while True:
            key = "image" if index == 0 else f"image_{index}"
            image = self.input.get(key)
            if image is None:
                break
            if isinstance(image, str):
                values.append(image)
            elif isinstance(image, dict) and isinstance(image.get("url"), str):
                values.append(image["url"])
            index += 1
        return values


@dataclass
class WeavyRecipeRun:
    run_id: str
    status: str
    node_runs: list[WeavyNodeRun] = field(default_factory=list)
    error: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    run_index: int | None = None
    input_index: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status.upper() in TERMINAL_STATUSES

    @property
    def is_success(self) -> bool:
        return self.status.upper() in SUCCESS_STATUSES

    @property
    def is_failed(self) -> bool:
        return self.status.upper() in FAILED_STATUSES


@dataclass
class WeavyBatch:
    batch_id: str
    recipe_id: str
    recipe_runs: list[WeavyRecipeRun] = field(default_factory=list)
    remaining_credits: int | None = None
    user_remaining_credits: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def credits(self) -> int | None:
        if self.user_remaining_credits is not None:
            return self.user_remaining_credits
        return self.remaining_credits

    @property
    def status(self) -> str:
        if not self.recipe_runs:
            return "PENDING"
        statuses = {run.status.upper() for run in self.recipe_runs}
        if statuses <= SUCCESS_STATUSES:
            return "COMPLETED"
        if statuses <= FAILED_STATUSES:
            return "FAILED"
        if statuses <= TERMINAL_STATUSES and statuses & SUCCESS_STATUSES and statuses & FAILED_STATUSES:
            return "PARTIALLY_COMPLETED"
        return "RUNNING"

    @property
    def is_terminal(self) -> bool:
        return bool(self.recipe_runs) and all(run.is_terminal for run in self.recipe_runs)

    @property
    def is_success(self) -> bool:
        return self.status == "COMPLETED"

    @property
    def is_failed(self) -> bool:
        return self.status == "FAILED"

    @property
    def is_partial(self) -> bool:
        return self.status == "PARTIALLY_COMPLETED"

    @property
    def refunded_run_count(self) -> int:
        return sum(
            1
            for run in self.recipe_runs
            if any(node_run.was_refunded for node_run in run.node_runs)
        )

    def errors(self) -> list[str]:
        values: list[str] = []
        for run in self.recipe_runs:
            for node_run in run.node_runs:
                if node_run.error and node_run.error not in values:
                    values.append(node_run.error)
            if run.error and run.error not in values:
                values.append(run.error)
        return values

    def results(self) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for run in self.recipe_runs:
            for node_run in run.node_runs:
                values.extend(node_run.result_items())
        return values
