import axios from 'axios'
import { ElMessage } from 'element-plus'

export const AUTH_TOKEN_KEY = 'ai_api_test_token'

const request = axios.create({
  baseURL: '/api',
  // AI 生成用例与失败诊断耗时可能较长，统一设为 120 秒
  timeout: 120000,
  headers: {
    'Content-Type': 'application/json',
  },
})

request.interceptors.request.use((config) => {
  const token = localStorage.getItem(AUTH_TOKEN_KEY)
  if (token) {
    config.headers = config.headers || {}
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

request.interceptors.response.use(
  (response) => response.data,
  (error) => {
    const statusCode = error.response?.status
    const detail = error.response?.data?.detail
    let message = '请求失败，请检查后端服务是否已启动'

    if (typeof detail === 'string') {
      message = detail
    } else if (Array.isArray(detail) && detail.length > 0) {
      message = detail.map((item) => item.msg || JSON.stringify(item)).join('；')
    } else if (error.message) {
      message = error.message
    }

    if (statusCode === 401) {
      window.dispatchEvent(new CustomEvent('auth-required'))
    }

    ElMessage.error(message)
    return Promise.reject(error)
  }
)

export default request
