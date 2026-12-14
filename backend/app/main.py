from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import app.models  # noqa: F401
from app.api.cases import router as cases_router
from app.api.endpoints import router as endpoints_router
from app.api.envs import router as envs_router
from app.api.mock_target import router as mock_target_router
from app.api.projects import router as projects_router
from app.api.suites import router as suites_router
from app.api.tasks import router as tasks_router
from app.api.webhook import router as webhook_router
from app.core.database import Base, engine, ensure_schema_updates
from app.services.runner_service import recover_zombie_tasks


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时自动建表、补齐增量列并自愈异常重启遗留的僵尸任务。"""
    Base.metadata.create_all(bind=engine)
    ensure_schema_updates(engine)
    recover_zombie_tasks()
    yield


app = FastAPI(
    title="AI API Test Platform",
    description="AI接口自动化测试",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(projects_router)
app.include_router(envs_router)
app.include_router(endpoints_router)
app.include_router(cases_router)
app.include_router(suites_router)
app.include_router(tasks_router)
app.include_router(webhook_router)
app.include_router(mock_target_router)


@app.get("/health", tags=["System"])
def health_check() -> dict[str, str]:
    """健康检查接口，确认服务已正常启动。"""
    return {"status": "ok"}
