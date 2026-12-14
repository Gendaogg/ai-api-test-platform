<template>
  <el-empty v-if="!projectState.currentProjectId" description="请先在顶部选择或创建一个项目" />

  <el-row v-else :gutter="16" class="report-split">
    <!-- 左侧：历史任务列表（带分页） -->
    <el-col :xs="24" :lg="8">
      <el-card shadow="never" class="page-card">
        <template #header>
          <div class="card-header">
            <div class="title-group">
              <span class="card-title">执行历史</span>
              <span class="count-pill">{{ tasks.length }}</span>
            </div>
            <el-button size="small" :icon="Refresh" :loading="listLoading" @click="fetchTaskList(false)">
              刷新
            </el-button>
          </div>
        </template>

        <div v-loading="listLoading" class="task-list">
          <el-empty
            v-if="!tasks.length"
            :image-size="64"
            description="暂无报告，请先在「用例编排」执行"
          />

          <div
            v-for="item in pagedTasks"
            :key="item.id"
            class="task-item"
            :class="{ active: activeTask?.id === item.id }"
            @click="selectTask(item.id)"
          >
            <div class="task-item-top">
              <div class="task-id-group">
                <span class="task-id">Task #{{ item.id }}</span>
                <el-tag :type="taskStatusTag(item.status)" effect="light" size="small">
                  {{ item.status }}
                </el-tag>
                <el-tag
                  :type="item.trigger_source === 'webhook' ? 'warning' : 'info'"
                  effect="plain"
                  size="small"
                >
                  {{ item.trigger_source }}
                </el-tag>
              </div>
              <span class="task-duration">{{ item.duration_ms }} ms</span>
            </div>

            <div class="task-item-mid">
              <el-progress
                :percentage="calcPassRate(item)"
                :status="item.failed_count > 0 ? 'exception' : item.status === 'completed' ? 'success' : undefined"
                :stroke-width="6"
                :show-text="false"
                style="flex: 1"
              />
              <span class="rate-text">{{ item.passed_count }}/{{ item.total_count }}</span>
            </div>

            <div class="task-item-bottom">
              <span>{{ formatDate(item.created_at) }}</span>
              <span>通过率 {{ calcPassRate(item) }}%</span>
            </div>
          </div>
        </div>

        <div v-if="tasks.length > 0" class="pagination-bar">
          <el-pagination
            v-model:current-page="taskPage"
            v-model:page-size="taskPageSize"
            :total="tasks.length"
            layout="total, prev, pager, next"
            background
            small
          />
        </div>
      </el-card>
    </el-col>

    <!-- 右侧：报告汇总与折叠明细（带筛选与分页） -->
    <el-col :xs="24" :lg="16">
      <el-card shadow="never" class="page-card" v-loading="detailLoading">
        <template #header>
          <div class="card-header">
            <div class="title-group">
              <span class="card-title">
                {{ activeTask ? `报告明细 · Task #${activeTask.id}` : '报告明细' }}
              </span>
              <el-tag v-if="activeTask" :type="taskStatusTag(activeTask.status)" size="small">
                {{ activeTask.status }}
              </el-tag>
              <span v-if="isPolling" class="polling-tip">自动刷新进度中...</span>
            </div>

            <el-radio-group v-if="activeTask" v-model="logStatusFilter" size="small">
              <el-radio-button value="all">全部 ({{ activeTask.logs?.length || 0 }})</el-radio-button>
              <el-radio-button value="failed">失败 ({{ activeTask.failed_count }})</el-radio-button>
              <el-radio-button value="passed">通过 ({{ activeTask.passed_count }})</el-radio-button>
            </el-radio-group>
          </div>
        </template>

        <el-empty v-if="!activeTask" description="点击左侧任意一次执行记录查看详细报告" />

        <template v-else>
          <!-- 顶部 4 格汇总指标 -->
          <div class="metric-grid">
            <div class="metric-box">
              <div class="metric-label">总用例</div>
              <div class="metric-value">{{ activeTask.total_count }}</div>
            </div>
            <div class="metric-box success">
              <div class="metric-label">通过</div>
              <div class="metric-value">{{ activeTask.passed_count }}</div>
            </div>
            <div class="metric-box danger">
              <div class="metric-label">失败 / 异常</div>
              <div class="metric-value">{{ activeTask.failed_count }}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">总耗时</div>
              <div class="metric-value">{{ activeTask.duration_ms }} <small>ms</small></div>
            </div>
          </div>

          <el-empty
            v-if="!filteredLogs.length"
            :description="activeTask.status === 'pending' || activeTask.status === 'running' ? '测试引擎正在后台执行用例，请稍候...' : '当前筛选条件下无执行明细'"
          />

          <template v-else>
            <el-collapse v-model="expandedLogIds">
              <el-collapse-item v-for="log in pagedLogs" :key="log.id" :name="log.id">
                <template #title>
                  <div class="log-header">
                    <div class="log-header-left">
                      <el-tag :type="logStatusTag(log.status)" effect="light" size="small">
                        {{ log.status.toUpperCase() }}
                      </el-tag>
                      <span class="log-case-name">{{ log.case_name }}</span>
                      <el-tag v-if="log.response_status" size="small" type="info" effect="plain">
                        HTTP {{ log.response_status }}
                      </el-tag>
                      <span class="muted">{{ log.response_time_ms }} ms</span>
                    </div>
                    <div v-if="log.status !== 'passed'" class="log-header-right">
                      <el-button
                        type="danger"
                        size="small"
                        plain
                        :icon="MagicStick"
                        @click.stop="openDiagnosisDrawer(log, false)"
                      >
                        {{ log.ai_diagnosis ? '查看 AI 诊断' : 'AI 根因诊断' }}
                      </el-button>
                    </div>
                  </div>
                </template>

                <div class="log-body">
                  <el-alert
                    v-if="log.error_message"
                    type="error"
                    :closable="false"
                    show-icon
                    :title="`请求异常：${log.error_message}`"
                  />

                  <div v-if="Object.keys(log.extracted_vars || {}).length" class="section-block">
                    <div class="section-label">本步提取变量</div>
                    <div class="var-tags">
                      <el-tag
                        v-for="(val, key) in log.extracted_vars"
                        :key="key"
                        type="success"
                        effect="plain"
                        size="small"
                      >
                        {{ key }} = {{ val }}
                      </el-tag>
                    </div>
                  </div>

                  <div class="section-block">
                    <div class="section-label">断言校验明细</div>
                    <el-table
                      :data="log.assertion_results || []"
                      size="small"
                      border
                      empty-text="该用例未配置断言规则"
                    >
                      <el-table-column label="结果" width="76" align="center">
                        <template #default="{ row }">
                          <el-tag :type="row.passed ? 'success' : 'danger'" effect="light" size="small">
                            {{ row.passed ? '通过' : '失败' }}
                          </el-tag>
                        </template>
                      </el-table-column>
                      <el-table-column label="规则" min-width="210">
                        <template #default="{ row }">
                          <span class="mono-text">{{ formatRule(row.rule) }}</span>
                        </template>
                      </el-table-column>
                      <el-table-column label="实际值" width="150" show-overflow-tooltip>
                        <template #default="{ row }">
                          <span class="mono-text">{{ JSON.stringify(row.actual) }}</span>
                        </template>
                      </el-table-column>
                      <el-table-column prop="message" label="说明" min-width="180" />
                    </el-table>
                  </div>

                  <el-row :gutter="12">
                    <el-col :span="12">
                      <div class="section-label">实际请求快照（变量已渲染）</div>
                      <pre class="code-block">{{ JSON.stringify(log.request_snapshot, null, 2) }}</pre>
                    </el-col>
                    <el-col :span="12">
                      <div class="section-label">响应体快照（超 10KB 自动截断）</div>
                      <pre class="code-block">{{ formatResponseBody(log.response_body) }}</pre>
                    </el-col>
                  </el-row>
                </div>
              </el-collapse-item>
            </el-collapse>

            <div v-if="filteredLogs.length > logPageSize" class="pagination-bar">
              <el-pagination
                v-model:current-page="logPage"
                v-model:page-size="logPageSize"
                :total="filteredLogs.length"
                :page-sizes="[8, 15, 30]"
                layout="total, sizes, prev, pager, next"
                background
                small
              />
            </div>
          </template>
        </template>
      </el-card>
    </el-col>
  </el-row>

  <!-- AI 失败归因诊断抽屉 -->
  <el-drawer
    v-model="diagDrawerVisible"
    :title="`AI 失败根因诊断 — ${diagTargetLog?.case_name || ''}`"
    size="50%"
  >
    <div v-if="diagTargetLog" class="diag-container">
      <div class="diag-toolbar">
        <div class="diag-tags">
          <el-tag :type="logStatusTag(diagTargetLog.status)" effect="light" size="small">
            {{ diagTargetLog.status.toUpperCase() }}
          </el-tag>
          <el-tag v-if="diagTargetLog.response_status" type="info" effect="plain" size="small">
            HTTP {{ diagTargetLog.response_status }}
          </el-tag>
          <el-tag v-if="diagResult" :type="diagResult.cached ? 'success' : 'primary'" effect="plain" size="small">
            {{ diagResult.cached ? '缓存命中' : `实时分析 (${diagResult.model})` }}
          </el-tag>
        </div>
        <div class="diag-actions">
          <el-select
            v-model="selectedDiagModel"
            filterable
            allow-create
            default-first-option
            placeholder="选择或输入模型 ID"
            size="small"
            style="width: 185px"
          >
            <el-option
              v-for="m in aiConfig?.available_models || []"
              :key="m"
              :label="m"
              :value="m"
            />
          </el-select>
          <el-button
            size="small"
            :icon="Refresh"
            :loading="diagLoading"
            @click="openDiagnosisDrawer(diagTargetLog, true)"
          >
            重新诊断
          </el-button>
        </div>
      </div>

      <div
        v-loading="diagLoading"
        element-loading-text="正在分析请求快照、响应体与断言失败明细..."
        class="markdown-body"
        v-html="renderedDiagnosisHtml"
      />
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { MagicStick, Refresh } from '@element-plus/icons-vue'
import { marked } from 'marked'
import { aiApi, tasksApi } from '../api'
import { projectState } from '../stores/projectState'

