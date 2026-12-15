<template>
  <el-row :gutter="16" class="split-row">
    <!-- 左侧：项目管理 -->
    <el-col :xs="24" :lg="10">
      <el-card shadow="never" class="page-card full-card">
        <template #header>
          <div class="card-header">
            <div class="header-title-group">
              <span class="card-title">项目列表</span>
              <span class="count-pill">{{ filteredProjects.length }}</span>
            </div>
            <div class="header-actions">
              <el-button
                size="small"
                plain
                :loading="initializingDemo"
                :disabled="isReadOnlyViewer"
                @click="initDemoProject"
              >
                初始化演示项目
              </el-button>
              <el-button
                type="primary"
                size="small"
                :icon="Plus"
                :disabled="isReadOnlyViewer"
                @click="openProjectDialog()"
              >
                新建项目
              </el-button>
            </div>
          </div>
        </template>

        <div class="filter-bar">
          <el-input
            v-model="projectKeyword"
            placeholder="搜索项目名称或描述"
            clearable
            :prefix-icon="Search"
            size="default"
          />
        </div>

        <el-table
          :data="pagedProjects"
          v-loading="projectState.loading"
          border
          stripe
          size="default"
          empty-text="暂无项目，点击右上角新建"
          @row-click="(row) => selectProject(row.id)"
        >
          <el-table-column prop="id" label="ID" width="58" align="center" />
          <el-table-column label="项目信息" min-width="170">
            <template #default="{ row }">
              <div class="project-name-row">
                <span class="project-name">{{ row.name }}</span>
                <el-tag
                  v-if="row.id === projectState.currentProjectId"
                  type="primary"
                  effect="light"
                  size="small"
                >
                  当前
                </el-tag>
              </div>
              <div class="sub-desc">{{ row.description || '暂无描述' }}</div>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="128" align="right">
            <template #default="{ row }">
              <el-button
                type="primary"
                link
                size="small"
                :disabled="isReadOnlyViewer"
                @click.stop="openProjectDialog(row)"
              >
                编辑
              </el-button>
              <el-popconfirm
                title="删除项目将级联清理其环境、接口、用例与报告，确认删除？"
                @confirm="deleteProject(row.id)"
              >
                <template #reference>
                  <el-button
                    type="danger"
                    link
                    size="small"
                    :disabled="isReadOnlyViewer"
                    @click.stop
                  >
                    删除
                  </el-button>
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>

        <div class="pagination-bar">
          <el-pagination
            v-model:current-page="projectPage"
            v-model:page-size="projectPageSize"
            :total="filteredProjects.length"
            :page-sizes="[6, 10, 20]"
            layout="total, prev, pager, next"
            background
            small
          />
        </div>
      </el-card>
    </el-col>

    <!-- 右侧：当前项目下的环境与全局变量 -->
    <el-col :xs="24" :lg="14">
      <el-card shadow="never" class="page-card full-card">
        <template #header>
          <div class="card-header">
            <div class="header-title-group">
              <span class="card-title">环境与全局变量</span>
              <el-tag v-if="currentProject" type="info" effect="plain" size="small">
                {{ currentProject.name }}
              </el-tag>
            </div>
            <el-button
              type="primary"
              size="small"
              :icon="Plus"
              :disabled="!projectState.currentProjectId || isReadOnlyViewer"
              @click="openEnvDialog()"
            >
              新建环境
            </el-button>
          </div>
        </template>

        <el-empty v-if="!projectState.currentProjectId" description="请先在左侧选择或创建一个项目" />

        <template v-else>
          <div class="filter-bar">
            <el-input
              v-model="envKeyword"
              placeholder="搜索环境名或 Base URL"
              clearable
              :prefix-icon="Search"
              style="max-width: 300px"
            />
          </div>

          <el-table
            :data="pagedEnvs"
            v-loading="envLoading"
            border
            stripe
            empty-text="当前项目下暂无环境，点击右上角新建"
          >
            <el-table-column prop="name" label="环境" width="105">
              <template #default="{ row }">
                <el-tag effect="plain" size="small">{{ row.name }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="base_url" label="Base URL & 执行配置" min-width="200">
              <template #default="{ row }">
                <div class="mono-text" style="word-break: break-all">{{ row.base_url }}</div>
                <div class="env-meta-tags">
                  <el-tag size="small" type="info" effect="plain">
                    超时 {{ row.timeout_seconds ?? 10 }}s
                  </el-tag>
                  <el-tag
                    v-if="row.verify_ssl === false"
                    size="small"
                    type="warning"
                    effect="light"
                  >
                    跳过 SSL 校验
                  </el-tag>
                  <el-tag
                    v-if="Object.keys(row.default_headers || {}).length"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    默认头 {{ Object.keys(row.default_headers).length }} 项
                  </el-tag>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="全局变量" min-width="220">
              <template #default="{ row }">
                <div v-if="Object.keys(row.variables || {}).length" class="var-cell">
                  <div class="var-tags">
                    <el-tag
                      v-for="(val, key) in row.variables"
                      :key="key"
                      :type="isSensitiveKey(row, key) ? 'warning' : 'info'"
                      effect="plain"
                      size="small"
                    >
                      {{ key }}={{ formatEnvVarDisplay(row, key, val) }}
                    </el-tag>
                  </div>
                  <el-button
                    v-if="(row.masked_keys || []).length && !isReadOnlyViewer"
                    link
                    size="small"
                    type="info"
                    @click="toggleEnvSecrets(row.id)"
                  >
                    {{ revealedEnvIds[row.id] ? '隐藏敏感值' : '显示明文' }}
                  </el-button>
                </div>
                <span v-else class="muted">未配置</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="150" align="right" fixed="right">
              <template #default="{ row }">
                <el-button
                  type="primary"
                  link
                  size="small"
                  :disabled="isReadOnlyViewer"
                  @click="cloneEnv(row)"
                >
                  复制
                </el-button>
                <el-button
                  type="primary"
                  link
                  size="small"
                  :disabled="isReadOnlyViewer"
                  @click="openEnvDialog(row)"
                >
                  编辑
                </el-button>
                <el-popconfirm title="确认删除该环境？" @confirm="deleteEnv(row.id)">
                  <template #reference>
                    <el-button type="danger" link size="small" :disabled="isReadOnlyViewer">
                      删除
                    </el-button>
                  </template>
                </el-popconfirm>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination-bar">
            <el-pagination
              v-model:current-page="envPage"
              v-model:page-size="envPageSize"
              :total="filteredEnvs.length"
              :page-sizes="[6, 10, 20]"
              layout="total, sizes, prev, pager, next"
              background
              small
            />
          </div>
        </template>
      </el-card>
    </el-col>
  </el-row>

  <!-- 项目弹窗 -->
  <el-dialog
    v-model="projectDialogVisible"
    :title="editingProjectId ? '编辑项目' : '新建项目'"
    width="460px"
  >
    <el-form :model="projectForm" label-width="82px">
      <el-form-item label="项目名称" required>
        <el-input v-model="projectForm.name" placeholder="例如：订单中心接口测试" />
      </el-form-item>
      <el-form-item label="AI 规范/描述">
        <el-input
          v-model="projectForm.description"
          type="textarea"
          :rows="4"
          placeholder="推荐填写：全项目统一的响应包装结构、鉴权方式（Bearer/Cookie）与测试约定，AI 生成用例时会自动注入，大幅提升断言准确率"
        />
        <div class="field-hint">
          提示：此处内容会作为「项目级全局规范」自动喂给 AI 用例生成引擎。
        </div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="projectDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" @click="saveProject">保存</el-button>
    </template>
  </el-dialog>

  <!-- 环境弹窗 -->
  <el-dialog
    v-model="envDialogVisible"
    :title="editingEnvId ? '编辑环境' : '新建环境'"
    width="680px"
  >
    <el-form :model="envForm" label-width="102px">
      <el-row :gutter="12">
        <el-col :span="10">
          <el-form-item label="环境名称" required>
            <el-input v-model="envForm.name" placeholder="例如：local / dev / staging" />
          </el-form-item>
        </el-col>
        <el-col :span="14">
          <el-form-item label="Base URL" required>
            <el-input v-model="envForm.base_url" placeholder="例如：http://127.0.0.1:8000" />
          </el-form-item>
        </el-col>
      </el-row>

      <el-row :gutter="12">
        <el-col :span="12">
          <el-form-item label="超时时间(秒)">
            <el-input-number
              v-model="envForm.timeout_seconds"
              :min="1"
              :max="120"
              :step="1"
              style="width: 140px"
            />
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <el-form-item label="SSL 证书校验">
            <el-switch
              v-model="envForm.verify_ssl"
              active-text="开启"
              inactive-text="跳过"
            />
            <span class="field-hint" style="margin-left: 8px">内网自签名 HTTPS 可关闭</span>
          </el-form-item>
        </el-col>
      </el-row>

      <el-form-item label="全局变量">
        <div class="kv-list">
          <div v-for="(pair, index) in envForm.varPairs" :key="index" class="kv-row">
            <el-input v-model="pair.key" placeholder="变量名（如 username）" style="width: 170px" />
            <el-input
              v-model="pair.value"
              :type="pair.isSecret && !pair.showPlain ? 'password' : 'text'"
              :show-password="pair.isSecret"
              placeholder="变量值（如 tester01）"
            />
            <el-select v-model="pair.valueType" style="width: 96px">
              <el-option label="文本" value="string" />
              <el-option label="数字" value="number" />
              <el-option label="布尔" value="boolean" />
            </el-select>
            <el-button plain type="danger" @click="envForm.varPairs.splice(index, 1)">
              移除
            </el-button>
          </div>
          <div>
            <el-button plain size="small" :icon="Plus" @click="addVarPair">添加变量</el-button>
            <span class="field-hint" style="margin-left: 8px">
              含 password / token / secret / api_key 的键在列表中默认脱敏展示
            </span>
          </div>
        </div>
      </el-form-item>

      <el-form-item label="默认请求头">
        <div class="kv-list">
          <div v-for="(pair, index) in envForm.headerPairs" :key="index" class="kv-row">
            <el-input v-model="pair.key" placeholder="Header 名（如 X-Tenant-Id）" style="width: 210px" />
            <el-input v-model="pair.value" placeholder="Header 值（支持 {{var}} 变量）" />
            <el-button plain type="danger" @click="envForm.headerPairs.splice(index, 1)">
              移除
            </el-button>
          </div>
          <div>
            <el-button plain size="small" :icon="Plus" @click="addHeaderPair">
              添加默认请求头
            </el-button>
            <span class="field-hint" style="margin-left: 8px">
              自动附带到本环境所有请求，单条用例可同名覆盖
            </span>
          </div>
        </div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="envDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" @click="saveEnv">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { Plus, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { envsApi, projectsApi } from '../api'
import {
  isReadOnlyViewer,
  loadProjects,
  projectState,
  setCurrentProjectId,
} from '../stores/projectState'

const envs = ref([])
const envLoading = ref(false)
const submitting = ref(false)
const initializingDemo = ref(false)
const revealedEnvIds = reactive({})

const projectKeyword = ref('')
const projectPage = ref(1)
const projectPageSize = ref(8)

const envKeyword = ref('')
const envPage = ref(1)
const envPageSize = ref(8)

const projectDialogVisible = ref(false)
const editingProjectId = ref(null)
const projectForm = reactive({ name: '', description: '' })

const envDialogVisible = ref(false)
const editingEnvId = ref(null)
const envForm = reactive({
  name: '',
  base_url: '',
  timeout_seconds: 10,
  verify_ssl: true,
  varPairs: [],
  headerPairs: [],
})

const currentProject = computed(() =>
  projectState.projects.find((p) => p.id === projectState.currentProjectId)
)

const filteredProjects = computed(() => {
  const kw = projectKeyword.value.trim().toLowerCase()
  if (!kw) return projectState.projects
  return projectState.projects.filter(
    (p) =>
      p.name.toLowerCase().includes(kw) ||
      (p.description || '').toLowerCase().includes(kw)
  )
})

const pagedProjects = computed(() => {
  const start = (projectPage.value - 1) * projectPageSize.value
  return filteredProjects.value.slice(start, start + projectPageSize.value)
})

const filteredEnvs = computed(() => {
  const kw = envKeyword.value.trim().toLowerCase()
  if (!kw) return envs.value
  return envs.value.filter(
    (e) =>
      e.name.toLowerCase().includes(kw) ||
      e.base_url.toLowerCase().includes(kw)
  )
})

const pagedEnvs = computed(() => {
  const start = (envPage.value - 1) * envPageSize.value
  return filteredEnvs.value.slice(start, start + envPageSize.value)
})

watch(projectKeyword, () => {
  projectPage.value = 1
})

watch(envKeyword, () => {
  envPage.value = 1
})

watch(
  () => filteredProjects.value.length,
  (len) => {
    const maxPage = Math.max(1, Math.ceil(len / projectPageSize.value))
    if (projectPage.value > maxPage) projectPage.value = maxPage
  }
)

watch(
  () => filteredEnvs.value.length,
  (len) => {
    const maxPage = Math.max(1, Math.ceil(len / envPageSize.value))
    if (envPage.value > maxPage) envPage.value = maxPage
  }
)

function selectProject(projectId) {
  setCurrentProjectId(projectId)
}

async function fetchEnvs() {
  envPage.value = 1
  if (!projectState.currentProjectId) {
    envs.value = []
    return
  }
  envLoading.value = true
  try {
    envs.value = await envsApi.list(projectState.currentProjectId)
  } finally {
    envLoading.value = false
  }
}

watch(() => projectState.currentProjectId, fetchEnvs, { immediate: true })

function openProjectDialog(row = null) {
  editingProjectId.value = row ? row.id : null
  projectForm.name = row ? row.name : ''
  projectForm.description = row ? row.description || '' : ''
  projectDialogVisible.value = true
}

async function saveProject() {
  if (!projectForm.name.trim()) {
    ElMessage.warning('请填写项目名称')
    return
  }
  submitting.value = true
  try {
    const payload = {
      name: projectForm.name.trim(),
      description: projectForm.description.trim() || null,
    }
    if (editingProjectId.value) {
      await projectsApi.update(editingProjectId.value, payload)
      ElMessage.success('项目已更新')
    } else {
      const created = await projectsApi.create(payload)
      setCurrentProjectId(created.id)
      ElMessage.success('项目已创建')
    }
    projectDialogVisible.value = false
    await loadProjects()
  } finally {
    submitting.value = false
  }
}

async function deleteProject(projectId) {
  await projectsApi.remove(projectId)
  ElMessage.success('项目已删除')
  await loadProjects()
}

function isSensitiveKey(envRow, key) {
  return Array.isArray(envRow?.masked_keys) && envRow.masked_keys.includes(key)
}

function formatEnvVarDisplay(envRow, key, val) {
  if (isSensitiveKey(envRow, key) && !revealedEnvIds[envRow.id]) {
    return '***'
  }
  return val
}

function toggleEnvSecrets(envId) {
  revealedEnvIds[envId] = !revealedEnvIds[envId]
}

async function initDemoProject() {
  initializingDemo.value = true
  try {
    const res = await projectsApi.initDemo()
    setCurrentProjectId(res.project.id)
    await loadProjects()
    await fetchEnvs()
    ElMessage.success(res.message)
  } finally {
    initializingDemo.value = false
  }
}

function inferValueType(val) {
  if (typeof val === 'boolean') return 'boolean'
  if (typeof val === 'number') return 'number'
  return 'string'
}

function coerceTypedValue(raw, valueType) {
  if (valueType === 'number') {
    const num = Number(raw)
    if (raw === '' || Number.isNaN(num)) {
      return { ok: false, error: `数值类型变量值「${raw}」不是合法数字` }
    }
    return { ok: true, value: num }
  }
  if (valueType === 'boolean') {
    const lower = String(raw).trim().toLowerCase()
    if (['true', '1', 'yes'].includes(lower)) return { ok: true, value: true }
    if (['false', '0', 'no'].includes(lower)) return { ok: true, value: false }
    return { ok: false, error: `布尔类型变量值「${raw}」仅支持 true / false` }
  }
  return { ok: true, value: String(raw) }
}

function openEnvDialog(row = null) {
  editingEnvId.value = row ? row.id : null
  envForm.name = row ? row.name : ''
  envForm.base_url = row ? row.base_url : 'http://127.0.0.1:8000'
  envForm.timeout_seconds = row?.timeout_seconds ?? 10
  envForm.verify_ssl = row?.verify_ssl !== undefined ? Boolean(row.verify_ssl) : true
  const vars = row?.variables || {}
  const maskedSet = new Set(row?.masked_keys || [])
  envForm.varPairs = Object.entries(vars).map(([key, value]) => ({
    key,
    value: String(value),
    valueType: inferValueType(value),
    isSecret: maskedSet.has(key),
    showPlain: false,
  }))
  const headers = row?.default_headers || {}
  envForm.headerPairs = Object.entries(headers).map(([key, value]) => ({
    key,
    value: String(value),
  }))
  envDialogVisible.value = true
}

function addVarPair() {
  envForm.varPairs.push({
    key: '',
    value: '',
    valueType: 'string',
    isSecret: false,
    showPlain: false,
  })
}

function addHeaderPair() {
  envForm.headerPairs.push({ key: '', value: '' })
}

async function saveEnv() {
  if (!envForm.name.trim() || !envForm.base_url.trim()) {
    ElMessage.warning('请填写环境名称和 Base URL')
    return
  }
  const variables = {}
  for (const item of envForm.varPairs) {
    const k = item.key.trim()
    if (!k) continue
    const parsed = coerceTypedValue(item.value, item.valueType || 'string')
    if (!parsed.ok) {
      ElMessage.warning(`变量 ${k}：${parsed.error}`)
      return
    }
    variables[k] = parsed.value
  }
  const default_headers = {}
  for (const item of envForm.headerPairs) {
    const k = item.key.trim()
    if (!k) continue
    default_headers[k] = item.value
  }

  submitting.value = true
  try {
    const payload = {
      name: envForm.name.trim(),
      base_url: envForm.base_url.trim(),
      variables,
      default_headers,
      timeout_seconds: Number(envForm.timeout_seconds) || 10,
      verify_ssl: Boolean(envForm.verify_ssl),
    }
    if (editingEnvId.value) {
      await envsApi.update(projectState.currentProjectId, editingEnvId.value, payload)
      ElMessage.success('环境已更新')
    } else {
      await envsApi.create(projectState.currentProjectId, payload)
      ElMessage.success('环境已创建')
    }
    envDialogVisible.value = false
    await fetchEnvs()
  } finally {
    submitting.value = false
  }
}

async function cloneEnv(row) {
  await envsApi.clone(projectState.currentProjectId, row.id)
  ElMessage.success(`已复制环境「${row.name}」`)
  await fetchEnvs()
}

async function deleteEnv(envId) {
  await envsApi.remove(projectState.currentProjectId, envId)
  ElMessage.success('环境已删除')
  await fetchEnvs()
}
</script>

<style scoped>
.split-row {
  row-gap: 16px;
}

.full-card {
  height: 100%;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.header-title-group {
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

.filter-bar {
  margin-bottom: 12px;
}

.project-name-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.project-name {
  font-weight: 500;
  color: #111827;
}

.sub-desc {
  font-size: 12px;
  color: #6b7280;
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.var-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.muted {
  color: #9ca3af;
  font-size: 12px;
}

.kv-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.kv-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.env-meta-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}

.var-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.field-hint {
  font-size: 12px;
  color: #6b7280;
  line-height: 1.4;
  margin-top: 4px;
}
</style>
