import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.services import ai_service
from app.services.ai_service import (
    MAX_DIAGNOSIS_BODY_CHARS,
    AIConfigError,
    AIServiceError,
    diagnose_failed_log,
    generate_test_cases,
    probe_endpoint_sample,
)


class _FakeCompletions:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.recorded_messages: list[list[dict[str, str]]] = []
        self.recorded_kwargs: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        # 拷贝记录每次发给大模型的 messages，方便断言错因是否真的回传了
        self.recorded_messages.append([dict(m) for m in kwargs["messages"]])
        self.recorded_kwargs.append(dict(kwargs))
        content = self._responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class _FakeOpenAIClient:
    def __init__(self, responses: list[str]) -> None:
        self.completions = _FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


def _valid_ai_payload() -> dict[str, Any]:
    return {
        "cases": [
            {
                "name": "正常登录获取 Token",
                "category": "functional",
                "order_index": 10,
                "request_headers": {},
                "request_params": {},
                "request_body": {"username": "tester01", "password": "123456"},
                "extractors": [
                    {
                        "var_name": "token",
                        "source": "body",
                        "expression": "$.data.access_token",
                    }
                ],
                "assertions": [
                    {"type": "status_code", "operator": "eq", "expected": 200},
                    {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
                ],
            },
            {
                "name": "缺少密码字段（边界）",
                "category": "boundary",
                "order_index": 20,
                "request_headers": {},
                "request_params": {},
                "request_body": {"username": "tester01"},
                "extractors": [],
                "assertions": [
                    {"type": "status_code", "operator": "eq", "expected": 422},
                ],
            },
            {
                "name": "SQL 注入试探载荷（安全）",
                "category": "security",
                "order_index": 30,
                "request_headers": {},
                "request_params": {},
                "request_body": {"username": "admin' OR '1'='1", "password": "x"},
                "extractors": [],
                "assertions": [
                    {"type": "status_code", "operator": "eq", "expected": 401},
                ],
            },
        ]
    }


def test_generate_cases_success_on_first_attempt() -> None:
    """首次即返回合法结构化 JSON，开启 json_object 模式并一次通过。"""
    fake_client = _FakeOpenAIClient([json.dumps(_valid_ai_payload(), ensure_ascii=False)])
    endpoint_info = {"name": "靶场登录", "method": "POST", "path": "/api/mock-target/login"}

    result, attempts, model = generate_test_cases(
        endpoint_info=endpoint_info,
        client=fake_client,
        model="fake-model",
    )

    assert attempts == 1
    assert model == "fake-model"
    assert len(result.cases) == 3
    assert {c.category for c in result.cases} == {"functional", "boundary", "security"}
    assert fake_client.completions.recorded_kwargs[0]["response_format"] == {
        "type": "json_object"
    }


def test_generate_cases_retries_with_validation_error_feedback() -> None:
    """前两次分别返回坏 JSON 和缺少 security 分类，将错因回传后第 3 次成功。"""
    missing_security = {
        "cases": [c for c in _valid_ai_payload()["cases"] if c["category"] != "security"]
        + [
            {
                "name": "空密码边界",
                "category": "boundary",
                "order_index": 25,
                "request_body": {"username": "tester01", "password": ""},
                "assertions": [{"type": "status_code", "operator": "eq", "expected": 401}],
            }
        ]
    }
    fake_client = _FakeOpenAIClient(
        [
            "{not valid json",  # 第 1 次：JSON 语法错
            json.dumps(missing_security, ensure_ascii=False),  # 第 2 次：缺 security 分类
            json.dumps(_valid_ai_payload(), ensure_ascii=False),  # 第 3 次：修复成功
        ]
    )

    result, attempts, _ = generate_test_cases(
        endpoint_info={"name": "靶场登录", "method": "POST", "path": "/api/mock-target/login"},
        max_retries=2,
        client=fake_client,
        model="fake-model",
    )

    assert attempts == 3
    assert len(result.cases) == 3
    # 验证第 2 次和第 3 次调用都把上一次的错误详情回传给了大模型
    assert "未通过结构化校验" in fake_client.completions.recorded_messages[1][-1]["content"]
    assert "security" in fake_client.completions.recorded_messages[2][-1]["content"]


def test_generate_cases_fails_after_exhausting_retries() -> None:
    """连续 3 次（首次 + 2 次重试）均校验失败时，抛出友好的 AIServiceError。"""
    bad_operator = {
        "cases": [
            {
                "name": "非法操作符用例",
                "category": "functional",
                "assertions": [{"type": "status_code", "operator": "invalid_op", "expected": 200}],
            }
        ]
    }
    fake_client = _FakeOpenAIClient(
        [
            json.dumps(bad_operator),
            json.dumps(bad_operator),
            json.dumps(bad_operator),
        ]
    )

    with pytest.raises(AIServiceError, match="连续 3 次尝试后仍未通过结构化校验"):
        generate_test_cases(
            endpoint_info={"name": "登录", "method": "POST", "path": "/login"},
            max_retries=2,
            client=fake_client,
            model="fake-model",
        )


def test_missing_api_key_raises_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置有效 LLM_API_KEY 时立即抛出 AIConfigError，绝不硬编码兜底。"""
    monkeypatch.setattr(ai_service.settings, "llm_api_key", "your_api_key_here")
    with pytest.raises(AIConfigError, match="LLM_API_KEY 未配置"):
        generate_test_cases(
            endpoint_info={"name": "登录", "method": "POST", "path": "/login"},
        )


def test_diagnose_failed_log_truncates_large_body_and_returns_markdown() -> None:
    """失败诊断应截断超长响应体以保护 Token，并返回三段式 Markdown 报告。"""
    fake_markdown = (
        "### ① 核心失败原因推测\n上游库存 RPC 返回空值引发 500。\n\n"
        "### ② 责任归属倾向\n后端服务异常。\n\n"
        "### ③ 具体排查步骤建议\n1. 检查库存服务日志。"
    )
    fake_client = _FakeOpenAIClient([fake_markdown])
    huge_body = "X" * (MAX_DIAGNOSIS_BODY_CHARS + 2000)

    diagnosis, model = diagnose_failed_log(
        log_context={
            "case_name": "故障商品接口",
            "status": "failed",
            "response_status": 500,
            "response_body": huge_body,
            "assertion_results": [{"passed": False, "actual": 500}],
        },
        endpoint_info={"name": "故障接口", "method": "GET", "path": "/api/mock-target/buggy-item"},
        client=fake_client,
        model="fake-model",
    )

    assert model == "fake-model"
    assert "### ① 核心失败原因推测" in diagnosis
    # 确认发给大模型的 user prompt 已经做了截断，不会直接塞 5000 字进去
    sent_user_prompt = fake_client.completions.recorded_messages[0][1]["content"]
    assert "truncated for AI diagnosis" in sent_user_prompt
    assert len(sent_user_prompt) < len(huge_body)


def test_diagnose_failed_log_empty_response_raises_error() -> None:
    """大模型返回空文本时抛出 AIServiceError，不写入空缓存。"""
    fake_client = _FakeOpenAIClient(["   "])
    with pytest.raises(AIServiceError, match="诊断内容为空"):
        diagnose_failed_log(
            log_context={"case_name": "超时用例", "status": "error"},
            client=fake_client,
            model="fake-model",
        )


def test_probe_endpoint_sample_and_prompt_injection() -> None:
    """验证自动探针能采集真实响应与 Cookie 名（不泄露原值），并注入 AI Prompt。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"Set-Cookie": "SESSION_ID=secret_session_value; Path=/; Secure; HttpOnly"},
            json={"id": "530b", "email": "1@1.com", "role": "USER"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        sample = probe_endpoint_sample(
            base_url="http://192.168.88.225:8080",
            endpoint_info={
                "method": "POST",
                "path": "/api/auth/login",
                "body_schema": {"email": "1@1.com", "password": "123"},
            },
            client=mock_http,
        )

    assert sample["ok"] is True
    assert sample["status_code"] == 200
    assert sample["set_cookie_names"] == ["SESSION_ID"]
    # 确保敏感 Cookie 值没有被塞进探针摘要里发给外部大模型
    assert "secret_session_value" not in json.dumps(sample)

    fake_llm = _FakeOpenAIClient([json.dumps(_valid_ai_payload(), ensure_ascii=False)])
    generate_test_cases(
        endpoint_info={"name": "用户登录", "method": "POST", "path": "/api/auth/login"},
        project_convention="所有接口直接平铺返回 JSON，无 code/data 包裹",
        available_env_vars=["email", "password"],
        project_path_vars=["oid", "uid"],
        live_probe_sample=sample,
        client=fake_llm,
        model="fake-model",
    )

    sent_user_prompt = fake_llm.completions.recorded_messages[0][1]["content"]
    assert "project_convention" in sent_user_prompt
    assert "available_env_vars" in sent_user_prompt
    assert "password" in sent_user_prompt
    assert "project_path_vars" in sent_user_prompt
    assert "oid" in sent_user_prompt
    assert "live_probe_sample" in sent_user_prompt
    assert "SESSION_ID" in sent_user_prompt


def test_probe_endpoint_sample_network_error_degrades_gracefully() -> None:
    """探针网络不通时返回 ok=False 摘要而不抛异常，确保 AI 生成可降级继续。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        sample = probe_endpoint_sample(
            base_url="http://10.0.0.1:8080",
            endpoint_info={"method": "GET", "path": "/api/ping"},
            client=mock_http,
        )

    assert sample["ok"] is False
    assert "ConnectTimeout" in sample["error"]


def test_get_safe_ai_config_fetches_remote_models_filters_non_chat_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证从 LLM_BASE_URL/models 自动拉取对话模型、过滤非对话模型、默认模型置顶及 TTL 缓存与强制刷新。"""
    ai_service.clear_remote_models_cache()
    monkeypatch.setattr(ai_service.settings, "llm_api_key", "sk-live-1234567890abcdef")
    monkeypatch.setattr(ai_service.settings, "llm_base_url", "https://api.example-llm.com/v1/")
    monkeypatch.setattr(ai_service.settings, "llm_model", "deepseek-chat")
    monkeypatch.setattr(ai_service.settings, "llm_available_models", "stale-env-model")

    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        assert str(request.url) == "https://api.example-llm.com/v1/models"
        assert request.headers.get("Authorization") == "Bearer sk-live-1234567890abcdef"
        return httpx.Response(
            status_code=200,
            json={
                "object": "list",
                "data": [
                    {"id": "deepseek-reasoner"},
                    {"id": "deepseek-chat"},
                    {"id": "text-embedding-3-small"},
                    {"id": "whisper-1"},
                    {"id": "dall-e-3"},
                    {"id": "bge-reranker-v2"},
                    {"id": "gpt-4o-mini"},
                ],
            },
        )

    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
            # 首次拉取：命中远程，过滤非 Chat 模型，默认模型 deepseek-chat 置顶
            cfg1 = ai_service.get_safe_ai_config(refresh=False, http_client=mock_http)
            assert cfg1["models_source"] == "remote"
            assert cfg1["models_fetch_error"] is None
            assert cfg1["available_models"] == [
                "deepseek-chat",
                "deepseek-reasoner",
                "gpt-4o-mini",
            ]
            assert call_count == 1

            # 第二次不传 refresh：命中 5 分钟缓存，不再发网络请求
            cfg2 = ai_service.get_safe_ai_config(refresh=False, http_client=mock_http)
            assert cfg2["models_source"] == "cache"
            assert cfg2["available_models"] == cfg1["available_models"]
            assert call_count == 1

            # 显式 refresh=True：穿透缓存重新请求远程接口
            cfg3 = ai_service.get_safe_ai_config(refresh=True, http_client=mock_http)
            assert cfg3["models_source"] == "remote"
            assert call_count == 2
    finally:
        ai_service.clear_remote_models_cache()


def test_get_safe_ai_config_degrades_gracefully_on_http_error_or_ssrf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上游不支持 /models（404）或 base_url 触发 SSRF 时优雅降级为 .env 兜底列表且不报错。"""
    ai_service.clear_remote_models_cache()
    monkeypatch.setattr(ai_service.settings, "llm_api_key", "sk-live-1234567890abcdef")
    monkeypatch.setattr(ai_service.settings, "llm_base_url", "https://api.no-models.test/v1")
    monkeypatch.setattr(ai_service.settings, "llm_model", "custom-chat")
    monkeypatch.setattr(ai_service.settings, "llm_available_models", "custom-chat,custom-pro")

    def handler_404(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=404, json={"error": "not found"})

    try:
        with httpx.Client(transport=httpx.MockTransport(handler_404)) as mock_http:
            cfg = ai_service.get_safe_ai_config(refresh=True, http_client=mock_http)
        assert cfg["models_source"] == "env_fallback"
        assert cfg["available_models"] == ["custom-chat", "custom-pro"]
        assert cfg["models_fetch_error"] is not None and "404" in cfg["models_fetch_error"]

        # SSRF 云元数据地址直接被安全拦截并降级
        monkeypatch.setattr(ai_service.settings, "llm_base_url", "http://169.254.169.254/v1")
        cfg_ssrf = ai_service.get_safe_ai_config(refresh=True)
        assert cfg_ssrf["models_source"] == "env_fallback"
        assert cfg_ssrf["models_fetch_error"] is not None and "SSRF" in cfg_ssrf["models_fetch_error"]
    finally:
        ai_service.clear_remote_models_cache()


def test_get_safe_ai_config_unconfigured_key_skips_remote_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未配置有效 LLM_API_KEY 时直接走本地 .env 列表，不发起任何外网请求。"""
    ai_service.clear_remote_models_cache()
    monkeypatch.setattr(ai_service.settings, "llm_api_key", "your_api_key_here")
    monkeypatch.setattr(ai_service.settings, "llm_model", "deepseek-chat")
    monkeypatch.setattr(ai_service.settings, "llm_available_models", "deepseek-chat,qwen-plus")

    called = False

    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(status_code=200, json={"data": []})

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as mock_http:
        cfg = ai_service.get_safe_ai_config(refresh=True, http_client=mock_http)

    assert called is False
    assert cfg["api_key_configured"] is False
    assert cfg["models_source"] == "env_fallback"
    assert cfg["available_models"] == ["deepseek-chat", "qwen-plus"]
