import request from './request'

export const projectsApi = {
  list: () => request.get('/projects'),
  create: (data) => request.post('/projects', data),
  update: (projectId, data) => request.put(`/projects/${projectId}`, data),
  remove: (projectId) => request.delete(`/projects/${projectId}`),
}

export const envsApi = {
  list: (projectId) => request.get(`/projects/${projectId}/envs`),
  create: (projectId, data) => request.post(`/projects/${projectId}/envs`, data),
  update: (projectId, envId, data) => request.put(`/projects/${projectId}/envs/${envId}`, data),
  remove: (projectId, envId) => request.delete(`/projects/${projectId}/envs/${envId}`),
}

export const endpointsApi = {
  list: (projectId) => request.get(`/projects/${projectId}/endpoints`),
  create: (projectId, data) => request.post(`/projects/${projectId}/endpoints`, data),
  update: (endpointId, data) => request.put(`/endpoints/${endpointId}`, data),
  remove: (endpointId) => request.delete(`/endpoints/${endpointId}`),
  diffSwagger: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/diff-swagger`, data),
  importSwagger: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/import-swagger`, data),
  probe: (endpointId, data) => request.post(`/endpoints/${endpointId}/probe`, data),
  aiGenerateCases: (endpointId, data = { count: 6 }) =>
    request.post(`/endpoints/${endpointId}/ai-generate-cases`, data),
}

export const casesApi = {
  list: (projectId, params = {}) => request.get(`/projects/${projectId}/cases`, { params }),
  lineage: (projectId, params = {}) =>
    request.get(`/projects/${projectId}/cases/lineage`, { params }),
  applyTopologicalOrder: (projectId, data = {}) =>
    request.post(`/projects/${projectId}/cases/apply-topological-order`, data),
  create: (data) => request.post('/cases', data),
  batchCreate: (cases) => request.post('/cases/batch', { cases }),
  batchDelete: (caseIds) => request.post('/cases/batch-delete', { case_ids: caseIds }),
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
  getConfig: () => request.get('/ai/config'),
}

export const tasksApi = {
  listByProject: (projectId) => request.get(`/projects/${projectId}/tasks`),
  run: (data) => request.post('/tasks/run', data),
  runSuites: (data) => request.post('/tasks/run-suites', data),
  detail: (taskId) => request.get(`/tasks/${taskId}`),
  exportJunitXml: (taskId) => request.get(`/tasks/${taskId}/junit.xml`, { responseType: 'text' }),
  aiSummary: (taskId, data = { force_refresh: false }) =>
    request.post(`/tasks/${taskId}/ai-summary`, data),
  aiDiagnoseLog: (logId, data = { force_refresh: false }) =>
    request.post(`/logs/${logId}/ai-diagnose`, data),
  aiHealLog: (logId, data = {}) => request.post(`/logs/${logId}/ai-heal`, data),
  applyHealLog: (logId, data) => request.post(`/logs/${logId}/apply-heal`, data),
}
