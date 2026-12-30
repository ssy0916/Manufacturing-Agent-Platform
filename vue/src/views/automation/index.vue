<template>
  <!-- 企微端 AI 自动化业务工作台：询价捕获 / AI 识单 / 供应商比价 / CRM 与应收应付 -->
  <div class="flex flex-col gap-4 h-[calc(100vh-118px)]">
    <div class="flex items-center justify-between bg-white rounded-xl border border-gray-200 px-5 py-3">
      <div>
        <div class="text-base font-semibold text-gray-800">AI 自动化业务工作台</div>
        <div class="text-xs text-gray-400 mt-0.5">
          企微客户消息捕获 · 大模型/RAG 识单 · 供应商自动询价比价 · CRM/销售采购/应收应付与挂账对账
        </div>
      </div>
      <div class="flex items-center gap-2">
        <span class="text-[11px] px-2 py-1 rounded bg-gray-100 text-gray-500">
          企微回调：{{ wecom.enabled ? '已启用' : '演示回放模式' }}
        </span>
        <button @click="loadAll" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">刷新</button>
      </div>
    </div>

    <div class="flex gap-2 flex-wrap">
      <button v-for="t in tabs" :key="t.key" @click="tab = t.key"
              class="px-3.5 py-1.5 rounded-lg text-xs font-medium border"
              :class="tab === t.key ? 'bg-[var(--color-primary)] text-white border-[var(--color-primary)]' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50'">
        {{ t.label }}
      </button>
    </div>

    <div v-if="error" class="rounded-lg bg-red-50 border border-red-200 px-4 py-2.5 text-xs text-red-700 flex items-center justify-between">
      <span>{{ error }}</span>
      <button @click="error = ''" class="text-red-500">关闭</button>
    </div>

    <div class="flex-1 min-h-0 bg-white rounded-xl border border-gray-200 overflow-auto p-4">
      <!-- 询价捕获与 AI 识单 -->
      <div v-if="tab === 'inquiry'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <input v-model.number="replay.customerId" type="number" placeholder="客户ID"
                 class="w-24 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model="replay.externalUserId" placeholder="企微外部联系人ID"
                 class="w-44 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model="replay.content" placeholder="询价内容：深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷"
                 class="flex-1 min-w-[280px] h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <button @click="doReplay" :disabled="busy"
                  class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)] hover:opacity-90">
            捕获并 AI 识别
          </button>
        </div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">询价单号</th><th class="p-2">来源</th><th class="p-2">客户</th><th class="p-2">明细/报价</th><th class="p-2">状态</th><th class="p-2">操作</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in inquiries" :key="r.inquiryId">
              <td class="p-2 font-medium">{{ r.inquiryNo }}</td>
              <td class="p-2">{{ r.source }}</td>
              <td class="p-2">{{ r.customerName || '-' }}</td>
              <td class="p-2">{{ r.itemCount }} 行 / {{ r.quoteCount }} 报价</td>
              <td class="p-2">{{ statusText(r.status) }}</td>
              <td class="p-2">
                <button @click="loadDetail(r.inquiryId)" class="text-[var(--color-primary)] hover:underline">详情</button>
                <button class="ml-3 text-[var(--color-primary)] hover:underline" @click="doRecognize(r.inquiryId)">重识别</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="detail" class="mt-4 rounded-lg border border-gray-200 bg-gray-50 p-3">
          <div class="text-xs font-semibold mb-2">{{ detail.inquiry.inquiryNo }} · 结构化明细</div>
          <table class="w-full text-xs text-left">
            <thead class="text-gray-500"><tr><th class="p-1.5">原始文本</th><th class="p-1.5">匹配物料</th><th class="p-1.5">规格</th><th class="p-1.5">数量</th><th class="p-1.5">置信度</th></tr></thead>
            <tbody class="divide-y divide-gray-200">
              <tr v-for="it in detail.items" :key="it.itemId">
                <td class="p-1.5">{{ it.rawText }}</td>
                <td class="p-1.5">{{ it.goodsName || '未匹配' }}</td>
                <td class="p-1.5">{{ it.spec || '-' }}</td>
                <td class="p-1.5">{{ it.qty }}{{ it.unit || '' }}</td>
                <td class="p-1.5">{{ it.confidence }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 供应商询价与比价 -->
      <div v-if="tab === 'comparison'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <input v-model.number="quote.inquiryId" type="number" placeholder="询价单ID"
                 class="w-28 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model="quote.supplierIds" placeholder="发起询价供应商IDs（逗号分隔，如 4,6,7）"
                 class="w-56 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <button @click="doSend" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">自动发起询价</button>
          <button @click="doCompare" class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)]">执行比价</button>
          <button @click="doGenerateOrders" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">生成销售/采购订单与应收应付</button>
        </div>
        <div class="text-xs font-semibold mb-2">供应商报价收集</div>
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <input v-model.number="quote.supplierId" type="number" placeholder="供应商ID" class="w-24 h-8 px-2 rounded border text-xs"/>
          <input v-model.number="quote.goodsId" type="number" placeholder="商品ID" class="w-24 h-8 px-2 rounded border text-xs"/>
          <input v-model.number="quote.unitPrice" type="number" step="0.01" placeholder="单价" class="w-24 h-8 px-2 rounded border text-xs"/>
          <input v-model.number="quote.leadDays" type="number" placeholder="交期(天)" class="w-24 h-8 px-2 rounded border text-xs"/>
          <button @click="doSubmitQuote" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">收集报价</button>
        </div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">询价单</th><th class="p-2">商品</th><th class="p-2">推荐供应商</th><th class="p-2">推荐价</th><th class="p-2">最高价</th><th class="p-2">价差</th><th class="p-2">报价数</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in comparisons" :key="r.resultId">
              <td class="p-2">#{{ r.inquiryId }}</td>
              <td class="p-2">{{ r.goodsName || r.goodsId }}</td>
              <td class="p-2">{{ r.recommendedSupplierName }}</td>
              <td class="p-2">{{ r.recommendedPrice }}</td>
              <td class="p-2">{{ r.highestPrice }}</td>
              <td class="p-2">{{ r.priceSpread }}</td>
              <td class="p-2">{{ r.quoteCount }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- CRM 客户档案 -->
      <div v-if="tab === 'crm'">
        <div class="text-xs font-semibold mb-2">CRM 客户档案（行业 / 等级 / 授信 / 账期 / 应收余额）</div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">编码</th><th class="p-2">客户</th><th class="p-2">行业</th><th class="p-2">等级</th><th class="p-2">授信额度</th><th class="p-2">账期</th><th class="p-2">应收余额</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in crmCustomers" :key="r.customerId">
              <td class="p-2">{{ r.customerCode || '-' }}</td>
              <td class="p-2">{{ r.customerName }}</td>
              <td class="p-2">{{ r.industry || '-' }}</td>
              <td class="p-2">{{ r.level }}</td>
              <td class="p-2">{{ r.creditLimit ?? '-' }}</td>
              <td class="p-2">{{ r.settlementDays ?? 0 }} 天</td>
              <td class="p-2">{{ r.receivableBalance }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 订单 / 应收应付 / 对账台账 -->
      <div v-if="tab === 'finance'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <select v-model="billSide" class="h-8 px-2 rounded border border-gray-200 text-xs">
            <option value="receivable">应收单</option>
            <option value="payable">应付单</option>
          </select>
          <input v-model.number="settle.billId" type="number" placeholder="单据ID" class="w-24 h-8 px-2 rounded border text-xs"/>
          <input v-model.number="settle.amount" type="number" step="0.01" placeholder="核销金额" class="w-28 h-8 px-2 rounded border text-xs"/>
          <button @click="doSettle" class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)]">挂账核销</button>
          <input v-model.number="statement.partnerId" type="number" placeholder="客户/供应商ID" class="w-32 h-8 px-2 rounded border text-xs"/>
          <button @click="doStatement" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">生成对账单</button>
          <span class="text-[11px] text-gray-400">识单反馈准确率：{{ accuracy.accuracyRate }}（{{ accuracy.total }} 条反馈）</span>
        </div>
        <div class="text-xs font-semibold mb-2">销售订单 {{ salesOrders.length }} / 采购订单 {{ purchaseOrders.length }}</div>
        <table class="w-full text-xs text-left mb-4">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">单号</th><th class="p-2">往来对象</th><th class="p-2">金额</th><th class="p-2">状态</th><th class="p-2">创建时间</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in salesOrders" :key="r.salesOrderId">
              <td class="p-2">{{ r.salesOrderNo }}</td>
              <td class="p-2">{{ r.customerName }}</td>
              <td class="p-2">{{ r.totalAmount }}</td>
              <td class="p-2">{{ r.status === 1 ? '已确认' : '已取消' }}</td>
              <td class="p-2">{{ r.createTime }}</td>
            </tr>
            <tr v-for="r in purchaseOrders" :key="r.poId">
              <td class="p-2">{{ r.poNo }}</td>
              <td class="p-2">{{ r.supplierName }}</td>
              <td class="p-2">{{ r.totalAmount }}</td>
              <td class="p-2">{{ r.status === 1 ? '已下达' : '已取消' }}</td>
              <td class="p-2">{{ r.createTime }}</td>
            </tr>
          </tbody>
        </table>
        <div class="text-xs font-semibold mb-2">{{ billSide === 'receivable' ? '应收单' : '应付单' }}</div>
        <table class="w-full text-xs text-left mb-4">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">单号</th><th class="p-2">来源单</th><th class="p-2">金额</th><th class="p-2">已核销</th><th class="p-2">余额</th><th class="p-2">到期日</th><th class="p-2">状态</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in bills" :key="r.billId">
              <td class="p-2">{{ r.billNo }}</td>
              <td class="p-2">{{ r.sourceNo }}</td>
              <td class="p-2">{{ r.amount }}</td>
              <td class="p-2">{{ r.settledAmount }}</td>
              <td class="p-2">{{ r.balance }}</td>
              <td class="p-2">{{ r.dueDate || '-' }}</td>
              <td class="p-2">{{ r.status === 2 ? '已核销' : r.status === 1 ? '部分核销' : '未核销' }}</td>
            </tr>
          </tbody>
        </table>
        <div class="text-xs font-semibold mb-2">挂账对账单</div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">对账单号</th><th class="p-2">往来对象</th><th class="p-2">期间</th><th class="p-2">发生额</th><th class="p-2">已核销</th><th class="p-2">余额</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in statements" :key="r.statementId">
              <td class="p-2">{{ r.statementNo }}</td>
              <td class="p-2">{{ r.partnerName }}</td>
              <td class="p-2">{{ r.periodStart }} ~ {{ r.periodEnd }}</td>
              <td class="p-2">{{ r.totalAmount }}</td>
              <td class="p-2">{{ r.settledAmount }}</td>
              <td class="p-2">{{ r.balance }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from '@/utils/toast'
import * as api from '@/api/automation'

const tabs = [
  { key: 'inquiry', label: '企微询价与 AI 识单' },
  { key: 'comparison', label: '供应商询价与比价' },
  { key: 'crm', label: 'CRM 客户档案' },
  { key: 'finance', label: '订单 / 应收应付 / 对账' },
]
const tab = ref('inquiry')
const busy = ref(false)
const error = ref('')
const wecom = reactive({ enabled: false, configured: false })
const inquiries = ref([])
const detail = ref(null)
const comparisons = ref([])
const crmCustomers = ref([])
const salesOrders = ref([])
const purchaseOrders = ref([])
const bills = ref([])
const statements = ref([])
const accuracy = reactive({ accuracyRate: 0, total: 0 })
const billSide = ref('receivable')
const replay = reactive({ customerId: 4, externalUserId: 'wmExtUser004', content: '深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷' })
const quote = reactive({ inquiryId: 1, supplierIds: '4,6,7', supplierId: 4, goodsId: 20, unitPrice: 60, leadDays: 2 })
const settle = reactive({ billId: null, amount: null })
const statement = reactive({ partnerId: 4 })

const statusText = (s) => ['待识别', '已识别', '已询价', '已比价', '已转销售订单', '已取消'][s] || s

const run = async (fn, okText) => {
  error.value = ''
  busy.value = true
  try {
    const res = await fn()
    if (res.code !== 200 && res.code !== 0) error.value = res.msg || '操作失败'
    else if (okText) ElMessage.success(okText)
    await loadAll()
    return res
  } catch (e) {
    error.value = e.message || '请求失败'
  } finally {
    busy.value = false
  }
}

const loadAll = async () => {
  try {
    const [w, inq, cmp, crm, so, po, acc, st] = await Promise.all([
      api.getWecomStatus(), api.getInquiries(), api.getComparisons(),
      api.getCrmCustomers(), api.getSalesOrders(), api.getPurchaseOrders(),
      api.getAccuracy(), api.getStatements(),
    ])
    Object.assign(wecom, w.data || {})
    inquiries.value = inq.rows || []
    comparisons.value = cmp.rows || []
    crmCustomers.value = crm.rows || []
    salesOrders.value = so.rows || []
    purchaseOrders.value = po.rows || []
    statements.value = st.rows || []
    Object.assign(accuracy, acc.data || {})
    await loadBills()
  } catch (e) {
    error.value = e.message || '加载失败'
  }
}

const loadBills = async () => {
  const res = await api.getFinanceBills(billSide.value)
  bills.value = res.rows || []
}
watch(billSide, loadBills)

const doReplay = () => run(() => api.replayWecomMessage({
  customerId: replay.customerId, externalUserId: replay.externalUserId,
  msgType: 'text', content: replay.content,
}), '消息已捕获并完成 AI 识别')
const loadDetail = async (id) => {
  const res = await run(() => api.getInquiryDetail(id))
  detail.value = res?.data || null
}
const doRecognize = (id) => run(() => api.recognizeInquiry(id), '识别完成')
const doSend = () => run(() => api.sendInquiry(quote.inquiryId, {
  supplierIds: quote.supplierIds.split(',').map((s) => Number(s.trim())).filter(Boolean),
  channel: 'mock',
}), '询价邀请已生成')
const doSubmitQuote = () => run(() => api.submitQuote({
  inquiryId: quote.inquiryId, supplierId: quote.supplierId, goodsId: quote.goodsId,
  unitPrice: quote.unitPrice, leadDays: quote.leadDays, qty: 20,
}), '报价已收集')
const doCompare = () => run(() => api.runComparison(quote.inquiryId), '比价完成')
const doGenerateOrders = () => run(() => api.generateOrders(quote.inquiryId, {
  customerId: 4, warehouseId: 1, salePrices: { 19: 12, 20: 95, 18: 42 }, creditDays: 15,
}), '销售/采购订单与应收应付已生成')
const doSettle = () => run(() => api.settleBill({
  side: billSide.value, billId: settle.billId, amount: settle.amount, method: 'wecom',
}), '核销成功')
const doStatement = () => run(() => api.createStatement({
  side: billSide.value, partnerId: statement.partnerId,
  periodStart: '2026-01-01', periodEnd: '2027-12-31',
}), '对账单已生成')

onMounted(loadAll)
</script>
