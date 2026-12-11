from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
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


@router.get("", response_model=list[EnvironmentRead], summary="获取项目下的环境列表")
def list_environments(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[Environment]:
    _ensure_project_exists(project_id, db)
    stmt = (
        select(Environment)
        .where(Environment.project_id == project_id)
        .order_by(Environment.id.asc())
    )
    return list(db.execute(stmt).scalars().all())


@router.post(
    "",
    response_model=EnvironmentRead,
    status_code=status.HTTP_201_CREATED,
    summary="在项目下创建环境",
)
def create_environment(
    project_id: int,
    payload: EnvironmentCreate,
    db: Session = Depends(get_db),
) -> Environment:
    _ensure_project_exists(project_id, db)
    env = Environment(project_id=project_id, **payload.model_dump())
    db.add(env)
    db.commit()
    db.refresh(env)
    return env


@router.put("/{env_id}", response_model=EnvironmentRead, summary="更新环境配置与全局变量")
def update_environment(
    project_id: int,
    env_id: int,
    payload: EnvironmentUpdate,
    db: Session = Depends(get_db),
) -> Environment:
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
    return env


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
