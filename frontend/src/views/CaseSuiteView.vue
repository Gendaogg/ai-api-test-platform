<template>
  <el-card shadow="never" class="page-card">
    <template #header>
      <div class="toolbar">
        <div class="toolbar-left">
          <el-input
            v-model="keyword"
            placeholder="搜索用例名称或路径"
            clearable
            :prefix-icon="Search"
            style="width: 200px"
          />
          <el-select
            v-model="filterEndpointId"
            placeholder="按关联接口筛选"
            clearable
            filterable
            style="width: 240px"
            @change="fetchCases"
          >
            <el-option
              v-for="ep in endpoints"
              :key="ep.id"
              :label="`[${ep.method}] ${ep.path} (${ep.name})`"
              :value="ep.id"
            />
          </el-select>
          <el-select
            v-model="filterCategory"
            placeholder="全部分类"
            clearable
            style="width: 115px"
            @change="fetchCases"
          >
            <el-option label="正向功能" value="functional" />
            <el-option label="边界异常" value="boundary" />
            <el-option label="安全合规" value="security" />
          </el-select>
          <el-select
            v-model="selectedEnvId"
            placeholder="选择执行环境"
            style="width: 195px"
            :disabled="!envs.length"
          >
            <el-option
              v-for="env in envs"
              :key="env.id"
              :label="`${env.name} (${env.base_url})`"
              :value="env.id"
            />
          </el-select>
        </div>

        <div class="toolbar-right">
          <el-button
            :icon="Connection"
            :disabled="!projectState.currentProjectId || !cases.length"
            @click="openLineageDrawer()"
          >
            血缘检查
          </el-button>
          <el-button
            :icon="FolderOpened"
            :disabled="!projectState.currentProjectId"
            @click="openSuitesDrawer"
          >
            测试套件 ({{ suites.length }})
          </el-button>
          <el-button
            :icon="Plus"
            :disabled="!projectState.currentProjectId"
            @click="openCaseDrawer()"
          >
            新增用例
          </el-button>
          <el-popconfirm
            :title="`确认批量删除已勾选的 ${selectedCaseIds.length} 条用例？`"
            @confirm="batchDeleteSelected"
          >
            <template #reference>
              <el-button
                type="danger"
                plain
                :icon="Delete"
                :loading="batchDeleting"
                :disabled="!selectedCaseIds.length"
              >
                批量删除 ({{ selectedCaseIds.length }})
              </el-button>
            </template>
          </el-popconfirm>
          <el-button
            :icon="VideoPlay"
            :loading="running"
            :disabled="!selectedCaseIds.length || !selectedEnvId"
            @click="runCases(false)"
          >
            运行选中 ({{ selectedCaseIds.length }})
          </el-button>
          <el-button
            type="primary"
            :icon="VideoPlay"
            :loading="running"
            :disabled="!filteredCases.length || !selectedEnvId"
            @click="runCases(true)"
          >
            {{ hasActiveFilter ? `运行筛选 (${filteredCases.length})` : `运行全部 (${cases.length})` }}
          </el-button>
        </div>
      </div>
    </template>

    <el-empty v-if="!projectState.currentProjectId" description="请先在顶部选择或创建一个项目" />

    <template v-else>
      <el-table
        ref="caseTableRef"
        :data="pagedCases"
        row-key="id"
        v-loading="loading"
        border
        stripe
        empty-text="暂无用例，可去「接口管理」生成或点击右上角手动新增"
        @selection-change="handleSelectionChange"
      >
        <el-table-column type="selection" width="46" :reserve-selection="true" />
        <el-table-column prop="order_index" label="顺序" width="70" align="center" />
        <el-table-column label="用例名称" min-width="210" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tag
              v-if="row.is_ai_generated"
              type="info"
              effect="plain"
              size="small"
              style="margin-left: 6px"
            >
              AI
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="关联接口" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">
            <template v-if="endpointMap[row.endpoint_id]">
              <el-tag
                :type="methodTagType(endpointMap[row.endpoint_id].method)"
                size="small"
                effect="light"
                style="margin-right: 6px"
              >
                {{ endpointMap[row.endpoint_id].method }}
              </el-tag>
              <span class="mono-text">{{ endpointMap[row.endpoint_id].path }}</span>
            </template>
            <span v-else class="muted">接口 #{{ row.endpoint_id }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="category" label="分类" width="98" align="center">
          <template #default="{ row }">
            <el-tag :type="categoryTagType(row.category)" effect="plain" size="small">
              {{ categoryLabel(row.category) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="规则配置" width="126" align="center">
          <template #default="{ row }">
            <span class="rule-count">
              {{ (row.extractors || []).length }} 提取 / {{ (row.assertions || []).length }} 断言
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="118" align="right" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link size="small" @click="openCaseDrawer(row)">编辑</el-button>
            <el-popconfirm title="确认删除该测试用例？" @confirm="deleteCase(row.id)">
              <template #reference>
                <el-button type="danger" link size="small">删除</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination-bar">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :total="filteredCases.length"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next"
          background
        />
      </div>
    </template>

    <!-- 用例新增 / 编辑抽屉 -->
    <el-drawer
      v-model="drawerVisible"
      :title="editingCaseId ? '编辑测试用例' : '新增测试用例'"
      size="62%"
      destroy-on-close
    >
      <el-form :model="caseForm" label-width="96px">
        <el-row :gutter="14">
          <el-col :span="14">
            <el-form-item label="关联接口" required>
              <el-select v-model="caseForm.endpoint_id" placeholder="请选择接口" style="width: 100%">
                <el-option
                  v-for="ep in endpoints"
                  :key="ep.id"
                  :label="`[${ep.method}] ${ep.path} (${ep.name})`"
                  :value="ep.id"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="执行顺序">
              <el-input-number v-model="caseForm.order_index" :min="0" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-row :gutter="14">
          <el-col :span="14">
            <el-form-item label="用例名称" required>
              <el-input v-model="caseForm.name" placeholder="例如：登录并提取 Token" />
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="用例分类">
              <el-select v-model="caseForm.category" style="width: 100%">
                <el-option label="正向功能 (functional)" value="functional" />
                <el-option label="边界异常 (boundary)" value="boundary" />
                <el-option label="安全合规 (security)" value="security" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>

        <el-divider content-position="left">
          请求参数（支持 <span v-pre>{{token}}</span> 变量与
          <span v-pre>{{$random_email}} / {{$timestamp}} / {{$uuid_short}}</span> 动态函数）
        </el-divider>

        <el-form-item label="Headers">
          <el-input v-model="caseForm.headersText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="Query Params">
          <el-input v-model="caseForm.paramsText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="JSON Body">
          <el-input v-model="caseForm.bodyText" type="textarea" :rows="4" />
        </el-form-item>

        <el-divider content-position="left">变量提取规则（供下游用例使用）</el-divider>

        <div class="rule-section">
          <div v-for="(ext, idx) in caseForm.extractors" :key="idx" class="rule-row">
            <el-input v-model="ext.var_name" placeholder="变量名，如 token" style="width: 150px" />
            <el-select v-model="ext.source" style="width: 135px">
              <el-option label="body (JSONPath)" value="body" />
              <el-option label="header" value="header" />
              <el-option label="cookie" value="cookie" />
              <el-option label="status_code" value="status_code" />
            </el-select>
            <el-input
              v-model="ext.expression"
              placeholder="如 $.id / X-Trace-Id / SESSION_ID"
              :disabled="ext.source === 'status_code'"
            />
            <el-button type="danger" plain @click="caseForm.extractors.splice(idx, 1)">
              移除
            </el-button>
          </div>
          <div>
            <el-button plain size="small" :icon="Plus" @click="addExtractor">
              添加提取规则
            </el-button>
          </div>
        </div>

        <el-divider content-position="left">多维度断言规则</el-divider>

        <div class="rule-section">
          <div v-for="(rule, idx) in caseForm.assertions" :key="idx" class="rule-row">
            <el-select
              v-model="rule.type"
              style="width: 135px"
              @change="handleAssertionTypeChange(rule)"
            >
              <el-option label="status_code" value="status_code" />
              <el-option label="jsonpath" value="jsonpath" />
              <el-option label="header" value="header" />
              <el-option label="cookie" value="cookie" />
              <el-option label="json_schema" value="json_schema" />
              <el-option label="response_time" value="response_time" />
            </el-select>
            <el-input
              v-model="rule.expression"
              :placeholder="assertionExpressionPlaceholder(rule.type)"
              :disabled="!assertionNeedsExpression(rule.type)"
              style="width: 185px"
            />
            <el-select v-model="rule.operator" style="width: 120px">
              <el-option label="eq (==)" value="eq" />
              <el-option label="neq (!=)" value="neq" />
              <el-option label="contains" value="contains" />
              <el-option label="exists" value="exists" />
              <el-option label="in (枚举)" value="in" />
              <el-option label="regex (正则)" value="regex" />
              <el-option label="lt (<)" value="lt" />
              <el-option label="gt (>)" value="gt" />
              <el-option label="length_eq" value="length_eq" />
              <el-option label="length_gt" value="length_gt" />
              <el-option label="length_lt" value="length_lt" />
              <el-option label="schema (契约)" value="schema" />
            </el-select>
            <el-input
              v-model="rule.expectedText"
              :placeholder="assertionExpectedPlaceholder(rule)"
            />
            <el-button type="danger" plain @click="caseForm.assertions.splice(idx, 1)">
              移除
            </el-button>
          </div>
          <div>
            <el-button plain size="small" :icon="Plus" @click="addAssertion">
              添加断言规则
            </el-button>
          </div>
        </div>
      </el-form>

      <template #footer>
        <div class="drawer-footer">
          <el-button @click="drawerVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveCase">保存用例</el-button>
        </div>
      </template>
    </el-drawer>

    <!-- 7.2 变量血缘图谱与断链检查抽屉 -->
    <el-drawer
      v-model="lineageDrawerVisible"
      :title="lineageTargetSuite ? `变量血缘检查 — 套件「${lineageTargetSuite.name}」` : '变量血缘与断链检查'"
      size="58%"
      destroy-on-close
    >
      <div v-loading="lineageLoading" class="drawer-stack">
        <template v-if="lineageReport">
          <div class="lineage-summary-bar">
            <el-tag :type="lineageReport.issue_count ? 'danger' : 'success'" effect="light">
              {{ lineageReport.issue_count ? `发现 ${lineageReport.issue_count} 处断链/乱序风险` : '全部变量链路完整' }}
            </el-tag>
            <el-tag v-if="lineageReport.has_cycle" type="danger">检测到循环依赖</el-tag>
            <el-tag type="info" effect="plain">
              环境变量：{{ lineageReport.env_var_names.length ? lineageReport.env_var_names.join(', ') : '无' }}
            </el-tag>
            <el-button
              v-if="lineageReport.needs_reorder && !lineageReport.has_cycle"
              type="primary"
              size="small"
              :loading="applyingTopoOrder"
              @click="applyTopologicalOrder"
            >
              一键拓扑排序
            </el-button>
          </div>

          <div v-if="lineageReport.issues.length" class="lineage-issues">
            <el-alert
              v-for="(issue, idx) in lineageReport.issues"
              :key="idx"
              type="error"
              show-icon
              :closable="false"
              :title="issue.message"
            />
          </div>

          <el-divider content-position="left">变量生产 → 消费依赖边 ({{ lineageReport.edges.length }})</el-divider>
          <el-table
            :data="lineageReport.edges"
            size="small"
            border
            empty-text="当前用例集暂无跨步骤变量引用"
          >
            <el-table-column prop="var_name" label="变量名" width="130">
              <template #default="{ row }">
                <span class="mono-text">{{ row.var_name }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="from_label" label="来源（生产者）" min-width="150" show-overflow-tooltip />
            <el-table-column prop="to_case_name" label="目标（消费者）" min-width="150" show-overflow-tooltip />
            <el-table-column label="状态" width="100" align="center">
              <template #default="{ row }">
                <el-tag :type="row.status === 'ok' ? 'success' : 'danger'" size="small">
                  {{ row.status === 'ok' ? '正常' : '顺序倒置' }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>

          <el-divider content-position="left">建议执行顺序</el-divider>
          <el-table :data="lineageReport.suggested_order" size="small" border>
            <el-table-column prop="old_order_index" label="原顺序" width="82" align="center" />
            <el-table-column prop="suggested_order_index" label="建议顺序" width="90" align="center" />
            <el-table-column prop="case_name" label="用例名称" min-width="200" show-overflow-tooltip />
          </el-table>
        </template>
      </div>
    </el-drawer>

    <!-- 7.1 测试套件管理与并发执行抽屉 -->
    <el-drawer
      v-model="suitesDrawerVisible"
      title="测试套件（上下文隔离 · 并发执行）"
      size="64%"
      destroy-on-close
    >
      <div class="drawer-stack">
        <div class="suite-toolbar">
          <div class="suite-toolbar-left">
            <span class="muted">并发度</span>
            <el-input-number v-model="suiteConcurrency" :min="1" :max="8" size="small" style="width: 100px" />
            <el-button
              type="primary"
              size="small"
              :icon="VideoPlay"
              :loading="runningSuites"
              :disabled="!selectedSuiteIds.length || !selectedEnvId"
              @click="runSelectedSuites"
            >
              并发运行选中套件 ({{ selectedSuiteIds.length }})
            </el-button>
          </div>
          <el-button size="small" :icon="Plus" @click="openSuiteEditor()">新建套件</el-button>
        </div>

        <el-table
          :data="suites"
          row-key="id"
          v-loading="suitesLoading"
          border
          size="small"
          empty-text="暂无测试套件，可按角色/业务流创建多个隔离套件并发回归"
          @selection-change="(rows) => (selectedSuiteIds = rows.map((r) => r.id))"
        >
          <el-table-column type="selection" width="44" />
          <el-table-column prop="name" label="套件名称" min-width="150" show-overflow-tooltip />
          <el-table-column prop="case_count" label="用例数" width="76" align="center" />
          <el-table-column label="套件变量" min-width="140" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="mono-text">
                {{ Object.keys(row.variables || {}).length ? Object.keys(row.variables).join(', ') : '-' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="210" align="right">
            <template #default="{ row }">
              <el-button type="primary" link size="small" @click="openLineageDrawer(row)">血缘</el-button>
              <el-button type="primary" link size="small" @click="openSuiteEditor(row)">编辑</el-button>
              <el-popconfirm title="确认删除该套件（不会删除用例）？" @confirm="deleteSuite(row.id)">
                <template #reference>
                  <el-button type="danger" link size="small">删除</el-button>
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>

        <!-- 套件创建 / 编辑表单 -->
        <el-card v-if="suiteEditorVisible" shadow="never" class="suite-editor-card">
          <template #header>
            <div class="suite-toolbar">
              <strong>{{ editingSuiteId ? '编辑测试套件' : '新建测试套件' }}</strong>
              <el-button link size="small" @click="suiteEditorVisible = false">收起</el-button>
            </div>
          </template>
          <el-form label-width="92px" size="small">
            <el-form-item label="套件名称" required>
              <el-input v-model="suiteForm.name" placeholder="例如：管理员交易全链路 / 越权专项" />
            </el-form-item>
            <el-form-item label="套件说明">
              <el-input v-model="suiteForm.description" placeholder="可选，描述本套件覆盖的业务流" />
            </el-form-item>
            <el-form-item label="套件变量">
              <el-input
                v-model="suiteForm.variablesText"
                type="textarea"
                :rows="2"
                placeholder='JSON 对象，例如 {"username": "admin01"}，仅在当前套件上下文生效'
              />
            </el-form-item>
            <el-form-item label="包含用例" required>
              <el-select
                v-model="suiteForm.caseIds"
                multiple
                filterable
                placeholder="按执行顺序勾选套件内的用例"
                style="width: 100%"
              >
                <el-option
                  v-for="c in cases"
                  :key="c.id"
                  :label="`[#${c.order_index}] ${c.name}`"
                  :value="c.id"
                />
              </el-select>
            </el-form-item>
            <div class="drawer-footer">
              <el-button @click="suiteEditorVisible = false">取消</el-button>
              <el-button type="primary" :loading="savingSuite" @click="saveSuite">保存套件</el-button>
            </div>
          </el-form>
        </el-card>
      </div>
    </el-drawer>
  </el-card>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Connection, Delete, FolderOpened, Plus, Search, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { casesApi, endpointsApi, envsApi, suitesApi, tasksApi } from '../api'
import { projectState } from '../stores/projectState'

const router = useRouter()

const loading = ref(false)
const saving = ref(false)
const running = ref(false)
const batchDeleting = ref(false)

const cases = ref([])
const endpoints = ref([])
const envs = ref([])
const selectedEnvId = ref(null)
const filterEndpointId = ref(null)
const filterCategory = ref('')
const keyword = ref('')
const currentPage = ref(1)
const pageSize = ref(10)
const selectedCaseIds = ref([])
const caseTableRef = ref(null)

// 7.1 测试套件状态
const suites = ref([])
const suitesDrawerVisible = ref(false)
const suitesLoading = ref(false)
const selectedSuiteIds = ref([])
const suiteConcurrency = ref(3)
const runningSuites = ref(false)
const suiteEditorVisible = ref(false)
const editingSuiteId = ref(null)
const savingSuite = ref(false)
const suiteForm = reactive({
  name: '',
  description: '',
  variablesText: '{}',
  caseIds: [],
})

// 7.2 变量血缘检查状态
const lineageDrawerVisible = ref(false)
const lineageLoading = ref(false)
const lineageReport = ref(null)
const lineageTargetSuite = ref(null)
const applyingTopoOrder = ref(false)

const drawerVisible = ref(false)
const editingCaseId = ref(null)
const caseForm = reactive({
  endpoint_id: null,
  name: '',
  category: 'functional',
  order_index: 0,
  headersText: '{}',
  paramsText: '{}',
  bodyText: '{}',
  extractors: [],
  assertions: [],
})

const endpointMap = computed(() => {
  const map = {}
  for (const ep of endpoints.value) {
    map[ep.id] = ep
  }
  return map
})

const hasActiveFilter = computed(
  () => Boolean(filterEndpointId.value || filterCategory.value || keyword.value.trim())
)

const filteredCases = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return cases.value
  return cases.value.filter((c) => {
    const ep = endpointMap.value[c.endpoint_id]
    return (
      c.name.toLowerCase().includes(kw) ||
      (ep && ep.path.toLowerCase().includes(kw))
    )
  })
})

const pagedCases = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return filteredCases.value.slice(start, start + pageSize.value)
})

watch(keyword, () => {
  currentPage.value = 1
})

watch(
  () => filteredCases.value.length,
  (len) => {
    const maxPage = Math.max(1, Math.ceil(len / pageSize.value))
    if (currentPage.value > maxPage) currentPage.value = maxPage
  }
)

function methodTagType(method) {
  const map = { GET: 'success', POST: 'primary', PUT: 'warning', DELETE: 'danger', PATCH: 'info' }
  return map[method] || 'info'
}

function categoryTagType(category) {
  const map = { functional: 'success', boundary: 'warning', security: 'danger' }
  return map[category] || 'info'
}

function categoryLabel(category) {
  const map = { functional: '正向功能', boundary: '边界异常', security: '安全合规' }
  return map[category] || category
}

async function fetchCases() {
  currentPage.value = 1
  if (caseTableRef.value) caseTableRef.value.clearSelection()
  selectedCaseIds.value = []

  if (!projectState.currentProjectId) {
    cases.value = []
    return
  }
  loading.value = true
  try {
    const params = {}
    if (filterEndpointId.value) params.endpoint_id = filterEndpointId.value
    if (filterCategory.value) params.category = filterCategory.value
    cases.value = await casesApi.list(projectState.currentProjectId, params)
  } finally {
    loading.value = false
  }
}

async function fetchAllProjectData() {
  const pid = projectState.currentProjectId
  filterEndpointId.value = null
  if (!pid) {
    cases.value = []
    endpoints.value = []
    envs.value = []
    suites.value = []
    selectedEnvId.value = null
    return
  }
  const [epList, envList, suiteList] = await Promise.all([
    endpointsApi.list(pid),
    envsApi.list(pid),
    suitesApi.list(pid),
  ])
  endpoints.value = epList
  envs.value = envList
  suites.value = suiteList
  if (!envList.some((e) => e.id === selectedEnvId.value)) {
    selectedEnvId.value = envList.length > 0 ? envList[0].id : null
  }
  await fetchCases()
}

watch(() => projectState.currentProjectId, fetchAllProjectData, { immediate: true })

function handleSelectionChange(rows) {
  selectedCaseIds.value = rows.map((r) => r.id)
}

function assertionNeedsExpression(type) {
  return ['jsonpath', 'header', 'cookie', 'json_schema'].includes(type)
}

function assertionExpressionPlaceholder(type) {
  const map = {
    jsonpath: 'JSONPath（如 $.code）',
    header: 'Header 名（如 Content-Type）',
    cookie: 'Cookie 名（如 SESSION_ID）',
    json_schema: '可选 JSONPath（留空验整包）',
  }
  return map[type] || '无需填写'
}

function assertionExpectedPlaceholder(rule) {
  if (rule.type === 'json_schema' || rule.operator === 'schema') {
    return 'JSON Schema 对象，如 {"type":"object","required":["id"]}'
  }
  if (rule.operator === 'in') return 'JSON 数组，如 [200, 201] 或 ["ADMIN","USER"]'
  if (rule.operator === 'regex') return '正则表达式，如 ^138\\d{8}$'
  if (['length_eq', 'length_gt', 'length_lt'].includes(rule.operator)) return '非负整数，如 1'
  if (rule.operator === 'exists') return 'true 或 false（留空默认 true）'
  return '期望值（如 200 / 0 / true）'
}

function handleAssertionTypeChange(rule) {
  if (rule.type === 'json_schema') {
    rule.operator = 'schema'
  } else if (rule.operator === 'schema' && rule.type !== 'jsonpath') {
    rule.operator = 'eq'
  }
}

function parseExpectedValue(text, operator, type) {
  const raw = String(text ?? '').trim()
  const isPlaceholder = raw.includes('{{') && raw.includes('}}')

  if (type === 'json_schema' || operator === 'schema') {
    if (isPlaceholder) return { ok: true, value: raw }
    try {
      const parsed = JSON.parse(raw)
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        return { ok: false, error: 'JSON Schema 断言的期望值必须是 JSON 对象' }
      }
      return { ok: true, value: parsed }
    } catch {
      return { ok: false, error: 'JSON Schema 断言的期望值 JSON 格式不正确' }
    }
  }

  if (operator === 'in') {
    if (isPlaceholder) return { ok: true, value: raw }
    try {
      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed) || parsed.length === 0) {
        return { ok: false, error: 'in 操作符的期望值必须是非空 JSON 数组，如 [200, 201]' }
      }
      return { ok: true, value: parsed }
    } catch {
      return { ok: false, error: 'in 操作符的期望值必须是合法 JSON 数组，如 ["ADMIN","USER"]' }
    }
  }

  if (operator === 'regex') {
    if (!raw) return { ok: false, error: 'regex 操作符的期望值不能为空' }
    return { ok: true, value: raw }
  }

  if (['length_eq', 'length_gt', 'length_lt'].includes(operator)) {
    if (isPlaceholder) return { ok: true, value: raw }
    if (!/^\d+$/.test(raw)) {
      return { ok: false, error: `${operator} 操作符的期望值必须是非负整数` }
    }
    return { ok: true, value: Number(raw) }
  }

  if (raw === '') {
    return { ok: true, value: operator === 'exists' ? true : '' }
  }
  if (raw === 'true') return { ok: true, value: true }
  if (raw === 'false') return { ok: true, value: false }
  if (raw === 'null') return { ok: true, value: null }
  if (/^-?\d+(\.\d+)?$/.test(raw)) return { ok: true, value: Number(raw) }
  return { ok: true, value: raw }
}

