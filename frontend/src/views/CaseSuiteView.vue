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
            :disabled="!projectState.currentProjectId || isReadOnlyViewer"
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
                :disabled="!selectedCaseIds.length || isReadOnlyViewer"
              >
                批量删除 ({{ selectedCaseIds.length }})
              </el-button>
            </template>
          </el-popconfirm>
          <el-button
            :icon="VideoPlay"
            :loading="running"
            :disabled="!selectedCaseIds.length || !selectedEnvId || isReadOnlyViewer"
            @click="runCases(false)"
          >
            运行选中 ({{ selectedCaseIds.length }})
          </el-button>
          <el-button
            type="primary"
            :icon="VideoPlay"
            :loading="running"
            :disabled="!filteredCases.length || !selectedEnvId || isReadOnlyViewer"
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
        <el-table-column prop="order_index" label="顺序" width="66" align="center" />
        <el-table-column label="启用" width="68" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled !== false"
              size="small"
              :disabled="isReadOnlyViewer"
              @change="(val) => toggleCaseEnabled(row, val)"
            />
          </template>
        </el-table-column>
        <el-table-column label="用例名称" min-width="210" show-overflow-tooltip>
          <template #default="{ row }">
            <span :class="{ 'disabled-case-text': row.enabled === false }">{{ row.name }}</span>
            <el-tag
              v-if="row.body_type && row.body_type !== 'json'"
              type="warning"
              effect="plain"
              size="small"
              style="margin-left: 6px"
            >
              {{ String(row.body_type).toUpperCase() }}
            </el-tag>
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
        <el-table-column label="操作" width="160" align="right" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              link
              size="small"
              :disabled="isReadOnlyViewer"
              @click="cloneCase(row)"
            >
              复制
            </el-button>
            <el-button type="primary" link size="small" @click="openCaseDrawer(row)">
              {{ isReadOnlyViewer ? '查看' : '编辑' }}
            </el-button>
            <el-popconfirm title="确认删除该测试用例？" @confirm="deleteCase(row.id)">
              <template #reference>
                <el-button type="danger" link size="small" :disabled="isReadOnlyViewer">删除</el-button>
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

        <el-row :gutter="14">
          <el-col :span="14">
            <el-form-item label="Body 类型">
              <el-radio-group v-model="caseForm.body_type" size="small">
                <el-radio-button value="json">JSON (对象/数组)</el-radio-button>
                <el-radio-button value="form">Form 表单</el-radio-button>
                <el-radio-button value="multipart">Multipart 上传</el-radio-button>
                <el-radio-button value="raw">Raw 文本</el-radio-button>
              </el-radio-group>
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="启用状态">
              <el-switch
                v-model="caseForm.enabled"
                active-text="参与回归"
                inactive-text="已停用"
              />
            </el-form-item>
          </el-col>
        </el-row>

        <div class="param-divider-row">
          <span class="param-divider-title">
            请求参数（支持 <span v-pre>{{token}}</span> 变量与
            <span v-pre>{{$random_email}} / {{$timestamp}}</span> 动态函数）
          </span>
          <div class="param-divider-actions">
            <el-popover placement="bottom-end" :width="440" trigger="click">
              <template #reference>
                <el-button size="small" plain>变量与动态函数速查</el-button>
              </template>
              <div class="helper-popover">
                <div class="helper-section-title">当前环境可用变量（点击复制）</div>
                <div v-if="currentEnvVarKeys.length" class="helper-chip-list">
                  <el-tag
                    v-for="vKey in currentEnvVarKeys"
                    :key="vKey"
                    size="small"
                    type="success"
                    effect="plain"
                    class="clickable-chip"
                    @click="copyPlaceholder(formatVarChip(vKey))"
                  >
                    {{ formatVarChip(vKey) }}
                  </el-tag>
                </div>
                <div v-else class="muted" style="margin-bottom: 8px">当前环境暂无全局变量</div>

                <div class="helper-section-title" style="margin-top: 8px">
                  内置动态函数（共 {{ engineFunctions.length }} 个，点击复制）
                </div>
                <div class="helper-fn-list">
                  <div
                    v-for="fn in engineFunctions"
                    :key="fn.name"
                    class="helper-fn-row"
                    @click="copyPlaceholder(fn.syntax)"
                  >
                    <span class="mono-text fn-syntax">{{ fn.syntax }}</span>
                    <span class="muted">{{ fn.description }}</span>
                  </div>
                </div>
              </div>
            </el-popover>
            <el-button size="small" plain @click="formatAllCaseJson">格式化 JSON</el-button>
          </div>
        </div>

        <el-form-item label="Headers">
          <el-input v-model="caseForm.headersText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="Path Params">
          <el-input
            v-model="caseForm.pathParamsText"
            type="textarea"
            :rows="2"
            placeholder='可选：仅当前用例局部覆写路径 {{id}} 占位符（不污染全局上下文），如 {"id": 99999999}；正向复用上游时留 {}'
          />
        </el-form-item>
        <el-form-item label="Query Params">
          <el-input v-model="caseForm.paramsText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item :label="bodyFieldLabel">
          <el-input
            v-model="caseForm.bodyText"
            type="textarea"
            :rows="4"
            :placeholder="bodyFieldPlaceholder"
          />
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

        <!-- 单步 / 带前置依赖即时同步试跑区（支持未保存草稿，不污染正式历史报告） -->
        <el-divider content-position="left">即时同步试跑（支持草稿调试，不污染正式报告）</el-divider>
        <div class="debug-panel">
          <div class="debug-toolbar">
            <el-select
              v-model="debugEnvId"
              placeholder="选择试跑环境"
              size="small"
              style="width: 210px"
              :disabled="!envs.length"
            >
              <el-option
                v-for="env in envs"
                :key="env.id"
                :label="`${env.name} (${env.base_url})`"
                :value="env.id"
              />
            </el-select>
            <el-switch
              v-model="debugIncludeDeps"
              size="small"
              active-text="自动先跑前置血缘依赖"
              inactive-text="仅跑当前单步"
            />
            <el-button
              type="success"
              size="small"
              :icon="VideoPlay"
              :loading="debugging"
              :disabled="!debugEnvId || !caseForm.endpoint_id || isReadOnlyViewer"
              @click="runCaseDebug"
            >
              立即试跑
            </el-button>
            <el-button
              v-if="debugResult"
              link
              size="small"
              type="info"
              @click="debugResult = null"
            >
              清空结果
            </el-button>
          </div>

          <div v-if="debugResult" class="debug-result-box">
            <div class="debug-summary-line">
              <el-tag
                :type="debugResult.status === 'passed' ? 'success' : debugResult.status === 'error' ? 'warning' : 'danger'"
                size="small"
                effect="light"
              >
                {{ debugResult.status.toUpperCase() }}
              </el-tag>
              <el-tag v-if="debugResult.target_result?.response_status" size="small" type="info" effect="plain">
                HTTP {{ debugResult.target_result.response_status }}
              </el-tag>
              <span class="muted">总耗时 {{ debugResult.total_duration_ms }} ms</span>
              <span v-if="debugResult.dependency_count > 0" class="muted">
                · 自动执行了 {{ debugResult.dependency_count }} 条前置依赖用例
              </span>
            </div>

            <div v-if="debugResult.steps.length > 1" class="debug-steps-pills">
              <el-tag
                v-for="(st, si) in debugResult.steps"
                :key="si"
                size="small"
                :type="st.status === 'passed' ? 'success' : 'danger'"
                effect="plain"
              >
                {{ st.is_dependency ? `前置${si + 1}: ` : '目标: ' }}{{ st.case_name }}
                ({{ st.response_status ?? st.status }})
              </el-tag>
            </div>

            <el-alert
              v-if="debugResult.target_result?.error_message"
              type="error"
              :closable="false"
              show-icon
              :title="debugResult.target_result.error_message"
              style="margin-top: 8px"
            />

            <div
              v-if="Object.keys(debugResult.target_result?.extracted_vars || {}).length"
              class="debug-vars-row"
            >
              <span class="muted">提取变量：</span>
              <el-tag
                v-for="(val, key) in debugResult.target_result.extracted_vars"
                :key="key"
                size="small"
                type="success"
                effect="plain"
              >
                {{ key }}={{ val }}
              </el-tag>
            </div>

            <el-table
              v-if="(debugResult.target_result?.assertion_results || []).length"
              :data="debugResult.target_result.assertion_results"
              size="small"
              border
              style="margin-top: 8px"
            >
              <el-table-column label="断言" width="70" align="center">
                <template #default="{ row }">
                  <el-tag :type="row.passed ? 'success' : 'danger'" size="small">
                    {{ row.passed ? '通过' : '失败' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="规则" min-width="180">
                <template #default="{ row }">
                  <span class="mono-text">{{ formatDebugRule(row.rule) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="实际值" width="130" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="mono-text">{{ JSON.stringify(row.actual) }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="message" label="说明" min-width="150" />
            </el-table>

            <div style="margin-top: 8px">
              <div class="muted" style="margin-bottom: 4px">目标接口响应体预览：</div>
              <pre class="debug-code">{{ formatDebugResponseBody(debugResult.target_result?.response_body) }}</pre>
            </div>
          </div>
        </div>
      </el-form>

      <template #footer>
        <div class="drawer-footer">
          <el-button @click="drawerVisible = false">取消</el-button>
          <el-button
            type="primary"
            :loading="saving"
            :disabled="isReadOnlyViewer"
            @click="saveCase"
          >
            保存用例
          </el-button>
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
              :disabled="isReadOnlyViewer"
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
              :disabled="!selectedSuiteIds.length || !selectedEnvId || isReadOnlyViewer"
              @click="runSelectedSuites"
            >
              并发运行选中套件 ({{ selectedSuiteIds.length }})
            </el-button>
          </div>
          <el-button
            size="small"
            :icon="Plus"
            :disabled="isReadOnlyViewer"
            @click="openSuiteEditor()"
          >
            新建套件
          </el-button>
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
              <el-button
                type="primary"
                link
                size="small"
                :disabled="isReadOnlyViewer"
                @click="openSuiteEditor(row)"
              >
                编辑
              </el-button>
              <el-popconfirm title="确认删除该套件（不会删除用例）？" @confirm="deleteSuite(row.id)">
                <template #reference>
                  <el-button type="danger" link size="small" :disabled="isReadOnlyViewer">删除</el-button>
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
              <div class="suite-case-picker">
                <el-select
                  v-model="suiteAddCaseId"
                  filterable
                  clearable
                  placeholder="搜索并选择用例添加到套件末尾..."
                  style="width: 100%"
                  @change="appendCaseToSuite"
                >
                  <el-option
                    v-for="c in availableCasesForSuite"
                    :key="c.id"
                    :label="`[#${c.order_index}] ${c.name}`"
                    :value="c.id"
                  />
                </el-select>
                <div v-if="suiteForm.caseIds.length" class="suite-ordered-list">
                  <div
                    v-for="(cid, idx) in suiteForm.caseIds"
                    :key="cid"
                    class="suite-ordered-item"
                  >
                    <span class="suite-step-no">{{ idx + 1 }}</span>
                    <span class="suite-step-name">{{ caseNameById(cid) }}</span>
                    <div class="suite-step-actions">
                      <el-button
                        link
                        size="small"
                        :disabled="idx === 0"
                        @click="moveSuiteCase(idx, -1)"
                      >
                        上移
                      </el-button>
                      <el-button
                        link
                        size="small"
                        :disabled="idx === suiteForm.caseIds.length - 1"
                        @click="moveSuiteCase(idx, 1)"
                      >
                        下移
                      </el-button>
                      <el-button
                        link
                        type="danger"
                        size="small"
                        @click="suiteForm.caseIds.splice(idx, 1)"
                      >
                        移除
                      </el-button>
                    </div>
                  </div>
                </div>
                <div v-else class="muted" style="margin-top: 4px">
                  尚未选择用例，请从上方下拉框添加（支持上移/下移调整执行顺序）
                </div>
              </div>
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
import { useRoute, useRouter } from 'vue-router'
import { Connection, Delete, FolderOpened, Plus, Search, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { casesApi, endpointsApi, envsApi, suitesApi, tasksApi } from '../api'
import { isReadOnlyViewer, projectState } from '../stores/projectState'

const route = useRoute()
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
const suiteAddCaseId = ref(null)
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

// V3.0 单步/带依赖即时试跑 + 动态函数速查状态
const engineFunctions = ref([])
const debugEnvId = ref(null)
const debugIncludeDeps = ref(true)
const debugging = ref(false)
const debugResult = ref(null)

const drawerVisible = ref(false)
const editingCaseId = ref(null)
const caseForm = reactive({
  endpoint_id: null,
  name: '',
  category: 'functional',
  order_index: 0,
  enabled: true,
  body_type: 'json',
  headersText: '{}',
  pathParamsText: '{}',
  paramsText: '{}',
  bodyText: '{}',
  extractors: [],
  assertions: [],
})

const currentEnvVarKeys = computed(() => {
  const env = envs.value.find((e) => e.id === (debugEnvId.value || selectedEnvId.value))
  return Object.keys(env?.variables || {})
})

const bodyFieldLabel = computed(() => {
  const map = {
    json: 'JSON Body',
    form: 'Form 表单 JSON',
    multipart: 'Multipart 字段 JSON',
    raw: 'Raw 原始请求体',
  }
  return map[caseForm.body_type] || 'JSON Body'
})

const bodyFieldPlaceholder = computed(() => {
  if (caseForm.body_type === 'form') {
    return '键值对 JSON 对象，发送时自动按 application/x-www-form-urlencoded 编码，如 {"grant_type":"password","username":"{{username}}"}'
  }
  if (caseForm.body_type === 'multipart') {
    return 'JSON 对象，普通字段填字符串；文件字段可写 {"file":{"filename":"demo.txt","content":"hello","content_type":"text/plain"}}'
  }
  if (caseForm.body_type === 'raw') {
    return '任意纯文本、XML 或自定义字符串（支持 {{var}} 变量渲染）'
  }
  return 'JSON 对象 {} 或 JSON 数组 [...]（GET/DELETE 默认留 {} 不发送）'
})

const availableCasesForSuite = computed(() => {
  const chosen = new Set(suiteForm.caseIds)
  return cases.value.filter((c) => !chosen.has(c.id))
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
  const qEpId = Number(route.query.endpointId)
  if (qEpId && epList.some((e) => e.id === qEpId)) {
    filterEndpointId.value = qEpId
  }
  await fetchCases()

  const qEditCaseId = Number(route.query.editCaseId)
  if (qEditCaseId) {
    const targetCase = cases.value.find((c) => c.id === qEditCaseId)
    if (targetCase) {
      router.replace({ path: '/cases' })
      openCaseDrawer(targetCase)
    }
  }
}

watch(() => projectState.currentProjectId, fetchAllProjectData, { immediate: true })

watch(
  () => route.query.editCaseId,
  (newId) => {
    const cid = Number(newId)
    if (!cid) return
    const found = cases.value.find((c) => c.id === cid)
    if (found) {
      router.replace({ path: '/cases' })
      openCaseDrawer(found)
    }
  }
)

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

function formatVarChip(varName) {
  return `{{${varName}}}`
}

async function copyPlaceholder(text) {
  try {
    if (window.isSecureContext && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    ElMessage.success(`已复制 ${text}`)
  } catch {
    ElMessage.warning(`复制失败，请手动复制：${text}`)
  }
}

async function ensureEngineFunctionsLoaded() {
  if (engineFunctions.value.length) return
  try {
    engineFunctions.value = await casesApi.engineFunctions()
  } catch {
    // 忽略非关键提示加载失败
  }
}

function formatAllCaseJson() {
  try {
    caseForm.headersText = JSON.stringify(JSON.parse(caseForm.headersText || '{}'), null, 2)
  } catch {
    ElMessage.warning('Headers 不是合法 JSON，无法格式化')
    return
  }
  try {
    caseForm.pathParamsText = JSON.stringify(JSON.parse(caseForm.pathParamsText || '{}'), null, 2)
  } catch {
    ElMessage.warning('Path Params 不是合法 JSON，无法格式化')
    return
  }
  try {
    caseForm.paramsText = JSON.stringify(JSON.parse(caseForm.paramsText || '{}'), null, 2)
  } catch {
    ElMessage.warning('Query Params 不是合法 JSON，无法格式化')
    return
  }
  if (caseForm.body_type !== 'raw') {
    try {
      caseForm.bodyText = JSON.stringify(JSON.parse(caseForm.bodyText || '{}'), null, 2)
    } catch {
      ElMessage.warning('Body 不是合法 JSON，无法格式化')
      return
    }
  }
  ElMessage.success('已格式化 JSON')
}

function openCaseDrawer(row = null) {
  editingCaseId.value = row ? row.id : null
  caseForm.endpoint_id = row ? row.endpoint_id : endpoints.value[0]?.id || null
  caseForm.name = row ? row.name : ''
  caseForm.category = row ? row.category : 'functional'
  caseForm.order_index = row ? row.order_index : (cases.value.length + 1) * 10
  caseForm.enabled = row ? row.enabled !== false : true
  caseForm.body_type = row?.body_type || 'json'
  caseForm.headersText = JSON.stringify(row?.request_headers || {}, null, 2)
  caseForm.pathParamsText = JSON.stringify(row?.path_params || {}, null, 2)
  caseForm.paramsText = JSON.stringify(row?.request_params || {}, null, 2)
  if (caseForm.body_type === 'raw' && typeof row?.request_body === 'string') {
    caseForm.bodyText = row.request_body
  } else {
    caseForm.bodyText = JSON.stringify(row?.request_body ?? {}, null, 2)
  }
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
  debugEnvId.value = selectedEnvId.value || envs.value[0]?.id || null
  debugResult.value = null
  ensureEngineFunctionsLoaded()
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

function parseCaseBody(text, bodyType) {
  if (bodyType === 'raw') {
    return { ok: true, value: String(text ?? '') }
  }
  if (bodyType === 'form' || bodyType === 'multipart') {
    const obj = parseJsonObject(text, bodyFieldLabel.value)
    return obj ? { ok: true, value: obj } : { ok: false, value: null }
  }
  try {
    const parsed = JSON.parse(text || '{}')
    if (typeof parsed !== 'object' || parsed === null) {
      ElMessage.warning('JSON Body 必须是 JSON 对象 {} 或数组 [...]')
      return { ok: false, value: null }
    }
    return { ok: true, value: parsed }
  } catch {
    ElMessage.warning('JSON Body 格式不正确')
    return { ok: false, value: null }
  }
}

function buildCasePayloadFromForm() {
  if (!caseForm.endpoint_id || !caseForm.name.trim()) {
    ElMessage.warning('请选择关联接口并填写用例名称')
    return null
  }
  const request_headers = parseJsonObject(caseForm.headersText, 'Headers')
  const path_params = parseJsonObject(caseForm.pathParamsText, 'Path Params')
  const request_params = parseJsonObject(caseForm.paramsText, 'Query Params')
  const parsedBody = parseCaseBody(caseForm.bodyText, caseForm.body_type)
  if (!request_headers || !path_params || !request_params || !parsedBody.ok) return null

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
      return null
    }
    const parsedExpected = parseExpectedValue(a.expectedText, a.operator, a.type)
    if (!parsedExpected.ok) {
      ElMessage.warning(`第 ${i + 1} 条断言：${parsedExpected.error}`)
      return null
    }
    assertions.push({
      type: a.type,
      operator: a.operator,
      expression: assertionNeedsExpression(a.type) ? expr || null : null,
      expected: parsedExpected.value,
    })
  }

  return {
    project_id: projectState.currentProjectId,
    endpoint_id: caseForm.endpoint_id,
    name: caseForm.name.trim(),
    category: caseForm.category,
    order_index: caseForm.order_index,
    enabled: Boolean(caseForm.enabled),
    body_type: caseForm.body_type || 'json',
    request_headers,
    path_params,
    request_params,
    request_body: parsedBody.value,
    extractors,
    assertions,
  }
}

async function saveCase() {
  const payload = buildCasePayloadFromForm()
  if (!payload) return

  saving.value = true
  try {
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

async function runCaseDebug() {
  if (!debugEnvId.value) {
    ElMessage.warning('请先选择试跑环境')
    return
  }
  const formPayload = buildCasePayloadFromForm()
  if (!formPayload) return

  debugging.value = true
  try {
    debugResult.value = await casesApi.debug(projectState.currentProjectId, {
      env_id: debugEnvId.value,
      endpoint_id: formPayload.endpoint_id,
      case_id: editingCaseId.value,
      name: formPayload.name,
      body_type: formPayload.body_type,
      request_headers: formPayload.request_headers,
      path_params: formPayload.path_params,
      request_params: formPayload.request_params,
      request_body: formPayload.request_body,
      extractors: formPayload.extractors,
      assertions: formPayload.assertions,
      include_dependencies: debugIncludeDeps.value,
    })
  } finally {
    debugging.value = false
  }
}

function formatDebugRule(rule) {
  if (!rule) return '-'
  const target = rule.expression ? `${rule.type}(${rule.expression})` : rule.type
  const expected = rule.expected !== undefined ? ` ${JSON.stringify(rule.expected)}` : ''
  return `${target} ${rule.operator}${expected}`
}

function formatDebugResponseBody(body) {
  if (!body) return '(空)'
  try {
    return JSON.stringify(JSON.parse(body), null, 2)
  } catch {
    return body
  }
}

async function toggleCaseEnabled(row, enabled) {
  await casesApi.update(row.id, { enabled })
  row.enabled = enabled
  ElMessage.success(enabled ? `已启用「${row.name}」` : `已停用「${row.name}」（全量回归将跳过）`)
}

async function cloneCase(row) {
  const cloned = await casesApi.clone(row.id)
  ElMessage.success(`已克隆用例「${cloned.name}」`)
  await fetchCases()
}

function caseNameById(caseId) {
  const found = cases.value.find((c) => c.id === caseId)
  return found ? `[#${found.order_index}] ${found.name}` : `用例 #${caseId}`
}

function appendCaseToSuite(caseId) {
  if (!caseId) return
  if (!suiteForm.caseIds.includes(caseId)) {
    suiteForm.caseIds.push(caseId)
  }
  suiteAddCaseId.value = null
}

function moveSuiteCase(idx, delta) {
  const target = idx + delta
  if (target < 0 || target >= suiteForm.caseIds.length) return
  const list = [...suiteForm.caseIds]
  const tmp = list[idx]
  list[idx] = list[target]
  list[target] = tmp
  suiteForm.caseIds = list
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

.disabled-case-text {
  color: #9ca3af;
  text-decoration: line-through;
}

.param-divider-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin: 14px 0 12px;
  padding-bottom: 6px;
  border-bottom: 1px solid #e5e7eb;
}

.param-divider-title {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.param-divider-actions {
  display: flex;
  gap: 6px;
}

.helper-popover {
  max-height: 360px;
  overflow-y: auto;
}

.helper-section-title {
  font-size: 12.5px;
  font-weight: 600;
  color: #111827;
  margin-bottom: 6px;
}

.helper-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.clickable-chip {
  cursor: pointer;
}

.helper-fn-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.helper-fn-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 5px 6px;
  border-radius: 4px;
  cursor: pointer;
}

.helper-fn-row:hover {
  background: #f3f4f6;
}

.fn-syntax {
  font-size: 12px;
  color: #2563eb;
}

.debug-panel {
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 12px;
  background: #f9fafb;
}

.debug-toolbar,
.debug-summary-line,
.debug-steps-pills,
.debug-vars-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.debug-result-box {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed #d1d5db;
}

.debug-steps-pills,
.debug-vars-row {
  margin-top: 8px;
}

.debug-code {
  margin: 0;
  padding: 10px;
  background: #111827;
  color: #e5e7eb;
  border-radius: 6px;
  font-size: 12px;
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.suite-case-picker {
  width: 100%;
}

.suite-ordered-list {
  margin-top: 8px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #ffffff;
  max-height: 220px;
  overflow-y: auto;
}

.suite-ordered-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid #f3f4f6;
  font-size: 12.5px;
}

.suite-ordered-item:last-child {
  border-bottom: none;
}

.suite-step-no {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: #eff6ff;
  color: #2563eb;
  font-weight: 600;
  font-size: 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.suite-step-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.suite-step-actions {
  display: flex;
  gap: 4px;
  flex-shrink: 0;
}
</style>
