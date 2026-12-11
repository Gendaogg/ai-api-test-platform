import pytest

from app.services.swagger_parser import (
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