function openCaseDrawer(row = null) {
  editingCaseId.value = row ? row.id : null
  caseForm.endpoint_id = row ? row.endpoint_id : endpoints.value[0]?.id || null
  caseForm.name = row ? row.name : ''
  caseForm.category = row ? row.category : 'functional'
  caseForm.order_index = row ? row.order_index : (cases.value.length + 1) * 10
  caseForm.headersText = JSON.stringify(row?.request_headers || {}, null, 2)
  caseForm.paramsText = JSON.stringify(row?.request_params || {}, null, 2)
  caseForm.bodyText = JSON.stringify(row?.request_body || {}, null, 2)
  caseForm.extractors = (row?.extractors || []).map((e) => ({
    var_name: e.var_name || '',
    source: e.source || 'body',
    expression: e.expression || '',
  }))
  caseForm.assertions = (row?.assertions || []).map((a) => ({
    type: a.type || 'status_code',
    expression: a.expression || '',
    operator: a.operator || 'eq',
    expectedText:
      a.expected === undefined || a.expected === null
        ? ''
        : typeof a.expected === 'object'
          ? JSON.stringify(a.expected)
          : String(a.expected),
  }))
  if (!row && !caseForm.assertions.length) {
    caseForm.assertions.push({
      type: 'status_code',
      expression: '',
      operator: 'eq',
      expectedText: '200',
    })
  }
  drawerVisible.value = true
}

