import logging
from typing import Any

import httpx

from app.core.config import settings
from app.core.security import SSRFBlockedError, validate_outbound_url

logger = logging.getLogger(__name__)


def calc_pass_rate(passed_count: int, total_count: int) -> float:
    if total_count <= 0:
        return 0.0
    return round((passed_count / total_count) * 100.0, 2)


def should_dispatch_alert(
    *,
    passed_count: int,
    total_count: int,
    failed_count: int,
    task_status: str,
    alert_on_failure_only: bool = True,
    pass_rate_threshold: int = 100,
) -> bool:
    """根据通过率阈值与失败状态判断是否触发告警。"""
    if not alert_on_failure_only:
        return True
    if task_status != "completed" or failed_count > 0:
        return True
    return calc_pass_rate(passed_count, total_count) < float(pass_rate_threshold)


def _build_summary_lines(
    task_summary: dict[str, Any],
    failed_cases: list[str] | None = None,
    job_name: str | None = None,
) -> tuple[str, list[str], bool]:
    total = int(task_summary.get("total_count") or 0)
    passed = int(task_summary.get("passed_count") or 0)
    failed = int(task_summary.get("failed_count") or 0)
    duration_ms = int(task_summary.get("duration_ms") or 0)
    task_id = task_summary.get("id")
    status = str(task_summary.get("status") or "completed")
    pass_rate = calc_pass_rate(passed, total)
    has_issue = failed > 0 or status != "completed"

    prefix = "🚨 接口巡检告警" if has_issue else "✅ 接口巡检通过"
    title = f"{prefix}｜{job_name or f'Task #{task_id}'}"

    lines = [
        f"- **任务 ID**：#{task_id}（状态：`{status}`）",
        f"- **执行结果**：通过 {passed} / 总计 {total}（通过率 **{pass_rate}%**，失败 **{failed}**）",
        f"- **总耗时**：{duration_ms} ms",
    ]
    if failed_cases:
        top_names = "、".join(failed_cases[:5])
        suffix = f" 等 {len(failed_cases)} 条" if len(failed_cases) > 5 else ""
        lines.append(f"- **失败用例 Top**：{top_names}{suffix}")
    return title, lines, has_issue


def build_feishu_payload(
    task_summary: dict[str, Any],
    failed_cases: list[str] | None = None,
    job_name: str | None = None,
) -> dict[str, Any]:
    """构建飞书群机器人 Interactive 告警卡片。"""
    title, lines, has_issue = _build_summary_lines(task_summary, failed_cases, job_name)
    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "red" if has_issue else "green",
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": "\n".join(lines),
                }
            ],
        },
    }


def build_dingtalk_payload(
    task_summary: dict[str, Any],
    failed_cases: list[str] | None = None,
    job_name: str | None = None,
) -> dict[str, Any]:
    """构建钉钉群机器人 Markdown 告警消息。"""
    title, lines, _ = _build_summary_lines(task_summary, failed_cases, job_name)
    return {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": f"### {title}\n\n" + "\n".join(lines),
        },
    }


def build_generic_webhook_payload(
    task_summary: dict[str, Any],
    failed_cases: list[str] | None = None,
    job_name: str | None = None,
) -> dict[str, Any]:
    """构建通用 JSON Webhook 回调体（兼容企业微信/Slack 中转或内部告警中心）。"""
    total = int(task_summary.get("total_count") or 0)
    passed = int(task_summary.get("passed_count") or 0)
    return {
        "event": "api_test_alert",
        "job_name": job_name,
        "task_id": task_summary.get("id"),
        "status": task_summary.get("status"),
        "total_count": total,
        "passed_count": passed,
        "failed_count": int(task_summary.get("failed_count") or 0),
        "pass_rate": calc_pass_rate(passed, total),
        "duration_ms": int(task_summary.get("duration_ms") or 0),
        "failed_cases": (failed_cases or [])[:10],
    }


def send_task_alert(
    *,
    channel: str,
    webhook_url: str | None,
    task_summary: dict[str, Any],
    failed_cases: list[str] | None = None,
    job_name: str | None = None,
    timeout: float = 8.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """向飞书/钉钉/自定义 Webhook 发送任务告警卡片（带 SSRF 校验与异常兜底）。"""
    ch = (channel or "none").strip().lower()
    if ch == "none" or not (webhook_url and webhook_url.strip()):
        return {"sent": False, "status_code": None, "error": "Alert channel not configured"}

    try:
        safe_url = validate_outbound_url(
            webhook_url,
            block_cloud_metadata=settings.ssrf_block_cloud_metadata,
            block_private_ips=settings.ssrf_block_private_ips,
            allowed_hosts=settings.ssrf_allowed_hosts,
        )
    except SSRFBlockedError as exc:
        logger.warning("Blocked unsafe alert webhook URL: %s", exc)
        return {"sent": False, "status_code": None, "error": f"SSRF blocked: {exc}"}

    if ch == "feishu":
        body = build_feishu_payload(task_summary, failed_cases, job_name)
    elif ch == "dingtalk":
        body = build_dingtalk_payload(task_summary, failed_cases, job_name)
    elif ch == "webhook":
        body = build_generic_webhook_payload(task_summary, failed_cases, job_name)
    else:
        return {"sent": False, "status_code": None, "error": f"Unsupported alert channel: {channel}"}

    try:
        if client is not None:
            resp = client.post(safe_url, json=body)
        else:
            with httpx.Client(timeout=timeout, follow_redirects=False) as own_client:
                resp = own_client.post(safe_url, json=body)
        ok = 200 <= resp.status_code < 300
        return {
            "sent": ok,
            "status_code": resp.status_code,
            "error": None if ok else f"HTTP {resp.status_code}: {resp.text[:200]}",
        }
    except Exception as exc:
        logger.warning("Failed to dispatch %s alert: %s", ch, exc)
        return {"sent": False, "status_code": None, "error": f"{type(exc).__name__}: {exc}"}
