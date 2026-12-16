"""Domain error codes and exception hierarchy (UI-independent)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Structured error codes translated by the View layer."""

    AUTH_REQUIRED = "auth_required"
    INVALID_INSTANCE = "invalid_instance"
    NETWORK_ERROR = "network_error"
    TIMEOUT = "timeout"
    API_ERROR = "api_error"
    UNAUTHORIZED = "unauthorized"
    MIAUTH_FAILED = "miauth_failed"
    NOT_FOUND = "not_found"
    VALIDATION_ERROR = "validation_error"
    UNKNOWN = "unknown"


class MistError(Exception):
    """Base domain exception carrying a structured ErrorCode."""

    def __init__(
        self,
        code: ErrorCode,
        detail: str | None = None,
        *,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.detail = detail
        self.params: dict[str, Any] = dict(params) if params else {}
        message = f"{code.value}: {detail}" if detail else code.value
        super().__init__(message)


class AuthRequiredError(MistError):
    """Raised when an operation requires an authenticated account."""

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(ErrorCode.AUTH_REQUIRED, detail)


class InvalidInstanceError(MistError):
    """Raised when an instance host/URL is malformed or empty."""

    def __init__(self, instance: str) -> None:
        super().__init__(
            ErrorCode.INVALID_INSTANCE,
            f"Invalid instance: {instance!r}",
            params={"instance": instance},
        )


class NetworkError(MistError):
    """Raised on connection or transport failures."""

    def __init__(self, detail: str | None = None, *, timed_out: bool = False) -> None:
        code = ErrorCode.TIMEOUT if timed_out else ErrorCode.NETWORK_ERROR
        super().__init__(code, detail)


class ApiError(MistError):
    """Raised when the Misskey API returns an error status."""

    def __init__(
        self,
        detail: str | None = None,
        *,
        status_code: int | None = None,
        api_code: str | None = None,
    ) -> None:
        code = (
            ErrorCode.UNAUTHORIZED
            if status_code in (401, 403)
            else ErrorCode.NOT_FOUND
            if status_code == 404
            else ErrorCode.API_ERROR
        )
        self.status_code = status_code
        self.api_code = api_code
        super().__init__(
            code,
            detail,
            params={
                "status_code": status_code,
                "api_code": api_code or "",
                "detail": detail or "",
            },
        )


class MiAuthFailedError(MistError):
    """Raised when MiAuth verification does not succeed."""

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(ErrorCode.MIAUTH_FAILED, detail)
