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
  importSwagger: (projectId, data) =>
    request.post(`/projects/${projectId}/endpoints/import-swagger`, data),
  probe: (endpointId, data) => request.post(`/endpoints/${endpointId}/probe`, data),
  aiGenerateCases: (endpointId, data = { count: 6 }) =>
    request.post(`/endpoints/${endpointId}/ai-generate-cases`, data),
}

export const casesApi = {
  list: (projectId, params = {}) => request.get(`/projects/${projectId}/cases`, { params }),
  create: (data) => request.post('/cases', data),
  batchCreate: (cases) => request.post('/cases/batch', { cases }),
  batchDelete: (caseIds) => request.post('/cases/batch-delete', { case_ids: caseIds }),
  update: (caseId, data) => request.put(`/cases/${caseId}`, data),
  remove: (caseId) => request.delete(`/cases/${caseId}`),
}

export const aiApi = {
  getConfig: () => request.get('/ai/config'),
}

export const tasksApi = {
  listByProject: (projectId) => request.get(`/projects/${projectId}/tasks`),
  run: (data) => request.post('/tasks/run', data),
  detail: (taskId) => request.get(`/tasks/${taskId}`),
  exportJunitXml: (taskId) => request.get(`/tasks/${taskId}/junit.xml`, { responseType: 'text' }),
  aiDiagnoseLog: (logId, data = { force_refresh: false }) =>
    request.post(`/logs/${logId}/ai-diagnose`, data),
}
