class OiiOiiError(Exception):
    """Base exception for OiiOii SDK errors."""


class OiiOiiConfigError(OiiOiiError):
    """Raised when SDK configuration is missing or invalid."""


class OiiOiiAuthError(OiiOiiError):
    """Raised when Supabase authentication fails."""


class OiiOiiAPIError(OiiOiiError):
    """Raised when an OiiOii request fails."""


class OiiOiiTimeoutError(OiiOiiError):
    """Raised when a generation does not finish before the timeout."""


class OiiOiiGenerationFailedError(OiiOiiError):
    """Raised when a generation task fails."""

    def __init__(self, task_id: str, error: str | None = None):
        message = error or "generation failed"
        super().__init__(f"OiiOii generation failed: {task_id}: {message}")
        self.task_id = task_id
        self.error = error
