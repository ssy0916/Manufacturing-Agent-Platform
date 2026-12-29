<template>
  <!-- 阶段 4 生产域视图：BOM/生产计划/工单/领料/完工入库/产能建议 -->
  <div class="flex flex-col gap-4 h-[calc(100vh-118px)]">
    <div class="flex items-center justify-between bg-white rounded-xl border border-gray-200 px-5 py-3">
      <div>
        <div class="text-base font-semibold text-gray-800">生产协同</div>
        <div class="text-xs text-gray-400 mt-0.5">SpringBoot 业务真相源 · 生产负责工单与领料需求，库存扣减与成品入库由仓储执行</div>
      </div>
      <button @click="loadAll" class="h-8 px-3 rounded-lg text-xs border border-gray-200 hover:bg-gray-50">刷新</button>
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
      <button @click="error = ''" class="text-red-500 hover:text-red-700">关闭</button>
    </div>

    <div class="flex-1 min-h-0 bg-white rounded-xl border border-gray-200 overflow-auto p-4">
      <!-- 生产工单 -->
      <div v-if="tab === 'orders'">
        <div class="flex items-center gap-2 mb-3 flex-wrap">
          <input v-model.number="draft.productGoodsId" type="number" placeholder="成品ID"
                 class="w-28 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model.number="draft.qty" type="number" placeholder="数量"
                 class="w-24 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <input v-model.number="draft.warehouseId" type="number" placeholder="入库仓库ID"
                 class="w-32 h-8 px-2.5 rounded border border-gray-200 text-xs"/>
          <button @click="createOrder" :disabled="busy"
                  class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)] hover:opacity-90 disabled:opacity-50">
            新建工单草稿
          </button>
          <span class="text-[11px] text-gray-400">仅创建 status=0 草稿，领料与完工需仓储审核执行</span>
        </div>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">工单号</th><th class="p-2">成品</th><th class="p-2">计划量</th><th class="p-2">完工量</th><th class="p-2">状态</th><th class="p-2">操作</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in orders" :key="r.orderId">
              <td class="p-2 font-medium">{{ r.orderNo }}</td><td class="p-2">{{ r.productGoodsId }}</td>
              <td class="p-2">{{ r.qty }}</td><td class="p-2">{{ r.completedQty }}</td>
              <td class="p-2">{{ orderStatus(r.status) }}</td>
              <td class="p-2 flex gap-1.5">
                <button v-if="r.status === 0" @click="doAction(r.orderId, 'release')" class="text-[var(--color-primary)] hover:underline">下达</button>
                <button v-if="r.status === 1" @click="doAction(r.orderId, 'issue-start')" class="text-[var(--color-primary)] hover:underline">开始领料</button>
                <button v-if="r.status === 2" @click="doAction(r.orderId, 'produce')" class="text-[var(--color-primary)] hover:underline">投产</button>
                <button v-if="r.status === 3" @click="doAction(r.orderId, 'complete')" class="text-[var(--color-primary)] hover:underline">完工</button>
              </td>
            </tr>
            <tr v-if="!orders.length"><td colspan="6" class="p-6 text-center text-gray-400">暂无生产工单</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 生产计划 -->
      <div v-else-if="tab === 'plans'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">计划号</th><th class="p-2">成品</th><th class="p-2">计划量</th><th class="p-2">状态</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in plans" :key="r.planId">
              <td class="p-2 font-medium">{{ r.planNo }}</td><td class="p-2">{{ r.productGoodsId }}</td>
              <td class="p-2">{{ r.planQty }}</td><td class="p-2">{{ r.status === 0 ? '草稿' : r.status === 1 ? '已下达' : '已完成' }}</td>
            </tr>
            <tr v-if="!plans.length"><td colspan="4" class="p-6 text-center text-gray-400">暂无生产计划</td></tr>
          </tbody>
        </table>
      </div>

      <!-- BOM -->
      <div v-else-if="tab === 'boms'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">成品ID</th><th class="p-2">物料ID</th><th class="p-2">单位用量</th><th class="p-2">版本</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in boms" :key="r.bomId">
              <td class="p-2">{{ r.productGoodsId }}</td><td class="p-2">{{ r.materialGoodsId }}</td>
              <td class="p-2">{{ r.usageQty }}</td><td class="p-2">v{{ r.version }}</td>
            </tr>
            <tr v-if="!boms.length"><td colspan="4" class="p-6 text-center text-gray-400">暂无 BOM 关系</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 领料 -->
      <div v-else-if="tab === 'issues'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">领料单号</th><th class="p-2">工单</th><th class="p-2">物料</th><th class="p-2">数量</th><th class="p-2">状态</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in issues" :key="r.issueId">
              <td class="p-2 font-medium">{{ r.issueNo }}</td><td class="p-2">{{ r.orderId }}</td>
              <td class="p-2">{{ r.goodsId }}</td><td class="p-2">{{ r.qty }}</td>
              <td class="p-2">{{ r.status === 0 ? '草稿（未扣库存）' : r.status }}</td>
            </tr>
            <tr v-if="!issues.length"><td colspan="5" class="p-6 text-center text-gray-400">暂无领料申请</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 完工入库 -->
      <div v-else-if="tab === 'completions'">
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">完工单号</th><th class="p-2">工单</th><th class="p-2">成品</th><th class="p-2">数量</th><th class="p-2">状态</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in completions" :key="r.completionId">
              <td class="p-2 font-medium">{{ r.completionNo }}</td><td class="p-2">{{ r.orderId }}</td>
              <td class="p-2">{{ r.productGoodsId }}</td><td class="p-2">{{ r.qty }}</td>
              <td class="p-2">{{ r.status === 0 ? '草稿（未增库存）' : r.status }}</td>
            </tr>
            <tr v-if="!completions.length"><td colspan="5" class="p-6 text-center text-gray-400">暂无完工入库单</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 产能建议 -->
      <div v-else>
        <table class="w-full text-xs text-left">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">成品</th><th class="p-2">计划负荷</th><th class="p-2">剩余产能</th><th class="p-2">建议</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in advice" :key="r.productGoodsId">
              <td class="p-2 font-medium">{{ r.productName || r.productGoodsId }}</td>
              <td class="p-2">{{ r.plannedLoad }}</td><td class="p-2">{{ r.availableCapacity }}</td>
              <td class="p-2">{{ r.suggestion }}</td>
            </tr>
            <tr v-if="!advice.length"><td colspan="4" class="p-6 text-center text-gray-400">暂无产能评估，请先创建生产计划</td></tr>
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
  createProductionOrder, getBoms, getCapacityAdvice, getCompletions,
  getMaterialIssues, getProductionOrders, getProductionPlans, transitionProductionOrder,
} from '@/api/enterprise.js'

