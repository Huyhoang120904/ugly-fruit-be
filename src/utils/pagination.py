"""Generic pagination response schema and offset helpers."""

from pydantic import BaseModel


class PaginatedResponse[T](BaseModel):
    """Standard paginated envelope for list endpoints."""

    items: list[T]
    total: int
    page: int
    page_size: int


def calculate_offset(page: int, page_size: int) -> int:
    """Convert 1-indexed page number and page size into a SQL OFFSET."""
    return (page - 1) * page_size
