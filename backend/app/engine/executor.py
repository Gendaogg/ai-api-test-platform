from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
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
SUPPORTED_BODY_TYPES = {"json", "form", "multipart", "raw"}


@dataclass
class CaseSpec:
    """引擎执行单条用例所需的纯 Python 输入结构（与 ORM 解耦）。"""

    case_id: int
    case_name: str
    method: str
    path: str
    headers: dict[str, Any] = field(default_factory=dict)
    path_params: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body: Any = field(default_factory=dict)
    body_type: str = "json"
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


def _merge_headers(
    default_headers: dict[str, Any] | None,
    case_headers: dict[str, Any] | None,
) -> dict[str, Any]:
    """合并环境默认请求头与单条用例请求头（用例头按大小写不敏感优先覆盖）。"""
    merged: dict[str, Any] = {}
    key_index: dict[str, str] = {}

    for source in (default_headers or {}, case_headers or {}):
        if not isinstance(source, dict):
            continue
        for k, v in source.items():
            key_str = str(k)
            lower_key = key_str.lower()
            if lower_key in key_index and key_index[lower_key] != key_str:
                merged.pop(key_index[lower_key], None)
            merged[key_str] = v
            key_index[lower_key] = key_str
    return merged


def _prepare_request_body(
    method: str,
    body_type: str,
    rendered_body: Any,
    rendered_headers: dict[str, Any],
) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    """根据 body_type 组装 httpx 请求参数，返回 (request_kwargs, snapshot_body, effective_headers)。"""
    btype = (body_type or "json").strip().lower()
    if btype not in SUPPORTED_BODY_TYPES:
        btype = "json"

    headers_copy = dict(rendered_headers)

    if btype == "json":
        send_json: Any = rendered_body
        if rendered_body is None or (
            method in METHODS_WITHOUT_EMPTY_BODY and rendered_body == {}
        ):
            send_json = None
        kwargs = {"json": send_json} if send_json is not None else {}
        return kwargs, send_json, headers_copy

    if btype == "form":
        if rendered_body is None or (
            method in METHODS_WITHOUT_EMPTY_BODY and rendered_body in ({}, "", [])
        ):
            return {}, None, headers_copy
        if isinstance(rendered_body, dict):
            form_data = {
                str(k): "" if v is None else str(v)
                for k, v in rendered_body.items()
            }
            return {"data": form_data}, form_data, headers_copy
        raw_str = str(rendered_body)
        return {"content": raw_str.encode("utf-8")}, raw_str, headers_copy

    if btype == "multipart":
        if rendered_body is None or (
            method in METHODS_WITHOUT_EMPTY_BODY and rendered_body in ({}, "", [])
        ):
            return {}, None, headers_copy
        # 移除手写 multipart Content-Type，交由 httpx 自动附带正确 boundary
        for hk in list(headers_copy.keys()):
            if hk.lower() == "content-type" and "multipart/form-data" in str(headers_copy[hk]).lower():
                headers_copy.pop(hk, None)

        files_payload: list[tuple[str, Any]] = []
        if isinstance(rendered_body, dict):
            for k, v in rendered_body.items():
                field_name = str(k)
                if isinstance(v, dict) and ("filename" in v or "content" in v):
                    filename = str(v.get("filename") or f"{field_name}.txt")
                    raw_content = v.get("content", "")
                    content_bytes = (
                        raw_content
                        if isinstance(raw_content, bytes)
                        else str(raw_content).encode("utf-8")
                    )
                    content_type = str(v.get("content_type") or "application/octet-stream")
                    files_payload.append((field_name, (filename, content_bytes, content_type)))
                else:
                    files_payload.append((field_name, (None, "" if v is None else str(v))))
            return ({"files": files_payload} if files_payload else {}), rendered_body, headers_copy
        raw_str = str(rendered_body)
        return {"content": raw_str.encode("utf-8")}, raw_str, headers_copy

    # raw 模式：按原始字符串或序列化后的文本发送
    if rendered_body is None or (
        method in METHODS_WITHOUT_EMPTY_BODY and rendered_body in ({}, "", [])
    ):
        return {}, None, headers_copy
    if isinstance(rendered_body, str):
        raw_text = rendered_body
    elif isinstance(rendered_body, (dict, list)):
        raw_text = json.dumps(rendered_body, ensure_ascii=False)
    else:
        raw_text = str(rendered_body)
    return {"content": raw_text.encode("utf-8")}, raw_text, headers_copy


