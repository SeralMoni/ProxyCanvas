class KaviloError(Exception):
    """Base exception for Kavilo SDK errors."""


class KaviloConfigError(KaviloError):
    """Raised when SDK configuration is missing or invalid."""


class KaviloAuthError(KaviloError):
    """Raised when Clerk authentication fails."""


class KaviloAPIError(KaviloError):
    """Raised when a Kavilo or Convex request fails."""


class KaviloTimeoutError(KaviloError):
    """Raised when generations do not finish before the timeout."""


class KaviloGenerationFailedError(KaviloError):
    """Raised when every requested generation fails."""

    def __init__(self, generation_ids: list[str], errors: list[str]):
        message = errors[0] if errors else "all generations failed"
        super().__init__(f"Kavilo generation failed: {', '.join(generation_ids)}: {message}")
        self.generation_ids = generation_ids
        self.errors = errors
