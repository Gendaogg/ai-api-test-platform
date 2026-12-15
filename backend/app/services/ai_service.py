import hashlib
import json
import logging
import re
import threading
import time
from typing import Any

from urllib.parse import urlsplit

import httpx
from openai import OpenAI, OpenAIError
from pydantic import ValidationError

from app.core.config import settings
from app.core.security import SSRFBlockedError, validate_outbound_url
from app.engine.context import RuntimeContext
from app.engine.executor import METHODS_WITHOUT_EMPTY_BODY, _build_url
from app.engine.extractor import parse_cookies_from_headers
from app.engine.sanitizer import (
    sanitize_data,
    sanitize_log_for_ai,
    sanitize_text_secrets,
    sanitize_url,
)
from app.schemas.ai import AICaseHealPatch, AIGeneratedCaseList

logger = logging.getLogger(__name__)

PLACEHOLDER_API_KEYS = {"", "your_api_key_here", "changeme"}
MAX_DIAGNOSIS_BODY_CHARS = 3000
MAX_PROBE_BODY_CHARS = 1500
MODELS_CACHE_TTL_SECONDS = 300.0

# 过滤明显的非对话模型（向量、重排、语音、生图、审核等），保持下拉列表聚焦于 Chat 模型
_NON_CHAT_MODEL_SUBSTRINGS = (
    "embedding",
    "rerank",
    "bge-",
    "tts",
    "whisper",
    "dall-e",
    "gpt-image",
    "wanx",
    "flux",
    "stable-diffusion",
    "sdxl",
    "kolors",
    "moderation",
    "transcribe",
    "paraformer",
    "cosyvoice",
    "sambert",
    "sensevoice",
    "realtime",
    "audio-preview",
    "davinci-002",
    "babbage-002",
)

_MODELS_CACHE_LOCK = threading.Lock()
_MODELS_CACHE: dict[tuple[str, str], tuple[float, list[str]]] = {}

FAILURE_DIAGNOSIS_SYSTEM_PROMPT = """你是一名资深的测试开发工程师（SDET）与后端故障排查专家。
请根据提供的接口自动化测试失败现场（接口定义、实际请求快照、响应状态/响应体、断言失败明细、异常信息），输出一份简洁、专业、可直接落地的中文 Markdown 诊断报告。

输出必须严格包含以下三个二级/三级标题分段（保持编号和标题一致）：
### ① 核心失败原因推测
（结合状态码、报错详情、断言期望 vs 实际值，一针见血指出最可能的根本原因）

### ② 责任归属倾向
（明确判断主要归属倾向：后端服务异常 / 前端或用例构造问题 / 环境与鉴权配置问题，并简述判断依据）

### ③ 具体排查步骤建议
（按优先级给出 3~5 条可直接执行的排查动作或验证方法）"""