class CaseExecutor:
    """串联变量渲染 -> HTTP 请求 -> 变量提取 -> 断言校验的单用例/链式执行器。"""

    def __init__(
        self,
        base_url: str,
        context: RuntimeContext | None = None,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
        mask_secrets: bool = True,
        verify_ssl: bool = True,
        default_headers: dict[str, Any] | None = None,
    ) -> None:
        self.base_url = base_url
        self.context = context if context is not None else RuntimeContext()
        self.timeout = timeout
        # 支持外部注入 httpx.Client（如 MockTransport），便于零网络单元测试
        self._external_client = client
        # 默认开启快照脱敏（Secure by Default）：真实请求仍发明文，但返回/落库快照自动打码
        self.mask_secrets = mask_secrets
        self.verify_ssl = verify_ssl
        self.default_headers = dict(default_headers) if default_headers else {}

    def run_case(
        self,
        case: CaseSpec,
        client: httpx.Client | None = None,
    ) -> CaseExecutionResult:
        """执行单条用例并更新上下文；调用方可通过 client 复用长连接。"""
        active_client = client or self._external_client
        if active_client is not None:
            return self._execute_with_client(case, active_client)

        with httpx.Client(timeout=self.timeout, verify=self.verify_ssl) as own_client:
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

        with httpx.Client(timeout=self.timeout, verify=self.verify_ssl) as own_client:
            for case in cases:
                results.append(self._execute_with_client(case, own_client))
        return results

    def _execute_with_client(
        self,
        case: CaseSpec,
        client: httpx.Client,
    ) -> CaseExecutionResult:
        method = case.method.upper()
        body_type = (case.body_type or "json").strip().lower()
        if body_type not in SUPPORTED_BODY_TYPES:
            body_type = "json"

        # 1. 使用当前上下文渲染路径参数（单用例局部覆盖，不污染全局上下文）、路径、请求头、Query 参数与请求体
        rendered_path_params = (
            self.context.render(case.path_params)
            if isinstance(case.path_params, dict) and case.path_params
            else {}
        )
        if rendered_path_params:
            path_ctx = RuntimeContext(
                {**self.context.env_vars, **self.context.runtime_vars, **rendered_path_params}
            )
            rendered_path = str(path_ctx.render(case.path))
        else:
            rendered_path = str(self.context.render(case.path))

        url = _build_url(self.base_url, rendered_path)
        merged_headers = _merge_headers(
            self.context.render(self.default_headers) if self.default_headers else {},
            self.context.render(case.headers or {}),
        )
        rendered_params = self.context.render(case.params or {})
        rendered_body = self.context.render(case.body)

        body_kwargs, snapshot_body, effective_headers = _prepare_request_body(
            method=method,
            body_type=body_type,
            rendered_body=rendered_body,
            rendered_headers=merged_headers,
        )

        request_snapshot: dict[str, Any] = {
            "method": method,
            "url": url,
            "headers": effective_headers,
            "params": rendered_params,
            "body_type": body_type,
            "body": snapshot_body,
        }
        if rendered_path_params:
            request_snapshot["path_params"] = rendered_path_params

        # 2. 发送 HTTP 请求并精确计时
        start = time.perf_counter()
        try:
            response = client.request(
                method=method,
                url=url,
                headers=effective_headers or None,
                params=rendered_params or None,
                **body_kwargs,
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

        # 5. 执行多维度断言（支持 {{var}} 及本步请求标量回显 {{_req_<field>}}，不污染共享上下文）
        assertion_ctx = RuntimeContext({**self.context.env_vars, **self.context.runtime_vars})
        if isinstance(rendered_body, dict):
            for bk, bv in rendered_body.items():
                key_s = str(bk)
                if key_s.isidentifier() and isinstance(bv, (str, int, float, bool)):
                    assertion_ctx.set(f"_req_{key_s}", bv)
        if isinstance(rendered_path_params, dict):
            for pk, pv in rendered_path_params.items():
                key_s = str(pk)
                if key_s.isidentifier() and isinstance(pv, (str, int, float, bool)):
                    assertion_ctx.set(f"_req_{key_s}", pv)
        rendered_assertions = assertion_ctx.render(case.assertions or [])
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


@dataclass
class SuiteSpec:
    """单个测试套件的纯 Python 执行规格（套件内串行，套件间上下文完全隔离）。"""

    suite_id: int
    suite_name: str
    cases: list[CaseSpec] = field(default_factory=list)
    suite_vars: dict[str, Any] = field(default_factory=dict)


@dataclass
class SuiteExecutionResult:
    """单个测试套件的执行汇总结果。"""

    suite_id: int
    suite_name: str
    results: list[CaseExecutionResult] = field(default_factory=list)
    duration_ms: int = 0


def run_suites_concurrently(
    base_url: str,
    suites: list[SuiteSpec],
    env_vars: dict[str, Any] | None = None,
    timeout: float = 10.0,
    max_concurrency: int = 3,
    mask_secrets: bool = True,
    verify_ssl: bool = True,
    default_headers: dict[str, Any] | None = None,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> list[SuiteExecutionResult]:
    """受控并发执行多个测试套件：每个套件拥有独立 RuntimeContext 与独立 httpx.Client。

    - 套件内部：按顺序串行执行，保障前置登录/提取变量的链式依赖；
    - 套件之间：使用受控线程池并发执行，互不污染变量上下文，并按输入套件顺序返回结果。
    """
    if not suites:
        return []

    base_env = dict(env_vars) if env_vars else {}
    workers = max(1, min(max_concurrency, len(suites)))

    def _run_one(suite: SuiteSpec) -> SuiteExecutionResult:
        merged_vars = {**base_env, **(suite.suite_vars or {})}
        ctx = RuntimeContext(merged_vars)
        start = time.perf_counter()

        if client_factory is not None:
            with client_factory() as client:
                executor = CaseExecutor(
                    base_url=base_url,
                    context=ctx,
                    timeout=timeout,
                    client=client,
                    mask_secrets=mask_secrets,
                    verify_ssl=verify_ssl,
                    default_headers=default_headers,
                )
                case_results = executor.run_suite(suite.cases)
        else:
            executor = CaseExecutor(
                base_url=base_url,
                context=ctx,
                timeout=timeout,
                mask_secrets=mask_secrets,
                verify_ssl=verify_ssl,
                default_headers=default_headers,
            )
            case_results = executor.run_suite(suite.cases)

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return SuiteExecutionResult(
            suite_id=suite.suite_id,
            suite_name=suite.suite_name,
            results=case_results,
            duration_ms=elapsed_ms,
        )

    if workers == 1 or len(suites) == 1:
        return [_run_one(suite) for suite in suites]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_one, suite) for suite in suites]
        return [f.result() for f in futures]
