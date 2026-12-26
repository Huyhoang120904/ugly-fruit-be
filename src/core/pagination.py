"""Generic pagination response schema."""

from pydantic import BaseModel


class PaginatedResponse[T](BaseModel):
    """Standard paginated envelope for list endpoints."""

    items: list[T]
    total: int
    page: int
    page_size: int
