import pytest

from app.services.swagger_parser import (
    extract_document_description,
    load_spec_from_text,
    parse_api_document,
    parse_openapi_spec,
)


def test_parse_openapi3_with_ref_anyof_and_bearer_security() -> None:
    """验证 OpenAPI 3.x 解析：$ref 展开、anyOf 可空类型、Query 参数、Bearer 鉴权自动补全。"""
    spec = {
        "openapi": "3.1.0",
        "components": {
            "securitySchemes": {
                "HTTPBearer": {"type": "http", "scheme": "bearer"},
            },
            "schemas": {
                "LoginReq": {
                    "type": "object",
                    "properties": {
                        "username": {"type": "string", "examples": ["tester01"]},
                        "password": {"type": "string", "examples": ["123456"]},
                        "nickname": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                        },
                    },
                }
            },
        },
        "paths": {
            "/api/mock-target/login": {
                "post": {
                    "summary": "靶场登录",
                    "description": "返回模拟 Token",
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/LoginReq"}
                            }
                        }
                    },
                }
            },
            "/api/mock-target/orders/{order_id}": {
                "get": {
                    "summary": "查询订单",
                    "security": [{"HTTPBearer": []}],
                    "parameters": [
                        {
                            "name": "include_detail",
                            "in": "query",
                            "schema": {"type": "boolean", "default": False},
                        }
                    ],
                }
            },
            "/health": {
                "get": {"summary": "健康检查"},
            },
        },
    }

    endpoints = parse_openapi_spec(spec, path_prefix="/api/mock-target")

    assert len(endpoints) == 2

    login_ep = endpoints[0]
    assert login_ep.method == "POST"
    assert login_ep.path == "/api/mock-target/login"
    assert login_ep.body_schema == {
        "username": "tester01",
        "password": "123456",
        "nickname": "string",
    }

    order_ep = endpoints[1]
    assert order_ep.method == "GET"
    assert order_ep.params_schema == {"include_detail": False}
    assert order_ep.headers_schema == {"Authorization": "Bearer {{token}}"}


def test_parse_circular_ref_does_not_infinite_loop() -> None:
    """遇到循环 $ref（如树形 Node -> children -> Node）不会触发死递归。"""
    spec = {
        "openapi": "3.0.0",
        "components": {
            "schemas": {
                "TreeNode": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/TreeNode"},
                        },
                    },
                }
            }
        },
        "paths": {
            "/api/tree": {
                "post": {
                    "summary": "保存树节点",
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/TreeNode"}
                            }
                        }
                    },
                }
            }
        },
    }

    endpoints = parse_openapi_spec(spec)
    assert len(endpoints) == 1
    assert endpoints[0].body_schema == {"id": 0, "children": [{}]}


def test_parse_swagger2_body_and_header_params() -> None:
    """兼容 Swagger 2.0（definitions + in=body + in=header）。"""
    spec = {
        "swagger": "2.0",
        "definitions": {
            "Item": {
                "type": "object",
                "properties": {"title": {"type": "string", "example": "book"}},
            }
        },
        "paths": {
            "/v1/items": {
                "post": {
                    "summary": "创建商品",
                    "parameters": [
                        {"name": "X-Tenant", "in": "header", "type": "string", "default": "cn"},
                        {"name": "body", "in": "body", "schema": {"$ref": "#/definitions/Item"}},
                    ],
                }
            }
        },
    }

    endpoints = parse_openapi_spec(spec)
    assert len(endpoints) == 1
    assert endpoints[0].headers_schema == {"X-Tenant": "cn"}
    assert endpoints[0].body_schema == {"title": "book"}


def test_parse_invalid_spec_raises_value_error() -> None:
    """缺少 paths 的非法文档应明确抛出 ValueError。"""
    with pytest.raises(ValueError, match="missing 'paths'"):
        parse_openapi_spec({"openapi": "3.0.0"})


