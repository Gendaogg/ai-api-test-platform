import json
import logging
import re
from typing import Any

from openai import OpenAI, OpenAIError
from pydantic import ValidationError

from app.core.config import settings
from app.schemas.ai import AIGeneratedCaseList

logger = logging.getLogger(__name__)

PLACEHOLDER_API_KEYS = {"", "your_api_key_here", "changeme"}
MAX_DIAGNOSIS_BODY_CHARS = 3000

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
生成的用例总数按用户要求为 5~8 条，且必须同时覆盖以下 3 类场景（每类至少 1 条）：
1. "functional"：标准正向业务流（如正常登录、正常查询、带完整合法参数）；
2. "boundary"：边界与异常场景（必填字段缺失、空字符串、非法数据类型、超长参数或不存在的资源 ID）；
3. "security"：安全与合规场景（未携带鉴权 Header、伪造/错误 Token、篡改资源 ID 测试越权 IDOR、特殊字符或 SQL 注入试探载荷）。

【字段 Schema 严格规范】
每条用例对象必须包含：
- "name": 字符串，简洁清晰的中文用例名称（1~150字）
- "category": 仅允许 "functional" | "boundary" | "security"
- "order_index": 非负整数，正向基础用例排在前面（如 10, 20, 30...）
- "request_headers": JSON 对象（字典），可用 "{{token}}" 占位符，无则 {}
- "request_params": JSON 对象（字典），Query 参数，无则 {}
- "request_body": JSON 对象（字典），JSON 请求体，GET 请求请填 {}
- "extractors": 数组，元素格式为 {"var_name": "token", "source": "body|header|status_code", "expression": "$.data.access_token"}，无则 []
- "assertions": 非空数组（至少 1 条），元素格式为：
  - {"type": "status_code", "operator": "eq|neq|lt|gt", "expected": 200}
  - {"type": "jsonpath", "expression": "$.code", "operator": "eq|neq|contains|exists|lt|gt", "expected": 0}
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


def get_safe_ai_config() -> dict[str, Any]:
    """返回脱敏后的当前大模型接入状态与可选模型清单（绝不暴露完整 Key）。"""
    raw_key = (settings.llm_api_key or "").strip()
    configured = raw_key.lower() not in PLACEHOLDER_API_KEYS
    if not configured:
        masked = "未配置"
    elif len(raw_key) <= 8:
        masked = "****"
    else:
        masked = f"{raw_key[:4]}****{raw_key[-4:]}"

    models: list[str] = []
    if settings.llm_model:
        models.append(settings.llm_model.strip())
    if settings.llm_available_models:
        for item in settings.llm_available_models.split(","):
            name = item.strip()
            if name and name not in models:
                models.append(name)

    # 补充常用阿里云百炼 / DeepSeek 兼容模型作为快捷候选项（前端也支持自由输入任意 Model ID）
    for fallback in ("qwen-plus", "qwen-max", "qwen-turbo", "deepseek-chat", "deepseek-v3"):
        if fallback not in models:
            models.append(fallback)

    return {
        "base_url": settings.llm_base_url,
        "default_model": settings.llm_model,
        "available_models": models,
        "api_key_configured": configured,
        "api_key_masked": masked,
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


def _build_endpoint_user_prompt(
    endpoint_info: dict[str, Any],
    count: int,
    extra_requirement: str | None = None,
) -> str:
    parts = [
        f"请为以下接口设计 {count} 条自动化测试用例（必须同时包含 functional、boundary、security 三类）：",
        json.dumps(endpoint_info, ensure_ascii=False, indent=2),
    ]
    if extra_requirement:
        parts.append(f"额外测试要求：{extra_requirement}")
    parts.append("请直接输出符合 Schema 要求的纯 JSON 对象。")
    return "\n\n".join(parts)


def generate_test_cases(
    endpoint_info: dict[str, Any],
    count: int = 6,
    extra_requirement: str | None = None,
    max_retries: int = 2,
    client: Any | None = None,
    model: str | None = None,
) -> tuple[AIGeneratedCaseList, int, str]:
    """调用大模型生成结构化测试用例（JSON 模式 + Pydantic 强校验 + 错因回传重试）。

    Args:
        endpoint_info: 接口定义字典（name, method, path, headers_schema, params_schema, body_schema, description）。
        count: 期望生成的用例条数（5~8）。
        extra_requirement: 可选补充提示。
        max_retries: 校验失败后的最大重试次数（默认 2，即最多尝试 3 次）。
        client: 可选注入的 OpenAI 兼容客户端（供单元测试 Mock 使用）。
        model: 可选指定模型名，默认读取 settings.llm_model。

    Returns:
        (validated_case_list, attempts_used, model_name)
    """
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
                # 把模型刚才的错误输出和精确校验报错回传给模型，引导其定点修复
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

    safe_log = dict(log_context)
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
