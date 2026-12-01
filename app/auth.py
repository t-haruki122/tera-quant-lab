"""JWT発行とユーザー認証・所有者確認の依存関係。"""

from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from app.config import get_settings
from app.database import get_db
from app.models.db_models import User
from app.rate_limit import client_ip, limiter
from app.services.api_token_service import TOKEN_PREFIX, find_token_user
from app.validation import SQLiteID


class SingleAuthorizationBearer(HTTPBearer):
    async def __call__(self, request: HTTPConnection) -> HTTPAuthorizationCredentials | None:
        if len(request.headers.getlist("authorization")) > 1:
            require_authenticated_user(None)
        return await super().__call__(request)


bearer = SingleAuthorizationBearer(auto_error=False)
AUTH_REQUIRED = "有効な認証トークンが必要です"


def create_access_token(user_id: int, token_version: int = 0) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "ver": token_version,
            "iat": now,
            "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
        },
        settings.secret_key,
        algorithm="HS256",
    )


async def find_authenticated_user(
    credentials: HTTPAuthorizationCredentials | None, db: AsyncSession,
) -> User | None:
    if credentials is None:
        return None
    try:
        payload = jwt.decode(
            credentials.credentials,
            get_settings().secret_key,
            algorithms=["HS256"],
            options={"require": ["sub", "iat", "exp"]},
        )
        subject = payload["sub"]
        if not isinstance(subject, str) or not subject.isascii() or not subject.isdecimal():
            return None
        user_id = int(subject)
        version = payload.get("ver", 0)
        if not 0 < user_id <= 2**63 - 1 or type(version) is not int:
            return None
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        return None
    user = await db.get(User, user_id)
    return user if user is not None and user.token_version == version else None


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    return require_authenticated_user(await find_authenticated_user(credentials, db))


def require_authenticated_user(user: User | None) -> User:
    if user is None:
        raise HTTPException(
            status_code=401,
            detail=AUTH_REQUIRED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def check_current_password(user: User, password: str, request: Request, *, status_code: int = 400) -> None:
    from app.services.user_service import verify_current_password

    settings = get_settings()
    ip = client_ip(request, settings)
    if settings.rate_limit_enabled:
        limiter.begin_login(ip, user.username, settings)
    valid = await verify_current_password(user, password)
    if settings.rate_limit_enabled:
        limiter.finish_login(ip, user.username, settings, success=valid)
    if not valid:
        raise HTTPException(status_code, "現在のパスワードが正しくありません")


async def require_user_owner(
    user_id: SQLiteID, current_user: User = Depends(get_current_user)
) -> User:
    if user_id != current_user.id:
        raise HTTPException(status_code=403, detail="他のユーザーのデータにはアクセスできません")
    return current_user


def has_api_token(credentials: HTTPAuthorizationCredentials | None) -> bool:
    return credentials is not None and credentials.credentials.startswith(TOKEN_PREFIX)


async def find_read_user(credentials: HTTPAuthorizationCredentials | None, db: AsyncSession) -> User | None:
    if credentials is not None and has_api_token(credentials):
        return require_authenticated_user(await find_token_user(credentials.credentials, db))
    return await find_authenticated_user(credentials, db)


async def get_read_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    return require_authenticated_user(await find_read_user(credentials, db))


async def require_read_owner(user_id: SQLiteID, user: User = Depends(get_read_user)) -> User:
    return await require_user_owner(user_id, user)