function addExtractor() {
  caseForm.extractors.push({ var_name: '', source: 'body', expression: '' })
}

function addAssertion() {
  caseForm.assertions.push({
    type: 'jsonpath',
    expression: '$.code',
    operator: 'eq',
    expectedText: '0',
  })
}

function parseJsonObject(text, label) {
  try {
    const obj = JSON.parse(text || '{}')
    if (typeof obj !== 'object' || obj === null || Array.isArray(obj)) {
      ElMessage.warning(`${label} 必须是 JSON 对象`)
      return null
    }
    return obj
  } catch {
    ElMessage.warning(`${label} JSON 格式不正确`)
    return null
  }
}

async function saveCase() {
  if (!caseForm.endpoint_id || !caseForm.name.trim()) {
    ElMessage.warning('请选择关联接口并填写用例名称')
    return
  }
  const request_headers = parseJsonObject(caseForm.headersText, 'Headers')
  const request_params = parseJsonObject(caseForm.paramsText, 'Query Params')
  const request_body = parseJsonObject(caseForm.bodyText, 'JSON Body')
  if (!request_headers || !request_params || !request_body) return

  const extractors = caseForm.extractors
    .filter((e) => e.var_name.trim())
    .map((e) => ({
      var_name: e.var_name.trim(),
      source: e.source,
      expression: e.source === 'status_code' ? '' : (e.expression || '').trim(),
    }))

  const assertions = []
  for (let i = 0; i < caseForm.assertions.length; i += 1) {
    const a = caseForm.assertions[i]
    const expr = (a.expression || '').trim()
    if (['jsonpath', 'header', 'cookie'].includes(a.type) && !expr) {
      ElMessage.warning(`第 ${i + 1} 条断言（${a.type}）必须填写表达式`)
      return
    }
    const parsedExpected = parseExpectedValue(a.expectedText, a.operator, a.type)
    if (!parsedExpected.ok) {
      ElMessage.warning(`第 ${i + 1} 条断言：${parsedExpected.error}`)
      return
    }
    assertions.push({
      type: a.type,
      operator: a.operator,
      expression: assertionNeedsExpression(a.type) ? expr || null : null,
      expected: parsedExpected.value,
    })
  }

  saving.value = true
  try {
    const payload = {
      project_id: projectState.currentProjectId,
      endpoint_id: caseForm.endpoint_id,
      name: caseForm.name.trim(),
      category: caseForm.category,
      order_index: caseForm.order_index,
      request_headers,
      request_params,
      request_body,
      extractors,
      assertions,
    }
    if (editingCaseId.value) {
      await casesApi.update(editingCaseId.value, payload)
      ElMessage.success('用例已更新')
    } else {
      await casesApi.create(payload)
      ElMessage.success('用例已创建')
    }
    drawerVisible.value = false
    await fetchCases()
  } finally {
    saving.value = false
  }
}

