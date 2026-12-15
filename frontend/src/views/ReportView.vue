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
            <div class="detail-header-actions">
              <el-button
                size="small"
                plain
                :disabled="tasks.length < 2"
                @click="openDiffDrawer"
              >
                报告对比
              </el-button>
              <el-button size="small" :icon="Refresh" :loading="listLoading" @click="fetchTaskList(false)">
                刷新
              </el-button>
            </div>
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
                  {{ triggerSourceLabel(item.trigger_source) }}
                </el-tag>
                <el-tag v-if="item.env_name" type="info" effect="plain" size="small">
                  {{ item.env_name }}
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
              <el-tag v-if="activeTask?.env_name" type="info" effect="plain" size="small">
                环境：{{ activeTask.env_name }}
              </el-tag>
              <span v-if="isPolling" class="polling-tip">自动刷新进度中...</span>
            </div>

            <div v-if="activeTask" class="detail-header-actions">
              <el-radio-group v-model="logStatusFilter" size="small">
                <el-radio-button value="all">全部 ({{ activeTask.logs?.length || 0 }})</el-radio-button>
                <el-radio-button value="failed">失败 ({{ activeTask.failed_count }})</el-radio-button>
                <el-radio-button value="passed">通过 ({{ activeTask.passed_count }})</el-radio-button>
              </el-radio-group>
              <el-button
                v-if="activeTask.failed_count > 0"
                type="primary"
                plain
                size="small"
                :icon="VideoPlay"
                :loading="rerunning"
                :disabled="activeTask.status === 'pending' || activeTask.status === 'running' || isReadOnlyViewer"
                @click="rerunActiveTask(true)"
              >
                仅重跑失败
              </el-button>
              <el-button
                size="small"
                plain
                :icon="Refresh"
                :loading="rerunning"
                :disabled="activeTask.status === 'pending' || activeTask.status === 'running' || isReadOnlyViewer"
                @click="rerunActiveTask(false)"
              >
                重跑全部
              </el-button>
              <el-button
                v-if="activeTask.failed_count > 0"
                type="warning"
                plain
                size="small"
                :icon="MagicStick"
                :disabled="activeTask.status === 'pending' || activeTask.status === 'running'"
                @click="openTaskSummaryDrawer(false)"
              >
                {{ activeTask.ai_summary ? '查看 AI 聚类总结' : 'AI 聚类总结' }}
              </el-button>
              <el-button
                size="small"
                :icon="Download"
                :loading="exportingJunit"
                :disabled="activeTask.status === 'pending' || activeTask.status === 'running'"
                @click="exportJunitXml"
              >
                导出 JUnit XML
              </el-button>
              <el-popconfirm
                title="确认删除该历史测试报告及其明细？"
                @confirm="deleteActiveTask"
              >
                <template #reference>
                  <el-button
                    type="danger"
                    plain
                    size="small"
                    :icon="Delete"
                    :disabled="activeTask.status === 'running' || isReadOnlyViewer"
                  >
                    删除
                  </el-button>
                </template>
              </el-popconfirm>
            </div>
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
                    <div class="log-header-right">
                      <el-button
                        size="small"
                        plain
                        :icon="Edit"
                        @click.stop="jumpEditCase(log)"
                      >
                        编辑用例
                      </el-button>
                      <el-button
                        size="small"
                        plain
                        :icon="CopyDocument"
                        @click.stop="copyCurl(log)"
                      >
                        复制 cURL
                      </el-button>
                      <el-button
                        v-if="log.status !== 'passed'"
                        type="warning"
                        size="small"
                        plain
                        :icon="Tools"
                        :disabled="isReadOnlyViewer"
                        @click.stop="openHealDrawer(log)"
                      >
                        AI 自愈
                      </el-button>
                      <el-button
                        v-if="log.status !== 'passed'"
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
                      <div class="section-label-row">
                        <span class="section-label">实际请求快照（变量已渲染·已脱敏）</span>
                        <el-button
                          type="primary"
                          link
                          size="small"
                          :icon="CopyDocument"
                          @click="copyCurl(log)"
                        >
                          复制 cURL
                        </el-button>
                      </div>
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
            plain
            :icon="Refresh"
            :loading="refreshingModels"
            title="从当前 LLM_BASE_URL 重新拉取可用模型列表"
            @click="refreshAiModels"
          />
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

  <!-- 7.4 任务级失败聚类与 AI 根因总结抽屉 -->
  <el-drawer
    v-model="summaryDrawerVisible"
    :title="`AI 任务失败聚类总结 — Task #${activeTask?.id || ''}`"
    size="54%"
  >
    <div class="diag-container">
      <div class="diag-toolbar">
        <div class="diag-tags">
          <el-tag v-if="summaryResult?.cascade_suspected" type="danger" effect="light" size="small">
            疑似级联失败
          </el-tag>
          <el-tag
            v-if="summaryResult"
            :type="summaryResult.cached ? 'success' : 'primary'"
            effect="plain"
            size="small"
          >
            {{ summaryResult.cached ? '缓存命中' : `实时分析 (${summaryResult.model})` }}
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
            plain
            :icon="Refresh"
            :loading="refreshingModels"
            title="从当前 LLM_BASE_URL 重新拉取可用模型列表"
            @click="refreshAiModels"
          />
          <el-button
            size="small"
            :icon="Refresh"
            :loading="summaryLoading"
            @click="openTaskSummaryDrawer(true)"
          >
            重新汇总
          </el-button>
        </div>
      </div>

      <el-table
        v-if="summaryResult?.clusters?.length"
        :data="summaryResult.clusters"
        size="small"
        border
      >
        <el-table-column prop="label" label="失败聚类分组" min-width="180" />
        <el-table-column prop="count" label="条数" width="68" align="center" />
        <el-table-column label="代表用例" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">{{ (row.case_names || []).join('、') }}</template>
        </el-table-column>
      </el-table>

      <div
        v-loading="summaryLoading"
        element-loading-text="正在聚类失败日志并生成任务级根因总结..."
        class="markdown-body"
        v-html="renderedSummaryHtml"
      />
    </div>
  </el-drawer>

  <!-- 7.4 AI 用例自愈补丁预览与一键应用抽屉 -->
  <el-drawer
    v-model="healDrawerVisible"
    :title="`AI 用例自愈建议 — ${healTargetLog?.case_name || ''}`"
    size="56%"
    destroy-on-close
  >
    <div v-loading="healLoading" element-loading-text="正在评估失败根因并生成强校验修复补丁..." class="diag-container">
      <template v-if="healResult">
        <el-alert
          :type="healResult.patch.can_auto_heal ? 'success' : 'warning'"
          show-icon
          :closable="false"
          :title="
            healResult.patch.can_auto_heal
              ? `建议自愈修复（模型 ${healResult.model} · 尝试 ${healResult.attempts} 次）`
              : '判定为服务端/真实业务缺陷，禁止通过篡改用例掩盖 Bug'
          "
          :description="healResult.patch.reason"
        />

        <template v-if="healResult.patch.can_auto_heal">
          <div v-for="diffItem in healPatchDiffList" :key="diffItem.field" class="section-block">
            <div class="section-label">变更字段：{{ diffItem.label }}</div>
            <el-row :gutter="10">
              <el-col :span="12">
                <div class="muted" style="margin-bottom: 4px">当前用例配置</div>
                <pre class="code-block">{{ JSON.stringify(diffItem.before, null, 2) }}</pre>
              </el-col>
              <el-col :span="12">
                <div class="muted" style="margin-bottom: 4px">AI 建议补丁</div>
                <pre class="code-block">{{ JSON.stringify(diffItem.after, null, 2) }}</pre>
              </el-col>
            </el-row>
          </div>
        </template>
      </template>
    </div>

    <template #footer>
      <div class="diag-actions" style="justify-content: flex-end">
        <el-button @click="healDrawerVisible = false">关闭</el-button>
        <el-button
          v-if="healResult?.patch?.can_auto_heal"
          plain
          type="primary"
          :loading="applyingHeal"
          :disabled="isReadOnlyViewer"
          @click="applyHealPatch(false)"
        >
          仅应用补丁
        </el-button>
        <el-button
          v-if="healResult?.patch?.can_auto_heal"
          type="primary"
          :loading="applyingHeal"
          :disabled="isReadOnlyViewer"
          @click="applyHealPatch(true)"
        >
          应用并重跑失败用例
        </el-button>
      </div>
    </template>
  </el-drawer>

  <!-- 8.2 历史测试报告 Diff 对比抽屉 -->
  <el-drawer v-model="diffDrawerVisible" title="历史测试报告 Diff 对比" size="60%" destroy-on-close>
    <div class="diag-container">
      <div class="diag-toolbar">
        <div class="diag-actions" style="flex-wrap: wrap">
          <span class="muted">基线（旧）</span>
          <el-select v-model="diffBaseTaskId" size="small" style="width: 170px">
            <el-option
              v-for="t in tasks"
              :key="`b-${t.id}`"
              :label="`Task #${t.id} (${calcPassRate(t)}%)`"
              :value="t.id"
            />
          </el-select>
          <span class="muted">对比（新）</span>
          <el-select v-model="diffTargetTaskId" size="small" style="width: 170px">
            <el-option
              v-for="t in tasks"
              :key="`t-${t.id}`"
              :label="`Task #${t.id} (${calcPassRate(t)}%)`"
              :value="t.id"
            />
          </el-select>
          <el-button
            type="primary"
            size="small"
            :loading="diffLoading"
            :disabled="!diffBaseTaskId || !diffTargetTaskId || diffBaseTaskId === diffTargetTaskId"
            @click="runTaskDiff"
          >
            开始对比
          </el-button>
        </div>
      </div>

      <div v-loading="diffLoading" class="diag-container">
        <template v-if="diffResult">
          <div class="metric-grid">
            <div class="metric-box">
              <div class="metric-label">通过率变化</div>
              <div class="metric-value">
                {{ diffResult.summary.pass_rate_delta >= 0 ? '+' : '' }}{{ diffResult.summary.pass_rate_delta }}%
              </div>
            </div>
            <div class="metric-box danger">
              <div class="metric-label">新增失败（退化）</div>
              <div class="metric-value">{{ diffResult.summary.new_failure_count }}</div>
            </div>
            <div class="metric-box success">
              <div class="metric-label">本次已修复</div>
              <div class="metric-value">{{ diffResult.summary.fixed_count }}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">耗时劣化</div>
              <div class="metric-value">{{ diffResult.summary.latency_regression_count }}</div>
            </div>
          </div>

          <div v-if="diffResult.new_failures.length" class="section-block">
            <div class="section-label">新增回归失败（重点排查）</div>
            <el-table :data="diffResult.new_failures" size="small" border>
              <el-table-column prop="case_name" label="用例名称" min-width="180" />
              <el-table-column prop="base_status" label="基线状态" width="95" align="center" />
              <el-table-column prop="target_status" label="新状态" width="95" align="center">
                <template #default="{ row }">
                  <el-tag type="danger" size="small">{{ row.target_status }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="target_response_status" label="HTTP" width="76" align="center" />
            </el-table>
          </div>

          <div v-if="diffResult.fixed_cases.length" class="section-block">
            <div class="section-label">本次已修复用例</div>
            <el-table :data="diffResult.fixed_cases" size="small" border>
              <el-table-column prop="case_name" label="用例名称" min-width="180" />
              <el-table-column prop="base_status" label="原状态" width="95" align="center" />
              <el-table-column prop="target_status" label="新状态" width="95" align="center">
                <template #default="{ row }">
                  <el-tag type="success" size="small">{{ row.target_status }}</el-tag>
                </template>
              </el-table-column>
            </el-table>
          </div>

          <div v-if="diffResult.latency_regressions.length" class="section-block">
            <div class="section-label">响应耗时劣化（增幅 ≥ 50% 且 ≥ +100ms）</div>
            <el-table :data="diffResult.latency_regressions" size="small" border>
              <el-table-column prop="case_name" label="用例名称" min-width="180" />
              <el-table-column prop="base_time_ms" label="基线(ms)" width="90" align="right" />
              <el-table-column prop="target_time_ms" label="本次(ms)" width="90" align="right" />
              <el-table-column label="增量" width="90" align="right">
                <template #default="{ row }">
                  <strong style="color: #dc2626">+{{ row.time_delta_ms }} ms</strong>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </template>
      </div>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  CopyDocument,
  Delete,
  Download,
  Edit,
  MagicStick,
  Refresh,
  Tools,
  VideoPlay,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { marked } from 'marked'
import { aiApi, tasksApi } from '../api'
import { isReadOnlyViewer, projectState } from '../stores/projectState'

const route = useRoute()
const router = useRouter()

const tasks = ref([])
const listLoading = ref(false)
const taskPage = ref(1)
const taskPageSize = ref(8)

const activeTask = ref(null)
const detailLoading = ref(false)
const rerunning = ref(false)
const exportingJunit = ref(false)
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
const refreshingModels = ref(false)
const selectedDiagModel = ref('')

// 7.4 任务级聚类总结与自愈补丁状态
const summaryDrawerVisible = ref(false)
const summaryLoading = ref(false)
const summaryResult = ref(null)

const healDrawerVisible = ref(false)
const healTargetLog = ref(null)
const healLoading = ref(false)
const healResult = ref(null)
const applyingHeal = ref(false)

// 8.2 历史报告 Diff 状态
const diffDrawerVisible = ref(false)
const diffBaseTaskId = ref(null)
const diffTargetTaskId = ref(null)
const diffLoading = ref(false)
const diffResult = ref(null)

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

function triggerSourceLabel(source) {
  const map = {
    manual: '手动执行',
    webhook: 'Webhook',
    suite: '套件并发',
    schedule: '定时巡检',
    rerun: '报告重跑',
  }
  return map[source] || source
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

function shellSingleQuote(value) {
  return `'${String(value).replace(/'/g, "'\\''")}'`
}

function buildCurlFromSnapshot(snapshot) {
  if (!snapshot || !snapshot.url) return ''
  const method = String(snapshot.method || 'GET').toUpperCase()
  let fullUrl = String(snapshot.url)

  const params = snapshot.params
  if (params && typeof params === 'object' && Object.keys(params).length > 0) {
    try {
      const urlObj = new URL(fullUrl)
      for (const [k, v] of Object.entries(params)) {
        if (v === null || v === undefined) continue
        if (Array.isArray(v)) {
          v.forEach((item) => urlObj.searchParams.append(k, String(item)))
        } else {
          urlObj.searchParams.append(k, String(v))
        }
      }
      fullUrl = urlObj.toString()
    } catch {
      const qs = new URLSearchParams()
      for (const [k, v] of Object.entries(params)) {
        if (v !== null && v !== undefined) qs.append(k, String(v))
      }
      const queryStr = qs.toString()
      if (queryStr) fullUrl += (fullUrl.includes('?') ? '&' : '?') + queryStr
    }
  }

  const lines = [`curl -X ${shellSingleQuote(method)} ${shellSingleQuote(fullUrl)}`]
  const headers = snapshot.headers && typeof snapshot.headers === 'object' ? snapshot.headers : {}
  let hasContentType = false
  for (const [key, val] of Object.entries(headers)) {
    if (val === null || val === undefined) continue
    if (key.toLowerCase() === 'content-type') hasContentType = true
    lines.push(`  -H ${shellSingleQuote(`${key}: ${val}`)}`)
  }

  if (snapshot.body !== null && snapshot.body !== undefined) {
    const btype = String(snapshot.body_type || 'json').toLowerCase()
    if (btype === 'form' && typeof snapshot.body === 'object' && !Array.isArray(snapshot.body)) {
      if (!hasContentType) {
        lines.push("  -H 'Content-Type: application/x-www-form-urlencoded'")
      }
      for (const [fk, fv] of Object.entries(snapshot.body)) {
        lines.push(`  --data-urlencode ${shellSingleQuote(`${fk}=${fv ?? ''}`)}`)
      }
    } else if (btype === 'multipart' && typeof snapshot.body === 'object' && !Array.isArray(snapshot.body)) {
      for (const [fk, fv] of Object.entries(snapshot.body)) {
        if (fv && typeof fv === 'object' && fv.filename) {
          lines.push(`  -F ${shellSingleQuote(`${fk}=@${fv.filename}`)}`)
        } else {
          lines.push(`  -F ${shellSingleQuote(`${fk}=${fv ?? ''}`)}`)
        }
      }
    } else {
      const isJsonObj = typeof snapshot.body === 'object'
      const bodyStr = isJsonObj ? JSON.stringify(snapshot.body) : String(snapshot.body)
      if (isJsonObj && !hasContentType && btype === 'json') {
        lines.push("  -H 'Content-Type: application/json'")
      }
      lines.push(`  --data-raw ${shellSingleQuote(bodyStr)}`)
    }
  }

  return lines.join(' \\\n')
}

async function copyTextToClipboard(text) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text)
    return
  }
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.style.position = 'fixed'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  textarea.select()
  const ok = document.execCommand('copy')
  document.body.removeChild(textarea)
  if (!ok) throw new Error('Clipboard copy failed')
}