CASE_GENERATION_SYSTEM_PROMPT = """你是一名资深测试开发工程师（SDET），擅长为 REST API 设计高质量的自动化测试用例。

你必须严格只输出一个合法 JSON 对象（不要输出任何 Markdown 解释文字），顶层格式为 {"cases": [...]}。

【覆盖要求】
严格按用户要求的条数生成（3~8 条），且必须同时覆盖以下 3 类场景（每类至少 1 条）：
1. "functional"：标准正向业务流（如正常登录、正常查询、带完整合法参数）；
2. "boundary"：边界与异常场景（必填字段缺失、空字符串、非法数据类型、超长参数或不存在的资源 ID）；
3. "security"：安全与合规场景（未携带鉴权凭证、伪造/错误凭证、篡改资源 ID 测试越权 IDOR、特殊字符或 SQL 注入试探载荷）。

【防幻觉红线（极其重要）】
1. 下面给出的字段格式仅用于说明 JSON 语法，**严禁照抄示例中的业务字段名（例如 $.code、$.data.access_token、4001 等）**！
2. 如果用户输入中提供了「实时探针采样响应（live_probe_sample）」或「项目级响应规范（project_convention）」或接口 description 中明确写了返回字段，请**严格按实际提供的真实字段结构、状态码和 Cookie/Header** 来设计断言与提取规则。
   - **状态码精确匹配**：若 `live_probe_sample.status_code` 是 2xx（如 200、201、204），正向用例必须严格断言该真实状态码（如 201 就断言 `eq 201`，204 就断言 `eq 204` 且不要对空响应体写 jsonpath 断言）；若探针状态码为 401/403（未鉴权样本），切勿将 401 当成正向预期。
   - 例如：若真实响应直接平铺返回 {"id": "...", "email": "..."}，则断言 $.id exists，绝不要凭空捏造 $.code 或 $.data；
   - 例如：若探针检测到下发了 Cookie（如 SESSION_ID），则使用 {"var_name": "session_id", "source": "cookie", "expression": "SESSION_ID"} 提取。
3. 如果接口信息、项目规范和探针中**均未提供响应体结构**，请遵循保守断言原则：只断言确定的 status_code（异常场景可用 neq 200 或合理的 4xx）与 response_time，**禁止凭空臆造不存在的 jsonpath 字段或业务错误码**！
4. **异常响应（4xx/5xx）不猜 Body 与状态码**：
   - 异常状态码必须优先选用接口「【预期响应】」中实际列出的状态码（例如文档仅列了 401 而未列 400 时，异常用例应断言 401，不要硬猜 400）；
   - 除非文档的「【预期响应】」或探针中明确给出了该 4xx/5xx 状态码的 JSON 响应体结构，否则异常用例**只能断言 `status_code` 和 `response_time`**，严禁臆造 `$.error`、`$.message`、`$.status`、`$.timestamp` 或对报错文案做脆弱的子串 `contains` 断言！
5. **不把 Schema 示例/枚举首项当真实值硬编码 `eq`**：
   - 对于 `id`、`name`、`created_at` 等依赖数据库真实状态的返回字段，应使用 `exists`（`expected: true`）；对于文档明确给出枚举集合的字段（如 `role` 枚举 `["ADMIN", "USER", "ROOT"]`），优先使用 `in` 操作符校验其落在合法枚举内，**禁止拿枚举首项（如 `"ROOT"`）写死 `eq`**；只有本次请求入参明确传入的字段才适合用 `eq` 校验。
   - 查询列表接口（返回数组）在未确保一定有数据时，不要强行断言 `$.[0].id exists`，可断言 `status_code`、`response_time` 或在确认有数据时使用 `length_gt`。
   - 边界用例只针对文档明确写出的约束（`required` / `minLength` / `maxLength` / `format` / `enum`），禁止编造文档未声明的规则（如自创“不能包含大写字母”）。
6. **跨接口变量名强制对齐与动态防冲突函数（极其重要）**：
   - 若输入提供了 `available_env_vars`，引用环境测试账号或全局变量时**必须严格使用其中真实存在的变量名**（如 `{{email}}`、`{{password}}`），严禁编造不存在的变量名（如 `{{global_test_email}}`）；注意只有登录/鉴权接口才使用环境里的已有账号，**「创建/注册新资源」的正向用例请优先使用引擎内置动态函数生成唯一值**（如 `{{$random_email}}`、`org_{{$uuid_short}}`、`{{$timestamp}}`、`{{$random_int(1000,9999)}}`、`{{$random_phone}}`），彻底避免多次回归撞 409 冲突！
   - **动态函数断言约束**：由于内置动态函数每次渲染都会生成新值，**严禁在 `assertions.expected` 中直接写 `{{$random_email}}` 等动态函数做 `eq` 断言**（应使用 `exists` 断言或先提取返回字段供下游校验）。
   - 若输入提供了 `project_path_vars`（项目接口路径中实际使用的路径占位符，如 `["oid", "uid"]`），则上游创建/查询接口提取资源 ID 时**必须优先使用匹配的变量名**（如组织 ID 提取为 `oid`、用户 ID 提取为 `uid`），不要另起 `org_id` / `user_id` 导致下游 `{{oid}}` / `{{uid}}` 无法渲染！

【字段 Schema 严格规范】
每条用例对象必须包含：
- "name": 字符串，简洁清晰的中文用例名称（1~150字）
- "category": 仅允许 "functional" | "boundary" | "security"
- "order_index": 非负整数，正向基础用例排在前面（如 10, 20, 30...）
- "request_headers": JSON 对象（字典），可用 "{{token}}" 或 "SESSION_ID={{session_id}}" 等占位符，无则 {}
- "request_params": JSON 对象（字典），Query 参数，无则 {}
- "request_body": JSON 对象（字典），JSON 请求体，GET/DELETE 请求请填 {}
- "extractors": 数组，元素格式为 {"var_name": "<变量名>", "source": "body|header|cookie|status_code", "expression": "<JSONPath/Header名/Cookie名>"}，无则 []
- "assertions": 非空数组（至少 1 条），元素格式为：
  - {"type": "status_code", "operator": "eq|neq|lt|gt|in", "expected": 200}（`in` 时 expected 为状态码数组如 `[200, 201]`）
  - {"type": "jsonpath", "expression": "<真实存在的JSONPath>", "operator": "eq|neq|contains|exists|lt|gt|in|regex|length_eq|length_gt|length_lt|schema", "expected": "<期望值；exists 时填 true；in 时填非空数组；length_* 时填非负整数；schema 时填 JSON Schema 对象>"}
  - {"type": "header", "expression": "<响应头名，如 Content-Type 或 Set-Cookie>", "operator": "eq|neq|contains|exists|regex|in", "expected": "<期望值>"}
  - {"type": "cookie", "expression": "<Cookie名，如 SESSION_ID>", "operator": "eq|neq|contains|exists|regex|in", "expected": "<期望值>"}
  - {"type": "json_schema", "expression": "<可选JSONPath，留空校验整个响应体>", "operator": "schema", "expected": {"type": "object", "required": ["id"]}}
  - {"type": "response_time", "operator": "lt|gt", "expected": 1000}

严禁使用上述枚举值之外的 category / source / type / operator！"""


