<template>
  <!-- 阶段 4 采购域视图：采购订单/申请/供应商/到货预约/补货建议 -->
  <div class="flex flex-col gap-4 h-[calc(100vh-118px)]">
    <div class="flex items-center justify-between bg-white rounded-xl border border-gray-200 px-5 py-3">
      <div>
        <div class="text-base font-semibold text-gray-800">采购协同</div>
        <div class="text-xs text-gray-400 mt-0.5">SpringBoot 业务真相源 · 采购负责订单与供应商交付，不维护库存副本</div>
      </div>
      <button @click="loadAll" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">刷新</button>
    </div>

    <!-- Tab 栏 -->
    <div class="flex gap-2 flex-wrap">
      <button v-for="t in tabs" :key="t.key" @click="tab = t.key"
              class="px-3.5 py-1.5 rounded-lg text-xs font-medium border"
              :class="tab === t.key ? 'bg-[var(--color-primary)] text-white border-[var(--color-primary)]' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50'">
        {{ t.label }}
      </button>
    </div>

    <!-- 错误提示（SpringBoot 未启动 / JWT 失效 / 状态机冲突） -->
    <div v-if="error" class="rounded-lg bg-red-50 border border-red-200 px-4 py-2.5 text-xs text-red-700 flex items-center justify-between">
      <span>{{ error }}</span>
      <button @click="error = ''" class="text-red-500 hover:text-red-700">关闭</button>
    </div>

    <div class="flex-1 min-h-0 bg-white rounded-xl border border-gray-200 overflow-auto p-4">
      <!-- 采购订单 -->
      <div v-if="tab === 'orders'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <input v-model.number="draft.supplierId" type="number" placeholder="供应商ID"
                 class="w-28 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model.number="draft.goodsId" type="number" placeholder="商品ID"
                 class="w-28 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model.number="draft.qty" type="number" placeholder="数量"
                 class="w-24 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model.number="draft.warehouseId" type="number" placeholder="仓库ID"
                 class="w-28 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <button @click="createOrder" :disabled="busy"
                  class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)] hover:opacity-90 disabled:opacity-50">
            新建订单草稿
          </button>
          <span class="text-[11px] text-gray-400">仅创建 status=0 草稿，库存不变</span>
        </div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">单号</th><th class="p-2">供应商</th><th class="p-2">商品</th><th class="p-2">数量</th><th class="p-2">状态</th><th class="p-2">操作</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in orders" :key="r.orderId">
              <td class="p-2 font-medium">{{ r.orderNo }}</td>
              <td class="p-2">{{ r.supplierName }}</td>
              <td class="p-2">{{ r.goodsId }}</td>
              <td class="p-2">{{ r.qty }}</td>
              <td class="p-2">{{ orderStatus(r.status) }}</td>
              <td class="p-2 flex gap-1.5">
                <button v-if="r.status === 0" @click="doAction('purchase', r.orderId, 'submit')" class="text-[var(--color-primary)] hover:underline">提交</button>
                <button v-if="r.status === 1" @click="doAction('purchase', r.orderId, 'audit')" class="text-[var(--color-primary)] hover:underline">审核</button>
                <button v-if="r.status === 2" @click="doAction('purchase', r.orderId, 'ship')" class="text-[var(--color-primary)] hover:underline">发货</button>
                <button v-if="r.status === 3" @click="doAction('purchase', r.orderId, 'complete')" class="text-[var(--color-primary)] hover:underline">完成</button>
              </td>
            </tr>
            <tr v-if="!orders.length"><td colspan="6" class="p-6 text-center text-gray-400">暂无采购订单</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 采购申请 -->
      <div v-else-if="tab === 'requests'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">申请单号</th><th class="p-2">商品</th><th class="p-2">数量</th><th class="p-2">原因</th><th class="p-2">状态</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in requests" :key="r.requestId">
              <td class="p-2 font-medium">{{ r.requestNo }}</td><td class="p-2">{{ r.goodsId }}</td>
              <td class="p-2">{{ r.qty }}</td><td class="p-2">{{ r.reason || '—' }}</td>
              <td class="p-2">{{ requestStatus(r.status) }}</td>
            </tr>
            <tr v-if="!requests.length"><td colspan="5" class="p-6 text-center text-gray-400">暂无采购申请</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 供应商 -->
      <div v-else-if="tab === 'suppliers'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">编码</th><th class="p-2">名称</th><th class="p-2">联系人</th><th class="p-2">电话</th><th class="p-2">评分</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in suppliers" :key="r.supplierId">
              <td class="p-2 font-medium">{{ r.supplierCode }}</td><td class="p-2">{{ r.supplierName }}</td>
              <td class="p-2">{{ r.contactName || '—' }}</td><td class="p-2">{{ r.contactPhone || '—' }}</td>
              <td class="p-2">{{ r.score }}</td>
            </tr>
            <tr v-if="!suppliers.length"><td colspan="5" class="p-6 text-center text-gray-400">暂无供应商</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 到货预约 -->
      <div v-else-if="tab === 'arrivals'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">预约单号</th><th class="p-2">订单</th><th class="p-2">商品</th><th class="p-2">预约量</th><th class="p-2">已验收</th><th class="p-2">状态</th><th class="p-2">操作</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in arrivals" :key="r.appointmentId">
              <td class="p-2 font-medium">{{ r.appointmentNo }}</td><td class="p-2">{{ r.orderId }}</td>
              <td class="p-2">{{ r.goodsId }}</td><td class="p-2">{{ r.expectedQty }}</td><td class="p-2">{{ r.receivedQty }}</td>
              <td class="p-2">{{ r.status === 0 ? '待到货' : r.status === 2 ? '已验收待入库' : '完成' }}</td>
              <td class="p-2">
                <button v-if="r.status === 0" @click="receive(r)" class="text-[var(--color-primary)] hover:underline">验收并建入库草稿</button>
              </td>
            </tr>
            <tr v-if="!arrivals.length"><td colspan="7" class="p-6 text-center text-gray-400">暂无到货预约</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 补货建议 -->
      <div v-else>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">商品</th><th class="p-2">安全库存</th><th class="p-2">可用量</th><th class="p-2">建议采购量</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in suggestions" :key="r.goodsId">
              <td class="p-2 font-medium">{{ r.goodsName || r.goodsId }}</td>
              <td class="p-2">{{ r.safetyStock }}</td><td class="p-2">{{ r.availableQty }}</td>
              <td class="p-2 text-red-600 font-medium">{{ r.suggestedQty }}</td>
            </tr>
            <tr v-if="!suggestions.length"><td colspan="4" class="p-6 text-center text-gray-400">当前无低库存补货建议</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from '@/utils/toast.js'
