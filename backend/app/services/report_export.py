from datetime import datetime
import json
import re
import shlex
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from app.engine.sanitizer import sanitize_log_for_ai, sanitize_request_snapshot

# XML 1.0 禁止出现的非法控制字符（保留 \t \n \r），防止 Jenkins / GitHub Actions 解析 JUnit XML 报错
_INVALID_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_XML_BODY_CHARS = 2000


def _clean_xml_text(value: Any) -> str:
    text = "" if value is None else str(value)
    return _INVALID_XML_CTRL_RE.sub("", text)


def _merge_url_with_params(url: str, params: dict[str, Any] | None) -> str:
    """将 request_snapshot.params 合并到 URL Query 中，保留已有查询参数。"""
    if not params or not isinstance(params, dict):
        return url

    parts = urlsplit(url)
    existing = parse_qsl(parts.query, keep_blank_values=True)
    for key, val in params.items():
        if val is None:
            continue
        if isinstance(val, list):
            for item in val:
                existing.append((str(key), str(item)))
        else:
            existing.append((str(key), str(val)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(existing), parts.fragment))


def build_curl_command(
    request_snapshot: dict[str, Any] | None,
    sanitize: bool = True,
) -> str:
    """将请求快照转为安全转义（POSIX 单引号，无 Shell 展开风险）的可执行 cURL 命令。"""
    if not isinstance(request_snapshot, dict):
        return ""

    snap = sanitize_request_snapshot(request_snapshot) if sanitize else request_snapshot
    method = str(snap.get("method") or "GET").upper()
    raw_url = str(snap.get("url") or "").strip()
    if not raw_url:
        return ""

    full_url = _merge_url_with_params(raw_url, snap.get("params"))
    headers = snap.get("headers") if isinstance(snap.get("headers"), dict) else {}
    body = snap.get("body")

    lines = [f"curl -X {shlex.quote(method)} {shlex.quote(full_url)}"]

    has_content_type = False
    for key, val in headers.items():
        if val is None:
            continue
        if str(key).lower() == "content-type":
            has_content_type = True
        lines.append(f"  -H {shlex.quote(f'{key}: {val}')}")

    if body is not None:
        if isinstance(body, (dict, list)):
            body_str = json.dumps(body, ensure_ascii=False)
            if not has_content_type:
                lines.append("  -H 'Content-Type: application/json'")
        else:
            body_str = str(body)
        lines.append(f"  --data-raw {shlex.quote(body_str)}")

    return " \\\n".join(lines)


def _format_assertion_rule(rule: Any) -> str:
    if not isinstance(rule, dict):
        return str(rule)
    r_type = rule.get("type", "")
    expr = rule.get("expression")
    target = f"{r_type}({expr})" if expr else str(r_type)
    op = rule.get("operator", "")
    expected = rule.get("expected")
    expected_str = f" {json.dumps(expected, ensure_ascii=False)}" if expected is not None else ""
    return f"{target} {op}{expected_str}".strip()


def _format_classname(snapshot: dict[str, Any] | None) -> str:
    if not isinstance(snapshot, dict):
        return "API"
    method = str(snapshot.get("method") or "HTTP").upper()
    raw_url = str(snapshot.get("url") or "").strip()
    if not raw_url:
        return method
    path = urlsplit(raw_url).path or "/"
    return f"{method} {path}"