async function deleteCase(caseId) {
  await casesApi.remove(caseId)
  ElMessage.success('用例已删除')
  await fetchCases()
}

async function batchDeleteSelected() {
  if (!selectedCaseIds.value.length) return
  batchDeleting.value = true
  try {
    const res = await casesApi.batchDelete(selectedCaseIds.value)
    ElMessage.success(`已批量删除 ${res.deleted_count} 条用例`)
    await fetchCases()
  } finally {
    batchDeleting.value = false
  }
}

async function runCases(runAll) {
  if (!selectedEnvId.value) {
    ElMessage.warning('请先在「项目与环境」页面创建一个测试环境')
    return
  }
  if (!runAll && !selectedCaseIds.value.length) {
    ElMessage.warning('请先勾选要运行的测试用例，或点击「运行全部」')
    return
  }
  let targetCaseIds = null
  if (!runAll) {
    targetCaseIds = selectedCaseIds.value
  } else if (hasActiveFilter.value) {
    targetCaseIds = filteredCases.value.map((c) => c.id)
  }

  running.value = true
  try {
    const res = await tasksApi.run({
      project_id: projectState.currentProjectId,
      env_id: selectedEnvId.value,
      case_ids: targetCaseIds,
    })
    ElMessage.success(`任务 #${res.task_id} 已提交执行`)
    router.push({ path: '/reports', query: { taskId: String(res.task_id) } })
  } finally {
    running.value = false
  }
}

