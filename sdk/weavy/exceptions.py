from __future__ import annotations


class WeavyError(Exception):
    """Base exception for Weavy SDK errors."""


class WeavyConfigError(WeavyError):
    """Raised when required SDK configuration is missing or invalid."""


class WeavyAuthError(WeavyError):
    """Raised when Firebase credentials cannot authenticate with Weavy."""


class WeavyAPIError(WeavyError):
    """Raised when a Weavy API request fails."""


class WeavyTimeoutError(WeavyError):
    """Raised when a batch does not finish before the timeout."""


class WeavyBatchFailedError(WeavyError):
    """Raised when every run in a Weavy batch fails."""

    def __init__(self, batch_id: str, message: str, raw: dict | None = None):
        super().__init__(f"Weavy batch failed: {batch_id}: {message}")
        self.batch_id = batch_id
        self.message = message
        self.raw = raw or {}
