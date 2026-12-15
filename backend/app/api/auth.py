from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    AuthError,
    create_access_token,
    decode_access_token,
    hash_password,
    resolve_jwt_secret,
    verify_password,
)
from app.models.user import User
from app.schemas.auth import (
    AuthStatusRead,
    TokenResponse,
    UserLoginRequest,
    UserRead,
    UserRegisterRequest,
)

router = APIRouter(prefix="/api/auth", tags=["Auth & Security"])


def _get_signing_secret() -> str:
    try:
        return resolve_jwt_secret(settings.jwt_secret_key, settings.auth_enabled)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.get("/status", response_model=AuthStatusRead, summary="查询平台登录鉴权与限流配置状态")
def get_auth_status(db: Session = Depends(get_db)) -> AuthStatusRead:
    user_count = db.execute(select(func.count(User.id))).scalar() or 0
    return AuthStatusRead(
        auth_enabled=settings.auth_enabled,
        guest_demo_enabled=settings.auth_guest_demo_enabled,
        allow_public_register=settings.allow_public_register,
        has_users=user_count > 0,
        ai_rate_limit_per_minute=settings.ai_rate_limit_per_minute,
        guest_ai_rate_limit_per_minute=settings.guest_ai_rate_limit_per_minute,
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="注册账号（首个注册用户自动成为 admin，其余默认为 qa；关闭公开注册后仅 admin 可建号）",
)
def register_user(
    payload: UserRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    total_users = db.execute(select(func.count(User.id))).scalar() or 0
    if total_users > 0 and not settings.allow_public_register:
        claims = getattr(request.state, "user", None)
        is_admin = isinstance(claims, dict) and str(claims.get("role", "")).lower() == "admin"
        if not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前服务端已关闭公开注册（ALLOW_PUBLIC_REGISTER=false），请联系管理员创建账号",
            )

    username = payload.username.strip()
    existing = db.execute(select(User).where(User.username == username)).scalars().first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"用户名 '{username}' 已存在",
        )

    role = "admin" if total_users == 0 else "qa"

    user = User(
        username=username,
        password_hash=hash_password(payload.password),
        role=role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    secret = _get_signing_secret()
    token = create_access_token(
        {"sub": str(user.id), "username": user.username, "role": user.role},
        secret=secret,
        expire_minutes=settings.jwt_expire_minutes,
    )
    return TokenResponse(
        access_token=token,
        expires_in_minutes=settings.jwt_expire_minutes,
        user=UserRead.model_validate(user),
    )


@router.post("/login", response_model=TokenResponse, summary="用户名密码登录签发 JWT")
def login_user(
    payload: UserLoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    username = payload.username.strip()
    user = db.execute(select(User).where(User.username == username)).scalars().first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该账号已被停用",
        )

    secret = _get_signing_secret()
    token = create_access_token(
        {"sub": str(user.id), "username": user.username, "role": user.role},
        secret=secret,
        expire_minutes=settings.jwt_expire_minutes,
    )
    return TokenResponse(
        access_token=token,
        expires_in_minutes=settings.jwt_expire_minutes,
        user=UserRead.model_validate(user),
    )


@router.post(
    "/guest",
    response_model=TokenResponse,
    summary="一键获取只读演示访客 Token（viewer 角色，受严格 AI 限流）",
)
def guest_demo_login() -> TokenResponse:
    if not settings.auth_guest_demo_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前服务端未开启访客演示模式",
        )
    secret = _get_signing_secret()
    guest_minutes = 120
    token = create_access_token(
        {"sub": "0", "username": "guest_viewer", "role": "viewer"},
        secret=secret,
        expire_minutes=guest_minutes,
    )
    return TokenResponse(
        access_token=token,
        expires_in_minutes=guest_minutes,
        user=UserRead(id=0, username="guest_viewer", role="viewer", is_active=True),
    )


@router.get("/me", response_model=UserRead, summary="获取当前登录用户信息")
def get_current_user_info(request: Request, db: Session = Depends(get_db)) -> UserRead:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
        secret = _get_signing_secret()
        try:
            claims = decode_access_token(raw_token, secret)
        except AuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"登录态无效或已过期：{exc}",
            ) from exc

        sub = str(claims.get("sub", ""))
        if sub == "0" and claims.get("role") == "viewer":
            return UserRead(id=0, username=str(claims.get("username", "guest_viewer")), role="viewer")

        user = db.get(User, int(sub)) if sub.isdigit() else None
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户不存在或已停用",
            )
        return UserRead.model_validate(user)

    if not settings.auth_enabled:
        return UserRead(id=0, username="local_dev", role="admin")

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="请先登录获取访问令牌",
    )