def test_parse_openapi_yaml_and_convert_path_params() -> None:
    """支持 OpenAPI 3.0 YAML 文本直接解析，并自动将 {oid} 转为 {{oid}}。"""
    yaml_text = """
openapi: 3.0.0
info:
  title: farm management app
  version: 1.0.0
paths:
  /api/auth/login:
    post:
      summary: 用户登录
      requestBody:
        content:
          application/json:
            example:
              email: 1@1.com
              password: '123'
  /api/organization/{oid}:
    patch:
      summary: 更新组织
      requestBody:
        content:
          application/json:
            example:
              name: PATCH
              location: PATCH Street
"""
    spec = load_spec_from_text(yaml_text)
    endpoints, fmt = parse_api_document(spec, convert_path_params=True)

    assert fmt == "openapi"
    assert len(endpoints) == 2
    assert endpoints[0].path == "/api/auth/login"
    assert endpoints[0].body_schema == {"email": "1@1.com", "password": "123"}
    assert endpoints[1].path == "/api/organization/{{oid}}"
    assert endpoints[1].method == "PATCH"


def test_parse_postman_collection_v2_1_with_nested_folders() -> None:
    """支持 Postman Collection v2.1 JSON（含多层目录、:uid 路径变量、Query、Body 和 Bearer 鉴权）。"""
    postman_json = """
{
  "info": {
    "name": "Farm API",
    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
  },
  "auth": { "type": "bearer" },
  "item": [
    {
      "name": "User",
      "item": [
        {
          "name": "更新用户",
          "request": {
            "method": "PATCH",
            "header": [{"key": "X-Tenant", "value": "farm"}],
            "url": {
              "raw": "{{base_url}}/api/user/:uid?dry_run=false",
              "path": ["api", "user", ":uid"],
              "query": [{"key": "dry_run", "value": "false"}]
            },
            "body": {
              "mode": "raw",
              "raw": "{\\"name\\": \\"Updated\\"}"
            }
          }
        }
      ]
    }
  ]
}
"""
    spec = load_spec_from_text(postman_json)
    endpoints, fmt = parse_api_document(spec, convert_path_params=True)

    assert fmt == "postman"
    assert len(endpoints) == 1
    ep = endpoints[0]
    assert ep.name == "[User] 更新用户"
    assert ep.method == "PATCH"
    assert ep.path == "/api/user/{{uid}}"
    assert ep.params_schema == {"dry_run": "false"}
    assert ep.body_schema == {"name": "Updated"}
    assert ep.headers_schema["X-Tenant"] == "farm"
    assert ep.headers_schema["Authorization"] == "Bearer {{token}}"


