import request from './request'

export const projectsApi = {
  list: () => request.get('/projects'),
  create: (data) => request.post('/projects', data),
  update: (projectId, data) => request.put(`/projects/${projectId}`, data),
  remove: (projectId) => request.delete(`/projects/${projectId}`),
  initDemo: () => request.post('/projects/init-demo'),
}

export const envsApi = {
  list: (projectId) => request.get(`/projects/${projectId}/envs`),
  create: (projectId, data) => request.post(`/projects/${projectId}/envs`, data),
  update: (projectId, envId, data) => request.put(`/projects/${projectId}/envs/${envId}`, data),
  clone: (projectId, envId) => request.post(`/projects/${projectId}/envs/${envId}/clone`),
  remove: (projectId, envId) => request.delete(`/projects/${projectId}/envs/${envId}`),
}

export const endpointsApi = {
  list: (projectId) => request.get(`/projects/${projectId}/endpoints`),
  create: (projectId, data) => request.post(`/projects/${projectId}/endpoints`, data),
  update: (endpointId, data) => request.put(`/endpoints/${endpointId}`, data),
  remove: (endpointId) => request.delete(`/endpoints/${endpointId}`),
  batchDelete: (endpointIds) =>
    request.post('/endpoints/batch-delete', { endpoint_ids: endpointIds }),
  diffSwagger: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/diff-swagger`, data),
  importSwagger: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/import-swagger`, data),
  importCurl: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/import-curl`, data),
  probe: (endpointId, data) => request.post(`/endpoints/${endpointId}/probe`, data),
  aiGenerateCases: (endpointId, data = { count: 6 }) =>
    request.post(`/endpoints/${endpointId}/ai-generate-cases`, data),
}

export const casesApi = {
  list: (projectId, params = {}) => request.get(`/projects/${projectId}/cases`, { params }),
  lineage: (projectId, params = {}) =>
    request.get(`/projects/${projectId}/cases/lineage`, { params }),
  previewLineage: (projectId, data) =>
    request.post(`/projects/${projectId}/cases/preview-lineage`, data),
  applyTopologicalOrder: (projectId, data = {}) =>
    request.post(`/projects/${projectId}/cases/apply-topological-order`, data),
  debug: (projectId, data) => request.post(`/projects/${projectId}/cases/debug`, data),
  engineFunctions: () => request.get('/engine/functions'),
  create: (data) => request.post('/cases', data),
  batchCreate: (cases) => request.post('/cases/batch', { cases }),
  batchDelete: (caseIds) => request.post('/cases/batch-delete', { case_ids: caseIds }),
  clone: (caseId) => request.post(`/cases/${caseId}/clone`),
  update: (caseId, data) => request.put(`/cases/${caseId}`, data),
  remove: (caseId) => request.delete(`/cases/${caseId}`),
}

export const suitesApi = {
  list: (projectId) => request.get(`/projects/${projectId}/suites`),
  create: (projectId, data) => request.post(`/projects/${projectId}/suites`, data),
  detail: (suiteId) => request.get(`/suites/${suiteId}`),
  update: (suiteId, data) => request.put(`/suites/${suiteId}`, data),
  remove: (suiteId) => request.delete(`/suites/${suiteId}`),
}

export const aiApi = {
  getConfig: (refresh = false) =>
    request.get('/ai/config', { params: refresh ? { refresh: true } : {} }),
}

export const tasksApi = {
  listByProject: (projectId) => request.get(`/projects/${projectId}/tasks`),
  run: (data) => request.post('/tasks/run', data),
  runSuites: (data) => request.post('/tasks/run-suites', data),
  rerun: (taskId, data = { failed_only: false }) => request.post(`/tasks/${taskId}/rerun`, data),
  remove: (taskId) => request.delete(`/tasks/${taskId}`),
  detail: (taskId) => request.get(`/tasks/${taskId}`),
  diff: (baseTaskId, targetTaskId) =>
    request.get('/tasks/diff', {
      params: { base_task_id: baseTaskId, target_task_id: targetTaskId },
    }),
  exportJunitXml: (taskId) => request.get(`/tasks/${taskId}/junit.xml`, { responseType: 'text' }),
  aiSummary: (taskId, data = { force_refresh: false }) =>
    request.post(`/tasks/${taskId}/ai-summary`, data),
  aiDiagnoseLog: (logId, data = { force_refresh: false }) =>
    request.post(`/logs/${logId}/ai-diagnose`, data),
  aiHealLog: (logId, data = {}) => request.post(`/logs/${logId}/ai-heal`, data),
  applyHealLog: (logId, data) => request.post(`/logs/${logId}/apply-heal`, data),
}

export const dashboardApi = {
  get: (projectId, days = 14) =>
    request.get(`/projects/${projectId}/dashboard`, { params: { days } }),
}

export const schedulesApi = {
  list: (projectId) => request.get(`/projects/${projectId}/schedules`),
  create: (projectId, data) => request.post(`/projects/${projectId}/schedules`, data),
  update: (jobId, data) => request.put(`/schedules/${jobId}`, data),
  remove: (jobId) => request.delete(`/schedules/${jobId}`),
  trigger: (jobId) => request.post(`/schedules/${jobId}/trigger`),
  testAlert: (jobId) => request.post(`/schedules/${jobId}/test-alert`),
}

export const authApi = {
  status: () => request.get('/auth/status'),
  register: (data) => request.post('/auth/register', data),
  login: (data) => request.post('/auth/login', data),
  guest: () => request.post('/auth/guest'),
  me: () => request.get('/auth/me'),
}