import {
  createPurchaseOrder, getArrivals, getPurchaseOrders, getPurchaseRequests,
  getPurchaseSuggestions, getSuppliers, receiveArrival, transitionPurchaseOrder,
} from '@/api/enterprise.js'

const tabs = [
  { key: 'orders', label: '采购订单' }, { key: 'requests', label: '采购申请' },
  { key: 'suppliers', label: '供应商' }, { key: 'arrivals', label: '到货预约' },
  { key: 'suggestions', label: '补货建议' },
]
const tab = ref('orders')
const busy = ref(false)
const error = ref('')
const orders = ref([])
const requests = ref([])
const suppliers = ref([])
const arrivals = ref([])
const suggestions = ref([])
const draft = reactive({ supplierId: 1, goodsId: 10, qty: 20, warehouseId: 1 })

const orderStatus = (s) => ({ 0: '草稿', 1: '已提交', 2: '已审核', 3: '到货中', 4: '完成', 9: '已取消' }[s] || s)
const requestStatus = (s) => ({ 0: '草稿', 1: '已提交', 2: '已审核', 3: '已转订单', 9: '已取消' }[s] || s)
const fail = (e) => {
  error.value = '业务后端请求失败（请确认 SpringBoot 已启动且 JWT 有效）：' + (e?.response?.data?.msg || e?.message || '未知错误')
  ElMessage.error(error.value)
}

const loadAll = async () => {
  try {
    error.value = ''
    const [a, b, c, d, e] = await Promise.all([
      getPurchaseOrders(), getPurchaseRequests(), getSuppliers(), getArrivals(), getPurchaseSuggestions(),
    ])
    orders.value = a.data || []
    requests.value = b.data || []
    suppliers.value = c.data || []
    arrivals.value = d.data || []
    suggestions.value = e.data || []
  } catch (err) { fail(err) }
}

const createOrder = async () => {
  busy.value = true
  try {
    const res = await createPurchaseOrder({ ...draft })
    ElMessage.success('采购订单草稿已创建：' + (res.data?.orderNo || ''))
    loadAll()
  } catch (err) { fail(err) } finally { busy.value = false }
}

const doAction = async (domain, id, action) => {
  try {
    await transitionPurchaseOrder(id, action)
    ElMessage.success('状态已流转：' + action)
    loadAll()
  } catch (err) { fail(err) }
}

const receive = async (row) => {
  try {
    const res = await receiveArrival(row.appointmentId, { receivedQty: row.expectedQty, locationId: 100, batchNo: '' })
    ElMessage.success('已生成仓储入库草稿：' + (res.data?.draftDocumentNo || '') + '（库存尚未变动）')
    loadAll()
  } catch (err) { fail(err) }
}

onMounted(loadAll)
</script>
