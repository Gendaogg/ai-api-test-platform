import { computed, reactive } from 'vue'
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

export const authState = reactive({
  authEnabled: false,
  guestDemoEnabled: true,
  allowPublicRegister: true,
  hasUsers: false,
  currentUser: null,
})

export const isReadOnlyViewer = computed(
  () => String(authState.currentUser?.role || '').toLowerCase() === 'viewer'
)

export function setCurrentUser(user) {
  authState.currentUser = user || null
}

export function setAuthStatus(statusPayload) {
  if (!statusPayload) return
  authState.authEnabled = Boolean(statusPayload.auth_enabled)
  authState.guestDemoEnabled = Boolean(statusPayload.guest_demo_enabled)
  authState.allowPublicRegister =
    statusPayload.allow_public_register === undefined
      ? true
      : Boolean(statusPayload.allow_public_register)
  authState.hasUsers = Boolean(statusPayload.has_users)
}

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