class AIConfigError(Exception):
    """大模型环境变量（如 LLM_API_KEY）缺失或未配置。"""


class AIServiceError(Exception):
    """大模型接口调用失败或重试耗尽后仍未通过结构化校验。"""


def _strip_json_fences(raw_text: str) -> str:
    """兜底剥离极少数兼容模型偶尔包裹的 ```json ... ``` 围栏。"""
    cleaned = raw_text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else cleaned


def clear_remote_models_cache() -> None:
    """清空远程模型列表内存缓存（供测试或切换接入点后手动重置）。"""
    with _MODELS_CACHE_LOCK:
        _MODELS_CACHE.clear()


def _is_non_chat_model(model_id: str) -> bool:
    lower = model_id.strip().lower()
    return any(token in lower for token in _NON_CHAT_MODEL_SUBSTRINGS)


def _extract_model_ids(payload: Any) -> list[str]:
    """兼容 OpenAI 标准 {\"data\": [{\"id\": ...}]} 与 Ollama {\"models\": [{\"name\": ...}]} 格式。"""
    raw_items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    elif isinstance(payload, list):
        raw_items = payload

    seen: set[str] = set()
    ids: list[str] = []
    for item in raw_items:
        model_id = ""
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(item.get("id") or item.get("name") or "").strip()
        if model_id and model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
    return ids


def fetch_remote_models(
    base_url: str,
    api_key: str,
    *,
    force_refresh: bool = False,
    timeout: float = 5.0,
    client: httpx.Client | None = None,
) -> tuple[list[str], str, str | None]:
    """请求 OpenAI 兼容 GET {base_url}/models 动态拉取可用对话模型（带 5 分钟缓存与 SSRF 防护）。

    返回: (models, source, error_message)，source 为 "remote" | "cache" | "env_fallback"。
    """
    normalized_base = (base_url or "").strip().rstrip("/")
    if not normalized_base:
        return [], "env_fallback", "LLM_BASE_URL 未配置"

    models_url = (
        normalized_base
        if normalized_base.endswith("/models")
        else f"{normalized_base}/models"
    )
    try:
        safe_url = validate_outbound_url(
            models_url,
            block_cloud_metadata=settings.ssrf_block_cloud_metadata,
            block_private_ips=settings.ssrf_block_private_ips,
            allowed_hosts=settings.ssrf_allowed_hosts,
        )
    except SSRFBlockedError as exc:
        logger.warning("Blocked unsafe LLM models URL: %s", exc)
        return [], "env_fallback", f"SSRF 安全拦截：{exc}"

    key_fp = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    cache_key = (normalized_base, key_fp)
    now = time.monotonic()

    if not force_refresh:
        with _MODELS_CACHE_LOCK:
            cached = _MODELS_CACHE.get(cache_key)
            if cached and (now - cached[0]) < MODELS_CACHE_TTL_SECONDS:
                return list(cached[1]), "cache", None

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    try:
        if client is not None:
            resp = client.get(safe_url, headers=headers)
        else:
            with httpx.Client(timeout=timeout, follow_redirects=False) as own_client:
                resp = own_client.get(safe_url, headers=headers)
        if resp.status_code < 200 or resp.status_code >= 300:
            err = f"上游 /models 返回 HTTP {resp.status_code}"
            logger.warning("Failed to fetch remote LLM models from %s: %s", safe_url, err)
            return [], "env_fallback", err
        payload = resp.json()
    except Exception as exc:
        safe_err = sanitize_text_secrets(f"{type(exc).__name__}: {exc}") or type(exc).__name__
        logger.warning("Failed to fetch remote LLM models from %s: %s", safe_url, safe_err)
        return [], "env_fallback", f"自动拉取模型失败（已降级本地配置）：{safe_err}"

    raw_ids = _extract_model_ids(payload)
    if not raw_ids:
        return [], "env_fallback", "上游 /models 未返回任何模型 ID"

    # 过滤明显的非对话模型；若全被过滤则保留原清单，避免误杀私有命名模型
    chat_ids = [mid for mid in raw_ids if not _is_non_chat_model(mid)]
    final_ids = sorted(chat_ids if chat_ids else raw_ids)

    with _MODELS_CACHE_LOCK:
        _MODELS_CACHE[cache_key] = (now, list(final_ids))

    return final_ids, "remote", None


