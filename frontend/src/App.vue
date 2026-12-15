<template>
  <el-container class="app-shell">
    <el-aside width="216px" class="app-aside">
      <div class="brand">
        <div class="brand-mark">
          <el-icon :size="16"><Cpu /></el-icon>
        </div>
        <div class="brand-text">
          <div class="brand-title">API Test Studio</div>
          <div class="brand-sub">AI 接口自动化平台</div>
        </div>
      </div>

      <el-menu
        :default-active="route.path"
        router
        background-color="#111827"
        text-color="#9ca3af"
        active-text-color="#ffffff"
        class="app-menu"
      >
        <el-menu-item index="/dashboard">
          <el-icon><Odometer /></el-icon>
          <span>质量大盘</span>
        </el-menu-item>
        <el-menu-item index="/projects">
          <el-icon><FolderOpened /></el-icon>
          <span>项目与环境</span>
        </el-menu-item>
        <el-menu-item index="/endpoints">
          <el-icon><Connection /></el-icon>
          <span>接口管理</span>
        </el-menu-item>
        <el-menu-item index="/cases">
          <el-icon><List /></el-icon>
          <span>用例编排</span>
        </el-menu-item>
        <el-menu-item index="/reports">
          <el-icon><DataAnalysis /></el-icon>
          <span>测试报告</span>
        </el-menu-item>
        <el-menu-item index="/schedules">
          <el-icon><Timer /></el-icon>
          <span>定时巡检</span>
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container class="app-body">
      <el-header class="app-header">
        <div class="header-left">
          <span class="page-title">{{ route.meta.title || '工作台' }}</span>
        </div>
        <div class="header-right">
          <span class="project-label">当前项目</span>
          <el-select
            :model-value="projectState.currentProjectId"
            placeholder="请先创建项目"
            style="width: 210px"
            size="default"
            :loading="projectState.loading"
            @change="handleProjectChange"
          >
            <el-option
              v-for="item in projectState.projects"
              :key="item.id"
              :label="`#${item.id} ${item.name}`"
              :value="item.id"
            />
          </el-select>
          <el-button :icon="Refresh" plain title="刷新项目列表" @click="refreshProjects" />

          <!-- 8.3 轻量登录态/角色展示 -->
          <el-tag
            v-if="currentUser"
            :type="currentUser.role === 'viewer' ? 'warning' : 'success'"
            effect="plain"
            size="small"
            class="user-pill"
          >
            {{ currentUser.username }} ({{ currentUser.role }})
          </el-tag>
          <el-button
            v-if="hasStoredToken"
            size="small"
            plain
            @click="logout"
          >
            退出
          </el-button>
          <el-button
            v-else
            size="small"
            :type="authStatus.auth_enabled ? 'primary' : 'default'"
            plain
            :icon="User"
            @click="authDialogVisible = true"
          >
            {{ authStatus.auth_enabled ? '登录' : '账号' }}
          </el-button>
        </div>
      </el-header>

      <el-main class="app-main">
        <el-alert
          v-if="isReadOnlyViewer"
          type="warning"
          show-icon
          :closable="false"
          class="viewer-banner"
          title="当前处于只读访客演示模式（viewer）：可浏览全站数据、查看报告 Diff 与受限 AI 诊断，环境变量敏感值已脱敏且写操作已锁定"
        />
        <router-view />
      </el-main>
    </el-container>

    <!-- 8.3 JWT 登录 / 注册 / 访客演示弹窗 -->
    <el-dialog
      v-model="authDialogVisible"
      title="平台账号登录（JWT 鉴权）"
      width="420px"
      :close-on-click-modal="!authStatus.auth_enabled"
    >
      <el-alert
        v-if="!authStatus.auth_enabled"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="当前 AUTH_ENABLED=false（本地免登模式），仍可提前测试登录与角色权限"
      />
      <el-tabs v-model="authTab">
        <el-tab-pane label="账号登录" name="login" />
        <el-tab-pane
          v-if="canShowRegisterTab"
          label="注册新账号"
          name="register"
        />
      </el-tabs>
      <el-alert
        v-if="!canShowRegisterTab"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 10px"
        title="服务端已关闭公开注册（ALLOW_PUBLIC_REGISTER=false），请直接登录或使用只读访客模式体验"
      />
      <el-form label-width="72px" style="margin-top: 8px">
        <el-form-item label="用户名" required>
          <el-input v-model="authForm.username" placeholder="3~64 位字母数字下划线" />
        </el-form-item>
        <el-form-item label="密码" required>
          <el-input
            v-model="authForm.password"
            type="password"
            show-password
            placeholder="至少 6 位"
            @keyup.enter="submitAuth"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <div class="auth-footer">
          <el-button
            v-if="authStatus.guest_demo_enabled"
            size="small"
            plain
            :loading="authSubmitting"
            @click="loginAsGuest"
          >
            只读访客体验
          </el-button>
          <div>
            <el-button @click="authDialogVisible = false">取消</el-button>
            <el-button type="primary" :loading="authSubmitting" @click="submitAuth">
              {{ authTab === 'login' ? '登录' : '注册并登录' }}
            </el-button>
          </div>
        </div>
      </template>
    </el-dialog>
  </el-container>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import {
  Connection,
  Cpu,
  DataAnalysis,
  FolderOpened,
  List,
  Odometer,
  Refresh,
  Timer,
  User,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { authApi } from './api'
import { AUTH_TOKEN_KEY } from './api/request'
import {
  isReadOnlyViewer,
  loadProjects,
  projectState,
  setAuthStatus,
  setCurrentProjectId,
  setCurrentUser,
} from './stores/projectState'

const route = useRoute()

const authStatus = reactive({
  auth_enabled: false,
  guest_demo_enabled: true,
  allow_public_register: true,
  has_users: false,
})
const currentUser = ref(null)
const hasStoredToken = ref(Boolean(localStorage.getItem(AUTH_TOKEN_KEY)))
const authDialogVisible = ref(false)
const authTab = ref('login')
const authSubmitting = ref(false)
const authForm = reactive({ username: '', password: '' })

const canShowRegisterTab = computed(
  () => !authStatus.has_users || authStatus.allow_public_register
)

function handleProjectChange(projectId) {
  setCurrentProjectId(projectId)
}

async function refreshProjects() {
  try {
    await loadProjects()
  } catch {
    // 错误已由 Axios 拦截器统一提示
  }
}

async function initAuthAndProjects() {
  try {
    const st = await authApi.status()
    Object.assign(authStatus, st)
    setAuthStatus(st)
    if (!st.has_users) {
      authTab.value = 'register'
    } else if (!st.allow_public_register) {
      authTab.value = 'login'
    }
  } catch {
    // 忽略探测异常
  }

  hasStoredToken.value = Boolean(localStorage.getItem(AUTH_TOKEN_KEY))
  if (hasStoredToken.value || !authStatus.auth_enabled) {
    try {
      currentUser.value = await authApi.me()
      setCurrentUser(currentUser.value)
      await refreshProjects()
      return
    } catch {
      localStorage.removeItem(AUTH_TOKEN_KEY)
      hasStoredToken.value = false
      currentUser.value = null
      setCurrentUser(null)
    }
  }

  if (authStatus.auth_enabled) {
    authDialogVisible.value = true
  }
}

async function submitAuth() {
  if (!authForm.username.trim() || !authForm.password) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  authSubmitting.value = true
  try {
    const res =
      authTab.value === 'login'
        ? await authApi.login({ username: authForm.username.trim(), password: authForm.password })
        : await authApi.register({ username: authForm.username.trim(), password: authForm.password })
    localStorage.setItem(AUTH_TOKEN_KEY, res.access_token)
    hasStoredToken.value = true
    currentUser.value = res.user
    setCurrentUser(res.user)
    authDialogVisible.value = false
    authForm.password = ''
    ElMessage.success(`欢迎，${res.user.username} (${res.user.role})`)
    await refreshProjects()
  } finally {
    authSubmitting.value = false
  }
}

async function loginAsGuest() {
  authSubmitting.value = true
  try {
    const res = await authApi.guest()
    localStorage.setItem(AUTH_TOKEN_KEY, res.access_token)
    hasStoredToken.value = true
    currentUser.value = res.user
    setCurrentUser(res.user)
    authDialogVisible.value = false
    ElMessage.success('已进入只读访客演示模式')
    await refreshProjects()
  } finally {
    authSubmitting.value = false
  }
}

function logout() {
  localStorage.removeItem(AUTH_TOKEN_KEY)
  hasStoredToken.value = false
  currentUser.value = null
  setCurrentUser(null)
  ElMessage.info('已退出登录')
  if (authStatus.auth_enabled) {
    authDialogVisible.value = true
  } else {
    initAuthAndProjects()
  }
}

function onAuthRequired() {
  localStorage.removeItem(AUTH_TOKEN_KEY)
  hasStoredToken.value = false
  currentUser.value = null
  setCurrentUser(null)
  authDialogVisible.value = true
}

onMounted(() => {
  window.addEventListener('auth-required', onAuthRequired)
  initAuthAndProjects()
})

onUnmounted(() => {
  window.removeEventListener('auth-required', onAuthRequired)
})
</script>

<style scoped>
.app-shell {
  height: 100vh;
  overflow: hidden;
}

.app-aside {
  background-color: #111827;
  color: #f9fafb;
  display: flex;
  flex-direction: column;
  border-right: 1px solid #1f2937;
}

.brand {
  height: 58px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 16px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.brand-mark {
  width: 30px;
  height: 30px;
  border-radius: 7px;
  background: #2563eb;
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-title {
  font-size: 14px;
  font-weight: 600;
  color: #f9fafb;
  line-height: 1.2;
}

.brand-sub {
  font-size: 11px;
  color: #9ca3af;
  margin-top: 2px;
}

.app-menu {
  border-right: none;
  padding: 10px 8px;
  flex: 1;
}

.app-menu :deep(.el-menu-item) {
  height: 42px;
  line-height: 42px;
  border-radius: 6px;
  margin-bottom: 4px;
}

.app-menu :deep(.el-menu-item.is-active) {
  background-color: #2563eb !important;
  font-weight: 500;
}

.app-body {
  height: 100vh;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.app-header {
  height: 58px;
  background-color: #ffffff;
  border-bottom: 1px solid #e5e7eb;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 22px;
  flex-shrink: 0;
}

.page-title {
  font-size: 16px;
  font-weight: 600;
  color: #111827;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.project-label {
  font-size: 13px;
  color: #6b7280;
}

.user-pill {
  font-size: 12px;
}

.auth-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
}

.app-main {
  flex: 1;
  overflow-y: auto;
  background-color: #f5f7fa;
  padding: 18px 22px;
}

.viewer-banner {
  margin-bottom: 14px;
}
</style>
