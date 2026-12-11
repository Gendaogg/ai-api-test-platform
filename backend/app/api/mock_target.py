from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/mock-target", tags=["Mock Target"])
bearer_scheme = HTTPBearer(auto_error=False)

# 内置模拟用户与订单数据（仅用于本地/云端演示链式调用与 AI 诊断）
MOCK_USERS: dict[str, dict[str, Any]] = {
    "tester01": {"password": "123456", "user_id": 1001, "token": "mock-token-tester01"},
    "admin": {"password": "admin123", "user_id": 2002, "token": "mock-token-admin"},
}

TOKEN_TO_USER: dict[str, dict[str, Any]] = {
    info["token"]: {"username": username, "user_id": info["user_id"]}
    for username, info in MOCK_USERS.items()
}

MOCK_ORDERS: dict[int, dict[str, Any]] = {
    1001: {
        "order_id": 1001,
        "owner_id": 1001,
        "item_name": "机械键盘 Pro",
        "amount": 399.0,
        "status": "paid",
        "detail": {"warehouse": "SH-01", "carrier": "SF Express"},
    },
    1002: {
        "order_id": 1002,
        "owner_id": 2002,
        "item_name": "4K 显示器",
        "amount": 2199.0,
        "status": "shipped",
        "detail": {"warehouse": "BJ-02", "carrier": "JD Logistics"},
    },
}


class MockLoginRequest(BaseModel):
    username: str = Field(..., examples=["tester01"], description="测试账号，默认 tester01")
    password: str = Field(..., examples=["123456"], description="测试密码，默认 123456")


@router.post("/login", summary="靶场登录接口（返回模拟 Token）")
def mock_login(payload: MockLoginRequest, response: Response) -> Any:
    """校验用户名与密码，通过后返回 access_token 与 user_id，并在响应头附带 X-Trace-Id。"""
    user = MOCK_USERS.get(payload.username)
    if not user or user["password"] != payload.password:
        return JSONResponse(
            status_code=401,
            content={
                "code": 4010,
                "message": "Invalid username or password",
                "data": None,
            },
        )

    response.headers["X-Trace-Id"] = f"trace-login-{user['user_id']}"
    return {
        "code": 0,
        "message": "login success",
        "data": {
            "access_token": user["token"],
            "token_type": "Bearer",
            "user_id": user["user_id"],
            "username": payload.username,
        },
    }


@router.get("/orders/{order_id}", summary="靶场订单查询接口（需 Bearer Token 鉴权）")
def mock_get_order(
    order_id: int,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    include_detail: bool = Query(
        default=False,
        description="是否返回物流明细字段",
    ),
) -> Any:
    """校验 Authorization Bearer Token 与订单归属，演示链式鉴权与越权校验。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        return JSONResponse(
            status_code=401,
            content={
                "code": 4011,
                "message": "Unauthorized: missing or malformed Authorization header",
                "data": None,
            },
        )

    token = credentials.credentials.strip()
    current_user = TOKEN_TO_USER.get(token)
    if not current_user:
        return JSONResponse(
            status_code=401,
            content={
                "code": 4012,
                "message": "Unauthorized: invalid or expired token",
                "data": None,
            },
        )

    order = MOCK_ORDERS.get(order_id)
    if not order:
        return JSONResponse(
            status_code=404,
            content={
                "code": 4040,
                "message": f"Order {order_id} not found",
                "data": None,
            },
        )

    if order["owner_id"] != current_user["user_id"]:
        return JSONResponse(
            status_code=403,
            content={
                "code": 4030,
                "message": "Forbidden: you do not have permission to access this order",
                "data": None,
            },
        )

    result = dict(order)
    if not include_detail:
        result.pop("detail", None)

    response.headers["X-Trace-Id"] = f"trace-order-{order_id}"
    return {
        "code": 0,
        "message": "ok",
        "data": result,
    }


@router.get("/buggy-item", summary="靶场故障接口（故意触发异常，供 AI 失败诊断演练）")
def mock_buggy_item(
    mode: str = Query(
        default="server_error",
        description="故障模式：server_error（返回 500）或 bad_schema（返回 200 但字段异常）",
    ),
) -> JSONResponse:
    """故意模拟两类典型线上接口故障，方便验证断言失败与 AI 根因诊断闭环。"""
    if mode == "bad_schema":
        return JSONResponse(
            status_code=200,
            content={
                "code": 1004,
                "message": "inventory data partially corrupted",
                "data": {
                    "sku_id": "SKU-9001",
                    "price": "NaN_ERROR",
                },
            },
        )

    return JSONResponse(
        status_code=500,
        content={
            "code": 5001,
            "message": "Internal Server Error: AttributeError 'NoneType' object has no attribute 'price'",
            "error_detail": "Upstream inventory RPC returned null payload for sku_id=SKU-9001 after 3 retries",
            "trace_id": "trace-buggy-5001",
        },
    )