def get_safe_ai_config(
    *,
    refresh: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """返回脱敏后的当前大模型接入状态与动态可选模型清单（绝不暴露完整 Key）。"""
    raw_key = (settings.llm_api_key or "").strip()
    configured = raw_key.lower() not in PLACEHOLDER_API_KEYS
    if not configured:
        masked = "未配置"
    elif len(raw_key) <= 8:
        masked = "****"
    else:
        masked = f"{raw_key[:4]}****{raw_key[-4:]}"

    default_model = (settings.llm_model or "").strip()
    env_models: list[str] = []
    if default_model:
        env_models.append(default_model)
    if settings.llm_available_models:
        for item in settings.llm_available_models.split(","):
            name = item.strip()
            if name and name not in env_models:
                env_models.append(name)

    models_source = "env_fallback"
    fetch_error: str | None = None
    models: list[str] = []

    if configured:
        remote_models, models_source, fetch_error = fetch_remote_models(
            base_url=settings.llm_base_url,
            api_key=raw_key,
            force_refresh=refresh,
            client=http_client,
        )
        if remote_models:
            # 将 .env 指定的默认模型置顶，其余按远程实际可用清单展示（避免混入其他厂商的过时模型）
            if default_model:
                models.append(default_model)
            for mid in remote_models:
                if mid not in models:
                    models.append(mid)
        else:
            models = list(env_models)
    else:
        models = list(env_models)

    if not models:
        models = ["deepseek-chat", "qwen-plus"]

    return {
        "base_url": settings.llm_base_url,
        "default_model": default_model,
        "available_models": models,
        "api_key_configured": configured,
        "api_key_masked": masked,
        "models_source": models_source,
        "models_fetch_error": fetch_error,
    }


def _build_openai_client() -> OpenAI:
    """从 .env 配置构建 OpenAI 兼容客户端（严禁硬编码密钥）。"""
    api_key = (settings.llm_api_key or "").strip()
    if api_key.lower() in PLACEHOLDER_API_KEYS:
        raise AIConfigError(
            "LLM_API_KEY 未配置，请在项目根目录 .env 文件中填入有效的大模型 API Key 后重试。"
        )
    return OpenAI(
        api_key=api_key,
        base_url=settings.llm_base_url,
        timeout=60.0,
    )


def probe_endpoint_sample(
    base_url: str,
    endpoint_info: dict[str, Any],
    env_vars: dict[str, Any] | None = None,
    extra_headers: dict[str, Any] | None = None,
    override_headers: dict[str, Any] | None = None,
    override_params: dict[str, Any] | None = None,
    override_body: Any = None,
    timeout: float = 8.0,
    verify_ssl: bool = True,
    default_headers: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """向测试环境发送 1 次试探请求，采样真实响应状态码、Cookie 名称与响应体结构。

    网络失败时不抛异常，返回包含 error 的摘要，交由调用方优雅降级为普通生成。
    """
    ctx = RuntimeContext(env_vars or {})
    method = str(endpoint_info.get("method", "GET")).upper()
    rendered_path = str(ctx.render(endpoint_info.get("path", "")))
    url = _build_url(base_url, rendered_path)

    merged_headers: dict[str, Any] = dict(default_headers or {})
    if override_headers is not None:
        merged_headers.update(override_headers)
    else:
        merged_headers.update(endpoint_info.get("headers_schema") or {})
        if extra_headers:
            merged_headers.update(extra_headers)

    rendered_headers = ctx.render(merged_headers)
    raw_params = override_params if override_params is not None else (endpoint_info.get("params_schema") or {})
    rendered_params = ctx.render(raw_params)
    raw_body = override_body if override_body is not None else endpoint_info.get("body_schema")
    rendered_body = ctx.render(raw_body)

    send_json: Any = rendered_body
    if rendered_body is None or (method in METHODS_WITHOUT_EMPTY_BODY and rendered_body == {}):
        send_json = None

    start = time.perf_counter()
    try:
        if client is not None:
            response = client.request(
                method=method,
                url=url,
                headers=rendered_headers or None,
                params=rendered_params or None,
                json=send_json,
            )
        else:
            with httpx.Client(timeout=timeout, verify=verify_ssl) as own_client:
                response = own_client.request(
                    method=method,
                    url=url,
                    headers=rendered_headers or None,
                    params=rendered_params or None,
                    json=send_json,
                )
    except Exception as exc:
        logger.warning("Live probe request failed for %s %s: %s", method, sanitize_url(url), exc)
        return {
            "ok": False,
            "request_url": sanitize_url(url) or url,
            "error": sanitize_text_secrets(f"{type(exc).__name__}: {exc}") or f"{type(exc).__name__}: {exc}",
        }

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    set_cookie_headers = response.headers.get_list("set-cookie")
    cookies_map = parse_cookies_from_headers(dict(response.headers), set_cookie_headers)
    for ck, cv in response.cookies.items():
        cookies_map[str(ck)] = str(cv)

    raw_text = response.text or ""
    body_is_json = False
    body_sample: Any = None
    try:
        parsed = response.json()
        body_is_json = True
        # 脱敏探针响应体中的真实 token/password 值，仅保留字段结构供 AI 生成精准断言
        sanitized_parsed = sanitize_data(parsed)
        serialized = json.dumps(sanitized_parsed, ensure_ascii=False)
        if len(serialized) <= MAX_PROBE_BODY_CHARS:
            body_sample = sanitized_parsed
        else:
            body_sample = serialized[:MAX_PROBE_BODY_CHARS] + "... [truncated]"
    except ValueError:
        safe_raw = sanitize_text_secrets(raw_text) or ""
        body_sample = (
            safe_raw[:MAX_PROBE_BODY_CHARS] + "... [truncated]"
            if len(safe_raw) > MAX_PROBE_BODY_CHARS
            else safe_raw
        )

    # 只把 Cookie 名称传给大模型（不暴露真实敏感 Session 值）
    return {
        "ok": True,
        "request_url": sanitize_url(url) or url,
        "status_code": response.status_code,
        "response_time_ms": elapsed_ms,
        "content_type": response.headers.get("content-type", ""),
        "body_is_json": body_is_json,
        "response_body_sample": body_sample,
        "set_cookie_names": sorted(cookies_map.keys()),
    }


def _build_endpoint_user_prompt(
    endpoint_info: dict[str, Any],
    count: int,
    extra_requirement: str | None = None,
    project_convention: str | None = None,
    available_env_vars: list[str] | None = None,
    project_path_vars: list[str] | None = None,
    live_probe_sample: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {"endpoint": endpoint_info}
    if project_convention:
        payload["project_convention"] = project_convention
    if available_env_vars:
        payload["available_env_vars"] = available_env_vars
    if project_path_vars:
        payload["project_path_vars"] = project_path_vars
    if live_probe_sample and live_probe_sample.get("ok"):
        payload["live_probe_sample"] = live_probe_sample

    parts = [
        f"请为以下接口设计 {count} 条自动化测试用例（必须同时包含 functional、boundary、security 三类）：",
        json.dumps(payload, ensure_ascii=False, indent=2),
    ]
    if extra_requirement:
        parts.append(f"额外测试要求：{extra_requirement}")
    parts.append("请严格遵守防幻觉红线，仅输出符合 Schema 要求的纯 JSON 对象。")
    return "\n\n".join(parts)


def generate_test_cases(
    endpoint_info: dict[str, Any],
    count: int = 6,
    extra_requirement: str | None = None,
    project_convention: str | None = None,
    available_env_vars: list[str] | None = None,
    project_path_vars: list[str] | None = None,
    live_probe_sample: dict[str, Any] | None = None,
    max_retries: int = 2,
    client: Any | None = None,
    model: str | None = None,
) -> tuple[AIGeneratedCaseList, int, str]:
    """调用大模型生成结构化测试用例（JSON 模式 + Pydantic 强校验 + 错因回传重试）。"""
    active_client = client if client is not None else _build_openai_client()
    model_name = model or settings.llm_model

    messages: list[dict[str, str]] = [
        {"role": "system", "content": CASE_GENERATION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": _build_endpoint_user_prompt(
                endpoint_info=endpoint_info,
                count=count,
                extra_requirement=extra_requirement,
                project_convention=project_convention,
                available_env_vars=available_env_vars,
                project_path_vars=project_path_vars,
                live_probe_sample=live_probe_sample,
            ),
        },
    ]

    last_error = ""
    total_attempts = max_retries + 1

    for attempt in range(1, total_attempts + 1):
        try:
            completion = active_client.chat.completions.create(
                model=model_name,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.3,
            )
        except OpenAIError as exc:
            logger.exception("LLM API request failed on attempt %s", attempt)
            raise AIServiceError(f"调用大模型接口失败：{exc}") from exc
        except Exception as exc:
            logger.exception("Unexpected error calling LLM on attempt %s", attempt)
            raise AIServiceError(f"调用大模型时发生未知错误：{exc}") from exc

        raw_content = ""
        if completion.choices and completion.choices[0].message:
            raw_content = completion.choices[0].message.content or ""

        try:
            parsed_json = json.loads(_strip_json_fences(raw_content))
            validated = AIGeneratedCaseList.model_validate(parsed_json)
            return validated, attempt, model_name
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            last_error = str(exc)
            logger.warning(
                "AI output validation failed on attempt %s/%s: %s",
                attempt,
                total_attempts,
                last_error,
            )

            if attempt < total_attempts:
                messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你上一次返回的 JSON 未通过结构化校验，错误详情如下：\n{last_error}\n\n"
                            "请严格修复上述所有错误（确保合法 JSON、字段枚举值准确、每条用例含至少 1 条断言、"
                            "且同时覆盖 functional / boundary / security 三类），仅返回修复后的纯 JSON 对象。"
                        ),
                    }
                )

    raise AIServiceError(
        f"AI 生成用例在连续 {total_attempts} 次尝试后仍未通过结构化校验，请稍后重试。最后一次错误：{last_error}"
    )


