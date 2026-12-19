"""Domain-specific exception hierarchy mapped cleanly to HTTP status codes."""


class AppException(Exception):
    """Base exception for all clinic domain and validation errors."""

    def __init__(self, status_code: int, error_code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details if details is not None else {}


class BadRequestError(AppException):
    def __init__(self, message: str, error_code: str = "BAD_REQUEST", details: dict | None = None) -> None:
        super().__init__(400, error_code, message, details)


class UnauthorizedError(AppException):
    def __init__(self, message: str = "Authentication required", error_code: str = "UNAUTHORIZED") -> None:
        super().__init__(401, error_code, message)


class ForbiddenError(AppException):
    def __init__(self, message: str = "Insufficient permissions", error_code: str = "FORBIDDEN") -> None:
        super().__init__(403, error_code, message)


class NotFoundError(AppException):
    def __init__(self, message: str, error_code: str = "NOT_FOUND") -> None:
        super().__init__(404, error_code, message)


class ConflictError(AppException):
    def __init__(self, message: str, error_code: str = "CONFLICT", details: dict | None = None) -> None:
        super().__init__(409, error_code, message, details)


class UnprocessableError(AppException):
    def __init__(self, message: str, error_code: str = "UNPROCESSABLE_ENTITY") -> None:
        super().__init__(422, error_code, message)
