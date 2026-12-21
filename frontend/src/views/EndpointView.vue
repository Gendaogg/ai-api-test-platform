<template>
  <el-card shadow="never" class="page-card">
    <template #header>
      <div class="toolbar">
        <div class="toolbar-left">
          <el-input
            v-model="keyword"
            placeholder="搜索接口名称或路径"
            clearable
            :prefix-icon="Search"
            style="width: 240px"
          />
          <el-select v-model="filterMethod" placeholder="全部方法" clearable style="width: 115px">
            <el-option v-for="m in ['GET', 'POST', 'PUT', 'DELETE', 'PATCH']" :key="m" :value="m" />
          </el-select>
          <el-select
            v-model="filterTag"
            placeholder="全部分组标签"
            clearable
            filterable
            style="width: 150px"
          >
            <el-option v-for="t in availableTags" :key="t" :label="t" :value="t" />
          </el-select>
        </div>

        <div class="toolbar-right">
          <el-popconfirm
            :title="batchDeleteConfirmTitle"
            @confirm="batchDeleteSelectedEndpoints"
          >
            <template #reference>
              <el-button
                type="danger"
                plain
                :icon="Delete"
                :loading="batchDeleting"
                :disabled="!selectedEndpoints.length || isReadOnlyViewer"
              >
                批量删除 ({{ selectedEndpoints.length }})
              </el-button>
            </template>
          </el-popconfirm>
          <el-button
            :icon="MagicStick"
            :disabled="!selectedEndpoints.length || isReadOnlyViewer"
            @click="openBatchAiDrawer"
          >
            批量 AI 生成 ({{ selectedEndpoints.length }})
          </el-button>
          <el-button
            :icon="DocumentCopy"
            :disabled="!projectState.currentProjectId || isReadOnlyViewer"
            @click="openCurlDialog"
          >
            导入 cURL
          </el-button>
          <el-button
            :icon="Upload"
            :disabled="!projectState.currentProjectId || isReadOnlyViewer"
            @click="openSwaggerDialog"
          >
            导入文档
          </el-button>
          <el-button
            type="primary"
            :icon="Plus"
            :disabled="!projectState.currentProjectId || isReadOnlyViewer"
            @click="openEndpointDialog()"
          >
            新增接口
          </el-button>
        </div>
      </div>
    </template>

    <el-empty v-if="!projectState.currentProjectId" description="请先在顶部选择或创建一个项目" />

    <template v-else>
      <el-table
        ref="endpointTableRef"
        :data="pagedEndpoints"
        row-key="id"
        v-loading="loading"
        border
        stripe
        empty-text="暂无接口，可点击右上角导入文档或手动新增"
        @selection-change="handleEndpointSelectionChange"
      >
        <el-table-column type="selection" width="46" :reserve-selection="true" />
        <el-table-column prop="id" label="ID" width="64" align="center" />
        <el-table-column prop="method" label="方法" width="90" align="center">
          <template #default="{ row }">
            <el-tag :type="methodTagType(row.method)" effect="light" size="small">
              {{ row.method }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="path" label="接口路径" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono-text">{{ row.path }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="接口名称 / 分组" min-width="200">
          <template #default="{ row }">
            <div class="ep-name-cell">
              <span>{{ row.name }}</span>
              <div v-if="(row.tags || []).length" class="ep-tag-list">
                <el-tag
                  v-for="tag in row.tags"
                  :key="tag"
                  size="small"
                  type="info"
                  effect="plain"
                  style="cursor: pointer"
                  @click="filterTag = tag"
                >
                  {{ tag }}
                </el-tag>
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="用例数" width="88" align="center">
          <template #default="{ row }">
            <el-button
              v-if="row.case_count > 0"
              type="success"
              link
              size="small"
              @click="router.push({ path: '/cases', query: { endpointId: String(row.id) } })"
            >
              {{ row.case_count }} 条
            </el-button>
            <el-tag v-else type="warning" effect="plain" size="small">0 条</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="业务说明" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="desc-text">{{ row.description || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" align="right" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              plain
              size="small"
              :icon="MagicStick"
              :disabled="isReadOnlyViewer"
              @click="openAiDrawer(row)"
            >
              AI 生成用例
            </el-button>
            <el-button
              type="primary"
              link
              size="small"
              :disabled="isReadOnlyViewer"
              @click="openEndpointDialog(row)"
            >
              编辑
            </el-button>
            <el-popconfirm title="确认删除该接口及关联用例？" @confirm="deleteEndpoint(row.id)">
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
          :total="filteredEndpoints.length"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next"
          background
        />
      </div>
    </template>

    <!-- 手动新增 / 编辑接口弹窗 -->
    <el-dialog
      v-model="endpointDialogVisible"
      :title="editingEndpointId ? '编辑接口' : '新增接口'"
      width="620px"
    >
      <el-form :model="epForm" label-width="96px">
        <el-form-item label="接口名称" required>
          <el-input v-model="epForm.name" placeholder="例如：用户登录" />
        </el-form-item>
        <el-form-item label="请求方法" required>
          <el-select v-model="epForm.method" style="width: 140px">
            <el-option v-for="m in ['GET', 'POST', 'PUT', 'DELETE', 'PATCH']" :key="m" :value="m" />
          </el-select>
        </el-form-item>
        <el-form-item label="接口路径" required>
          <el-input v-model="epForm.path" placeholder="例如：/api/mock-target/orders/1001" />
        </el-form-item>
        <el-form-item label="分组标签">
          <el-select
            v-model="epForm.tags"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="输入或选择接口分组标签（如 Auth、Orders）"
            style="width: 100%"
          >
            <el-option v-for="t in availableTags" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="业务说明">
          <el-input
            v-model="epForm.description"
            type="textarea"
            :rows="6"
            placeholder="供 AI 生成测试用例参考（导入 OpenAPI 时会自动提取参数约束与预期响应契约）"
          />
        </el-form-item>
        <el-form-item label="Headers JSON">
          <el-input v-model="epForm.headersText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="Params JSON">
          <el-input v-model="epForm.paramsText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="Body JSON">
          <el-input v-model="epForm.bodyText" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="endpointDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="saveEndpoint">保存</el-button>
      </template>
    </el-dialog>

    <!-- 粘贴 cURL 一键导入弹窗 -->
    <el-dialog
      v-model="curlDialogVisible"
      title="粘贴 cURL 命令导入接口与用例"
      width="660px"
    >
      <div class="swagger-tip">
        <span>支持 Chrome DevTools / Postman / Swagger 复制的 cURL（自动识别 JSON / Form / Multipart / Cookie / Basic Auth）：</span>
        <el-button type="primary" link @click="fillSampleCurl">填入演示 cURL</el-button>
      </div>
      <el-form label-width="112px">
        <el-form-item label="cURL 命令" required>
          <el-input
            v-model="curlForm.curl_command"
            type="textarea"
            :rows="7"
            placeholder="curl -X POST 'http://127.0.0.1:8000/api/mock-target/login' -H 'Content-Type: application/json' --data-raw '{&quot;username&quot;:&quot;tester01&quot;,&quot;password&quot;:&quot;123456&quot;}'"
          />
        </el-form-item>
        <el-form-item label="接口名称">
          <el-input v-model="curlForm.name" placeholder="可选，留空自动使用 Method + Path" />
        </el-form-item>
        <el-form-item label="分组标签">
          <el-select
            v-model="curlForm.tags"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="默认归入 cURL 分组"
            style="width: 100%"
          >
            <el-option v-for="t in availableTags" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="同步生成用例">
          <el-switch
            v-model="curlForm.create_case"
            active-text="同时生成可执行正向用例"
            inactive-text="仅导入接口定义"
          />
        </el-form-item>
        <el-form-item label="重复接口策略">
          <el-switch
            v-model="curlForm.overwrite"
            active-text="覆盖已有同路径接口"
            inactive-text="复用已有接口"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="curlDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="curlImporting" @click="submitCurlImport">
          解析并导入
        </el-button>
      </template>
    </el-dialog>

    <!-- 多格式接口文档导入弹窗（OpenAPI / Swagger / Postman，支持 YAML & JSON） -->
    <el-dialog
      v-model="swaggerDialogVisible"
      title="导入接口文档（OpenAPI / Swagger / Postman）"
      width="660px"
    >
      <div class="swagger-tip">
        <span>演示快捷入口：</span>
        <el-button type="primary" link @click="fillBuiltInMockSwagger">
          填入本平台内置靶场文档 (/openapi.json)
        </el-button>
      </div>

      <el-tabs v-model="swaggerTab">
        <el-tab-pane label="上传文件 (.yaml / .json)" name="file">
          <el-upload
            drag
            :auto-upload="false"
            :show-file-list="false"
            accept=".yaml,.yml,.json"
            :on-change="handleDocFileChange"
          >
            <el-icon class="el-icon--upload" :size="36"><UploadFilled /></el-icon>
            <div class="el-upload__text">
              将接口文档拖到此处，或 <em>点击选择本地文件</em>
            </div>
            <template #tip>
              <div class="el-upload__tip">
                支持 OpenAPI 3.x / Swagger 2.0（.yaml / .yml / .json）以及 Postman Collection v2.1（.json）
              </div>
            </template>
          </el-upload>
          <div v-if="swaggerForm.fileName" class="uploaded-file-bar">
            <el-tag type="success" effect="plain">已读取：{{ swaggerForm.fileName }}</el-tag>
            <span class="muted">{{ swaggerForm.fileContent.length }} 字符</span>
            <el-button type="info" link size="small" @click="clearUploadedFile">清除</el-button>
          </div>
        </el-tab-pane>

        <el-tab-pane label="粘贴 YAML / JSON" name="text">
          <el-input
            v-model="swaggerForm.rawText"
            type="textarea"
            :rows="9"
            placeholder="直接粘贴 OpenAPI YAML、OpenAPI JSON、Swagger 2.0 或 Postman Collection JSON 内容，系统自动识别格式"
          />
        </el-tab-pane>

        <el-tab-pane label="通过 URL 导入" name="url">
          <el-form label-width="110px">
            <el-form-item label="文档 URL" required>
              <el-input
                v-model="swaggerForm.spec_url"
                placeholder="支持 JSON 或 YAML，如 http://127.0.0.1:8000/openapi.json 或 /v3/api-docs.yaml"
              />
            </el-form-item>
          </el-form>
        </el-tab-pane>
      </el-tabs>

      <el-form label-width="116px" style="margin-top: 14px">
        <el-form-item label="路径前缀过滤">
          <el-input
            v-model="swaggerForm.path_prefix"
            placeholder="可选，如 /api/mock-target（留空导入全部接口）"
          />
        </el-form-item>
        <el-form-item label="拼接文档前缀">
          <el-switch
            v-model="swaggerForm.include_server_base_path"
            active-text="开启"
            inactive-text="忽略"
          />
          <span class="switch-hint">自动拼接 OpenAPI servers / basePath 前缀（如 /api）</span>
        </el-form-item>
        <el-form-item label="路径参数转换">
          <el-switch
            v-model="swaggerForm.convert_path_params"
            active-text="开启"
            inactive-text="保持原样"
          />
          <span class="switch-hint" v-pre>自动将 {id} 或 :id 转为引擎变量 {{id}}</span>
        </el-form-item>
        <el-form-item label="重复接口策略">
          <el-switch
            v-model="swaggerForm.overwrite"
            active-text="覆盖更新"
            inactive-text="自动跳过"
          />
        </el-form-item>
      </el-form>

      <!-- OpenAPI 契约变更 Diff 与受影响用例预览区 -->
      <div v-if="swaggerDiffResult" class="diff-preview-box">
        <div class="diff-summary-bar">
          <el-tag type="success" size="small">新增 {{ swaggerDiffResult.summary.added_count }}</el-tag>
          <el-tag type="warning" size="small">变更 {{ swaggerDiffResult.summary.modified_count }}</el-tag>
          <el-tag v-if="swaggerDiffResult.summary.breaking_count" type="danger" size="small">
            破坏性 {{ swaggerDiffResult.summary.breaking_count }}
          </el-tag>
          <el-tag type="info" size="small">移除 {{ swaggerDiffResult.summary.removed_count }}</el-tag>
          <el-tag type="info" effect="plain" size="small">
            无变化 {{ swaggerDiffResult.summary.unchanged_count }}
          </el-tag>
          <span class="diff-impact-tip">
            受影响存量用例：<strong>{{ swaggerDiffResult.summary.impacted_case_count }}</strong> 条
          </span>
        </div>

        <div v-if="swaggerDiffResult.modified.length" class="diff-section">
          <div class="diff-section-title">变更接口明细</div>
          <div v-for="item in swaggerDiffResult.modified" :key="`${item.method}-${item.path}`" class="diff-item">
            <div class="diff-item-head">
              <el-tag :type="item.breaking ? 'danger' : 'warning'" size="small" effect="light">
                {{ item.breaking ? '破坏性' : '兼容变更' }}
              </el-tag>
              <span class="mono-text">{{ item.method }} {{ item.path }}</span>
              <span v-if="item.impacted_cases.length" class="muted">
                影响 {{ item.impacted_cases.length }} 条用例
              </span>
            </div>
            <ul class="diff-change-list">
              <li v-for="(ch, ci) in item.changes" :key="ci">{{ ch.detail }}</li>
            </ul>
          </div>
        </div>

        <div v-if="swaggerDiffResult.removed.length" class="diff-section">
          <div class="diff-section-title">新文档中已移除/废弃的存量接口</div>
          <div v-for="item in swaggerDiffResult.removed" :key="`rm-${item.endpoint_id}`" class="diff-item">
            <span class="mono-text">{{ item.method }} {{ item.path }}</span>
            <span class="muted">
              （{{ item.name }}，关联 {{ item.impacted_cases.length }} 条用例）
            </span>
          </div>
        </div>
      </div>

      <template #footer>
        <el-button @click="swaggerDialogVisible = false">取消</el-button>
        <el-button :loading="diffing" @click="previewSwaggerDiff">
          预览变更 Diff
        </el-button>
        <el-button type="primary" :loading="importing" @click="submitSwaggerImport">
          解析并导入
        </el-button>
      </template>
    </el-dialog>

    <!-- AI 生成结构化用例预览抽屉 -->
    <el-drawer
      v-model="aiDrawerVisible"
      :title="`AI 生成测试用例 — ${aiTargetEndpoint?.name || ''}`"
      size="66%"
      destroy-on-close
    >
      <div v-if="aiTargetEndpoint" class="ai-drawer-body">
        <div class="ai-controls">
          <div v-if="aiConfig" class="ai-config-bar">
            <span class="control-label">当前接入点</span>
            <span class="mono-text">{{ aiConfig.base_url }}</span>
            <el-tag
              :type="aiConfig.api_key_configured ? 'success' : 'danger'"
              effect="plain"
              size="small"
            >
              Key: {{ aiConfig.api_key_masked }}
            </el-tag>
            <el-tooltip
              v-if="aiConfig.models_fetch_error"
              :content="aiConfig.models_fetch_error"
              placement="top"
            >
              <el-tag type="warning" effect="plain" size="small">
                本地兜底 ({{ aiConfig.available_models?.length || 0 }})
              </el-tag>
            </el-tooltip>
            <el-tag
              v-else
              :type="aiConfig.models_source === 'env_fallback' ? 'info' : 'success'"
              effect="plain"
              size="small"
            >
              {{ modelSourceLabel(aiConfig) }}
            </el-tag>
            <el-button
              size="small"
              link
              type="primary"
              :icon="Refresh"
              :loading="refreshingModels"
              @click="refreshAiModels"
            >
              刷新模型
            </el-button>
          </div>
          <div class="ai-target-line">
            <el-tag :type="methodTagType(aiTargetEndpoint.method)" effect="light" size="small">
              {{ aiTargetEndpoint.method }}
            </el-tag>
            <span class="mono-text">{{ aiTargetEndpoint.path }}</span>
            <span class="divider-dot" />
            <span class="control-label">模型</span>
            <el-select
              v-model="aiForm.model"
              filterable
              allow-create
              default-first-option
              placeholder="选择或输入模型 ID"
              size="small"
              style="width: 210px"
            >
              <el-option
                v-for="m in aiConfig?.available_models || []"
                :key="m"
                :label="m"
                :value="m"
              />
            </el-select>
            <span class="divider-dot" />
            <span class="control-label">生成条数</span>
            <el-input-number v-model="aiForm.count" :min="3" :max="8" size="small" />
          </div>

          <!-- 可选白盒试跑区：用户先手动试跑 1 次确认拿到正常响应，再喂给 AI -->
          <div class="probe-box">
            <div class="probe-header">
              <div class="probe-header-left">
                <span class="probe-title">步骤 1（推荐）：手动试跑一次采样真实响应</span>
                <el-select
                  v-model="aiForm.probeEnvId"
                  placeholder="选择测试环境"
                  size="small"
                  style="width: 210px"
                  :disabled="!projectEnvs.length"
                >
                  <el-option
                    v-for="env in projectEnvs"
                    :key="env.id"
                    :label="`${env.name} (${env.base_url})`"
                    :value="env.id"
                  />
                </el-select>
                <el-button
                  size="small"
                  :icon="VideoPlay"
                  :loading="probing"
                  :disabled="!aiForm.probeEnvId"
                  @click="runManualProbe"
                >
                  试跑一次
                </el-button>
                <el-button
                  type="primary"
                  link
                  size="small"
                  @click="showProbeParams = !showProbeParams"
                >
                  {{ showProbeParams ? '收起试跑参数' : '编辑试跑 Headers / Body' }}
                </el-button>
              </div>
              <el-button
                v-if="manualProbeResult"
                type="info"
                link
                size="small"
                @click="manualProbeResult = null"
              >
                清除样本
              </el-button>
            </div>

            <div v-if="showProbeParams" class="probe-editor">
              <el-row :gutter="10">
                <el-col :span="12">
                  <div class="probe-field-label">
                    Headers JSON（支持 <span v-pre>{{session_id}}</span> 等环境变量）
                  </div>
                  <el-input
                    v-model="probeParamsForm.headersText"
                    type="textarea"
                    :rows="3"
                    placeholder='例如：{"Cookie": "SESSION_ID={{session_id}}"}'
                  />
                </el-col>
                <el-col :span="12">
                  <div class="probe-field-label">Body JSON（GET/DELETE 可留空 {}）</div>
                  <el-input
                    v-model="probeParamsForm.bodyText"
                    type="textarea"
                    :rows="3"
                    placeholder="{}"
                  />
                </el-col>
              </el-row>
            </div>

            <div v-if="manualProbeResult" class="probe-result">
              <div class="probe-result-meta">
                <template v-if="manualProbeResult.ok">
                  <el-tag
                    :type="manualProbeResult.status_code >= 200 && manualProbeResult.status_code < 300 ? 'success' : 'warning'"
                    effect="light"
                    size="small"
                  >
                    真实返回 HTTP {{ manualProbeResult.status_code }}
                  </el-tag>
                  <span class="muted">{{ manualProbeResult.response_time_ms }} ms</span>
                  <el-tag
                    v-if="manualProbeResult.set_cookie_names?.length"
                    type="info"
                    effect="plain"
                    size="small"
                  >
                    Cookie: {{ manualProbeResult.set_cookie_names.join(', ') }}
                  </el-tag>
                  <span
                    v-if="manualProbeResult.status_code === 401 || manualProbeResult.status_code === 403"
                    class="probe-warn"
                  >
                    当前未通过鉴权！请点「编辑试跑 Headers / Body」补全 Cookie 或 Token 后重跑，再让 AI 生成
                  </span>
                  <span v-else class="probe-ok-tip">
                    生成用例时将自动携带此真实响应样本（不会重复发请求）
                  </span>
                </template>
                <template v-else>
                  <el-tag type="danger" effect="light" size="small">试跑失败</el-tag>
                  <span class="probe-warn">{{ manualProbeResult.error }}</span>
                </template>
              </div>
              <pre v-if="manualProbeResult.ok" class="code-block probe-code">{{ formatProbeBody(manualProbeResult.response_body_sample) }}</pre>
            </div>
          </div>

          <div class="ai-extra-row">
            <el-input
              v-model="aiForm.extra_requirement"
              placeholder="步骤 2（可选）：补充测试上下文（例如业务说明、预期异常状态码等）"
            />
            <el-button
              type="primary"
              :icon="MagicStick"
              :loading="aiGenerating"
              @click="runAiGenerate"
            >
              {{
                manualProbeResult?.ok
                  ? '基于真实响应生成用例'
                  : aiPreviewCases.length
                    ? '重新生成'
                    : '生成预览用例'
              }}
            </el-button>
          </div>
        </div>

        <div v-if="aiMeta" class="ai-meta">
          <el-tag type="info" effect="plain" size="small">模型：{{ aiMeta.model }}</el-tag>
          <el-tag type="success" effect="plain" size="small">
            校验通过（尝试 {{ aiMeta.attempts }} 次）
          </el-tag>
          <el-tag
            v-if="aiMeta.probe_summary?.ok"
            type="primary"
            effect="plain"
            size="small"
          >
            已采样 HTTP {{ aiMeta.probe_summary.status_code }}
            <template v-if="aiMeta.probe_summary.set_cookie_names?.length">
              · Cookie: {{ aiMeta.probe_summary.set_cookie_names.join(', ') }}
            </template>
          </el-tag>
          <el-tag
            v-else-if="aiMeta.probe_summary && !aiMeta.probe_summary.ok"
            type="warning"
            effect="plain"
            size="small"
          >
            采样失败（已降级普通生成）
          </el-tag>
          <span class="muted">
            已勾选 {{ selectedAiCases.length }} / {{ aiPreviewCases.length }} 条（勾选确认后才入库）
          </span>
        </div>

        <el-alert
          v-if="aiMeta?.extractor_warnings?.length"
          type="warning"
          show-icon
          :closable="false"
          :title="`探针反查提示（${aiMeta.extractor_warnings.length} 项待核对）`"
        >
          <ul class="warning-list">
            <li v-for="(w, wi) in aiMeta.extractor_warnings" :key="wi">{{ w }}</li>
          </ul>
        </el-alert>

        <el-table
          ref="aiTableRef"
          :data="aiPreviewCases"
          v-loading="aiGenerating"
          element-loading-text="正在生成正向、边界、安全三类用例并执行结构化校验..."
          border
          stripe
          max-height="500"
          empty-text="点击上方「生成预览用例」获取结构化建议"
          @selection-change="handleAiSelectionChange"
        >
          <el-table-column type="selection" width="46" />
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="expand-detail">
                <div v-if="Object.keys(row.path_params || {}).length">
                  <strong>Path Params：</strong>
                  <span class="mono-text">{{ JSON.stringify(row.path_params) }}</span>
                </div>
                <div><strong>Headers：</strong><span class="mono-text">{{ JSON.stringify(row.request_headers) }}</span></div>
                <div><strong>Params：</strong><span class="mono-text">{{ JSON.stringify(row.request_params) }}</span></div>
                <div><strong>Body：</strong><span class="mono-text">{{ JSON.stringify(row.request_body) }}</span></div>
                <div><strong>提取规则：</strong><span class="mono-text">{{ JSON.stringify(row.extractors) }}</span></div>
                <div><strong>断言规则：</strong><span class="mono-text">{{ JSON.stringify(row.assertions) }}</span></div>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="category" label="分类" width="98" align="center">
            <template #default="{ row }">
              <el-tag :type="categoryTagType(row.category)" effect="plain" size="small">
                {{ categoryLabel(row.category) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="用例名称" min-width="220">
            <template #default="{ row }">
              <el-input v-model="row.name" size="small" />
            </template>
          </el-table-column>
          <el-table-column label="顺序" width="110" align="center">
            <template #default="{ row }">
              <el-input-number v-model="row.order_index" :min="0" size="small" style="width: 90px" />
            </template>
          </el-table-column>
          <el-table-column label="断言数" width="76" align="center">
            <template #default="{ row }">{{ row.assertions?.length || 0 }}</template>
          </el-table-column>
        </el-table>
      </div>

      <template #footer>
        <div class="drawer-footer">
          <el-button @click="aiDrawerVisible = false">关闭</el-button>
          <el-button
            type="primary"
            :disabled="!selectedAiCases.length"
            :loading="aiSaving"
            @click="saveSelectedAiCases"
          >
            保存已勾选的 {{ selectedAiCases.length }} 条用例
          </el-button>
        </div>
      </template>
    </el-drawer>

    <!-- 批量 AI 生成测试用例抽屉（受控并发 2 + 进度条 + 分组预览勾选） -->
    <el-drawer
      v-model="batchAiDrawerVisible"
      :title="`批量 AI 生成测试用例（已选 ${batchItems.length} 个接口）`"
      size="72%"
      :close-on-click-modal="!batchRunning"
    >
      <div class="ai-drawer-body">
        <div class="ai-controls">
          <div v-if="aiConfig" class="ai-config-bar">
            <span class="control-label">当前接入点</span>
            <span class="mono-text">{{ aiConfig.base_url }}</span>
            <el-tag
              :type="aiConfig.api_key_configured ? 'success' : 'danger'"
              effect="plain"
              size="small"
            >
              Key: {{ aiConfig.api_key_masked }}
            </el-tag>
            <el-tooltip
              v-if="aiConfig.models_fetch_error"
              :content="aiConfig.models_fetch_error"
              placement="top"
            >
              <el-tag type="warning" effect="plain" size="small">
                本地兜底 ({{ aiConfig.available_models?.length || 0 }})
              </el-tag>
            </el-tooltip>
            <el-tag
              v-else
              :type="aiConfig.models_source === 'env_fallback' ? 'info' : 'success'"
              effect="plain"
              size="small"
            >
              {{ modelSourceLabel(aiConfig) }}
            </el-tag>
            <el-button
              size="small"
              link
              type="primary"
              :icon="Refresh"
              :loading="refreshingModels"
              :disabled="batchRunning"
              @click="refreshAiModels"
            >
              刷新模型
            </el-button>
            <span class="muted">受控并发度：2（防止限流与网关超时，仅预览不直接入库）</span>
          </div>

          <div class="ai-target-line">
            <span class="control-label">模型</span>
            <el-select
              v-model="batchForm.model"
              filterable
              allow-create
              default-first-option
              placeholder="选择或输入模型 ID"
              size="small"
              style="width: 210px"
              :disabled="batchRunning"
            >
              <el-option
                v-for="m in aiConfig?.available_models || []"
                :key="m"
                :label="m"
                :value="m"
              />
            </el-select>
            <span class="divider-dot" />
            <span class="control-label">每接口条数</span>
            <el-input-number
              v-model="batchForm.count"
              :min="3"
              :max="8"
              size="small"
              :disabled="batchRunning"
            />
            <span class="muted">
              预计约 {{ batchItems.length * batchForm.count }} 条（按 T0鉴权 → T1创建/读 → T2详改/刷新 → T3清理 分层链式生成）
            </span>
          </div>

          <div class="batch-probe-bar">
            <el-switch
              v-model="batchForm.autoProbe"
              size="small"
              :disabled="batchRunning || !projectEnvs.length"
              active-text="白盒链式接力试跑（推荐）"
              inactive-text="纯文档生成"
            />
            <el-select
              v-model="batchForm.probeEnvId"
              placeholder="选择试跑环境"
              size="small"
              style="width: 220px"
              :disabled="batchRunning || !batchForm.autoProbe || !projectEnvs.length"
            >
              <el-option
                v-for="env in projectEnvs"
                :key="env.id"
                :label="`${env.name} (${env.base_url})`"
                :value="env.id"
              />
            </el-select>
            <el-checkbox
              v-if="batchForm.autoProbe"
              v-model="batchForm.skipDestructiveProbe"
              size="small"
              :disabled="batchRunning"
            >
              跳过 DELETE / 登出试跑
            </el-checkbox>
            <span v-if="!projectEnvs.length" class="probe-warn">
              当前项目暂无环境，已切换为纯文档生成
            </span>
            <span v-else-if="batchForm.autoProbe" class="muted">
              真实 Token/ID 仅在服务端内存会话中接力，不透传给前端与大模型
            </span>
          </div>

          <div class="ai-extra-row">
            <el-input
              v-model="batchForm.extra_requirement"
              :disabled="batchRunning"
              placeholder="可选：本批统一补充要求（如鉴权 Cookie 名称、测试账号、通用状态码规则等）"
            />
            <el-button
              v-if="!batchRunning"
              type="primary"
              :icon="MagicStick"
              :disabled="!batchItems.length"
              @click="startBatchAiGenerate"
            >
              {{ batchCompletedCount > 0 ? '继续 / 补跑未完成项' : '开始分层链式生成' }}
            </el-button>
            <el-button
              v-else
              type="danger"
              plain
              @click="stopBatchAiGenerate"
            >
              停止继续
            </el-button>
          </div>

          <div v-if="batchRunning || batchCompletedCount > 0" class="batch-progress-bar">
            <el-progress
              :percentage="batchProgressPercent"
              :status="batchFailedCount > 0 && !batchRunning ? 'warning' : batchProgressPercent === 100 && batchFailedCount === 0 ? 'success' : undefined"
              :stroke-width="8"
              style="flex: 1"
            />
            <span class="muted">
              已完成 {{ batchCompletedCount }}/{{ batchItems.length }}（成功 {{ batchSuccessCount }}，失败 {{ batchFailedCount }}）
            </span>
          </div>
        </div>

        <!-- 入库前静态血缘体检横幅 -->
        <div v-if="batchLineageReport" class="batch-lineage-box">
          <el-alert
            :type="batchLineageReport.issue_count === 0 ? 'success' : 'warning'"
            show-icon
            :closable="false"
            :title="
              batchLineageReport.issue_count === 0
                ? `入库前血缘预检通过：已勾选的 ${batchLineageReport.total_cases} 条用例变量链路完整（0 断链 · 0 乱序）`
                : `入库前血缘预检发现 ${batchLineageReport.issue_count} 处断链/顺序风险（共 ${batchLineageReport.total_cases} 条已勾选用例）`
            "
          >
            <template v-if="batchLineageReport.issues?.length">
              <ul class="warning-list">
                <li v-for="(issue, idx) in batchLineageReport.issues.slice(0, 6)" :key="idx">
                  {{ issue.message }}
                </li>
                <li v-if="batchLineageReport.issues.length > 6" class="muted">
                  ... 其余 {{ batchLineageReport.issues.length - 6 }} 项风险
                </li>
              </ul>
            </template>
          </el-alert>
        </div>

        <el-collapse v-model="batchExpandedIds" class="batch-collapse">
          <el-collapse-item
            v-for="item in batchItems"
            :key="item.endpoint.id"
            :name="item.endpoint.id"
          >
            <template #title>
              <div class="batch-item-header">
                <div class="batch-item-left">
                  <el-tag :type="item.tierTagType" effect="plain" size="small">
                    {{ item.tierLabel }}
                  </el-tag>
                  <el-tag :type="batchStatusTagType(item.status)" effect="light" size="small">
                    {{ batchStatusLabel(item.status) }}
                  </el-tag>
                  <el-tag :type="methodTagType(item.endpoint.method)" effect="light" size="small">
                    {{ item.endpoint.method }}
                  </el-tag>
                  <span class="mono-text">{{ item.endpoint.path }}</span>
                  <span class="batch-ep-name">{{ item.endpoint.name }}</span>
                </div>
                <div class="batch-item-right">
                  <el-tag
                    v-if="item.probeSummary?.ok"
                    :type="item.probeSummary.status_code >= 200 && item.probeSummary.status_code < 300 ? 'success' : 'warning'"
                    effect="plain"
                    size="small"
                  >
                    探针 {{ item.probeSummary.status_code }}
                  </el-tag>
                  <el-tag
                    v-else-if="item.probeSummary?.skipped"
                    type="info"
                    effect="plain"
                    size="small"
                  >
                    跳过试跑
                  </el-tag>
                  <el-tag
                    v-if="item.relayVarNames?.length"
                    type="primary"
                    effect="plain"
                    size="small"
                  >
                    接力: {{ item.relayVarNames.join(', ') }}
                  </el-tag>
                  <el-tag
                    v-if="item.extractorWarnings?.length"
                    type="warning"
                    effect="light"
                    size="small"
                  >
                    {{ item.extractorWarnings.length }} 项待核对
                  </el-tag>
                  <span v-if="item.status === 'success'" class="muted">
                    已选 {{ item.cases.filter((c) => c._selected).length }} / {{ item.cases.length }} 条
                  </span>
                  <el-button
                    v-if="item.status === 'error' || item.status === 'cancelled'"
                    type="primary"
                    link
                    size="small"
                    :disabled="batchRunning"
                    @click.stop="retrySingleBatchItem(item)"
                  >
                    重试
                  </el-button>
                </div>
              </div>
            </template>

            <div class="batch-item-body">
              <el-alert
                v-if="item.status === 'error'"
                type="error"
                :closable="false"
                show-icon
                :title="`生成失败：${item.error}`"
              />
              <div v-else-if="item.status === 'running'" class="muted" style="padding: 8px 4px">
                正在执行白盒采样、大模型生成与真实响应反查自愈校验...
              </div>
              <div v-else-if="item.status === 'pending'" class="muted" style="padding: 8px 4px">
                排队等待中（将在上游分层完成后接力执行）...
              </div>
              <div v-else-if="item.status === 'cancelled'" class="muted" style="padding: 8px 4px">
                已中止，可点击右侧「重试」单独生成。
              </div>

              <template v-else-if="item.cases.length">
                <el-alert
                  v-if="item.extractorWarnings?.length"
                  type="warning"
                  :closable="false"
                  show-icon
                  style="margin-bottom: 8px"
                  title="以下提取规则或结构断言在真实探针响应中未匹配，建议入库前核对："
                >
                  <ul class="warning-list">
                    <li v-for="(w, wi) in item.extractorWarnings" :key="wi">{{ w }}</li>
                  </ul>
                </el-alert>

                <el-table
                  :data="item.cases"
                  border
                  stripe
                  size="small"
                >
                  <el-table-column width="48" align="center">
                    <template #header>
                      <el-checkbox
                        :model-value="item.cases.every((c) => c._selected)"
                        :indeterminate="item.cases.some((c) => c._selected) && !item.cases.every((c) => c._selected)"
                        @change="(val) => toggleGroupCases(item, val)"
                      />
                    </template>
                    <template #default="{ row }">
                      <el-checkbox v-model="row._selected" />
                    </template>
                  </el-table-column>
                  <el-table-column type="expand">
                    <template #default="{ row }">
                      <div class="expand-detail">
                        <div v-if="Object.keys(row.path_params || {}).length">
                          <strong>Path Params：</strong>
                          <span class="mono-text">{{ JSON.stringify(row.path_params) }}</span>
                        </div>
                        <div><strong>Headers：</strong><span class="mono-text">{{ JSON.stringify(row.request_headers) }}</span></div>
                        <div><strong>Params：</strong><span class="mono-text">{{ JSON.stringify(row.request_params) }}</span></div>
                        <div><strong>Body：</strong><span class="mono-text">{{ JSON.stringify(row.request_body) }}</span></div>
                        <div><strong>提取规则：</strong><span class="mono-text">{{ JSON.stringify(row.extractors) }}</span></div>
                        <div><strong>断言规则：</strong><span class="mono-text">{{ JSON.stringify(row.assertions) }}</span></div>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column prop="category" label="分类" width="92" align="center">
                    <template #default="{ row }">
                      <el-tag :type="categoryTagType(row.category)" effect="plain" size="small">
                        {{ categoryLabel(row.category) }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="用例名称" min-width="210">
                    <template #default="{ row }">
                      <el-input v-model="row.name" size="small" />
                    </template>
                  </el-table-column>
                  <el-table-column label="顺序" width="102" align="center">
                    <template #default="{ row }">
                      <el-input-number v-model="row.order_index" :min="0" size="small" style="width: 84px" />
                    </template>
                  </el-table-column>
                  <el-table-column label="断言数" width="68" align="center">
                    <template #default="{ row }">{{ row.assertions?.length || 0 }}</template>
                  </el-table-column>
                </el-table>
              </template>
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>

      <template #footer>
        <div class="drawer-footer">
          <span class="muted" style="margin-right: auto">
            共勾选 {{ totalBatchSelectedCases.length }} 条用例等待入库
          </span>
          <el-button
            :disabled="!totalBatchSelectedCases.length || batchRunning"
            :loading="batchLineageChecking"
            @click="runBatchPreviewLineage(true)"
          >
            入库前血缘预检
          </el-button>
          <el-button :disabled="batchRunning" @click="batchAiDrawerVisible = false">关闭</el-button>
          <el-button
            type="primary"
            :disabled="!totalBatchSelectedCases.length || batchRunning"
            :loading="batchSaving"
            @click="saveSelectedBatchCases"
          >
            批量保存已勾选的 {{ totalBatchSelectedCases.length }} 条用例
          </el-button>
        </div>
      </template>
    </el-drawer>
  </el-card>
</template>

<script setup>
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Delete,
  DocumentCopy,
  MagicStick,
  Plus,
  Refresh,
  Search,
  Upload,
  UploadFilled,
  VideoPlay,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { aiApi, casesApi, endpointsApi, envsApi } from '../api'
import { isReadOnlyViewer, loadProjects, projectState } from '../stores/projectState'

const route = useRoute()
const router = useRouter()

const endpoints = ref([])
const loading = ref(false)
const submitting = ref(false)
const batchDeleting = ref(false)

const keyword = ref('')
const filterMethod = ref('')
const filterTag = ref('')
const currentPage = ref(1)
const pageSize = ref(10)
const endpointTableRef = ref(null)
const selectedEndpoints = ref([])

const endpointDialogVisible = ref(false)
const editingEndpointId = ref(null)
const epForm = reactive({
  name: '',
  method: 'GET',
  path: '',
  tags: [],
  description: '',
  headersText: '{}',
  paramsText: '{}',
  bodyText: '{}',
})

const curlDialogVisible = ref(false)
const curlImporting = ref(false)
const curlForm = reactive({
  curl_command: '',
  name: '',
  tags: ['cURL'],
  create_case: true,
  overwrite: false,
})

const swaggerDialogVisible = ref(false)
const swaggerTab = ref('file')
const importing = ref(false)
const diffing = ref(false)
const swaggerDiffResult = ref(null)
const swaggerForm = reactive({
  spec_url: '',
  rawText: '',
  fileName: '',
  fileContent: '',
  path_prefix: '',
  overwrite: true,
  convert_path_params: true,
  include_server_base_path: true,
})

const aiDrawerVisible = ref(false)
const aiTargetEndpoint = ref(null)
const aiGenerating = ref(false)
const aiSaving = ref(false)
const probing = ref(false)
const showProbeParams = ref(false)
const manualProbeResult = ref(null)
const aiConfig = ref(null)
const refreshingModels = ref(false)
const projectEnvs = ref([])
const probeParamsForm = reactive({
  headersText: '{}',
  bodyText: '{}',
})
const aiForm = reactive({
  count: 6,
  extra_requirement: '',
  model: '',
  probeEnvId: null,
})
const aiMeta = ref(null)
const aiPreviewCases = ref([])
const selectedAiCases = ref([])
const aiTableRef = ref(null)

const MAX_BATCH_ENDPOINTS = 10
const BATCH_CONCURRENCY = 2
const batchAiDrawerVisible = ref(false)
const batchRunning = ref(false)
const batchAborted = ref(false)
const batchSaving = ref(false)
const batchItems = ref([])
const batchExpandedIds = ref([])
const batchSessionId = ref('')
const batchProducedVars = ref([])
const batchLineageChecking = ref(false)
const batchLineageReport = ref(null)
const batchForm = reactive({
  count: 4,
  model: '',
  extra_requirement: '',
  probeEnvId: null,
  autoProbe: false,
  skipDestructiveProbe: true,
})

const batchSuccessCount = computed(
  () => batchItems.value.filter((i) => i.status === 'success').length
)
const batchFailedCount = computed(
  () => batchItems.value.filter((i) => i.status === 'error').length
)
const batchCompletedCount = computed(
  () => batchItems.value.filter((i) => ['success', 'error', 'cancelled'].includes(i.status)).length
)
const batchProgressPercent = computed(() => {
  if (!batchItems.value.length) return 0
  return Math.round((batchCompletedCount.value / batchItems.value.length) * 100)
})
const totalBatchSelectedCases = computed(() => {
  const list = []
  for (const item of batchItems.value) {
    if (item.status !== 'success') continue
    for (const c of item.cases) {
      if (c._selected) list.push(c)
    }
  }
  return list
})

const batchDeleteConfirmTitle = computed(() => {
  const epCount = selectedEndpoints.value.length
  const totalCases = selectedEndpoints.value.reduce(
    (sum, ep) => sum + Number(ep.case_count || 0),
    0
  )
  return totalCases > 0
    ? `确认批量删除已勾选的 ${epCount} 个接口（将同步级联清理 ${totalCases} 条关联用例）？`
    : `确认批量删除已勾选的 ${epCount} 个接口？`
})

const availableTags = computed(() => {
  const tagSet = new Set()
  for (const ep of endpoints.value) {
    for (const t of ep.tags || []) {
      if (t) tagSet.add(t)
    }
  }
  return Array.from(tagSet).sort()
})

const filteredEndpoints = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return endpoints.value.filter((ep) => {
    const matchMethod = !filterMethod.value || ep.method === filterMethod.value
    const matchTag = !filterTag.value || (ep.tags || []).includes(filterTag.value)
    const matchKw =
      !kw ||
      ep.name.toLowerCase().includes(kw) ||
      ep.path.toLowerCase().includes(kw)
    return matchMethod && matchTag && matchKw
  })
})

const pagedEndpoints = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return filteredEndpoints.value.slice(start, start + pageSize.value)
})

watch([keyword, filterMethod, filterTag], () => {
  currentPage.value = 1
})

watch(
  () => filteredEndpoints.value.length,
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

async function fetchEndpoints() {
  currentPage.value = 1
  if (endpointTableRef.value) endpointTableRef.value.clearSelection()
  selectedEndpoints.value = []
  if (!projectState.currentProjectId) {
    endpoints.value = []
    return
  }
  loading.value = true
  try {
    endpoints.value = await endpointsApi.list(projectState.currentProjectId)
    const aiEpId = Number(route.query.aiEndpointId)
    if (aiEpId && !isReadOnlyViewer.value) {
      const target = endpoints.value.find((e) => e.id === aiEpId)
      if (target) {
        router.replace({ path: '/endpoints' })
        openAiDrawer(target)
      }
    }
  } finally {
    loading.value = false
  }
}

watch(() => projectState.currentProjectId, fetchEndpoints, { immediate: true })

function openEndpointDialog(row = null) {
  editingEndpointId.value = row ? row.id : null
  epForm.name = row ? row.name : ''
  epForm.method = row ? row.method : 'GET'
  epForm.path = row ? row.path : ''
  epForm.tags = row ? [...(row.tags || [])] : []
  epForm.description = row ? row.description || '' : ''
  epForm.headersText = JSON.stringify(row?.headers_schema || {}, null, 2)
  epForm.paramsText = JSON.stringify(row?.params_schema || {}, null, 2)
  epForm.bodyText = JSON.stringify(row?.body_schema ?? {}, null, 2)
  endpointDialogVisible.value = true
}

function openCurlDialog() {
  curlForm.curl_command = ''
  curlForm.name = ''
  curlForm.tags = ['cURL']
  curlForm.create_case = true
  curlForm.overwrite = false
  curlDialogVisible.value = true
}

function fillSampleCurl() {
  curlForm.curl_command = `curl -X POST 'http://127.0.0.1:8000/api/mock-target/login' \\
  -H 'Content-Type: application/json' \\
  --data-raw '{"username":"tester01","password":"123456"}'`
  curlForm.name = '靶场登录 (cURL)'
}

async function submitCurlImport() {
  if (!curlForm.curl_command.trim()) {
    ElMessage.warning('请先粘贴 cURL 命令')
    return
  }
  curlImporting.value = true
  try {
    const res = await endpointsApi.importCurl(projectState.currentProjectId, {
      curl_command: curlForm.curl_command.trim(),
      name: curlForm.name.trim() || null,
      tags: curlForm.tags,
      create_case: curlForm.create_case,
      overwrite: curlForm.overwrite,
    })
    ElMessage.success(res.message)
    curlDialogVisible.value = false
    await fetchEndpoints()
  } finally {
    curlImporting.value = false
  }
}

function parseJsonOrWarn(text, fieldName, allowArray = false) {
  try {
    const parsed = JSON.parse(text || '{}')
    if (typeof parsed !== 'object' || parsed === null || (!allowArray && Array.isArray(parsed))) {
      ElMessage.warning(
        allowArray
          ? `${fieldName} 必须是 JSON 对象或数组（例如 {} 或 []）`
          : `${fieldName} 必须是 JSON 对象（例如 {}）`
      )
      return null
    }
    return parsed
  } catch {
    ElMessage.warning(`${fieldName} 不是合法的 JSON 格式`)
    return null
  }
}

async function saveEndpoint() {
  if (!epForm.name.trim() || !epForm.path.trim()) {
    ElMessage.warning('请填写接口名称和路径')
    return
  }
  const headers_schema = parseJsonOrWarn(epForm.headersText, 'Headers JSON')
  const params_schema = parseJsonOrWarn(epForm.paramsText, 'Params JSON')
  const body_schema = parseJsonOrWarn(epForm.bodyText, 'Body JSON', true)
  if (!headers_schema || !params_schema || !body_schema) return

  submitting.value = true
  try {
    const payload = {
      name: epForm.name.trim(),
      method: epForm.method,
      path: epForm.path.trim(),
      tags: epForm.tags,
      description: epForm.description.trim() || null,
      headers_schema,
      params_schema,
      body_schema,
    }
    if (editingEndpointId.value) {
      await endpointsApi.update(editingEndpointId.value, payload)
      ElMessage.success('接口已更新')
    } else {
      await endpointsApi.create(projectState.currentProjectId, payload)
      ElMessage.success('接口已创建')
    }
    endpointDialogVisible.value = false
    await fetchEndpoints()
  } finally {
    submitting.value = false
  }
}

async function deleteEndpoint(endpointId) {
  await endpointsApi.remove(endpointId)
  ElMessage.success('接口已删除')
  await fetchEndpoints()
}

async function batchDeleteSelectedEndpoints() {
  if (!selectedEndpoints.value.length) return
  batchDeleting.value = true
  try {
    const ids = selectedEndpoints.value.map((ep) => ep.id)
    const res = await endpointsApi.batchDelete(ids)
    const caseTip =
      res.deleted_cases_count > 0 ? `，同步清理 ${res.deleted_cases_count} 条关联用例` : ''
    ElMessage.success(`已批量删除 ${res.deleted_count} 个接口${caseTip}`)
    await fetchEndpoints()
  } finally {
    batchDeleting.value = false
  }
}

function openSwaggerDialog() {
  swaggerTab.value = 'file'
  swaggerDiffResult.value = null
  swaggerDialogVisible.value = true
}

function fillBuiltInMockSwagger() {
  swaggerTab.value = 'url'
  swaggerForm.spec_url = 'http://127.0.0.1:8000/openapi.json'
  swaggerForm.path_prefix = '/api/mock-target'
  swaggerForm.overwrite = true
  swaggerForm.convert_path_params = true
}

function handleDocFileChange(uploadFile) {
  const rawFile = uploadFile.raw
  if (!rawFile) return
  const reader = new FileReader()
  reader.onload = (event) => {
    swaggerForm.fileName = rawFile.name
    swaggerForm.fileContent = String(event.target?.result || '')
  }
  reader.onerror = () => {
    ElMessage.error('读取文件失败，请重试')
  }
  reader.readAsText(rawFile, 'utf-8')
}

function clearUploadedFile() {
  swaggerForm.fileName = ''
  swaggerForm.fileContent = ''
}

function buildSwaggerRequestPayload() {
  const payload = {
    path_prefix: swaggerForm.path_prefix.trim() || null,
    overwrite: swaggerForm.overwrite,
    convert_path_params: swaggerForm.convert_path_params,
    include_server_base_path: swaggerForm.include_server_base_path,
    sync_project_description: true,
  }
  if (swaggerTab.value === 'url') {
    if (!swaggerForm.spec_url.trim()) {
      ElMessage.warning('请输入文档 URL 地址')
      return null
    }
    payload.spec_url = swaggerForm.spec_url.trim()
  } else if (swaggerTab.value === 'file') {
    if (!swaggerForm.fileContent.trim()) {
      ElMessage.warning('请先选择或拖入 .yaml / .yml / .json 文件')
      return null
    }
    payload.raw_content = swaggerForm.fileContent
  } else {
    if (!swaggerForm.rawText.trim()) {
      ElMessage.warning('请粘贴 YAML 或 JSON 接口文档内容')
      return null
    }
    payload.raw_content = swaggerForm.rawText
  }
  return payload
}

async function previewSwaggerDiff() {
  const payload = buildSwaggerRequestPayload()
  if (!payload) return
  diffing.value = true
  try {
    swaggerDiffResult.value = await endpointsApi.diffSwagger(
      projectState.currentProjectId,
      payload
    )
  } finally {
    diffing.value = false
  }
}

async function submitSwaggerImport() {
  const payload = buildSwaggerRequestPayload()
  if (!payload) return

  importing.value = true
  try {
    const res = await endpointsApi.importSwagger(projectState.currentProjectId, payload)
    const syncNote = res.project_description_synced ? '（已自动同步文档全局说明到项目描述）' : ''
    ElMessage.success(
      `[${String(res.detected_format || 'openapi').toUpperCase()}] 导入完成：新增 ${res.created_count} 条，更新 ${res.updated_count} 条，跳过 ${res.skipped_count} 条${syncNote}`
    )
    swaggerDialogVisible.value = false
    await fetchEndpoints()
    if (res.project_description_synced) {
      await loadProjects()
    }
  } finally {
    importing.value = false
  }
}

function formatProbeBody(sample) {
  if (sample === null || sample === undefined || sample === '') return '(空响应体，例如 204 No Content)'
  if (typeof sample === 'string') return sample
  return JSON.stringify(sample, null, 2)
}

function modelSourceLabel(cfg) {
  const cnt = cfg?.available_models?.length || 0
  if (cfg?.models_source === 'remote') return `已自动拉取 ${cnt} 个模型`
  if (cfg?.models_source === 'cache') return `远程模型缓存 (${cnt})`
  return `本地配置 (${cnt})`
}

async function refreshAiModels() {
  refreshingModels.value = true
  try {
    const cfg = await aiApi.getConfig(true)
    aiConfig.value = cfg
    if (!aiForm.model) aiForm.model = cfg.default_model
    if (!batchForm.model) batchForm.model = cfg.default_model
    if (cfg.models_source === 'remote') {
      ElMessage.success(`已从接入点拉取 ${cfg.available_models.length} 个可用模型`)
    } else if (cfg.models_fetch_error) {
      ElMessage.warning(cfg.models_fetch_error)
    } else {
      ElMessage.info('未配置有效 API Key，已使用本地模型列表')
    }
  } finally {
    refreshingModels.value = false
  }
}

async function openAiDrawer(endpoint) {
  aiTargetEndpoint.value = endpoint
  aiForm.count = 6
  aiForm.extra_requirement = ''
  manualProbeResult.value = null
  showProbeParams.value = false
  probeParamsForm.headersText = JSON.stringify(endpoint.headers_schema || {}, null, 2)
  probeParamsForm.bodyText = JSON.stringify(endpoint.body_schema || {}, null, 2)
  aiMeta.value = null
  aiPreviewCases.value = []
  selectedAiCases.value = []
  aiDrawerVisible.value = true
  try {
    const [cfg, envList] = await Promise.all([
      aiApi.getConfig(),
      projectState.currentProjectId ? envsApi.list(projectState.currentProjectId) : Promise.resolve([]),
    ])
    aiConfig.value = cfg
    projectEnvs.value = envList
    if (!aiForm.model) {
      aiForm.model = cfg.default_model
    }
    if (!envList.some((e) => e.id === aiForm.probeEnvId)) {
      aiForm.probeEnvId = envList.length > 0 ? envList[0].id : null
    }
  } catch {
    // 忽略非关键配置拉取失败
  }
}

async function runManualProbe() {
  if (!aiTargetEndpoint.value || !aiForm.probeEnvId) return
  const headers = parseJsonOrWarn(probeParamsForm.headersText, '试跑 Headers JSON')
  const body = parseJsonOrWarn(probeParamsForm.bodyText, '试跑 Body JSON', true)
  if (!headers || !body) return

  probing.value = true
  try {
    const res = await endpointsApi.probe(aiTargetEndpoint.value.id, {
      env_id: aiForm.probeEnvId,
      headers,
      body,
    })
    manualProbeResult.value = res
    if (res.ok && (res.status_code === 401 || res.status_code === 403)) {
      showProbeParams.value = true
      ElMessage.warning(`试跑返回 HTTP ${res.status_code}，请补充鉴权 Headers 后再试跑`)
    } else if (res.ok) {
      ElMessage.success(`试跑完成：HTTP ${res.status_code}，现可点击生成精准用例`)
    }
  } finally {
    probing.value = false
  }
}

async function runAiGenerate() {
  if (!aiTargetEndpoint.value) return
  aiGenerating.value = true
  try {
    const res = await endpointsApi.aiGenerateCases(aiTargetEndpoint.value.id, {
      count: aiForm.count,
      extra_requirement: aiForm.extra_requirement.trim() || null,
      model: aiForm.model.trim() || null,
      probe_sample: manualProbeResult.value?.ok ? manualProbeResult.value : null,
    })
    aiMeta.value = {
      model: res.model,
      attempts: res.attempts,
      probe_summary: res.probe_summary,
      extractor_warnings: res.extractor_warnings || [],
    }
    aiPreviewCases.value = res.cases || []
    await nextTick()
    if (aiTableRef.value) {
      aiTableRef.value.clearSelection()
      aiPreviewCases.value.forEach((row) => aiTableRef.value.toggleRowSelection(row, true))
    }
    ElMessage.success(`已生成 ${aiPreviewCases.value.length} 条结构化用例，请审核勾选后保存`)
  } finally {
    aiGenerating.value = false
  }
}

function handleAiSelectionChange(rows) {
  selectedAiCases.value = rows
}

async function saveSelectedAiCases() {
  if (!selectedAiCases.value.length) return
  aiSaving.value = true
  try {
    await casesApi.batchCreate(selectedAiCases.value)
    ElMessage.success(`已保存 ${selectedAiCases.value.length} 条用例`)
    aiDrawerVisible.value = false
    router.push('/cases')
  } finally {
    aiSaving.value = false
  }
}

function handleEndpointSelectionChange(rows) {
  selectedEndpoints.value = rows
}

function batchStatusTagType(status) {
  const map = {
    pending: 'info',
    running: 'warning',
    success: 'success',
    error: 'danger',
    cancelled: 'info',
  }
  return map[status] || 'info'
}

function batchStatusLabel(status) {
  const map = {
    pending: '等待中',
    running: '生成中',
    success: '已完成',
    error: '失败',
    cancelled: '已中止',
  }
  return map[status] || status
}

function createBatchSessionId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `batch-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

function classifyBatchEndpoint(ep) {
  const path = String(ep.path || '').toLowerCase()
  const method = String(ep.method || 'GET').toUpperCase()
  const hasPathParam = path.includes('{{') || /\{[a-z0-9_]+\}/i.test(path)

  if (
    path.includes('/login') ||
    path.includes('/signin') ||
    path.includes('/sign-in') ||
    path.includes('/oauth/token') ||
    path.includes('/auth/token') ||
    path.endsWith('login')
  ) {
    return { tier: 0, subPriority: 0, tierLabel: 'T0 鉴权', tierTagType: 'primary' }
  }
  if (
    method === 'DELETE' ||
    path.includes('/logout') ||
    path.includes('/signout') ||
    path.includes('/sign-out') ||
    path.includes('/revoke')
  ) {
    return {
      tier: 3,
      subPriority: path.includes('logout') || path.includes('signout') ? 2 : 1,
      tierLabel: 'T3 清理',
      tierTagType: 'danger',
    }
  }
  if (path.includes('refresh')) {
    return { tier: 2, subPriority: 0, tierLabel: 'T2 详改', tierTagType: 'warning' }
  }
  if (method === 'POST' && !hasPathParam) {
    return { tier: 1, subPriority: 0, tierLabel: 'T1 创建', tierTagType: 'success' }
  }
  if (method === 'GET' && !hasPathParam) {
    return { tier: 1, subPriority: 1, tierLabel: 'T1 列表', tierTagType: 'success' }
  }
  return { tier: 2, subPriority: 1, tierLabel: 'T2 详改', tierTagType: 'warning' }
}

async function openBatchAiDrawer() {
  if (!selectedEndpoints.value.length) return
  if (selectedEndpoints.value.length > MAX_BATCH_ENDPOINTS) {
    ElMessage.warning(
      `为控制响应耗时与 Token 消耗，单次最多批量生成 ${MAX_BATCH_ENDPOINTS} 个接口（当前已选 ${selectedEndpoints.value.length} 个）`
    )
    return
  }

  // 四层 RESTful 分层排序：T0 鉴权登录 -> T1 无参创建/列表 -> T2 带参详改/刷新 -> T3 DELETE/登出
  const ordered = [...selectedEndpoints.value]
    .map((ep) => ({ ep, meta: classifyBatchEndpoint(ep) }))
    .sort(
      (a, b) =>
        a.meta.tier - b.meta.tier ||
        a.meta.subPriority - b.meta.subPriority ||
        a.ep.id - b.ep.id
    )

  batchItems.value = ordered.map(({ ep, meta }, idx) => ({
    orderOffset: idx * 100,
    tier: meta.tier,
    subPriority: meta.subPriority,
    tierLabel: meta.tierLabel,
    tierTagType: meta.tierTagType,
    endpoint: ep,
    status: 'pending',
    error: '',
    probeSummary: null,
    relayVarNames: [],
    extractorWarnings: [],
    cases: [],
  }))
  batchExpandedIds.value = []
  batchAborted.value = false
  batchSessionId.value = createBatchSessionId()
  batchProducedVars.value = []
  batchLineageReport.value = null
  batchForm.count = 4
  batchForm.extra_requirement = ''
  batchForm.skipDestructiveProbe = true
  batchAiDrawerVisible.value = true

  try {
    const [cfg, envList] = await Promise.all([
      aiApi.getConfig(),
      projectState.currentProjectId
        ? envsApi.list(projectState.currentProjectId)
        : Promise.resolve([]),
    ])
    aiConfig.value = cfg
    projectEnvs.value = envList
    if (!batchForm.model) {
      batchForm.model = cfg.default_model
    }
    if (!envList.some((e) => e.id === batchForm.probeEnvId)) {
      batchForm.probeEnvId = envList.length > 0 ? envList[0].id : null
    }
    batchForm.autoProbe = envList.length > 0
  } catch {
    // 忽略配置拉取失败
  }
}

function recordProducedVarsFromItem(item) {
  const varSet = new Set(batchProducedVars.value)
  for (const name of item.relayVarNames || []) {
    if (name) varSet.add(name)
  }
  for (const c of item.cases || []) {
    for (const ext of c.extractors || []) {
      if (ext?.var_name) varSet.add(String(ext.var_name).trim())
    }
  }
  batchProducedVars.value = Array.from(varSet).sort()
}

async function runSingleBatchItem(item) {
  item.status = 'running'
  item.error = ''
  item.probeSummary = null
  item.relayVarNames = []
  item.extractorWarnings = []
  try {
    const useAutoProbe = Boolean(batchForm.autoProbe && batchForm.probeEnvId)
    const reqBody = {
      count: batchForm.count,
      extra_requirement: batchForm.extra_requirement.trim() || null,
      model: batchForm.model.trim() || null,
      extra_produced_vars: [...batchProducedVars.value],
    }
    if (useAutoProbe) {
      reqBody.probe_env_id = batchForm.probeEnvId
      reqBody.auto_probe = true
      reqBody.skip_destructive_probe = batchForm.skipDestructiveProbe
      reqBody.batch_session_id = batchSessionId.value
    }
    const res = await endpointsApi.aiGenerateCases(item.endpoint.id, reqBody)
    item.probeSummary = res.probe_summary || null
    item.relayVarNames = res.extracted_relay_var_names || []
    item.extractorWarnings = res.extractor_warnings || []
    item.cases = (res.cases || []).map((c, idx) => ({
      ...c,
      order_index: item.orderOffset + (idx + 1) * 10,
      _selected: true,
    }))
    item.status = 'success'
    recordProducedVarsFromItem(item)
    if (!batchExpandedIds.value.includes(item.endpoint.id)) {
      batchExpandedIds.value.push(item.endpoint.id)
    }
  } catch (err) {
    item.status = 'error'
    item.error = err?.response?.data?.detail || err?.message || '请求失败'
    if (!batchExpandedIds.value.includes(item.endpoint.id)) {
      batchExpandedIds.value.push(item.endpoint.id)
    }
  }
}

async function runBatchQueueWithConcurrency(items, concurrency) {
  if (!items.length) return
  let cursor = 0
  async function worker() {
    while (cursor < items.length) {
      if (batchAborted.value) break
      const current = items[cursor++]
      if (batchAborted.value) {
        current.status = 'cancelled'
        continue
      }
      await runSingleBatchItem(current)
    }
  }
  const workerCount = Math.min(concurrency, items.length)
  await Promise.all(Array.from({ length: workerCount }, () => worker()))
}

async function runBatchPreviewLineage(notify = false) {
  const selected = totalBatchSelectedCases.value
  if (!projectState.currentProjectId || !selected.length) {
    batchLineageReport.value = null
    return
  }
  batchLineageChecking.value = true
  try {
    const casesPayload = selected.map((c, idx) => ({
      temp_id: idx + 1,
      endpoint_id: c.endpoint_id,
      name: c.name,
      order_index: c.order_index,
      request_headers: c.request_headers || {},
      path_params: c.path_params || {},
      request_params: c.request_params || {},
      request_body: c.request_body ?? {},
      extractors: c.extractors || [],
      assertions: c.assertions || [],
    }))
    const report = await casesApi.previewLineage(projectState.currentProjectId, {
      env_id: batchForm.probeEnvId || null,
      include_existing_cases: true,
      cases: casesPayload,
    })
    batchLineageReport.value = report
    if (notify) {
      if (report.issue_count === 0) {
        ElMessage.success('入库前血缘预检通过：0 断链、0 乱序')
      } else {
        ElMessage.warning(`血缘预检发现 ${report.issue_count} 处风险，请查看横幅明细`)
      }
    }
  } finally {
    batchLineageChecking.value = false
  }
}

async function startBatchAiGenerate() {
  const queue = batchItems.value.filter((i) => i.status !== 'success')
  if (!queue.length) {
    ElMessage.info('所有选中接口均已生成完毕')
    return
  }

  if (!batchSessionId.value) {
    batchSessionId.value = createBatchSessionId()
  }
  batchLineageReport.value = null
  for (const item of queue) {
    item.status = 'pending'
    item.error = ''
  }

  batchRunning.value = true
  batchAborted.value = false

  try {
    // 分层串行推进，保证上游鉴权/创建接口先提取变量并写入接力会话，下游再消费
    const stages = [
      { items: queue.filter((i) => i.tier === 0), concurrency: 1 },
      { items: queue.filter((i) => i.tier === 1 && i.subPriority === 0), concurrency: 1 },
      {
        items: queue.filter((i) => i.tier === 1 && i.subPriority !== 0),
        concurrency: BATCH_CONCURRENCY,
      },
      { items: queue.filter((i) => i.tier === 2), concurrency: BATCH_CONCURRENCY },
      { items: queue.filter((i) => i.tier >= 3), concurrency: BATCH_CONCURRENCY },
    ]

    for (const stage of stages) {
      if (batchAborted.value) break
      await runBatchQueueWithConcurrency(stage.items, stage.concurrency)
    }

    if (batchAborted.value) {
      for (const item of queue) {
        if (item.status === 'pending') item.status = 'cancelled'
      }
      ElMessage.warning('已停止剩余接口的批量生成，已完成的结果已保留')
    } else {
      ElMessage.success(
        `批量生成完成：成功 ${batchSuccessCount.value} 个接口，失败 ${batchFailedCount.value} 个接口`
      )
      if (totalBatchSelectedCases.value.length) {
        await runBatchPreviewLineage(false)
      }
    }
  } finally {
    batchRunning.value = false
  }
}

function stopBatchAiGenerate() {
  batchAborted.value = true
}

async function retrySingleBatchItem(item) {
  if (batchRunning.value) return
  batchRunning.value = true
  try {
    await runSingleBatchItem(item)
    if (totalBatchSelectedCases.value.length) {
      await runBatchPreviewLineage(false)
    }
  } finally {
    batchRunning.value = false
  }
}

function toggleGroupCases(item, checked) {
  for (const c of item.cases) {
    c._selected = Boolean(checked)
  }
}

async function saveSelectedBatchCases() {
  if (!totalBatchSelectedCases.value.length) return
  batchSaving.value = true
  try {
    const payload = totalBatchSelectedCases.value.map(({ _selected, ...rest }) => rest)
    await casesApi.batchCreate(payload)
    ElMessage.success(`已批量保存 ${payload.length} 条用例`)
    batchAiDrawerVisible.value = false
    if (endpointTableRef.value) endpointTableRef.value.clearSelection()
    selectedEndpoints.value = []
    router.push('/cases')
  } finally {
    batchSaving.value = false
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

.desc-text {
  color: #6b7280;
  font-size: 13px;
}

.swagger-tip {
  margin-bottom: 12px;
  padding: 8px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 13px;
  display: flex;
  align-items: center;
}

.uploaded-file-bar {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 10px;
}

.switch-hint {
  margin-left: 10px;
  font-size: 12px;
  color: #6b7280;
}

.ai-drawer-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ai-controls {
  padding: 12px 14px;
  background: #f8fafc;
  border-radius: 6px;
  border: 1px solid #e5e7eb;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ai-target-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ai-config-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding-bottom: 8px;
  border-bottom: 1px dashed #e5e7eb;
}

.divider-dot {
  width: 1px;
  height: 14px;
  background: #d1d5db;
  margin: 0 4px;
}

.control-label {
  font-size: 13px;
  color: #4b5563;
}

.ai-extra-row {
  display: flex;
  gap: 10px;
}

.probe-box {
  background: #ffffff;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.probe-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.probe-header-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.probe-title {
  font-size: 13px;
  font-weight: 500;
  color: #374151;
}

.probe-editor {
  padding-top: 4px;
}

.probe-field-label {
  font-size: 12px;
  color: #6b7280;
  margin-bottom: 4px;
}

.probe-result {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px dashed #e5e7eb;
}

.probe-result-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.probe-ok-tip {
  font-size: 12px;
  color: #16a34a;
}

.probe-code {
  max-height: 150px;
}

.probe-warn {
  font-size: 12px;
  color: #d97706;
}

.ai-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.muted {
  color: #6b7280;
  font-size: 12.5px;
}

.expand-detail {
  padding: 8px 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  background: #f9fafb;
}

.drawer-footer {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 10px;
}

.batch-progress-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-top: 4px;
}

.batch-probe-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 10px;
  background: #ffffff;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
}

.batch-lineage-box {
  margin-top: -2px;
}

.warning-list {
  margin: 4px 0 0 18px;
  padding: 0;
  font-size: 12px;
  line-height: 1.5;
}

.batch-collapse {
  border-radius: 6px;
}

.batch-item-header {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-right: 10px;
  gap: 10px;
}

.batch-item-left,
.batch-item-right {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.batch-ep-name {
  font-size: 13px;
  color: #4b5563;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.batch-item-body {
  padding: 6px 2px;
}

.diff-preview-box {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #f9fafb;
  max-height: 280px;
  overflow-y: auto;
}

.diff-summary-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.diff-impact-tip {
  margin-left: auto;
  font-size: 12.5px;
  color: #374151;
}

.diff-section {
  margin-top: 8px;
}

.diff-section-title {
  font-size: 12.5px;
  font-weight: 600;
  color: #111827;
  margin-bottom: 6px;
}

.diff-item {
  padding: 6px 8px;
  margin-bottom: 6px;
  background: #ffffff;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  font-size: 12.5px;
}

.diff-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.diff-change-list {
  margin: 6px 0 0 18px;
  padding: 0;
  color: #4b5563;
  font-size: 12px;
}

.ep-name-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ep-tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