def _truncate_for_prompt(text: str | None, max_chars: int = MAX_DIAGNOSIS_BODY_CHARS) -> str | None:
    """对过长的响应体做二次截断，避免高昂 Token 消耗与模型上下文溢出。"""
    if text is None or len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n... [truncated for AI diagnosis]"


def diagnose_failed_log(
    log_context: dict[str, Any],
    endpoint_info: dict[str, Any] | None = None,
    client: Any | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """对单条失败/异常的执行日志进行 AI 根因诊断，返回 (markdown_report, model_name)。"""
    active_client = client if client is not None else _build_openai_client()
    model_name = model or settings.llm_model

    # 纵深防御：发给外部大模型前强制再次脱敏（兼容旧版本未脱敏落库的历史日志）
    safe_log = sanitize_log_for_ai(log_context)
    safe_log["response_body"] = _truncate_for_prompt(safe_log.get("response_body"))

    payload: dict[str, Any] = {"execution_log": safe_log}
    if endpoint_info:
        payload["endpoint_definition"] = endpoint_info

    messages = [
        {"role": "system", "content": FAILURE_DIAGNOSIS_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "以下是本次接口自动化执行失败的完整现场，请按规定三段式 Markdown 格式输出诊断报告：\n\n"
                + json.dumps(payload, ensure_ascii=False, indent=2)
            ),
        },
    ]

    try:
        completion = active_client.chat.completions.create(
            model=model_name,
            messages=messages,
            temperature=0.2,
        )
    except OpenAIError as exc:
        logger.exception("LLM API request failed during failure diagnosis")
        raise AIServiceError(f"调用大模型诊断失败：{exc}") from exc
    except Exception as exc:
        logger.exception("Unexpected error during failure diagnosis")
        raise AIServiceError(f"AI 诊断发生未知错误：{exc}") from exc

    diagnosis = ""
    if completion.choices and completion.choices[0].message:
        diagnosis = (completion.choices[0].message.content or "").strip()

    if not diagnosis:
        raise AIServiceError("大模型返回的诊断内容为空，请稍后重试。")

    return diagnosis, model_name


