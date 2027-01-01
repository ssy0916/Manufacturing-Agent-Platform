/**
 * 企微端 AI 自动化业务域 API 层：
 * - 企微回调/回放、询价识别、供应商自动询价与比价、CRM、销售/采购订单、应收应付与对账；
 * - 统一走 FastAPI（/wms/*、/agent/*），由 axios 拦截器自动携带 Bearer JWT。
 */
import request from '@/utils/request'

export const getWecomStatus = () => request({ url: '/agent/wecom/status', method: 'get' })
export const getWecomMessages = () => request({ url: '/agent/wecom/messages', method: 'get' })
export const replayWecomMessage = (body) => request({ url: '/agent/wecom/inbound', method: 'post', data: body })
export const parseInquiry = (body) => request({ url: '/agent/inquiry/parse', method: 'post', data: body })
export const getAccuracy = () => request({ url: '/agent/inquiry/accuracy', method: 'get' })

export const getInquiries = () => request({ url: '/wms/inquiry/list', method: 'get' })
export const getInquiryDetail = (id) => request({ url: `/wms/inquiry/${id}`, method: 'get' })
export const createInquiry = (body) => request({ url: '/wms/inquiry/create', method: 'post', data: body })
export const recognizeInquiry = (id, body = {}) => request({ url: `/wms/inquiry/${id}/recognize`, method: 'post', data: body })
export const sendInquiry = (id, body) => request({ url: `/wms/inquiry/${id}/send`, method: 'post', data: body })
export const submitQuote = (body) => request({ url: '/wms/quotation/submit', method: 'post', data: body })
export const getQuotes = (inquiryId) => request({ url: '/wms/quotation/list', method: 'get', params: { inquiryId } })
export const runComparison = (id, body) => request({ url: `/wms/comparison/${id}`, method: 'post', data: body })
export const getComparisons = (inquiryId) => request({ url: '/wms/comparison/list', method: 'get', params: { inquiryId } })
export const generateOrders = (id, body) => request({ url: `/wms/inquiry/${id}/orders`, method: 'post', data: body })

// 独立 AI 算法模块与实验报告（/ai-algo）
export const getAiAlgoStatus = () => request({ url: '/ai-algo/status', method: 'get' })
export const recognizeAiAlgo = (body) => request({ url: '/ai-algo/recognize', method: 'post', data: body })
export const getAiEvaluation = () => request({ url: '/ai-algo/evaluation/latest', method: 'get' })
export const getAiRankingReport = () => request({ url: '/ai-algo/ranking/latest', method: 'get' })
export const getAiPerformanceReport = () => request({ url: '/ai-algo/performance/latest', method: 'get' })

export const getCrmCustomers = () => request({ url: '/wms/crm/customers', method: 'get' })
export const saveCrmCustomer = (body) => request({ url: '/wms/crm/customers', method: 'post', data: body })
export const getSalesOrders = () => request({ url: '/wms/salesOrder/list', method: 'get' })
export const getPurchaseOrders = () => request({ url: '/wms/purchaseOrder/list', method: 'get' })
export const getFinanceBills = (side) => request({ url: '/wms/finance/bills', method: 'get', params: { side } })
export const settleBill = (body) => request({ url: '/wms/finance/settle', method: 'post', data: body })
export const createStatement = (body) => request({ url: '/wms/finance/statement', method: 'post', data: body })
export const getStatements = () => request({ url: '/wms/finance/statement', method: 'get' })
