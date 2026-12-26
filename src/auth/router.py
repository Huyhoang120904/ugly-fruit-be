"""Authentication HTTP routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.dependencies import get_current_user
from src.auth.models import User
from src.auth.schemas import LoginRequest, TokenPair, UserCreate, UserRead
from src.auth.service import authenticate_user, issue_token_pair, register_user
from src.core.database import get_db

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(
    payload: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    """Create a new user account."""
    user = await register_user(db, payload)
    return UserRead.model_validate(user)


@router.post("/login", response_model=TokenPair)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenPair:
    """Authenticate by email/password and return a JWT token pair."""
    user = await authenticate_user(db, str(payload.email), payload.password)
    return issue_token_pair(user)


@router.get("/me", response_model=UserRead)
async def read_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserRead:
    """Return the currently authenticated user profile."""
    return UserRead.model_validate(current_user)