TASK_SUMMARY_SYSTEM_PROMPT = """你是一名资深测试开发架构师（SDET），擅长从大批量接口回归失败聚类中快速定位核心阻塞根因。
请根据已聚类的失败分组与任务汇总数据，输出一份精炼、可直接发给研发团队的中文 Markdown 总结报告，严格包含以下三段：

### ① 失败聚类与根因总览
（明确区分“单个上游问题引发的级联失败（如登录失败导致下游批量 401）”与“相互独立的后端/用例问题”）

### ② 优先级修复建议
（按投入产出比排序，指出先解决哪 1~2 个根因就能一次性恢复最多用例）

### ③ 本次回归质量结论
（给出是否建议放行发布、重点风险接口与后续补测建议）"""


CASE_HEAL_SYSTEM_PROMPT = """你是一名严谨的资深测试开发工程师（SDET），负责审查失败的接口自动化用例，并判断是否适合通过修改测试用例完成“自愈修复”。

你必须严格只输出一个合法 JSON 对象（不要输出 Markdown 代码块或额外文字），格式如下：
{
  "can_auto_heal": true | false,
  "reason": "简明扼要说明根因及为何建议/不建议修改用例",
  "patched_request_headers": null 或 完整替换后的字典,
  "patched_request_params": null 或 完整替换后的字典,
  "patched_request_body": null 或 完整替换后的字典,
  "patched_extractors": null 或 完整替换后的提取规则数组,
  "patched_assertions": null 或 完整替换后的断言规则数组
}

【严守工程防篡改红线（极其重要）】
1. **绝不掩盖后端真 Bug**：若响应为 HTTP 5xx 服务端异常、空指针/数据库报错、或明显违反接口契约的业务缺陷，**必须设置 `"can_auto_heal": false`**，并将所有 `patched_*` 设为 `null`，严禁把断言改成 `status_code eq 500` 来“骗绿”！
2. **仅修复用例自身过时/构造错误**：例如接口文档契约升级导致字段名变化、状态码从 200 合理变更为 201/204、断言误写死枚举首项、或提取表达式 JSONPath 与真实响应结构不匹配。
3. **只填需要修改的字段**：未改动的字段一律填 `null`；若修改 `patched_assertions`，必须返回该用例完整的新断言数组（至少 1 条），且严格遵守平台枚举规范：
   - type: status_code | jsonpath | response_time | header | cookie | json_schema
   - operator: eq | neq | contains | exists | lt | gt | in | regex | length_eq | length_gt | length_lt | schema
   - extractor source: body | header | cookie | status_code
4. **严禁破坏脱敏凭据占位符**：保留原有 `{{token}}` / `{{email}}` / `{{password}}` 等变量引用，不要用 `***` 覆盖变量占位符。"""


