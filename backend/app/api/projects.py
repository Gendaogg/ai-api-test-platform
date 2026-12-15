from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project
from app.models.suite import SuiteCase, TestSuite
from app.models.test_case import TestCase
from app.schemas.project import DemoInitResponse, ProjectCreate, ProjectRead, ProjectUpdate

router = APIRouter(prefix="/api/projects", tags=["Projects"])

DEMO_PROJECT_NAME = "内置靶场演示项目"
DEMO_PROJECT_CONVENTION = (
    "内置演示靶场统一返回 JSON 包装结构 {\"code\": 0, \"message\": \"...\", \"data\": ...}；"
    "业务接口使用 Authorization: Bearer {{token}} 鉴权，测试账号由环境变量 username/password 提供。"
)


@router.post(
    "/init-demo",
    response_model=DemoInitResponse,
    status_code=status.HTTP_201_CREATED,
    summary="一键初始化开箱即用的内置靶场演示项目（幂等：环境+接口+链式用例+套件）",
)
def init_demo_workspace(db: Session = Depends(get_db)) -> DemoInitResponse:
    existing = db.execute(
        select(Project).where(Project.name == DEMO_PROJECT_NAME)
    ).scalar_one_or_none()
    if existing:
        first_env = db.execute(
            select(Environment)
            .where(Environment.project_id == existing.id)
            .order_by(Environment.id.asc())
        ).scalars().first()
        first_suite = db.execute(
            select(TestSuite)
            .where(TestSuite.project_id == existing.id)
            .order_by(TestSuite.id.asc())
        ).scalars().first()
        ep_count = (
            db.execute(
                select(func.count(ApiEndpoint.id)).where(ApiEndpoint.project_id == existing.id)
            ).scalar()
            or 0
        )
        case_count = (
            db.execute(
                select(func.count(TestCase.id)).where(TestCase.project_id == existing.id)
            ).scalar()
            or 0
        )
        return DemoInitResponse(
            project=ProjectRead.model_validate(existing),
            env_id=first_env.id if first_env else 0,
            endpoint_count=int(ep_count),
            case_count=int(case_count),
            suite_id=first_suite.id if first_suite else 0,
            reused_existing=True,
            message=f"演示项目「{DEMO_PROJECT_NAME}」已存在，已自动切换至该项目",
        )

    project = Project(
        name=DEMO_PROJECT_NAME,
        description=DEMO_PROJECT_CONVENTION,
    )
    db.add(project)
    db.flush()

    env = Environment(
        project_id=project.id,
        name="local-mock",
        base_url="http://127.0.0.1:8000",
        variables={
            "username": "tester01",
            "password": "123456",
            "order_id": 1001,
        },
        default_headers={"Accept": "application/json"},
        timeout_seconds=10.0,
        verify_ssl=True,
    )
    db.add(env)
    db.flush()

    ep_login = ApiEndpoint(
        project_id=project.id,
        name="靶场用户登录",
        method="POST",
        path="/api/mock-target/login",
        headers_schema={},
        params_schema={},
        body_schema={"username": "{{username}}", "password": "{{password}}"},
        tags=["Mock Target", "Auth"],
        description="校验用户名密码并返回 access_token、user_id 及响应头 X-Trace-Id。",
    )
    ep_order = ApiEndpoint(
        project_id=project.id,
        name="靶场订单查询",
        method="GET",
        path="/api/mock-target/orders/{{order_id}}",
        headers_schema={"Authorization": "Bearer {{token}}"},
        params_schema={"include_detail": True},
        body_schema={},
        tags=["Mock Target", "Orders"],
        description="需携带 Bearer Token 查询订单，校验归属权限（无 Token 返回 401，越权返回 403）。",
    )
    ep_buggy = ApiEndpoint(
        project_id=project.id,
        name="靶场故障商品接口",
        method="GET",
        path="/api/mock-target/buggy-item",
        headers_schema={},
        params_schema={"mode": "server_error"},
        body_schema={},
        tags=["Mock Target", "Diagnostics"],
        description="故意模拟 500 服务端空指针缺陷，供演示测试报告失败排查与 AI 根因诊断。",
    )
    db.add_all([ep_login, ep_order, ep_buggy])
    db.flush()

    c_login = TestCase(
        project_id=project.id,
        endpoint_id=ep_login.id,
        name="登录并提取 Token 与 TraceId",
        category="functional",
        order_index=10,
        enabled=True,
        body_type="json",
        request_headers={},
        request_params={},
        request_body={"username": "{{username}}", "password": "{{password}}"},
        extractors=[
            {"var_name": "token", "source": "body", "expression": "$.data.access_token"},
            {"var_name": "uid", "source": "body", "expression": "$.data.user_id"},
            {"var_name": "trace_id", "source": "header", "expression": "X-Trace-Id"},
        ],
        assertions=[
            {"type": "status_code", "operator": "eq", "expected": 200},
            {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
            {"type": "jsonpath", "expression": "$.data.access_token", "operator": "exists", "expected": True},
        ],
        is_ai_generated=False,
    )
    c_order_ok = TestCase(
        project_id=project.id,
        endpoint_id=ep_order.id,
        name="携带 Token 查询本人订单明细",
        category="functional",
        order_index=20,
        enabled=True,
        body_type="json",
        request_headers={
            "Authorization": "Bearer {{token}}",
            "X-Trace-Id": "{{trace_id}}",
        },
        request_params={"include_detail": True},
        request_body={},
        extractors=[],
        assertions=[
            {"type": "status_code", "operator": "eq", "expected": 200},
            {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
            {"type": "jsonpath", "expression": "$.data.owner_id", "operator": "eq", "expected": "{{uid}}"},
            {"type": "response_time", "operator": "lt", "expected": 1500},
        ],
        is_ai_generated=False,
    )
    c_order_unauth = TestCase(
        project_id=project.id,
        endpoint_id=ep_order.id,
        name="未携带鉴权头查询订单应拒绝 (401)",
        category="security",
        order_index=30,
        enabled=True,
        body_type="json",
        request_headers={},
        request_params={},
        request_body={},
        extractors=[],
        assertions=[
            {"type": "status_code", "operator": "eq", "expected": 401},
            {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 4011},
        ],
        is_ai_generated=False,
    )
    c_buggy = TestCase(
        project_id=project.id,
        endpoint_id=ep_buggy.id,
        name="商品接口异常演示（预期 200 实返 500 供 AI 诊断）",
        category="boundary",
        order_index=40,
        enabled=True,
        body_type="json",
        request_headers={},
        request_params={"mode": "server_error"},
        request_body={},
        extractors=[],
        assertions=[
            {"type": "status_code", "operator": "eq", "expected": 200},
            {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
        ],
        is_ai_generated=False,
    )
    db.add_all([c_login, c_order_ok, c_order_unauth, c_buggy])
    db.flush()

    suite = TestSuite(
        project_id=project.id,
        name="靶场全链路演示套件",
        description="覆盖登录提取 Token → 链式鉴权查订单 → 安全拒访 → 500 故障诊断全流程",
        variables={},
    )
    db.add(suite)
    db.flush()

    for idx, tc in enumerate([c_login, c_order_ok, c_order_unauth, c_buggy]):
        db.add(SuiteCase(suite_id=suite.id, case_id=tc.id, order_index=(idx + 1) * 10))

    db.commit()
    db.refresh(project)

    return DemoInitResponse(
        project=ProjectRead.model_validate(project),
        env_id=env.id,
        endpoint_count=3,
        case_count=4,
        suite_id=suite.id,
        reused_existing=False,
        message="已一键初始化内置靶场演示项目（含 1 个环境、3 个接口、4 条链式用例与 1 个演示套件）",
    )


@router.get("", response_model=list[ProjectRead], summary="获取项目列表")
def list_projects(db: Session = Depends(get_db)) -> list[Project]:
    stmt = select(Project).order_by(Project.id.asc())
    return list(db.execute(stmt).scalars().all())


@router.post(
    "",
    response_model=ProjectRead,
    status_code=status.HTTP_201_CREATED,
    summary="创建项目",
)
def create_project(
    payload: ProjectCreate,
    db: Session = Depends(get_db),
) -> Project:
    existing = db.execute(
        select(Project).where(Project.name == payload.name)
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project '{payload.name}' already exists",
        )

    project = Project(**payload.model_dump())
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@router.get("/{project_id}", response_model=ProjectRead, summary="获取项目详情")
def get_project(project_id: int, db: Session = Depends(get_db)) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


@router.put("/{project_id}", response_model=ProjectRead, summary="更新项目")
def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    update_data = payload.model_dump(exclude_unset=True)
    if "name" in update_data and update_data["name"] != project.name:
        duplicate = db.execute(
            select(Project).where(Project.name == update_data["name"])
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project '{update_data['name']}' already exists",
            )

    for field, value in update_data.items():
        setattr(project, field, value)

    db.commit()
    db.refresh(project)
    return project


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除项目",
)
def delete_project(project_id: int, db: Session = Depends(get_db)) -> Response:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    db.delete(project)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
