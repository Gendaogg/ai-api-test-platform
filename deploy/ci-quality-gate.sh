#!/usr/bin/env bash
# ==============================================================================
# CI/CD 质量门禁脚本：等待被测服务就绪 -> Webhook 触发回归 -> 轮询结果 -> 导出 JUnit XML
#
# 必需环境变量：
#   TEST_PLATFORM_URL   测试平台地址，如 https://test.example.com（末尾不带 /）
#   TEST_PROJECT_ID     测试平台中的项目 ID，如 2
#   WEBHOOK_TOKEN       测试平台 .env 中配置的 WEBHOOK_TOKEN
#
# 可选环境变量：
#   TARGET_HEALTH_URL   被测服务健康检查地址，如 https://paw.example.com/health
#   TEST_ENV_ID         指定执行环境 ID（不传默认该项目第一个环境）
#   TEST_SUITE_IDS      逗号分隔的套件 ID，如 "1,2"（不传默认项目全量回归）
#   JUNIT_OUTPUT_PATH   JUnit XML 输出路径（默认 junit-report.xml）
#   POLL_INTERVAL_SEC   轮询间隔秒数（默认 3）
#   POLL_TIMEOUT_SEC    轮询超时秒数（默认 300）
# ==============================================================================
set -euo pipefail

: "${TEST_PLATFORM_URL:?Missing TEST_PLATFORM_URL}"
: "${TEST_PROJECT_ID:?Missing TEST_PROJECT_ID}"
: "${WEBHOOK_TOKEN:?Missing WEBHOOK_TOKEN}"

BASE_URL="${TEST_PLATFORM_URL%/}"
JUNIT_OUTPUT_PATH="${JUNIT_OUTPUT_PATH:-junit-report.xml}"
POLL_INTERVAL_SEC="${POLL_INTERVAL_SEC:-3}"
POLL_TIMEOUT_SEC="${POLL_TIMEOUT_SEC:-300}"

# 1. 可选：等待被测业务平台健康检查通过，避免容器刚重启尚未就绪导致误报
if [ -n "${TARGET_HEALTH_URL:-}" ]; then
  echo ">>> [1/4] Waiting for target service health: ${TARGET_HEALTH_URL}"
  ready=0
  for i in $(seq 1 30); do
    if curl -fsS --max-time 5 "${TARGET_HEALTH_URL}" >/dev/null 2>&1; then
      echo "Target service is healthy (attempt ${i})."
      ready=1
      break
    fi
    echo "Waiting for target service... (${i}/30)"
    sleep 2
  done
  if [ "${ready}" -ne 1 ]; then
    echo "ERROR: Target service did not become healthy in time."
    exit 1
  fi
else
  echo ">>> [1/4] TARGET_HEALTH_URL not set, skipping health check."
fi

# 2. 组装请求体并触发 Webhook 回归任务
echo ">>> [2/4] Triggering API regression on ${BASE_URL} (project_id=${TEST_PROJECT_ID})..."
PAYLOAD="$(python3 - <<'PY'
import json, os

body = {}
env_id = os.environ.get("TEST_ENV_ID", "").strip()
if env_id:
    body["env_id"] = int(env_id)

suite_ids_raw = os.environ.get("TEST_SUITE_IDS", "").strip()
if suite_ids_raw:
    body["suite_ids"] = [int(x.strip()) for x in suite_ids_raw.split(",") if x.strip()]

print(json.dumps(body))
PY
)"

TRIGGER_RESP="$(curl --fail-with-body -sS -X POST "${BASE_URL}/api/webhook/trigger/${TEST_PROJECT_ID}" \
  -H "X-Webhook-Token: ${WEBHOOK_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${PAYLOAD}")"

echo "Trigger response: ${TRIGGER_RESP}"
TASK_ID="$(printf '%s' "${TRIGGER_RESP}" | python3 -c "import json,sys; print(json.load(sys.stdin)['task_id'])")"
echo "Queued Task ID: ${TASK_ID}"

# 3. 轮询任务执行状态直到 completed / failed 或超时
echo ">>> [3/4] Polling task #${TASK_ID} status (timeout=${POLL_TIMEOUT_SEC}s)..."
DEADLINE=$(( $(date +%s) + POLL_TIMEOUT_SEC ))
FINAL_JSON=""
STATUS=""

while true; do
  FINAL_JSON="$(curl --fail-with-body -sS "${BASE_URL}/api/webhook/tasks/${TASK_ID}" \
    -H "X-Webhook-Token: ${WEBHOOK_TOKEN}")"

  read -r STATUS TOTAL PASSED FAILED DURATION <<< "$(printf '%s' "${FINAL_JSON}" | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(d.get('status',''), d.get('total_count',0), d.get('passed_count',0), d.get('failed_count',0), d.get('duration_ms',0))
")"

  echo "Task #${TASK_ID} status=${STATUS} (total=${TOTAL}, passed=${PASSED}, failed=${FAILED}, duration=${DURATION}ms)"

  if [ "${STATUS}" = "completed" ] || [ "${STATUS}" = "failed" ]; then
    break
  fi

  if [ "$(date +%s)" -ge "${DEADLINE}" ]; then
    echo "ERROR: Polling task #${TASK_ID} timed out after ${POLL_TIMEOUT_SEC}s."
    exit 1
  fi
  sleep "${POLL_INTERVAL_SEC}"
done

# 4. 下载 JUnit XML 报告并执行质量门禁判定
echo ">>> [4/4] Downloading JUnit XML report to ${JUNIT_OUTPUT_PATH}..."
curl --fail-with-body -sS "${BASE_URL}/api/webhook/tasks/${TASK_ID}/junit.xml" \
  -H "X-Webhook-Token: ${WEBHOOK_TOKEN}" \
  -o "${JUNIT_OUTPUT_PATH}"

echo "============================================================"
echo "API Regression Summary (Task #${TASK_ID})"
echo "  Status : ${STATUS}"
echo "  Total  : ${TOTAL}"
echo "  Passed : ${PASSED}"
echo "  Failed : ${FAILED}"
echo "  Time   : ${DURATION} ms"
echo "  JUnit  : ${JUNIT_OUTPUT_PATH}"
echo "============================================================"

if [ "${STATUS}" != "completed" ] || [ "${FAILED}" -gt 0 ]; then
  echo "QUALITY GATE FAILED: Regression task #${TASK_ID} has ${FAILED} failure(s) (status=${STATUS})."
  exit 1
fi

echo "QUALITY GATE PASSED: All ${PASSED}/${TOTAL} test cases passed!"
