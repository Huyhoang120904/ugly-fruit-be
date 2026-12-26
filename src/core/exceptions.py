"""Application exception hierarchy and RFC 7807 Problem Details handlers."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.core.logging import get_logger, request_id_ctx

logger = get_logger(__name__)

PROBLEM_BASE_URI = "https://uglyfruit.supply/problems"
PROBLEM_MEDIA_TYPE = "application/problem+json"


class ProblemDetail(BaseModel):
    """RFC 7807 Problem Details response body."""

    type: str
    title: str
    status: int
    detail: str
    code: str
    request_id: str | None = None
    errors: list[dict[str, Any]] | None = None


class AppException(Exception):
    """Base domain exception rendered as RFC 7807 Problem Details."""

    def __init__(
        self,
        *,
        status_code: int,
        title: str,
        code: str,
        detail: str,
        problem_type: str | None = None,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.title = title
        self.code = code
        self.detail = detail
        self.problem_type = problem_type or f"{PROBLEM_BASE_URI}/{code.lower().replace('_', '-')}"
        self.errors = errors


class BadRequestError(AppException):
    """400 Bad Request domain error."""

    def __init__(self, detail: str, code: str = "BAD_REQUEST") -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            title="Bad Request",
            code=code,
            detail=detail,
        )


class UnauthorizedError(AppException):
    """401 Unauthorized domain error."""

    def __init__(self, detail: str = "Authentication required", code: str = "UNAUTHORIZED") -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            title="Unauthorized",
            code=code,
            detail=detail,
        )


class ForbiddenError(AppException):
    """403 Forbidden domain error."""

    def __init__(self, detail: str = "Insufficient permissions", code: str = "FORBIDDEN") -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            title="Forbidden",
            code=code,
            detail=detail,
        )


class NotFoundError(AppException):
    """404 Not Found domain error."""

    def __init__(self, detail: str, code: str = "NOT_FOUND") -> None:
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not Found",
            code=code,
            detail=detail,
        )


class ConflictError(AppException):
    """409 Conflict domain error."""

    def __init__(self, detail: str, code: str = "CONFLICT") -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            title="Conflict",
            code=code,
            detail=detail,
        )


class ServiceUnavailableError(AppException):
    """503 Service Unavailable domain error."""

    def __init__(self, detail: str, code: str = "SERVICE_UNAVAILABLE") -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            title="Service Unavailable",
            code=code,
            detail=detail,
        )


def _get_request_id(request: Request) -> str | None:
    req_id = getattr(request.state, "request_id", None)
    if isinstance(req_id, str):
        return req_id
    return request_id_ctx.get()


def _problem_response(problem: ProblemDetail) -> JSONResponse:
    content = problem.model_dump(exclude_none=True)
    if "request_id" not in content:
        content["request_id"] = None
    return JSONResponse(
        status_code=problem.status,
        content=content,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register global RFC 7807 exception handlers on the FastAPI app."""

    @app.exception_handler(AppException)
    async def handle_app_exception(request: Request, exc: AppException) -> JSONResponse:
        problem = ProblemDetail(
            type=exc.problem_type,
            title=exc.title,
            status=exc.status_code,
            detail=exc.detail,
            code=exc.code,
            request_id=_get_request_id(request),
            errors=exc.errors,
        )
        return _problem_response(problem)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(part) for part in err.get("loc", ())),
                "message": err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        problem = ProblemDetail(
            type=f"{PROBLEM_BASE_URI}/validation-error",
            title="Validation Error",
            status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Request payload failed validation.",
            code="VALIDATION_ERROR",
            request_id=_get_request_id(request),
            errors=errors,
        )
        return _problem_response(problem)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = _get_request_id(request)
        logger.exception("unhandled_exception", path=request.url.path, error=str(exc))
        problem = ProblemDetail(
            type=f"{PROBLEM_BASE_URI}/internal-server-error",
            title="Internal Server Error",
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected internal error occurred.",
            code="INTERNAL_SERVER_ERROR",
            request_id=request_id,
        )
        return _problem_response(problem)