const route = useRoute()

const tasks = ref([])
const listLoading = ref(false)
const taskPage = ref(1)
const taskPageSize = ref(8)

const activeTask = ref(null)
const detailLoading = ref(false)
const expandedLogIds = ref([])
const logStatusFilter = ref('all')
const logPage = ref(1)
const logPageSize = ref(8)

const isPolling = ref(false)
let pollTimer = null

const diagDrawerVisible = ref(false)
const diagTargetLog = ref(null)
const diagLoading = ref(false)
const diagResult = ref(null)
const aiConfig = ref(null)
const selectedDiagModel = ref('')

const pagedTasks = computed(() => {
  const start = (taskPage.value - 1) * taskPageSize.value
  return tasks.value.slice(start, start + taskPageSize.value)
})

const filteredLogs = computed(() => {
  const logs = activeTask.value?.logs || []
  if (logStatusFilter.value === 'passed') {
    return logs.filter((l) => l.status === 'passed')
  }
  if (logStatusFilter.value === 'failed') {
    return logs.filter((l) => l.status !== 'passed')
  }
  return logs
})

const pagedLogs = computed(() => {
  const start = (logPage.value - 1) * logPageSize.value
  return filteredLogs.value.slice(start, start + logPageSize.value)
})

watch(logStatusFilter, () => {
  logPage.value = 1
})

