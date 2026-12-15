from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.engine.sanitizer import (
    find_sensitive_keys,
    sanitize_env_variables,
    sanitize_headers,
)
from app.models.environment import Environment
from app.models.project import Project
from app.schemas.environment import EnvironmentCreate, EnvironmentRead, EnvironmentUpdate

router = APIRouter(prefix="/api/projects/{project_id}/envs", tags=["Environments"])


def _ensure_project_exists(project_id: int, db: Session) -> None:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )


def _is_viewer_request(request: Request | None) -> bool:
    if request is None:
        return False
    claims = getattr(request.state, "user", None)
    return isinstance(claims, dict) and str(claims.get("role", "")).lower() == "viewer"


def _serialize_env(env: Environment, request: Request | None = None) -> EnvironmentRead:
    raw_vars = dict(env.variables or {})
    raw_headers = dict(env.default_headers or {})
    masked_keys = find_sensitive_keys(raw_vars)
    if _is_viewer_request(request):
        exposed_vars = sanitize_env_variables(raw_vars)
        exposed_headers = sanitize_headers(raw_headers)
    else:
        exposed_vars = raw_vars
        exposed_headers = raw_headers

    return EnvironmentRead(
        id=env.id,
        project_id=env.project_id,
        name=env.name,
        base_url=env.base_url,
        variables=exposed_vars,
        default_headers=exposed_headers,
        timeout_seconds=float(env.timeout_seconds if env.timeout_seconds is not None else 10.0),
        verify_ssl=bool(env.verify_ssl if env.verify_ssl is not None else True),
        masked_keys=masked_keys,
    )


@router.get("", response_model=list[EnvironmentRead], summary="获取项目下的环境列表（viewer 自动服务端脱敏）")
def list_environments(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> list[EnvironmentRead]:
    _ensure_project_exists(project_id, db)
    stmt = (
        select(Environment)
        .where(Environment.project_id == project_id)
        .order_by(Environment.id.asc())
    )
    rows = list(db.execute(stmt).scalars().all())
    return [_serialize_env(row, request) for row in rows]


@router.post(
    "",
    response_model=EnvironmentRead,
    status_code=status.HTTP_201_CREATED,
    summary="在项目下创建环境",
)
def create_environment(
    project_id: int,
    payload: EnvironmentCreate,
    request: Request,
    db: Session = Depends(get_db),
) -> EnvironmentRead:
    _ensure_project_exists(project_id, db)
    env = Environment(project_id=project_id, **payload.model_dump())
    db.add(env)
    db.commit()
    db.refresh(env)
    return _serialize_env(env, request)


@router.post(
    "/{env_id}/clone",
    response_model=EnvironmentRead,
    status_code=status.HTTP_201_CREATED,
    summary="一键复制环境配置与全局变量",
)
def clone_environment(
    project_id: int,
    env_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> EnvironmentRead:
    env = db.get(Environment, env_id)
    if not env or env.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Environment not found in this project",
        )
    cloned_name = f"{env.name}-copy"[:50]
    cloned = Environment(
        project_id=project_id,
        name=cloned_name,
        base_url=env.base_url,
        variables=dict(env.variables or {}),
        default_headers=dict(env.default_headers or {}),
        timeout_seconds=float(env.timeout_seconds or 10.0),
        verify_ssl=bool(env.verify_ssl),
    )
    db.add(cloned)
    db.commit()
    db.refresh(cloned)
    return _serialize_env(cloned, request)


@router.put("/{env_id}", response_model=EnvironmentRead, summary="更新环境配置与全局变量")
def update_environment(
    project_id: int,
    env_id: int,
    payload: EnvironmentUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> EnvironmentRead:
    env = db.get(Environment, env_id)
    if not env or env.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Environment not found in this project",
        )

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(env, field, value)

    db.commit()
    db.refresh(env)
    return _serialize_env(env, request)


@router.delete(
    "/{env_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除环境",
)
def delete_environment(
    project_id: int,
    env_id: int,
    db: Session = Depends(get_db),
) -> Response:
    env = db.get(Environment, env_id)
    if not env or env.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Environment not found in this project",
        )

    db.delete(env)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
