"""Generic async SQLAlchemy base repository."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import Base


class BaseRepository[ModelT: Base]:
    """Minimal CRUD helpers shared by domain repositories."""

    model: type[ModelT]

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, entity_id: Any) -> ModelT | None:
        """Load an entity by primary key."""
        return await self.db.get(self.model, entity_id)

    def add(self, instance: ModelT) -> ModelT:
        """Stage a new ORM instance on the current session."""
        self.db.add(instance)
        return instance

    async def flush(self) -> None:
        """Flush staged changes to the database without committing."""
        await self.db.flush()

    async def refresh(self, instance: ModelT) -> None:
        """Refresh an ORM instance from the database."""
        await self.db.refresh(instance)

    async def commit(self) -> None:
        """Commit the current database transaction."""
        await self.db.commit()

    async def rollback(self) -> None:
        """Roll back the current database transaction."""
        await self.db.rollback()
