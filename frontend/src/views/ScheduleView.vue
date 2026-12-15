<template>
  <el-card shadow="never" class="page-card">
    <template #header>
      <div class="toolbar">
        <div class="toolbar-left">
          <span class="card-title">定时巡检与飞书/钉钉告警</span>
          <span class="muted">基于轻量 APScheduler，支持 Cron 定时触发全量回归或指定套件，失败自动推群机器人</span>
        </div>
        <div class="toolbar-right">
          <el-button :icon="Refresh" plain :loading="loading" @click="fetchData">刷新</el-button>
          <el-button
            type="primary"
            :icon="Plus"
            :disabled="!projectState.currentProjectId || !envs.length || isReadOnlyViewer"
            @click="openJobDialog()"
          >
            新建巡检任务
          </el-button>
        </div>
      </div>
    </template>

    <el-empty v-if="!projectState.currentProjectId" description="请先在顶部选择或创建一个项目" />

    <el-table
      v-else
      :data="jobs"
      v-loading="loading"
      border
      stripe
      empty-text="暂无定时巡检任务，点击右上角创建（支持每 30 分钟/每日定时巡检）"
    >
      <el-table-column prop="name" label="任务名称" min-width="160" show-overflow-tooltip />
      <el-table-column label="Cron 表达式" width="135">
        <template #default="{ row }">
          <span class="mono-text">{{ row.cron_expr }}</span>
        </template>
      </el-table-column>
      <el-table-column label="执行范围" min-width="145" show-overflow-tooltip>
        <template #default="{ row }">
          <el-tag size="small" effect="plain">
            {{ row.suite_id ? `套件: ${suiteName(row.suite_id)}` : '项目全量用例' }}
          </el-tag>
          <span class="muted" style="margin-left: 6px">{{ envName(row.env_id) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="告警通道" width="120" align="center">
        <template #default="{ row }">
          <el-tag :type="row.alert_channel === 'none' ? 'info' : 'warning'" size="small" effect="light">
            {{ channelLabel(row.alert_channel) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="76" align="center">
        <template #default="{ row }">
          <el-switch
            :model-value="row.enabled"
            :disabled="isReadOnlyViewer"
            @change="(val) => toggleEnabled(row, val)"
          />
        </template>
      </el-table-column>
      <el-table-column label="最近状态" width="165" align="center">
        <template #default="{ row }">
          <template v-if="row.last_status">
            <el-tag
              :type="row.last_status === 'passed' ? 'success' : 'danger'"
              size="small"
            >
              {{ row.last_status.toUpperCase() }}
            </el-tag>
            <el-button
              v-if="row.last_task_id"
              type="primary"
              link
              size="small"
              style="margin-left: 6px"
              @click="router.push({ path: '/reports', query: { taskId: String(row.last_task_id) } })"
            >
              报告 #{{ row.last_task_id }}
            </el-button>
          </template>
          <span v-else class="muted">尚未运行</span>
        </template>
      </el-table-column>
      <el-table-column label="下次运行" width="165">
        <template #default="{ row }">
          <span class="muted">{{ formatTime(row.next_run_at) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="235" align="right" fixed="right">
        <template #default="{ row }">
          <el-button type="primary" link size="small" :disabled="isReadOnlyViewer" @click="triggerNow(row)">立即巡检</el-button>
          <el-button
            v-if="row.alert_channel !== 'none'"
            type="warning"
            link
            size="small"
            :disabled="isReadOnlyViewer"
            @click="sendTestAlert(row)"
          >
            测试告警
          </el-button>
          <el-button type="primary" link size="small" :disabled="isReadOnlyViewer" @click="openJobDialog(row)">编辑</el-button>
          <el-popconfirm title="确认删除该定时巡检任务？" @confirm="removeJob(row.id)">
            <template #reference>
              <el-button type="danger" link size="small" :disabled="isReadOnlyViewer">删除</el-button>
            </template>
          </el-popconfirm>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="dialogVisible"
      :title="editingJobId ? '编辑定时巡检任务' : '新建定时巡检任务'"
      width="580px"
    >
      <el-form label-width="112px">
        <el-form-item label="任务名称" required>
          <el-input v-model="form.name" placeholder="例如：每日 9 点核心交易巡检" />
        </el-form-item>
        <el-form-item label="执行环境" required>
          <el-select v-model="form.env_id" style="width: 100%">
            <el-option
              v-for="env in envs"
              :key="env.id"
              :label="`${env.name} (${env.base_url})`"
              :value="env.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="执行套件">
          <el-select v-model="form.suite_id" clearable placeholder="留空表示运行项目全量用例" style="width: 100%">
            <el-option
              v-for="s in suites"
              :key="s.id"
              :label="`${s.name} (${s.case_count} 条用例)`"
              :value="s.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="Cron 表达式" required>
          <el-input v-model="form.cron_expr" placeholder="5 段标准 Cron，如 */30 * * * *" />
          <div class="cron-presets">
            <el-button size="small" text @click="form.cron_expr = '*/30 * * * *'">每 30 分钟</el-button>
            <el-button size="small" text @click="form.cron_expr = '0 */2 * * *'">每 2 小时</el-button>
            <el-button size="small" text @click="form.cron_expr = '0 9 * * *'">每日 09:00</el-button>
            <el-button size="small" text @click="form.cron_expr = '0 2 * * *'">每日 02:00</el-button>
          </div>
        </el-form-item>
        <el-form-item label="告警通道">
          <el-select v-model="form.alert_channel" style="width: 100%">
            <el-option label="不推送告警" value="none" />
            <el-option label="飞书群机器人 (Interactive 卡片)" value="feishu" />
            <el-option label="钉钉群机器人 (Markdown)" value="dingtalk" />
            <el-option label="通用 JSON Webhook" value="webhook" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.alert_channel !== 'none'" label="Webhook 地址" required>
          <el-input
            v-model="form.alert_webhook_url"
            placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
          />
        </el-form-item>
        <el-form-item v-if="form.alert_channel !== 'none'" label="触发告警条件">
          <el-switch
            v-model="form.alert_on_failure_only"
            active-text="仅失败/低于阈值时推送"
            inactive-text="每次执行均推送"
          />
        </el-form-item>
        <el-form-item v-if="form.alert_channel !== 'none'" label="通过率阈值(%)">
          <el-input-number v-model="form.pass_rate_threshold" :min="1" :max="100" />
        </el-form-item>
        <el-form-item label="立即启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveJob">保存</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup>
import { reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { envsApi, schedulesApi, suitesApi } from '../api'
import { isReadOnlyViewer, projectState } from '../stores/projectState'

const router = useRouter()

const loading = ref(false)
const saving = ref(false)
const jobs = ref([])
const envs = ref([])
const suites = ref([])

const dialogVisible = ref(false)
const editingJobId = ref(null)
const form = reactive({
  name: '',
  env_id: null,
  suite_id: null,
  cron_expr: '0 9 * * *',
  enabled: true,
  alert_channel: 'none',
  alert_webhook_url: '',
  alert_on_failure_only: true,
  pass_rate_threshold: 100,
})

function envName(envId) {
  return envs.value.find((e) => e.id === envId)?.name || `Env #${envId}`
}

function suiteName(suiteId) {
  return suites.value.find((s) => s.id === suiteId)?.name || `#${suiteId}`
}

function channelLabel(ch) {
  const map = { none: '关闭', feishu: '飞书', dingtalk: '钉钉', webhook: 'Webhook' }
  return map[ch] || ch
}

function formatTime(isoStr) {
  if (!isoStr) return '-'
  return String(isoStr).replace('T', ' ').slice(0, 19)
}

async function fetchData() {
  const pid = projectState.currentProjectId
  if (!pid) {
    jobs.value = []
    envs.value = []
    suites.value = []
    return
  }
  loading.value = true
  try {
    const [jobList, envList, suiteList] = await Promise.all([
      schedulesApi.list(pid),
      envsApi.list(pid),
      suitesApi.list(pid),
    ])
    jobs.value = jobList
    envs.value = envList
    suites.value = suiteList
  } finally {
    loading.value = false
  }
}

watch(() => projectState.currentProjectId, fetchData, { immediate: true })

function openJobDialog(row = null) {
  editingJobId.value = row ? row.id : null
  form.name = row ? row.name : ''
  form.env_id = row ? row.env_id : envs.value[0]?.id || null
  form.suite_id = row ? row.suite_id : null
  form.cron_expr = row ? row.cron_expr : '0 9 * * *'
  form.enabled = row ? row.enabled : true
  form.alert_channel = row ? row.alert_channel : 'none'
  form.alert_webhook_url = row ? row.alert_webhook_url || '' : ''
  form.alert_on_failure_only = row ? row.alert_on_failure_only : true
  form.pass_rate_threshold = row ? row.pass_rate_threshold : 100
  dialogVisible.value = true
}

async function saveJob() {
  if (!form.name.trim() || !form.env_id || !form.cron_expr.trim()) {
    ElMessage.warning('请填写任务名称、执行环境和 Cron 表达式')
    return
  }
  saving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      env_id: form.env_id,
      suite_id: form.suite_id || null,
      cron_expr: form.cron_expr.trim(),
      enabled: form.enabled,
      alert_channel: form.alert_channel,
      alert_webhook_url: form.alert_channel === 'none' ? null : form.alert_webhook_url.trim(),
      alert_on_failure_only: form.alert_on_failure_only,
      pass_rate_threshold: form.pass_rate_threshold,
    }
    if (editingJobId.value) {
      await schedulesApi.update(editingJobId.value, payload)
      ElMessage.success('巡检任务已更新并同步至调度器')
    } else {
      await schedulesApi.create(projectState.currentProjectId, payload)
      ElMessage.success('巡检任务已创建')
    }
    dialogVisible.value = false
    await fetchData()
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(row, enabled) {
  await schedulesApi.update(row.id, { enabled })
  ElMessage.success(enabled ? '已启用定时巡检' : '已暂停定时巡检')
  await fetchData()
}

async function triggerNow(row) {
  const res = await schedulesApi.trigger(row.id)
  ElMessage.success(res.message)
}

async function sendTestAlert(row) {
  const res = await schedulesApi.testAlert(row.id)
  if (res.sent) {
    ElMessage.success(`测试告警发送成功（HTTP ${res.status_code}）`)
  } else {
    ElMessage.warning(`测试告警未发送成功：${res.error || '请检查 Webhook 地址'}`)
  }
}

async function removeJob(jobId) {
  await schedulesApi.remove(jobId)
  ElMessage.success('已删除巡检任务')
  await fetchData()
}
</script>

<style scoped>
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.card-title {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.muted {
  font-size: 12px;
  color: #6b7280;
}

.cron-presets {
  display: flex;
  gap: 6px;
  margin-top: 4px;
  flex-wrap: wrap;
}
</style>
