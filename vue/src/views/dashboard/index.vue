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
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import { ElMessage } from '@/utils/toast.js'
import { analyzeShortageImpact } from '@/api/enterprise.js'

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

onMounted(run)
</script>

<style scoped>
.md-body :deep(table) { border-collapse: collapse; margin: 10px 0; width: 100%; font-size: 13px; }
.md-body :deep(th), .md-body :deep(td) { border: 1px solid #e5e7eb; padding: 6px 12px; text-align: left; }
.md-body :deep(th) { background: #f9fafb; font-weight: 600; }
.md-body :deep(blockquote) { border-left: 3px solid var(--color-primary-border); background: #f8f9fc; padding: 8px 14px; margin: 10px 0; color: var(--color-primary); }
</style>
