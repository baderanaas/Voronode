"""Authentication endpoints — register, login, me."""

import math

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from backend.api.schemas import LoginResponse, RegisterRequest, UserResponse
from backend.auth.dependencies import get_current_user
from backend.auth.rate_limit import login_key, login_throttle
from backend.auth.user_store import UserStore
from backend.auth.utils import (
    MAX_PASSWORD_BYTES,
    burn_password_check,
    create_access_token,
    hash_password,
    password_too_long,
    verify_password,
)
from backend.core.config import settings

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserResponse, status_code=201)
def register(body: RegisterRequest):
    """Register a new user account and return a JWT access token."""
    if len(body.username) < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Username must be at least 3 characters",
        )
    if len(body.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password must be at least 8 characters",
        )
    if password_too_long(body.password):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Password must be at most {MAX_PASSWORD_BYTES} bytes",
        )
    store = UserStore()
    try:
        user = store.create_user(body.username, hash_password(body.password))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    token = create_access_token(user["id"], user["username"])
    return UserResponse(id=user["id"], username=user["username"], access_token=token)


@router.post("/login", response_model=LoginResponse)
def login(form: OAuth2PasswordRequestForm = Depends()):
    """Authenticate with username + password and return a JWT.

    Too many recent failures for the username return 429 with Retry-After,
    before the password is checked.
    """
    key = login_key(form.username)
    wait = login_throttle.retry_after(key, settings.login_max_failures_per_user)
    if wait > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts; try again later",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    store = UserStore()
    user = store.get_by_username(form.username)
    if not user:
        burn_password_check(form.password)
    if not user or not verify_password(form.password, user["hashed_pw"]):
        login_throttle.record_failure(key, settings.login_max_failures_per_user)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    login_throttle.reset(key)
    token = create_access_token(user["id"], user["username"])
    return LoginResponse(access_token=token)


@router.get("/me", response_model=UserResponse)
def me(current_user: dict = Depends(get_current_user)):
    """Return the currently authenticated user."""
    return UserResponse(id=current_user["id"], username=current_user["username"])
