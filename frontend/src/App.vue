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
            style="width: 220px"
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
        </div>
      </el-header>

      <el-main class="app-main">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup>
import { onMounted } from 'vue'
import { useRoute } from 'vue-router'
import {
  Connection,
  Cpu,
  DataAnalysis,
  FolderOpened,
  List,
  Refresh,
} from '@element-plus/icons-vue'
import { loadProjects, projectState, setCurrentProjectId } from './stores/projectState'

const route = useRoute()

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

onMounted(() => {
  refreshProjects()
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

.app-main {
  flex: 1;
  overflow-y: auto;
  background-color: #f5f7fa;
  padding: 18px 22px;
}
</style>
