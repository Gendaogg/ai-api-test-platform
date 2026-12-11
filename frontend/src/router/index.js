import { createRouter, createWebHistory } from 'vue-router'

import ProjectEnvView from '../views/ProjectEnvView.vue'
import EndpointView from '../views/EndpointView.vue'
import CaseSuiteView from '../views/CaseSuiteView.vue'
import ReportView from '../views/ReportView.vue'

const routes = [
  { path: '/', redirect: '/projects' },
  {
    path: '/projects',
    name: 'projects',
    component: ProjectEnvView,
    meta: { title: '项目与环境' },
  },
  {
    path: '/endpoints',
    name: 'endpoints',
    component: EndpointView,
    meta: { title: '接口管理' },
  },
  {
    path: '/cases',
    name: 'cases',
    component: CaseSuiteView,
    meta: { title: '用例编排' },
  },
  {
    path: '/reports',
    name: 'reports',
    component: ReportView,
    meta: { title: '测试报告' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

export default router