const tabs = [
  { key: 'orders', label: '生产工单' }, { key: 'plans', label: '生产计划' },
  { key: 'boms', label: 'BOM' }, { key: 'issues', label: '领料' },
  { key: 'completions', label: '完工入库' }, { key: 'advice', label: '产能建议' },
]
const tab = ref('orders')
const busy = ref(false)
const error = ref('')
const orders = ref([])
const plans = ref([])
const boms = ref([])
const issues = ref([])
const completions = ref([])
const advice = ref([])
const draft = reactive({ productGoodsId: 20, qty: 10, warehouseId: 1 })

const orderStatus = (s) => ({ 0: '草稿', 1: '已下达', 2: '领料中', 3: '生产中', 4: '已完工', 9: '已取消' }[s] || s)
const fail = (e) => {
  error.value = '业务后端请求失败（请确认 SpringBoot 已启动且 JWT 有效）：' + (e?.response?.data?.msg || e?.message || '未知错误')
  ElMessage.error(error.value)
}

const loadAll = async () => {
  try {
    error.value = ''
    const [a, b, c, d, e, f] = await Promise.all([
      getProductionOrders(), getProductionPlans(), getBoms(), getMaterialIssues(),
      getCompletions(), getCapacityAdvice(),
    ])
    orders.value = a.data || []
    plans.value = b.data || []
    boms.value = c.data || []
    issues.value = d.data || []
    completions.value = e.data || []
    advice.value = f.data || []
  } catch (err) { fail(err) }
}

const createOrder = async () => {
  busy.value = true
  try {
    const res = await createProductionOrder({ ...draft })
    ElMessage.success('生产工单草稿已创建：' + (res.data?.orderNo || ''))
    loadAll()
  } catch (err) { fail(err) } finally { busy.value = false }
}

const doAction = async (id, action) => {
  try {
    await transitionProductionOrder(id, action)
    ElMessage.success('状态已流转：' + action)
    loadAll()
  } catch (err) { fail(err) }
}

onMounted(loadAll)
</script>