async function fetchSuites() {
  if (!projectState.currentProjectId) {
    suites.value = []
    return
  }
  suitesLoading.value = true
  try {
    suites.value = await suitesApi.list(projectState.currentProjectId)
  } finally {
    suitesLoading.value = false
  }
}

function openSuitesDrawer() {
  suitesDrawerVisible.value = true
  suiteEditorVisible.value = false
  selectedSuiteIds.value = []
  fetchSuites()
}

function openSuiteEditor(row = null) {
  editingSuiteId.value = row ? row.id : null
  suiteForm.name = row ? row.name : ''
  suiteForm.description = row ? row.description || '' : ''
  suiteForm.variablesText = JSON.stringify(row?.variables || {}, null, 2)
  suiteForm.caseIds = row ? (row.cases || []).map((c) => c.case_id) : []
  suiteEditorVisible.value = true
}

async function saveSuite() {
  if (!suiteForm.name.trim()) {
    ElMessage.warning('请填写套件名称')
    return
  }
  const variables = parseJsonObject(suiteForm.variablesText, '套件变量')
  if (!variables) return

  savingSuite.value = true
  try {
    const payload = {
      name: suiteForm.name.trim(),
      description: suiteForm.description.trim() || null,
      variables,
      cases: suiteForm.caseIds.map((cid, idx) => ({
        case_id: cid,
        order_index: (idx + 1) * 10,
      })),
    }
    if (editingSuiteId.value) {
      await suitesApi.update(editingSuiteId.value, payload)
      ElMessage.success('测试套件已更新')
    } else {
      await suitesApi.create(projectState.currentProjectId, payload)
      ElMessage.success('测试套件已创建')
    }
    suiteEditorVisible.value = false
    await fetchSuites()
  } finally {
    savingSuite.value = false
  }
}

