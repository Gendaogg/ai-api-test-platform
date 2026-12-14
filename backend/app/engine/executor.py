from dataclasses import dataclass, field
import time
from typing import Any

import httpx

from app.engine.assertion import all_assertions_passed, evaluate_assertions
from app.engine.context import RuntimeContext
from app.engine.extractor import extract_variables
from app.engine.sanitizer import (
    sanitize_assertion_results,
    sanitize_data,
    sanitize_request_snapshot,
    sanitize_response_body,
    sanitize_text_secrets,
)

MAX_RESPONSE_BODY_BYTES = 10 * 1024  # 响应体快照最大保留 10KB
TRUNCATED_SUFFIX = "\n... [truncated]"
METHODS_WITHOUT_EMPTY_BODY = {"GET", "HEAD", "DELETE"}


@dataclass
class CaseSpec:
    """引擎执行单条用例所需的纯 Python 输入结构（与 ORM 解耦）。"""

    case_id: int
    case_name: str
    method: str
    path: str
    headers: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body: Any = field(default_factory=dict)
    extractors: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CaseExecutionResult:
    """单条用例执行完毕后的完整快照，可直接映射写入 execution_logs。"""

    case_id: int
    case_name: str
    status: str  # "passed" | "failed" | "error"
    request_snapshot: dict[str, Any]
    response_status: int | None = None
    response_time_ms: int = 0
    response_body: str | None = None
    extracted_vars: dict[str, Any] = field(default_factory=dict)
    assertion_results: list[dict[str, Any]] = field(default_factory=list)
    error_message: str | None = None


def _build_url(base_url: str, path: str) -> str:
    """拼接 base_url 与 path，避免出现双斜杠或漏斜杠。"""
    if path.startswith(("http://", "https://")):
        return path
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _truncate_text(text: str, max_bytes: int = MAX_RESPONSE_BODY_BYTES) -> str:
    """按 UTF-8 字节上限截断超长响应体，避免撑爆数据库和 AI 上下文。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated + TRUNCATED_SUFFIX


class CaseExecutor:
    """串联变量渲染 -> HTTP 请求 -> 变量提取 -> 断言校验的单用例/链式执行器。"""

    def __init__(
        self,
        base_url: str,
        context: RuntimeContext | None = None,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
        mask_secrets: bool = True,
    ) -> None:
        self.base_url = base_url
        self.context = context if context is not None else RuntimeContext()
        self.timeout = timeout
        # 支持外部注入 httpx.Client（如 MockTransport），便于零网络单元测试
        self._external_client = client
        # 默认开启快照脱敏（Secure by Default）：真实请求仍发明文，但返回/落库快照自动打码
        self.mask_secrets = mask_secrets

    def run_case(
        self,
        case: CaseSpec,
        client: httpx.Client | None = None,
    ) -> CaseExecutionResult:
        """执行单条用例并更新上下文；调用方可通过 client 复用长连接。"""
        active_client = client or self._external_client
        if active_client is not None:
            return self._execute_with_client(case, active_client)

        with httpx.Client(timeout=self.timeout) as own_client:
            return self._execute_with_client(case, own_client)

    def run_suite(self, cases: list[CaseSpec]) -> list[CaseExecutionResult]:
        """按顺序串行执行一组用例，共享同一个 RuntimeContext 与 HTTP 连接池。"""
        results: list[CaseExecutionResult] = []
        if not cases:
            return results

        if self._external_client is not None:
            for case in cases:
                results.append(self._execute_with_client(case, self._external_client))
            return results

        with httpx.Client(timeout=self.timeout) as own_client:
            for case in cases:
                results.append(self._execute_with_client(case, own_client))
        return results

    def _execute_with_client(
        self,
        case: CaseSpec,
        client: httpx.Client,
    ) -> CaseExecutionResult:
        method = case.method.upper()

        # 1. 使用当前上下文渲染路径、请求头、Query 参数与请求体
        rendered_path = str(self.context.render(case.path))
        url = _build_url(self.base_url, rendered_path)
        rendered_headers = self.context.render(case.headers or {})
        rendered_params = self.context.render(case.params or {})
        rendered_body = self.context.render(case.body)

        # GET/HEAD/DELETE 且 body 为默认空字典 {} 时，不强行发 JSON Body；
        # POST/PUT/PATCH 保留 {} 以支持“必填字段缺失”等边界测试。
        send_json: Any = rendered_body
        if rendered_body is None or (
            method in METHODS_WITHOUT_EMPTY_BODY and rendered_body == {}
        ):
            send_json = None

        request_snapshot = {
            "method": method,
            "url": url,
            "headers": rendered_headers,
            "params": rendered_params,
            "body": send_json,
        }

        # 2. 发送 HTTP 请求并精确计时
        start = time.perf_counter()
        try:
            response = client.request(
                method=method,
                url=url,
                headers=rendered_headers or None,
                params=rendered_params or None,
                json=send_json,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            raw_error = f"{type(exc).__name__}: {exc}"
            return CaseExecutionResult(
                case_id=case.case_id,
                case_name=case.case_name,
                status="error",
                request_snapshot=(
                    sanitize_request_snapshot(request_snapshot)
                    if self.mask_secrets
                    else request_snapshot
                ),
                response_status=None,
                response_time_ms=elapsed_ms,
                response_body=None,
                extracted_vars={},
                assertion_results=[],
                error_message=sanitize_text_secrets(raw_error) if self.mask_secrets else raw_error,
            )

        elapsed_ms = int((time.perf_counter() - start) * 1000)

        # 3. 解析响应体（非 JSON 响应体降级为纯文本，不崩溃）
        raw_text = response.text
        try:
            parsed_body: Any = response.json()
        except ValueError:
            parsed_body = raw_text

        response_data = {
            "status_code": response.status_code,
            "headers": dict(response.headers),
            "set_cookie_headers": response.headers.get_list("set-cookie"),
            "cookies": dict(response.cookies),
            "body": parsed_body,
            "response_time_ms": elapsed_ms,
        }

        # 4. 提取变量并写回共享上下文，供后续链式用例使用
        extracted_vars = extract_variables(response_data, case.extractors)
        if extracted_vars:
            self.context.update(extracted_vars)

        # 5. 执行多维度断言（先渲染断言中的 {{var}} 动态期望值）并汇总状态
        rendered_assertions = self.context.render(case.assertions or [])
        assertion_results = evaluate_assertions(response_data, rendered_assertions)
        status = "passed" if all_assertions_passed(assertion_results) else "failed"

        # 6. 返回结果前按策略脱敏（绝不影响上面已写入 RuntimeContext 的真实变量与已执行的断言）
        truncated_body = _truncate_text(raw_text)
        if self.mask_secrets:
            safe_snapshot = sanitize_request_snapshot(request_snapshot)
            safe_body = sanitize_response_body(truncated_body)
            safe_extracted = sanitize_data(extracted_vars)
            safe_assertions = sanitize_assertion_results(assertion_results)
        else:
            safe_snapshot = request_snapshot
            safe_body = truncated_body
            safe_extracted = extracted_vars
            safe_assertions = assertion_results

        return CaseExecutionResult(
            case_id=case.case_id,
            case_name=case.case_name,
            status=status,
            request_snapshot=safe_snapshot,
            response_status=response.status_code,
            response_time_ms=elapsed_ms,
            response_body=safe_body,
            extracted_vars=safe_extracted,
            assertion_results=safe_assertions,
            error_message=None,
        )
