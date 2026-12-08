"""JWT sign/verify and password hash/verify utilities."""

from datetime import datetime, timedelta, timezone

import bcrypt
from jose import jwt

from backend.core.config import settings


MAX_PASSWORD_BYTES = 72


def password_too_long(plain: str) -> bool:
    """bcrypt reads at most 72 bytes; bcrypt 5 refuses anything longer."""
    return len(plain.encode()) > MAX_PASSWORD_BYTES


def hash_password(plain: str) -> str:
    """bcrypt hash of plain; callers reject passwords over MAX_PASSWORD_BYTES first."""
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    """Whether plain matches hashed. A password too long to hash matches nothing."""
    if password_too_long(plain):
        return False
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def create_access_token(user_id: str, username: str) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expiry_minutes)
    payload = {"sub": user_id, "username": username, "exp": exp}
    return jwt.encode(
        payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm
    )


def decode_token(token: str) -> dict:
    """Decode and verify a JWT. Raises JWTError on invalid/expired token."""
    return jwt.decode(
        token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
    )
