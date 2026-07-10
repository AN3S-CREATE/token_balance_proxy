class UpstreamError(Exception):
    """A backend provider returned an error, or the call to it failed.

    Carries enough information for the router to shape an OpenAI-compatible
    error response, and (from Phase 2 on) to decide whether to fail over.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        error_type: str = "upstream_error",
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_type = error_type
        self.code = code
        self.retry_after = retry_after
