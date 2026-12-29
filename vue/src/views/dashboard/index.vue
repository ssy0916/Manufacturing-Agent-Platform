<template>
  <!-- 阶段 4 企业跨域协同看板：库存不足 → 采购建议 → 生产影响 -->
  <div class="flex flex-col gap-4 h-[calc(100vh-118px)] overflow-y-auto">
    <div class="bg-white rounded-xl border border-gray-200 px-5 py-4">
      <div class="text-base font-semibold text-gray-800">企业跨域协同看板</div>
      <div class="text-xs text-gray-400 mt-1">
        Enterprise Supervisor 编排链路：低库存识别 → 采购补货建议 → 生产计划影响评估（只读分析，不直接改库存）
      </div>
      <div class="mt-3 flex gap-2 items-center flex-wrap">
        <input v-model="question" @keydown.enter.exact="run"
               class="flex-1 min-w-[260px] h-9 px-3 rounded-lg border border-gray-200 text-sm focus:outline-none focus:border-[var(--color-primary)]"
               placeholder="输入协同分析问题，例如：哪些商品库存不足，对生产计划有什么影响？"/>
        <button @click="run" :disabled="loading"
                class="h-9 px-4 rounded-lg text-sm text-white bg-[var(--color-primary)] hover:opacity-90 disabled:opacity-50">
          {{ loading ? '分析中...' : '执行跨域分析' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="rounded-lg bg-red-50 border border-red-200 px-4 py-2.5 text-xs text-red-700">{{ error }}</div>

    <div v-if="result" class="grid grid-cols-3 gap-4">
      <div class="bg-white rounded-xl border border-gray-200 p-4">
        <div class="text-xs text-gray-400">低库存项</div>
        <div class="text-2xl font-semibold text-red-600 mt-1">{{ result.lowStock?.length || 0 }}</div>
      </div>
      <div class="bg-white rounded-xl border border-gray-200 p-4">
        <div class="text-xs text-gray-400">采购建议</div>
        <div class="text-2xl font-semibold text-amber-600 mt-1">{{ result.purchaseAdvice?.length || 0 }}</div>
      </div>
      <div class="bg-white rounded-xl border border-gray-200 p-4">
        <div class="text-xs text-gray-400">产能评估</div>
        <div class="text-2xl font-semibold text-green-600 mt-1">{{ result.productionImpact?.length || 0 }}</div>
      </div>
    </div>

    <div v-if="result" class="bg-white rounded-xl border border-gray-200 p-5">
      <div class="flex items-center justify-between mb-3">
        <span class="text-sm font-semibold text-gray-800">协同结论</span>
        <span class="text-[11px] text-gray-400">数据来源：{{ (result.sources || []).join(' · ') }}</span>
      </div>
      <div class="md-body text-sm text-gray-700 leading-relaxed" v-html="renderMd(result.answer)"></div>
    </div>

    <!-- 统一监控与执行审计：任务成功率 / 引擎分布 / 权限拒绝 / 轨迹复现 -->
    <div class="bg-white rounded-xl border border-gray-200 p-5">
      <div class="flex items-center justify-between mb-3">
        <span class="text-sm font-semibold text-gray-800">运行监控与执行审计</span>
        <button @click="loadMonitor" :disabled="monitorLoading"
                class="h-7 px-3 rounded-lg border border-gray-200 text-xs text-gray-600 hover:bg-gray-50 disabled:opacity-50">
          {{ monitorLoading ? '刷新中...' : '刷新' }}
        </button>
      </div>
      <div v-if="monitorError" class="rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700 mb-3">{{ monitorError }}</div>
      <div v-if="monitor" class="grid grid-cols-5 gap-3 mb-4">
        <div class="rounded-lg bg-gray-50 p-3">
          <div class="text-[11px] text-gray-400">总任务</div>
          <div class="text-xl font-semibold text-gray-800 mt-1">{{ monitor.tasks?.total || 0 }}</div>
        </div>
        <div class="rounded-lg bg-gray-50 p-3">
          <div class="text-[11px] text-gray-400">成功率</div>
          <div class="text-xl font-semibold text-green-600 mt-1">{{ Math.round((monitor.tasks?.successRate || 0) * 100) }}%</div>
        </div>
        <div class="rounded-lg bg-gray-50 p-3">
          <div class="text-[11px] text-gray-400">步骤总数</div>
          <div class="text-xl font-semibold text-gray-800 mt-1">{{ monitor.steps?.total || 0 }}</div>
        </div>
        <div class="rounded-lg bg-gray-50 p-3">
          <div class="text-[11px] text-gray-400">权限拒绝</div>
          <div class="text-xl font-semibold text-amber-600 mt-1">{{ monitor.toolAudit?.denied || 0 }}</div>
        </div>
        <div class="rounded-lg bg-gray-50 p-3">
          <div class="text-[11px] text-gray-400">平均预算消耗</div>
          <div class="text-xl font-semibold text-gray-800 mt-1">{{ monitor.budget?.avgUsed || 0 }}</div>
        </div>
      </div>
      <div v-if="monitor?.engines?.length" class="text-xs text-gray-500 mb-3">
        引擎分布：<span v-for="e in monitor.engines" :key="e.engine" class="mr-3">{{ e.engine }} {{ e.count }}</span>
      </div>
      <table v-if="monitor?.recentTasks?.length" class="w-full text-xs text-left border-collapse">
        <thead>
          <tr class="bg-gray-50 text-gray-500">
            <th class="px-3 py-2 border border-gray-200">时间</th>
            <th class="px-3 py-2 border border-gray-200">引擎</th>
            <th class="px-3 py-2 border border-gray-200">状态</th>
            <th class="px-3 py-2 border border-gray-200">问题</th>
            <th class="px-3 py-2 border border-gray-200">轨迹</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="t in monitor.recentTasks" :key="t.taskId" class="hover:bg-gray-50">
            <td class="px-3 py-1.5 border border-gray-200">{{ t.createdAt }}</td>
            <td class="px-3 py-1.5 border border-gray-200">{{ t.engine }}</td>
            <td class="px-3 py-1.5 border border-gray-200">{{ t.status }}</td>
            <td class="px-3 py-1.5 border border-gray-200">{{ t.question }}</td>
            <td class="px-3 py-1.5 border border-gray-200">
              <button @click="loadTrace(t.traceId)" class="text-[var(--color-primary)] hover:underline">查看</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="monitor" class="text-xs text-gray-400">暂无任务执行记录</div>

      <div v-if="trace" class="mt-4 rounded-lg border border-gray-200 bg-gray-50 p-3">
        <div class="flex items-center justify-between mb-2">
          <span class="text-xs font-semibold text-gray-700">轨迹详情：{{ trace.trajectory?.traceId }}</span>
          <button @click="trace = null" class="text-xs text-gray-400 hover:text-gray-700">关闭</button>
        </div>
        <div class="text-[11px] text-gray-500 mb-2">
          路由 {{ trace.trajectory?.route || '-' }} · 预算 {{ trace.trajectory?.budgetUsed ?? 0 }} · 步骤 {{ trace.steps?.length || 0 }}
        </div>
        <div v-for="s in trace.steps" :key="s.seq" class="text-[11px] text-gray-600 py-0.5">
          #{{ s.seq }} [{{ s.type }}] {{ s.agent }} · {{ s.status }} · {{ s.text }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import { ElMessage } from '@/utils/toast.js'
import { analyzeShortageImpact, getObservabilitySummary, getObservabilityTrace } from '@/api/enterprise.js'

const md = new MarkdownIt()
const renderMd = (content) => md.render(content || '')
const question = ref('哪些商品库存不足，需要补货，对生产计划有什么影响？')
const loading = ref(false)
const error = ref('')
const result = ref(null)

const run = async () => {
  if (loading.value || !question.value.trim()) return
  loading.value = true
  error.value = ''
  try {
    const res = await analyzeShortageImpact(question.value.trim())
    result.value = res.data
  } catch (e) {
    error.value = '跨域分析失败：' + (e?.response?.data?.msg || e?.message || '未知错误')
    ElMessage.error(error.value)
  } finally {
    loading.value = false
  }
}

const monitor = ref(null)
const monitorLoading = ref(false)
const monitorError = ref('')
const trace = ref(null)

const loadMonitor = async () => {
  monitorLoading.value = true
  monitorError.value = ''
  try {
    const res = await getObservabilitySummary()
    monitor.value = res.data
  } catch (e) {
    monitorError.value = '监控数据加载失败：' + (e?.response?.data?.msg || e?.message || '未知错误')
  } finally {
    monitorLoading.value = false
  }
}

const loadTrace = async (traceId) => {
  try {
    const res = await getObservabilityTrace(traceId)
    trace.value = res.data
  } catch (e) {
    ElMessage.error('轨迹加载失败：' + (e?.response?.data?.msg || e?.message || '未知错误'))
  }
}

onMounted(() => {
  run()
  loadMonitor()
})
</script>

<style scoped>
.md-body :deep(table) { border-collapse: collapse; margin: 10px 0; width: 100%; font-size: 13px; }
.md-body :deep(th), .md-body :deep(td) { border: 1px solid #e5e7eb; padding: 6px 12px; text-align: left; }
.md-body :deep(th) { background: #f9fafb; font-weight: 600; }
.md-body :deep(blockquote) { border-left: 3px solid var(--color-primary-border); background: #f8f9fc; padding: 8px 14px; margin: 10px 0; color: var(--color-primary); }
</style>