def cluster_failed_logs(logs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """对任务中的失败/异常日志按错误特征确定性聚类，并识别上游鉴权级联失败。"""
    failed_logs = [log for log in logs if str(log.get("status", "")).lower() != "passed"]
    if not failed_logs:
        return [], False

    clusters_map: dict[str, dict[str, Any]] = {}
    auth_fail_count = 0
    login_failed = False

    for raw_log in failed_logs:
        safe = sanitize_log_for_ai(raw_log)
        status = str(safe.get("status") or "failed").lower()
        resp_status = safe.get("response_status")
        snap = safe.get("request_snapshot") or {}
        raw_url = str(snap.get("url") or "")
        path = urlsplit(raw_url).path or "/"
        case_name = str(safe.get("case_name") or f"Case #{safe.get('case_id', '')}")
        log_id = int(safe.get("id") or 0)

        if "login" in path.lower() or "auth" in path.lower() or "登录" in case_name:
            login_failed = True

        if status == "error":
            err_msg = str(safe.get("error_message") or "RequestError")
            err_type = err_msg.split(":", 1)[0].strip() or "RequestError"
            fingerprint = f"error:{err_type}"
            label = f"网络/请求异常 ({err_type})"
            sample_err = err_msg[:200]
        elif resp_status in (401, 403):
            auth_fail_count += 1
            fingerprint = f"http_auth:{resp_status}"
            label = f"鉴权/权限拒绝 (HTTP {resp_status})"
            sample_err = f"HTTP {resp_status} on {path}"
        elif isinstance(resp_status, int) and resp_status >= 500:
            fingerprint = f"http_5xx:{resp_status}:{path}"
            label = f"服务端异常 HTTP {resp_status} ({path})"
            body_preview = str(safe.get("response_body") or "")[:180]
            sample_err = body_preview or f"HTTP {resp_status} on {path}"
        else:
            assertions = safe.get("assertion_results") or []
            first_fail = next(
                (a for a in assertions if isinstance(a, dict) and not a.get("passed")),
                None,
            )
            if first_fail and isinstance(first_fail.get("rule"), dict):
                r_type = first_fail["rule"].get("type", "unknown")
                r_op = first_fail["rule"].get("operator", "unknown")
                fingerprint = f"assert:{resp_status}:{r_type}:{r_op}"
                label = f"断言失败 HTTP {resp_status} ({r_type} {r_op})"
                sample_err = str(first_fail.get("message") or "Assertion failed")[:200]
            else:
                fingerprint = f"failed:{resp_status}:{path}"
                label = f"执行失败 HTTP {resp_status} ({path})"
                sample_err = f"HTTP {resp_status} on {path}"

        bucket = clusters_map.get(fingerprint)
        if bucket is None:
            clusters_map[fingerprint] = {
                "fingerprint": fingerprint,
                "label": label,
                "count": 1,
                "case_names": [case_name],
                "log_ids": [log_id],
                "sample_error": sample_err,
            }
        else:
            bucket["count"] += 1
            if len(bucket["case_names"]) < 10:
                bucket["case_names"].append(case_name)
            bucket["log_ids"].append(log_id)

    clusters = sorted(clusters_map.values(), key=lambda c: (-c["count"], c["fingerprint"]))
    cascade_suspected = (login_failed and auth_fail_count >= 1) or auth_fail_count >= 3
    return clusters, cascade_suspected


def summarize_task_failures(
    task_info: dict[str, Any],
    logs: list[dict[str, Any]],
    client: Any | None = None,
    model: str | None = None,
) -> tuple[str, list[dict[str, Any]], bool, str]:
    """先确定性聚类失败日志，再交由大模型输出任务级根因汇总 Markdown。"""
    clusters, cascade_suspected = cluster_failed_logs(logs)
    if not clusters:
        raise AIServiceError("本次测试任务无失败或异常用例，无需生成失败聚类总结。")

    active_client = client if client is not None else _build_openai_client()
    model_name = model or settings.llm_model

    payload = {
        "task_summary": {
            "task_id": task_info.get("id"),
            "total_count": task_info.get("total_count"),
            "passed_count": task_info.get("passed_count"),
            "failed_count": task_info.get("failed_count"),
            "duration_ms": task_info.get("duration_ms"),
            "cascade_suspected": cascade_suspected,
        },
        "failure_clusters": clusters,
    }
    messages = [
        {"role": "system", "content": TASK_SUMMARY_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "以下是本次回归任务的失败聚类摘要，请按三段式 Markdown 输出总结：\n\n"
                + json.dumps(payload, ensure_ascii=False, indent=2)
            ),
        },
    ]

    try:
        completion = active_client.chat.completions.create(
            model=model_name,
            messages=messages,
            temperature=0.2,
        )
    except OpenAIError as exc:
        logger.exception("LLM API request failed during task failure summary")
        raise AIServiceError(f"调用大模型生成任务总结失败：{exc}") from exc
    except Exception as exc:
        logger.exception("Unexpected error during task failure summary")
        raise AIServiceError(f"AI 任务总结发生未知错误：{exc}") from exc

    summary = ""
    if completion.choices and completion.choices[0].message:
        summary = (completion.choices[0].message.content or "").strip()
    if not summary:
        raise AIServiceError("大模型返回的任务总结为空，请稍后重试。")

    return summary, clusters, cascade_suspected, model_name


