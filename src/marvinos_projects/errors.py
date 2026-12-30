"""Errors shared by the service, adapters, and CLI."""

from __future__ import annotations

CODES = {
    400: "invalid", 403: "forbidden", 404: "not_found", 405: "method",
    409: "conflict", 413: "too_large", 415: "unsupported", 416: "range",
    422: "corrupt", 428: "needs_confirmation", 429: "busy", 500: "internal",
    502: "backend", 503: "unavailable", 504: "timeout", 507: "no_space",
}


class ProjectsError(Exception):
    def __init__(self, status: int, detail: str, *, code: str = "", **extra):
        super().__init__(detail)
        self.status = int(status)
        self.detail = str(detail)
        self.code = code or CODES.get(self.status, "error")
        self.extra = extra

    def body(self) -> dict:
        return {"detail": self.detail, "code": self.code, **self.extra}


def invalid(detail, **kw):
    return ProjectsError(400, detail, **kw)


def forbidden(detail, **kw):
    return ProjectsError(403, detail, **kw)


def not_found(detail, **kw):
    return ProjectsError(404, detail, **kw)


def conflict(detail, **kw):
    return ProjectsError(409, detail, **kw)


class BackendError(ProjectsError):
    """A File API call failed."""

    def __init__(self, status: int, detail: str, *, retry_after: float | None = None,
                 retryable: bool | None = None, unknown: bool = False):
        super().__init__(status, detail)
        self.retry_after = retry_after
        self.retryable = status in (429, 500, 502, 503, 504) if retryable is None else retryable
        # True when the request may have reached the backend and its outcome is unknown.
        self.unknown = unknown


class Cancelled(Exception):
    pass