def _build_failure_detail(safe_log: dict[str, Any]) -> tuple[str, str]:
    """组装 JUnit <failure>/<error> 的摘要 message 与完整排障 body（附脱敏 cURL 复现命令）。"""
    status = str(safe_log.get("status") or "failed").lower()
    snapshot = safe_log.get("request_snapshot") or {}
    response_status = safe_log.get("response_status")
    response_body = safe_log.get("response_body") or ""
    error_message = safe_log.get("error_message")
    assertions = safe_log.get("assertion_results") or []

    failed_assertions = [a for a in assertions if isinstance(a, dict) and not a.get("passed")]

    if status == "error":
        summary = _clean_xml_text(error_message or "Request execution error")
    elif failed_assertions:
        first = failed_assertions[0]
        summary = _clean_xml_text(
            f"{_format_assertion_rule(first.get('rule'))}: {first.get('message') or 'Assertion failed'}"
        )
    else:
        summary = f"Case {status} (HTTP {response_status})" if response_status else f"Case {status}"

    detail_lines: list[str] = []
    if snapshot:
        detail_lines.append(f"Request: {snapshot.get('method', 'GET')} {snapshot.get('url', '')}")
    if response_status is not None:
        detail_lines.append(f"HTTP Status: {response_status}")
    if error_message:
        detail_lines.append(f"Error: {error_message}")

    if failed_assertions:
        detail_lines.append("Failed Assertions:")
        for item in failed_assertions:
            rule_txt = _format_assertion_rule(item.get("rule"))
            msg_txt = item.get("message") or "Failed"
            actual_txt = json.dumps(item.get("actual"), ensure_ascii=False)
            detail_lines.append(f"- {rule_txt} => {msg_txt} (actual={actual_txt})")

    curl_cmd = build_curl_command(snapshot, sanitize=True)
    if curl_cmd:
        detail_lines.append("Reproduce (cURL, secrets masked):")
        detail_lines.append(curl_cmd)

    if response_body:
        clipped = (
            response_body[:MAX_XML_BODY_CHARS] + "\n... [truncated]"
            if len(response_body) > MAX_XML_BODY_CHARS
            else response_body
        )
        detail_lines.append("Response Body:")
        detail_lines.append(clipped)

    return summary[:300], _clean_xml_text("\n".join(detail_lines))


def build_junit_xml(
    task: dict[str, Any],
    logs: list[dict[str, Any]],
    project_name: str | None = None,
) -> str:
    """将执行任务与明细导出为标准 JUnit XML（兼容 GitHub Actions / GitLab CI / Jenkins）。"""
    task_id = task.get("id", 0)
    suite_title = f"{project_name} - Task #{task_id}" if project_name else f"Task #{task_id}"

    safe_logs = [sanitize_log_for_ai(log) for log in logs]
    total_tests = len(safe_logs)
    failures_count = sum(1 for item in safe_logs if item.get("status") == "failed")
    errors_count = sum(1 for item in safe_logs if item.get("status") == "error")

    duration_ms = int(task.get("duration_ms") or 0)
    if duration_ms == 0 and safe_logs:
        duration_ms = sum(int(item.get("response_time_ms") or 0) for item in safe_logs)
    total_time_sec = f"{duration_ms / 1000:.3f}"

    created_at = task.get("created_at")
    if isinstance(created_at, datetime):
        timestamp_str = created_at.isoformat(timespec="seconds")
    elif created_at:
        timestamp_str = str(created_at)
    else:
        timestamp_str = ""

    root = ET.Element(
        "testsuites",
        attrib={
            "name": "AI API Test Platform",
            "tests": str(total_tests),
            "failures": str(failures_count),
            "errors": str(errors_count),
            "time": total_time_sec,
        },
    )

    suite_attrib = {
        "name": _clean_xml_text(suite_title),
        "tests": str(total_tests),
        "failures": str(failures_count),
        "errors": str(errors_count),
        "skipped": "0",
        "time": total_time_sec,
    }
    if timestamp_str:
        suite_attrib["timestamp"] = _clean_xml_text(timestamp_str)

    testsuite = ET.SubElement(root, "testsuite", attrib=suite_attrib)

    properties = ET.SubElement(testsuite, "properties")
    for prop_key in ("id", "project_id", "env_id", "trigger_source", "status"):
        prop_val = task.get(prop_key)
        if prop_val is not None:
            ET.SubElement(
                properties,
                "property",
                attrib={
                    "name": "task_id" if prop_key == "id" else prop_key,
                    "value": _clean_xml_text(prop_val),
                },
            )

    for log in safe_logs:
        case_time_sec = f"{int(log.get('response_time_ms') or 0) / 1000:.3f}"
        testcase = ET.SubElement(
            testsuite,
            "testcase",
            attrib={
                "classname": _clean_xml_text(_format_classname(log.get("request_snapshot"))),
                "name": _clean_xml_text(log.get("case_name") or f"Case #{log.get('case_id', '')}"),
                "time": case_time_sec,
            },
        )

        status = str(log.get("status") or "").lower()
        if status == "failed":
            msg, body = _build_failure_detail(log)
            fail_el = ET.SubElement(
                testcase,
                "failure",
                attrib={"message": msg, "type": "AssertionError"},
            )
            fail_el.text = body
        elif status == "error":
            msg, body = _build_failure_detail(log)
            err_el = ET.SubElement(
                testcase,
                "error",
                attrib={"message": msg, "type": "RequestError"},
            )
            err_el.text = body

    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", xml_declaration=True)