def generate_case_heal_patch(
    log_context: dict[str, Any],
    current_case: dict[str, Any],
    endpoint_info: dict[str, Any] | None = None,
    max_retries: int = 2,
    client: Any | None = None,
    model: str | None = None,
) -> tuple[AICaseHealPatch, int, str]:
    """分析单条失败日志并输出经 Pydantic 强校验的自愈修复补丁（最多重试 2 次）。"""
    active_client = client if client is not None else _build_openai_client()
    model_name = model or settings.llm_model

    safe_log = sanitize_log_for_ai(log_context)
    safe_log["response_body"] = _truncate_for_prompt(safe_log.get("response_body"))

    payload: dict[str, Any] = {
        "execution_log": safe_log,
        "current_case": sanitize_data(current_case),
    }
    if endpoint_info:
        payload["endpoint_definition"] = endpoint_info

    messages: list[dict[str, str]] = [
        {"role": "system", "content": CASE_HEAL_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "请分析以下失败现场与当前用例定义，严格按 JSON Schema 返回自愈评估与补丁：\n\n"
                + json.dumps(payload, ensure_ascii=False, indent=2)
            ),
        },
    ]

    last_error = ""
    total_attempts = max_retries + 1

    for attempt in range(1, total_attempts + 1):
        try:
            completion = active_client.chat.completions.create(
                model=model_name,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.2,
            )
        except OpenAIError as exc:
            logger.exception("LLM API request failed during case heal attempt %s", attempt)
            raise AIServiceError(f"调用大模型生成自愈补丁失败：{exc}") from exc
        except Exception as exc:
            logger.exception("Unexpected error during case heal attempt %s", attempt)
            raise AIServiceError(f"AI 用例自愈发生未知错误：{exc}") from exc

        raw_content = ""
        if completion.choices and completion.choices[0].message:
            raw_content = completion.choices[0].message.content or ""

        try:
            parsed_json = json.loads(_strip_json_fences(raw_content))
            validated = AICaseHealPatch.model_validate(parsed_json)
            return validated, attempt, model_name
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            last_error = str(exc)
            logger.warning(
                "AI heal patch validation failed on attempt %s/%s: %s",
                attempt,
                total_attempts,
                last_error,
            )
            if attempt < total_attempts:
                messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你上一次返回的自愈 JSON 未通过校验，错误如下：\n{last_error}\n\n"
                            "请严格修复上述错误（注意严禁把断言改成 status_code eq 5xx），仅返回纯 JSON 对象。"
                        ),
                    }
                )

    raise AIServiceError(
        f"AI 自愈补丁在连续 {total_attempts} 次尝试后仍未通过校验。最后一次错误：{last_error}"
    )
