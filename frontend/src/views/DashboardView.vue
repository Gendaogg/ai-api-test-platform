<template>
  <el-empty v-if="!projectState.currentProjectId" description="当前暂无项目，可一键初始化内置靶场演示空间快速体验全链路">
    <div style="display: flex; gap: 10px; justify-content: center">
      <el-button
        type="primary"
        :loading="initializingDemo"
        :disabled="isReadOnlyViewer"
        @click="initDemoProject"
      >
        一键初始化靶场演示项目
      </el-button>
      <el-button @click="router.push('/projects')">去项目与环境管理</el-button>
    </div>
  </el-empty>

  <div v-else v-loading="loading" class="dashboard-stack">
    <div class="dashboard-toolbar">
      <div class="toolbar-title">
        <span>质量效能概览</span>
        <span class="muted">（接口自动化覆盖率 · 通过率趋势 · 慢接口 P95 排行）</span>
      </div>
      <div class="toolbar-actions">
        <el-radio-group v-model="days" size="small" @change="fetchDashboard">
          <el-radio-button :value="7">近 7 天</el-radio-button>
          <el-radio-button :value="14">近 14 天</el-radio-button>
          <el-radio-button :value="30">近 30 天</el-radio-button>
        </el-radio-group>
        <el-button size="small" :icon="Refresh" @click="fetchDashboard">刷新</el-button>
      </div>
    </div>

    <template v-if="dashboard">
      <!-- KPI 卡片行 -->
      <div class="kpi-grid">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">接口自动化覆盖率</div>
          <div class="kpi-value">{{ dashboard.overview.endpoint_coverage_rate }}%</div>
          <div class="kpi-sub">
            已覆盖 {{ dashboard.overview.covered_endpoints }} / {{ dashboard.overview.total_endpoints }} 个接口
            （安全用例覆盖 {{ dashboard.overview.security_covered_endpoints }} 个）
          </div>
        </el-card>

        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">近 {{ days }} 天综合通过率</div>
          <div
            class="kpi-value"
            :class="dashboard.overview.overall_pass_rate >= 90 ? 'text-ok' : 'text-warn'"
          >
            {{ dashboard.overview.overall_pass_rate }}%
          </div>
          <div class="kpi-sub">共执行 {{ dashboard.overview.recent_tasks_count }} 次回归任务</div>
        </el-card>

        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">测试用例资产（AI 占比）</div>
          <div class="kpi-value">
            {{ dashboard.overview.total_cases }}
            <small>({{ dashboard.overview.ai_case_ratio }}% AI)</small>
          </div>
          <div class="kpi-sub">
            功能 {{ dashboard.overview.category_counts.functional || 0 }} · 边界
            {{ dashboard.overview.category_counts.boundary || 0 }} · 安全
            {{ dashboard.overview.category_counts.security || 0 }}
          </div>
        </el-card>

        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">近期接口平均响应耗时</div>
          <div class="kpi-value">
            {{ dashboard.overview.avg_response_time_ms }} <small>ms</small>
          </div>
          <div class="kpi-sub">基于近期执行明细实时聚合统计</div>
        </el-card>
      </div>

      <!-- 每日通过率与执行量趋势 -->
      <el-card shadow="never" class="page-card">
        <template #header>
          <span class="card-title">近 {{ days }} 天回归通过率与执行量趋势</span>
        </template>
        <el-empty
          v-if="!dashboard.daily_trend.length"
          :image-size="56"
          description="统计窗口内暂无执行记录，去「用例编排」跑一次回归吧"
        />
        <div v-else class="trend-chart">
          <div
            v-for="pt in dashboard.daily_trend"
            :key="pt.date"
            class="trend-col"
            :title="`${pt.date}：通过 ${pt.passed_count} / 失败 ${pt.failed_count}（通过率 ${pt.pass_rate}%，均耗 ${pt.avg_duration_ms}ms）`"
          >
            <div class="trend-rate">{{ pt.pass_rate }}%</div>
            <div class="trend-bar-track">
              <div
                class="trend-bar-fill"
                :class="pt.pass_rate >= 90 ? 'bar-ok' : pt.pass_rate >= 60 ? 'bar-warn' : 'bar-err'"
                :style="{ height: `${Math.max(6, pt.pass_rate)}%` }"
              />
            </div>
            <div class="trend-date">{{ pt.date.slice(5) }}</div>
            <div class="trend-runs">{{ pt.task_count }}次</div>
          </div>
        </div>
      </el-card>

      <!-- 下半区：慢接口 P95 排行 & 未覆盖接口清单 -->
      <el-row :gutter="16">
        <el-col :xs="24" :lg="14">
          <el-card shadow="never" class="page-card">
            <template #header>
              <span class="card-title">慢接口 P95 耗时排行（Top 8）</span>
            </template>
            <el-table
              :data="dashboard.slow_endpoints"
              size="small"
              border
              empty-text="暂无接口耗时统计数据"
            >
              <el-table-column prop="method" label="方法" width="72" align="center">
                <template #default="{ row }">
                  <el-tag size="small" effect="light">{{ row.method }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="path" label="接口路径" min-width="180" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="mono-text">{{ row.path }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="sample_count" label="样本" width="60" align="center" />
              <el-table-column prop="avg_ms" label="均值(ms)" width="82" align="right" />
              <el-table-column prop="p95_ms" label="P95(ms)" width="82" align="right">
                <template #default="{ row }">
                  <strong :class="row.p95_ms >= 500 ? 'text-warn' : ''">{{ row.p95_ms }}</strong>
                </template>
              </el-table-column>
              <el-table-column prop="fail_rate" label="失败率" width="76" align="right">
                <template #default="{ row }">{{ row.fail_rate }}%</template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-col>

        <el-col :xs="24" :lg="10">
          <el-card shadow="never" class="page-card">
            <template #header>
              <div class="card-head-row">
                <span class="card-title">
                  待补充用例接口 ({{ dashboard.uncovered_endpoints.length }})
                </span>
                <el-button
                  v-if="dashboard.uncovered_endpoints.length"
                  type="primary"
                  link
                  size="small"
                  @click="router.push('/endpoints')"
                >
                  去接口管理生成 AI 用例 →
                </el-button>
              </div>
            </template>
            <el-table
              :data="dashboard.uncovered_endpoints"
              size="small"
              border
              max-height="300"
              empty-text="全部接口均已覆盖自动化用例！"
            >
              <el-table-column prop="method" label="方法" width="72" align="center">
                <template #default="{ row }">
                  <el-tag size="small" effect="plain">{{ row.method }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="path" label="路径" min-width="150" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="mono-text">{{ row.path }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="name" label="名称" min-width="110" show-overflow-tooltip />
              <el-table-column label="快捷操作" width="88" align="right">
                <template #default="{ row }">
                  <el-button
                    type="primary"
                    link
                    size="small"
                    :disabled="isReadOnlyViewer"
                    @click="router.push({ path: '/endpoints', query: { aiEndpointId: String(row.endpoint_id) } })"
                  >
                    AI 生成
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-col>
      </el-row>
    </template>
  </div>
</template>

<script setup>
import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { dashboardApi, projectsApi } from '../api'
import {
  isReadOnlyViewer,
  loadProjects,
  projectState,
  setCurrentProjectId,
} from '../stores/projectState'

const router = useRouter()
const days = ref(14)
const loading = ref(false)
const initializingDemo = ref(false)
const dashboard = ref(null)

async function initDemoProject() {
  initializingDemo.value = true
  try {
    const res = await projectsApi.initDemo()
    setCurrentProjectId(res.project.id)
    await loadProjects()
    ElMessage.success(res.message)
  } finally {
    initializingDemo.value = false
  }
}

async function fetchDashboard() {
  if (!projectState.currentProjectId) {
    dashboard.value = null
    return
  }
  loading.value = true
  try {
    dashboard.value = await dashboardApi.get(projectState.currentProjectId, days.value)
  } finally {
    loading.value = false
  }
}

watch(() => projectState.currentProjectId, fetchDashboard, { immediate: true })
</script>

<style scoped>
.dashboard-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.dashboard-toolbar,
.toolbar-actions,
.card-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.toolbar-title {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.muted {
  font-weight: 400;
  font-size: 12.5px;
  color: #6b7280;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.kpi-card {
  border-radius: 8px;
}

.kpi-label {
  font-size: 12.5px;
  color: #6b7280;
}

.kpi-value {
  font-size: 26px;
  font-weight: 700;
  color: #111827;
  margin: 6px 0 4px;
}

.kpi-value small {
  font-size: 13px;
  font-weight: 500;
  color: #6b7280;
}

.kpi-sub {
  font-size: 12px;
  color: #6b7280;
}

.text-ok {
  color: #16a34a;
}

.text-warn {
  color: #dc2626;
}

.card-title {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.trend-chart {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  height: 170px;
  padding: 8px 6px 0;
  overflow-x: auto;
}

.trend-col {
  min-width: 48px;
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.trend-rate {
  font-size: 11px;
  color: #374151;
}

.trend-bar-track {
  width: 24px;
  height: 105px;
  background: #f3f4f6;
  border-radius: 4px;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
}

.trend-bar-fill {
  width: 100%;
  border-radius: 4px 4px 0 0;
  transition: height 0.25s ease;
}

.bar-ok {
  background: #22c55e;
}

.bar-warn {
  background: #f59e0b;
}

.bar-err {
  background: #ef4444;
}

.trend-date {
  font-size: 11.5px;
  color: #4b5563;
}

.trend-runs {
  font-size: 11px;
  color: #9ca3af;
}
</style>
