from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import app.models  # noqa: F401
from app.api.auth import router as auth_router
from app.api.cases import router as cases_router
from app.api.dashboard import router as dashboard_router
from app.api.endpoints import router as endpoints_router
from app.api.envs import router as envs_router
from app.api.mock_target import router as mock_target_router
from app.api.projects import router as projects_router
from app.api.schedules import router as schedules_router
from app.api.suites import router as suites_router
from app.api.tasks import router as tasks_router
from app.api.webhook import router as webhook_router
from app.core.config import settings
from app.core.database import Base, engine, ensure_schema_updates
from app.core.security import (
    AuthError,
    ai_rate_limiter,
    decode_access_token,
    resolve_jwt_secret,
)
from app.services.runner_service import recover_zombie_tasks
from app.services.scheduler_service import shutdown_scheduler, start_scheduler

_PUBLIC_PATH_PREFIXES = (
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/auth/",
    "/api/webhook/",
    "/api/mock-target/",
)

_AI_RATE_LIMITED_SUFFIXES = (
    "/ai-generate-cases",
    "/ai-diagnose",
    "/ai-summary",
    "/ai-heal",
)

# 访客 viewer 角色允许只读 GET 以及受严格限流的演示类只读 POST 分析接口
_VIEWER_ALLOWED_POST_SUFFIXES = (
    "/diff-swagger",
    "/ai-diagnose",
    "/ai-summary",
)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：建表、增量列补齐、自愈僵尸任务并启停 APScheduler 定时巡检。"""
    Base.metadata.create_all(bind=engine)
    ensure_schema_updates(engine)
    recover_zombie_tasks()
    start_scheduler()
    try:
        yield
    finally:
        shutdown_scheduler()


app = FastAPI(
    title="AI API Test Platform",
    description="AI接口自动化测试",
    version="2.0.0",
    lifespan=lifespan,
)


def _extract_client_ip(request: Request) -> str:
    """优先从反向代理透传头提取真实客户端 IP（供 AI 滑动窗口限流使用）。"""
    xff = request.headers.get("X-Forwarded-For", "").strip()
    if xff:
        first_ip = xff.split(",", 1)[0].strip()
        if first_ip:
            return first_ip
    x_real_ip = request.headers.get("X-Real-IP", "").strip()
    if x_real_ip:
        return x_real_ip
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def auth_and_rate_limit_middleware(request: Request, call_next):
    """全局 JWT 登录鉴权、RBAC 角色控制与 AI 接口滑动窗口限流中间件。"""
    path = request.url.path
    method = request.method.upper()

    if method == "OPTIONS":
        return await call_next(request)

    is_public = any(path == p or path.startswith(p) for p in _PUBLIC_PATH_PREFIXES)
    user_claims: dict | None = None

    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
        try:
            secret = resolve_jwt_secret(settings.jwt_secret_key, settings.auth_enabled)
            user_claims = decode_access_token(raw_token, secret)
            request.state.user = user_claims
        except AuthError as exc:
            if settings.auth_enabled and not is_public:
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": f"登录令牌无效或已过期：{exc}"},
                )

    # 1. 全站 JWT 鉴权与 RBAC（仅当 AUTH_ENABLED=true 且访问非白名单 /api/* 路由时生效）
    if settings.auth_enabled and path.startswith("/api/") and not is_public:
        if user_claims is None:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "未登录或缺少 Bearer Token，请先登录"},
            )

        role = str(user_claims.get("role", "viewer")).lower()
        if role == "viewer" and method not in ("GET", "HEAD"):
            if not (method == "POST" and path.endswith(_VIEWER_ALLOWED_POST_SUFFIXES)):
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "访客（viewer）角色仅具备只读与受限诊断权限，禁止修改数据"},
                )

    # 2. AI 接口滑动窗口限流（防止公网刷爆 LLM Token 额度）
    if method == "POST" and path.endswith(_AI_RATE_LIMITED_SUFFIXES):
        role = str((user_claims or {}).get("role", "")).lower()
        limit = (
            settings.guest_ai_rate_limit_per_minute
            if role == "viewer"
            else settings.ai_rate_limit_per_minute
        )
        client_host = _extract_client_ip(request)
        subject = (
            f"user:{user_claims.get('sub')}:{role}"
            if user_claims
            else f"ip:{client_host}"
        )
        allowed, retry_after = ai_rate_limiter.check_and_record(
            key=f"ai:{subject}",
            limit=limit,
            window_seconds=60.0,
        )
        if not allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(retry_after)},
                content={
                    "detail": f"AI 调用频率超限（上限 {limit} 次/分钟），请在 {retry_after} 秒后重试"
                },
            )

    return await call_next(request)


_default_cors_origins = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]
_extra_cors_origins = [
    origin.strip()
    for origin in (settings.cors_origins or "").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(_default_cors_origins + _extra_cors_origins)),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(envs_router)
app.include_router(endpoints_router)
app.include_router(cases_router)
app.include_router(suites_router)
app.include_router(dashboard_router)
app.include_router(schedules_router)
app.include_router(tasks_router)
app.include_router(webhook_router)
app.include_router(mock_target_router)


@app.get("/health", tags=["System"])
def health_check() -> dict[str, str]:
    """健康检查接口，确认服务已正常启动。"""
    return {"status": "ok"}