function formatDate(isoStr) {
  if (!isoStr) return '-'
  return isoStr.replace('T', ' ').slice(0, 19)
}

function taskStatusTag(status) {
  const map = { pending: 'info', running: 'warning', completed: 'success', failed: 'danger' }
  return map[status] || 'info'
}

function logStatusTag(status) {
  const map = { passed: 'success', failed: 'danger', error: 'warning' }
  return map[status] || 'info'
}

function calcPassRate(task) {
  if (!task.total_count) return 0
  return Math.round((task.passed_count / task.total_count) * 100)
}

function formatRule(rule) {
  if (!rule) return '-'
  const target = rule.expression ? `${rule.type}(${rule.expression})` : rule.type
  let expected = ''
  if (rule.expected !== undefined) {
    const serialized = JSON.stringify(rule.expected)
    expected =
      serialized.length > 120 ? ` ${serialized.slice(0, 120)}...` : ` ${serialized}`
  }
  return `${target} ${rule.operator}${expected}`
}

function formatResponseBody(body) {
  if (!body) return '(空)'
  try {
    return JSON.stringify(JSON.parse(body), null, 2)
  } catch {
    return body
  }
}

function escapeRawHtml(markdown) {
  return String(markdown || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

const renderedDiagnosisHtml = computed(() => {
  if (!diagResult.value?.diagnosis) return ''
  return marked.parse(escapeRawHtml(diagResult.value.diagnosis))
})

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  isPolling.value = false
}

function startPolling(taskId) {
  stopPolling()
  isPolling.value = true
  pollTimer = setInterval(async () => {
    try {
      const detail = await tasksApi.detail(taskId)
      activeTask.value = detail
      if (detail.status === 'completed' || detail.status === 'failed') {
        stopPolling()
        expandedLogIds.value = (detail.logs || [])
          .filter((l) => l.status !== 'passed')
          .map((l) => l.id)
        await fetchTaskList(false)
      }
    } catch {
      stopPolling()
    }
  }, 1500)
}

async function selectTask(taskId) {
  stopPolling()
  logStatusFilter.value = 'all'
  logPage.value = 1
  detailLoading.value = true
  try {
    const detail = await tasksApi.detail(taskId)
    activeTask.value = detail
    expandedLogIds.value = (detail.logs || [])
      .filter((l) => l.status !== 'passed')
      .map((l) => l.id)
    if (detail.status === 'pending' || detail.status === 'running') {
      startPolling(taskId)
    }
  } finally {
    detailLoading.value = false
  }
}

async function fetchTaskList(autoSelect = true) {
  if (!projectState.currentProjectId) {
    tasks.value = []
    activeTask.value = null
    stopPolling()
    return
  }
  listLoading.value = true
  try {
    tasks.value = await tasksApi.listByProject(projectState.currentProjectId)
    const maxPage = Math.max(1, Math.ceil(tasks.value.length / taskPageSize.value))
    if (taskPage.value > maxPage) taskPage.value = maxPage

    if (autoSelect) {
      const queryTaskId = Number(route.query.taskId)
      if (queryTaskId && tasks.value.some((t) => t.id === queryTaskId)) {
        await selectTask(queryTaskId)
      } else if (tasks.value.length > 0) {
        await selectTask(tasks.value[0].id)
      } else {
        activeTask.value = null
      }
    }
  } finally {
    listLoading.value = false
  }
}

watch(() => projectState.currentProjectId, () => {
  taskPage.value = 1
  fetchTaskList(true)
}, { immediate: true })

watch(
  () => route.query.taskId,
  (newTaskId) => {
    const id = Number(newTaskId)
    if (id) selectTask(id)
  }
)

async function openDiagnosisDrawer(log, forceRefresh = false) {
  diagTargetLog.value = log
  diagDrawerVisible.value = true
  diagLoading.value = true
  if (forceRefresh) {
    diagResult.value = null
  }
  if (!aiConfig.value) {
    try {
      const cfg = await aiApi.getConfig()
      aiConfig.value = cfg
      if (!selectedDiagModel.value) {
        selectedDiagModel.value = cfg.default_model
      }
    } catch {
      // 忽略配置读取失败
    }
  }
  try {
    const res = await tasksApi.aiDiagnoseLog(log.id, {
      force_refresh: forceRefresh,
      model: selectedDiagModel.value.trim() || null,
    })
    diagResult.value = res
    log.ai_diagnosis = res.diagnosis
  } finally {
    diagLoading.value = false
  }
}

onUnmounted(stopPolling)
</script>

<style scoped>
.report-split {
  row-gap: 16px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.card-title {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.count-pill {
  font-size: 12px;
  color: #4b5563;
  background: #f3f4f6;
  padding: 1px 8px;
  border-radius: 10px;
}

.polling-tip {
  font-size: 12px;
  color: #d97706;
}

.task-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 220px;
}

.task-item {
  padding: 11px 12px;
  border: 1px solid #e5e7eb;
  border-left: 3px solid transparent;
  border-radius: 6px;
  background: #ffffff;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.task-item:hover {
  border-color: #cbd5e1;
  background: #f8fafc;
}

.task-item.active {
  border-color: #bfdbfe;
  border-left-color: #2563eb;
  background: #eff6ff;
}

.task-item-top,
.task-item-mid,
.task-item-bottom {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.task-id-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

.task-id {
  font-size: 13.5px;
  font-weight: 600;
  color: #111827;
}

.task-duration {
  font-size: 12px;
  color: #6b7280;
}

.task-item-mid {
  margin: 8px 0 6px;
}

.rate-text {
  font-size: 12px;
  color: #374151;
  min-width: 34px;
  text-align: right;
}

.task-item-bottom {
  font-size: 11.5px;
  color: #6b7280;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 16px;
}

.metric-box {
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #f9fafb;
}

.metric-box.success .metric-value {
  color: #16a34a;
}

.metric-box.danger .metric-value {
  color: #dc2626;
}

.metric-label {
  font-size: 12px;
  color: #6b7280;
}

.metric-value {
  font-size: 20px;
  font-weight: 600;
  color: #111827;
  margin-top: 4px;
}

.metric-value small {
  font-size: 12px;
  font-weight: 400;
  color: #6b7280;
}

.log-header {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-right: 12px;
}

.log-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.log-case-name {
  font-weight: 500;
  color: #111827;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.muted {
  color: #9ca3af;
  font-size: 12px;
}

.log-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 6px 4px;
}

.section-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.section-label {
  font-size: 12.5px;
  font-weight: 600;
  color: #374151;
  margin-bottom: 4px;
}

.var-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.diag-container {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.diag-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: 10px;
  border-bottom: 1px solid #e5e7eb;
}

.diag-tags,
.diag-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.markdown-body {
  min-height: 240px;
  line-height: 1.7;
  font-size: 14px;
  color: #1f2937;
}

.markdown-body :deep(h3) {
  margin: 18px 0 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid #e5e7eb;
  color: #111827;
  font-size: 15.5px;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 20px;
}

.markdown-body :deep(code) {
  background: #f3f4f6;
  padding: 2px 5px;
  border-radius: 4px;
  font-size: 12.5px;
}

.markdown-body :deep(pre) {
  background: #111827;
  color: #e5e7eb;
  padding: 12px;
  border-radius: 6px;
  overflow-x: auto;
}

.markdown-body :deep(pre code) {
  background: transparent;
  color: inherit;
  padding: 0;
}
</style>
