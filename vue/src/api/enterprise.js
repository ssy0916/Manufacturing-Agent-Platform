/**
 * 阶段 3/4 业务后端 API 层：
 * - SpringBoot 业务真相源经 /springboot 代理（共享 JWT，左侧 axios 拦截器自动带 Bearer）；
 * - Enterprise Supervisor 跨域协同分析经 FastAPI /agent/enterprise/analyze。
 * 所有写操作仅创建 status=0 草稿或状态机流转，库存变动由仓储域审核执行。
 */
import request from '@/utils/request'

const sb = (url, method = 'get', data = null, params = null) =>
  request({ baseURL: '/springboot', url, method, data, params })

export const getPurchaseOrders = (status) => sb('/procurement/orders', 'get', null, { status })
export const getPurchaseRequests = (status) => sb('/procurement/requests', 'get', null, { status })
export const getSuppliers = () => sb('/procurement/suppliers')
export const getArrivals = () => sb('/procurement/arrivals')
export const getPurchaseSuggestions = () => sb('/procurement/suggestions')
export const createPurchaseOrder = (body) => sb('/procurement/orders', 'post', body)
export const transitionPurchaseOrder = (id, action) => sb(`/procurement/orders/${id}/${action}`, 'post')
export const receiveArrival = (id, body) => sb(`/procurement/arrivals/${id}/receive`, 'post', body)

export const getProductionOrders = (status) => sb('/production/orders', 'get', null, { status })
export const getProductionPlans = (status) => sb('/production/plans', 'get', null, { status })
export const getBoms = () => sb('/production/boms')
export const getMaterialIssues = () => sb('/production/material-issues')
export const getCompletions = () => sb('/production/completions')
export const getCapacityAdvice = () => sb('/production/capacity-advice')
export const createProductionOrder = (body) => sb('/production/orders', 'post', body)
export const transitionProductionOrder = (id, action) => sb(`/production/orders/${id}/${action}`, 'post')

/** Enterprise Supervisor：库存不足 → 采购建议 → 生产影响 */
export const analyzeShortageImpact = (question) =>
  request({ baseURL: '/agent', url: '/enterprise/analyze', method: 'post', data: { question } })

/** 统一监控与执行审计（管理员） */
export const getObservabilitySummary = () =>
  request({ baseURL: '/agent', url: '/observability/summary', method: 'get' })
export const getObservabilityTrace = (traceId) =>
  request({ baseURL: '/agent', url: `/observability/traces/${traceId}`, method: 'get' })