def test_parse_rich_openapi_3_0_3_with_servers_cookie_auth_constraints_and_responses() -> None:
    """验证完整 OpenAPI 3.0.3 解析：servers 前缀、cookie 鉴权、security:[] 免鉴权、字段约束与 responses 契约。"""
    yaml_text = """
openapi: 3.0.3
info:
  title: Farm Management API
  version: 1.0.0
  description: "农场管理系统服务端 API。认证基于服务端 session（登录后返回 Set-Cookie: JSESSIONID）。"
servers:
  - url: /api
security:
  - sessionAuth: []
paths:
  /auth/login:
    post:
      tags: [auth]
      summary: 登录
      security: []
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/RequestAuthLogin'
      responses:
        '200':
          description: 登录成功，通过 Set-Cookie 返回 session
          headers:
            Set-Cookie:
              schema: { type: string }
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/ResponseUser'
        '401':
          description: 邮箱或密码错误
  /auth/logout:
    post:
      tags: [auth]
      summary: 登出
      responses:
        '204': { description: 已登出 }
  /user:
    post:
      tags: [user]
      summary: 创建用户
      security: []
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/RequestCreateUser'
      responses:
        '201':
          description: 创建成功
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/ResponseUser'
        '409': { description: 邮箱已存在 }
        '400': { description: 参数校验失败 }
  /user/list:
    get:
      tags: [user]
      summary: 按组织 ID 查询用户列表
      parameters:
        - name: oid
          in: query
          required: true
          description: 组织 ID，必须 16 位
          schema: { type: string, minLength: 16, maxLength: 16 }
      responses:
        '200':
          description: 用户列表
          content:
            application/json:
              schema:
                type: array
                items:
                  $ref: '#/components/schemas/ResponseUser'
        '400': { description: oid 不是 16 位 }
  /organization/{oid}:
    delete:
      tags: [organization]
      summary: 删除组织
      parameters:
        - name: oid
          in: path
          required: true
          schema: { type: string }
      responses:
        '204': { description: 已删除 }
components:
  securitySchemes:
    sessionAuth:
      type: apiKey
      in: cookie
      name: JSESSIONID
  schemas:
    UserRole:
      type: string
      enum: [ROOT, ADMIN, COLLECTOR, USER]
    RequestAuthLogin:
      type: object
      required: [email, password]
      properties:
        email: { type: string, format: email }
        password: { type: string, minLength: 3, maxLength: 30 }
    RequestCreateUser:
      type: object
      required: [organizationId, email, password, name]
      properties:
        organizationId: { type: string, minLength: 16, maxLength: 16 }
        email: { type: string, format: email }
        password: { type: string, minLength: 3, maxLength: 30 }
        name: { type: string, minLength: 3, maxLength: 30 }
        role: { $ref: '#/components/schemas/UserRole' }
    ResponseUser:
      type: object
      properties:
        id: { type: string }
        organizationId: { type: string }
        email: { type: string, format: email }
        role: { $ref: '#/components/schemas/UserRole' }
"""
    spec = load_spec_from_text(yaml_text)
    assert "JSESSIONID" in (extract_document_description(spec) or "")

    endpoints, fmt = parse_api_document(
        spec,
        convert_path_params=True,
        include_server_base_path=True,
    )
    assert fmt == "openapi"
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    # 1. servers 前缀 /api 自动拼接 + {oid} 自动转为 {{oid}}
    assert ("POST", "/api/auth/login") in by_key
    assert ("POST", "/api/auth/logout") in by_key
    assert ("POST", "/api/user") in by_key
    assert ("GET", "/api/user/list") in by_key
    assert ("DELETE", "/api/organization/{{oid}}") in by_key

    # 2. security: [] 免鉴权 vs 全局 sessionAuth(cookie: JSESSIONID) 自动补 Cookie 头
    login_ep = by_key[("POST", "/api/auth/login")]
    logout_ep = by_key[("POST", "/api/auth/logout")]
    create_user_ep = by_key[("POST", "/api/user")]
    list_user_ep = by_key[("GET", "/api/user/list")]
    del_org_ep = by_key[("DELETE", "/api/organization/{{oid}}")]

    assert login_ep.headers_schema == {}
    assert create_user_ep.headers_schema == {}
    assert logout_ep.headers_schema == {"Cookie": "JSESSIONID={{session_id}}"}
    assert list_user_ep.headers_schema == {"Cookie": "JSESSIONID={{session_id}}"}
    assert del_org_ep.headers_schema == {"Cookie": "JSESSIONID={{session_id}}"}

    # 3. 智能合规示例值：email 为合法邮箱、oid 为 16 位字符串
    assert login_ep.body_schema["email"] == "user@example.com"
    assert len(create_user_ep.body_schema["organizationId"]) == 16
    assert len(list_user_ep.params_schema["oid"]) == 16

    # 4. 完整约束与预期响应契约已写入 description 供 AI 使用
    assert create_user_ep.description is not None
    assert "HTTP 201" in create_user_ep.description
    assert "HTTP 409" in create_user_ep.description
    assert "HTTP 400" in create_user_ep.description
    assert "长度 16~16" in create_user_ep.description
    assert "ROOT/ADMIN/COLLECTOR/USER" in create_user_ep.description
    assert '"organizationId"' in create_user_ep.description

    assert logout_ep.description is not None
    assert "HTTP 204" in logout_ep.description
    assert "Cookie (JSESSIONID)" in logout_ep.description

    assert login_ep.description is not None
    assert "Set-Cookie" in login_ep.description
    assert "免鉴权" in login_ep.description

    assert list_user_ep.description is not None
    assert "组织 ID，必须 16 位" in list_user_ep.description