async function copyCurl(log) {
  const cmd = buildCurlFromSnapshot(log?.request_snapshot)
  if (!cmd) {
    ElMessage.warning('该记录缺少有效请求快照，无法生成 cURL')
    return
  }
  try {
    await copyTextToClipboard(cmd)
    ElMessage.success('已复制脱敏 cURL 命令到剪贴板')
  } catch {
    ElMessage.error('复制失败，请检查浏览器剪贴板权限')
  }
}

async function exportJunitXml() {
  if (!activeTask.value?.id) return
  exportingJunit.value = true
  try {
    const xmlText = await tasksApi.exportJunitXml(activeTask.value.id)
    const blob = new Blob([xmlText], { type: 'application/xml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `task-${activeTask.value.id}-junit.xml`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success(`已导出 task-${activeTask.value.id}-junit.xml`)
  } finally {
    exportingJunit.value = false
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

const renderedSummaryHtml = computed(() => {
  if (!summaryResult.value?.summary) return ''
  return marked.parse(escapeRawHtml(summaryResult.value.summary))
})

const healPatchDiffList = computed(() => {
  if (!healResult.value?.patch) return []
  const patch = healResult.value.patch
  const cur = healResult.value.current_case || {}
  const mapping = [
    ['patched_request_headers', 'request_headers', 'Headers'],
    ['patched_request_params', 'request_params', 'Query Params'],
    ['patched_request_body', 'request_body', 'JSON Body'],
    ['patched_extractors', 'extractors', '提取规则 (extractors)'],
    ['patched_assertions', 'assertions', '断言规则 (assertions)'],
  ]
  return mapping
    .filter(([patchKey]) => patch[patchKey] !== null && patch[patchKey] !== undefined)
    .map(([patchKey, curKey, label]) => ({
      field: curKey,
      label,
      before: cur[curKey],
      after: patch[patchKey],
    }))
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

async function ensureAiConfigLoaded() {
  if (aiConfig.value) return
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

async function refreshAiModels() {
  refreshingModels.value = true
  try {
    const cfg = await aiApi.getConfig(true)
    aiConfig.value = cfg
    if (!selectedDiagModel.value) {
      selectedDiagModel.value = cfg.default_model
    }
    if (cfg.models_source === 'remote') {
      ElMessage.success(`已拉取 ${cfg.available_models.length} 个可用模型`)
    } else if (cfg.models_fetch_error) {
      ElMessage.warning(cfg.models_fetch_error)
    } else {
      ElMessage.info('未配置有效 API Key，已使用本地模型列表')
    }
  } finally {
    refreshingModels.value = false
  }
}

async function openTaskSummaryDrawer(forceRefresh = false) {
  if (!activeTask.value?.id) return
  summaryDrawerVisible.value = true
  summaryLoading.value = true
  if (forceRefresh) {
    summaryResult.value = null
  }
  await ensureAiConfigLoaded()
  try {
    const res = await tasksApi.aiSummary(activeTask.value.id, {
      force_refresh: forceRefresh,
      model: selectedDiagModel.value.trim() || null,
    })
    summaryResult.value = res
    activeTask.value.ai_summary = res.summary
  } finally {
    summaryLoading.value = false
  }
}

async function openHealDrawer(log) {
  healTargetLog.value = log
  healResult.value = null
  healDrawerVisible.value = true
  healLoading.value = true
  await ensureAiConfigLoaded()
  try {
    healResult.value = await tasksApi.aiHealLog(log.id, {
      model: selectedDiagModel.value.trim() || null,
    })
  } finally {
    healLoading.value = false
  }
}

async function applyHealPatch(rerunFailedAfter = false) {
  if (!healTargetLog.value?.id || !healResult.value?.patch?.can_auto_heal) return
  applyingHeal.value = true
  try {
    const res = await tasksApi.applyHealLog(healTargetLog.value.id, {
      patch: healResult.value.patch,
    })
    ElMessage.success(res.message || '自愈补丁已应用')
    healDrawerVisible.value = false
    if (rerunFailedAfter && activeTask.value?.id) {
      await rerunActiveTask(true)
    }
  } finally {
    applyingHeal.value = false
  }
}

function jumpEditCase(log) {
  if (!log?.case_id) return
  router.push({ path: '/cases', query: { editCaseId: String(log.case_id) } })
}

async function rerunActiveTask(failedOnly = false) {
  if (!activeTask.value?.id) return
  rerunning.value = true
  try {
    const res = await tasksApi.rerun(activeTask.value.id, { failed_only: failedOnly })
    ElMessage.success(res.message || `已提交重跑任务 #${res.task_id}`)
    await fetchTaskList(false)
    await selectTask(res.task_id)
  } finally {
    rerunning.value = false
  }
}

async function deleteActiveTask() {
  if (!activeTask.value?.id) return
  const delId = activeTask.value.id
  await tasksApi.remove(delId)
  ElMessage.success(`已删除测试报告 #${delId}`)
  await fetchTaskList(true)
}

async function openDiffDrawer() {
  if (tasks.value.length < 2) return
  diffTargetTaskId.value = tasks.value[0].id
  diffBaseTaskId.value = tasks.value[1].id
  diffResult.value = null
  diffDrawerVisible.value = true
  await runTaskDiff()
}

async function runTaskDiff() {
  if (!diffBaseTaskId.value || !diffTargetTaskId.value) return
  diffLoading.value = true
  try {
    diffResult.value = await tasksApi.diff(diffBaseTaskId.value, diffTargetTaskId.value)
  } finally {
    diffLoading.value = false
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

.log-header-left,
.log-header-right,
.detail-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.log-header-left {
  min-width: 0;
}

.log-header-right {
  flex-shrink: 0;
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

.section-label-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}

.section-label-row .section-label {
  margin-bottom: 0;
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