async function deleteSuite(suiteId) {
  await suitesApi.remove(suiteId)
  ElMessage.success('测试套件已删除')
  selectedSuiteIds.value = selectedSuiteIds.value.filter((id) => id !== suiteId)
  await fetchSuites()
}

async function runSelectedSuites() {
  if (!selectedEnvId.value) {
    ElMessage.warning('请先选择执行环境')
    return
  }
  if (!selectedSuiteIds.value.length) return
  runningSuites.value = true
  try {
    const res = await tasksApi.runSuites({
      project_id: projectState.currentProjectId,
      env_id: selectedEnvId.value,
      suite_ids: selectedSuiteIds.value,
      max_concurrency: suiteConcurrency.value,
    })
    ElMessage.success(`套件并发任务 #${res.task_id} 已提交执行`)
    suitesDrawerVisible.value = false
    router.push({ path: '/reports', query: { taskId: String(res.task_id) } })
  } finally {
    runningSuites.value = false
  }
}

async function openLineageDrawer(suite = null) {
  lineageTargetSuite.value = suite
  lineageDrawerVisible.value = true
  lineageLoading.value = true
  try {
    const params = {}
    if (selectedEnvId.value) params.env_id = selectedEnvId.value
    if (suite?.id) params.suite_id = suite.id
    lineageReport.value = await casesApi.lineage(projectState.currentProjectId, params)
  } finally {
    lineageLoading.value = false
  }
}

async function applyTopologicalOrder() {
  applyingTopoOrder.value = true
  try {
    const res = await casesApi.applyTopologicalOrder(projectState.currentProjectId, {
      env_id: selectedEnvId.value || null,
      suite_id: lineageTargetSuite.value?.id || null,
    })
    ElMessage.success(`已按变量依赖拓扑排序更新 ${res.updated_count} 条执行顺序`)
    await openLineageDrawer(lineageTargetSuite.value)
    await fetchCases()
    if (lineageTargetSuite.value) await fetchSuites()
  } finally {
    applyingTopoOrder.value = false
  }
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

.muted {
  color: #9ca3af;
  font-size: 12.5px;
}

.rule-count {
  font-size: 12px;
  color: #4b5563;
}

.rule-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 8px 8px;
}

.rule-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.drawer-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

.drawer-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.lineage-summary-bar,
.suite-toolbar,
.suite-toolbar-left {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.lineage-issues {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.suite-editor-card {
  margin-top: 8px;
  background: #f9fafb;
}
</style>
