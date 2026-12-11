import { reactive } from 'vue'
import { projectsApi } from '../api'

const STORAGE_KEY = 'ai_api_test_current_project_id'

function loadInitialProjectId() {
  const saved = localStorage.getItem(STORAGE_KEY)
  const parsed = saved ? Number(saved) : null
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

export const projectState = reactive({
  projects: [],
  currentProjectId: loadInitialProjectId(),
  loading: false,
})

export function setCurrentProjectId(projectId) {
  projectState.currentProjectId = projectId || null
  if (projectId) {
    localStorage.setItem(STORAGE_KEY, String(projectId))
  } else {
    localStorage.removeItem(STORAGE_KEY)
  }
}

export async function loadProjects() {
  projectState.loading = true
  try {
    const list = await projectsApi.list()
    projectState.projects = list
    const exists = list.some((p) => p.id === projectState.currentProjectId)
    if (!exists) {
      setCurrentProjectId(list.length > 0 ? list[0].id : null)
    }
    return list
  } finally {
    projectState.loading = false
  }
}
