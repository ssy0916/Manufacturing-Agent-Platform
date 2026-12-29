<template>
  <!--
    AI 草稿人工确认弹窗（Human-in-the-loop）：
    覆盖「触发 → 展示 → 确认 / 取消 → 状态同步 → 异常提示」完整闭环。
    1. 触发：后端 SSE 下发 event: approval（含服务端一次性 confirmToken）；
    2. 展示：草稿标题、摘要、明细与风险边界，禁止遮罩点击误关；
    3. 确认 / 取消：由父级携带 confirmations + resume 恢复同一 LangGraph 断点；
    4. 状态同步：时间线 approval 步骤随确认/取消由 waiting_approval 覆盖为 done/error；
    5. 异常提示：令牌过期禁用确认，令牌失效/越权/网络异常展示中文错误并支持重试。
  -->
  <div v-if="approval"
       class="fixed inset-0 z-[2500] flex items-center justify-center bg-black/45"
       @click.self="onMaskClick">
    <div class="w-[560px] max-w-[calc(100vw-32px)] rounded-xl bg-white shadow-2xl overflow-hidden">
      <!-- 标题栏 -->
      <div class="flex items-center justify-between px-5 py-4 border-b border-gray-200">
        <div class="flex items-center gap-2.5">
          <span class="w-8 h-8 rounded-lg bg-[var(--color-primary-bg)] text-[var(--color-primary)] flex items-center justify-center">
            <svg class="w-4.5 h-4.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>
            </svg>
          </span>
          <div>
            <h3 class="text-base font-semibold text-gray-800">{{ approval.title || 'AI 草稿人工确认' }}</h3>
            <p class="text-[11px] text-gray-400 mt-0.5">服务端令牌绑定当前用户与载荷，仅确认后可继续</p>
          </div>
        </div>
        <span class="px-2 py-0.5 rounded-full text-[11px] bg-amber-50 text-amber-700 border border-amber-200">待确认</span>
      </div>

      <!-- 内容区 -->
      <div class="px-5 py-4 space-y-3 max-h-[60vh] overflow-y-auto">
        <div class="rounded-lg bg-gray-50 border border-gray-200 px-3.5 py-2.5">
          <div class="text-[11px] text-gray-400 mb-1">用户请求</div>
          <div class="text-sm text-gray-700 whitespace-pre-wrap break-words">{{ approval.summary || approval.question || '—' }}</div>
        </div>

        <!-- 草稿明细（识别/预览接口签发时携带） -->
        <div v-if="approval.items && approval.items.length" class="rounded-lg border border-gray-200 overflow-hidden">
          <div class="px-3.5 py-2 bg-gray-50 border-b border-gray-200 text-xs font-medium text-gray-600">拟建草稿明细</div>
          <div class="divide-y divide-gray-100">
            <div v-for="(item, idx) in approval.items" :key="idx" class="px-3.5 py-2 text-xs text-gray-700 flex items-center justify-between gap-3">
              <span class="truncate">{{ item.goodsName || item.name || item.rawText || `明细 ${idx + 1}` }}</span>
              <span class="text-gray-500 flex-shrink-0">
                <template v-if="item.qty !== undefined">数量 {{ item.qty }}</template>
                <template v-if="item.confidence !== undefined"> · 置信度 {{ (item.confidence * 100).toFixed(0) }}%</template>
              </span>
            </div>
          </div>
        </div>

        <!-- 风险边界提示 -->
        <div class="rounded-lg bg-[var(--color-primary-bg)] border border-[var(--color-primary)]/20 px-3.5 py-2.5 text-xs text-gray-600 leading-relaxed">
          {{ approval.riskHint || '仅允许创建 status=0 草稿，不会直接扣减库存；正式执行仍需人工审核' }}
        </div>

        <!-- 状态与倒计时 -->
        <div class="flex items-center justify-between text-xs">
          <span class="text-gray-400">
            能力：{{ approval.capability || 'in_order_draft' }}
          </span>
          <span :class="expired ? 'text-red-500 font-medium' : countdown <= 60 ? 'text-amber-600 font-medium' : 'text-gray-400'">
            {{ expired ? '确认令牌已过期，请重新发起' : `剩余 ${formatCountdown(countdown)}（${approval.expiresAt || ''}）` }}
          </span>
        </div>

        <!-- 异常提示：令牌失效 / 越权 / 网络错误 -->
        <div v-if="error"
             class="rounded-lg bg-red-50 border border-red-200 px-3.5 py-2.5 text-xs text-red-700 flex items-start gap-2">
          <svg class="w-4 h-4 flex-shrink-0 mt-0.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <circle cx="12" cy="12" r="10"/><path d="M12 8v4m0 4h.01"/>
          </svg>
          <span class="leading-relaxed">{{ error }}</span>
        </div>
      </div>

      <!-- 底部操作 -->
      <div class="flex items-center justify-end gap-3 px-5 py-4 border-t border-gray-200 bg-gray-50/60">
        <button @click="$emit('cancel')" :disabled="submitting"
                class="h-9 px-4 rounded-lg text-sm border border-gray-300 bg-white text-gray-600 hover:bg-gray-100 disabled:opacity-50">
          {{ submitting ? '处理中...' : '取消操作' }}
        </button>
        <button @click="$emit('confirm')" :disabled="submitting || expired"
                class="h-9 px-5 rounded-lg text-sm font-medium text-white flex items-center gap-1.5"
                :class="(submitting || expired) ? 'bg-[var(--color-primary)]/50 cursor-not-allowed' : 'bg-[var(--color-primary)] hover:opacity-90'">
          <svg v-if="submitting" class="w-3.5 h-3.5 animate-spin" viewBox="0 0 24 24" fill="none">
            <circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="3" stroke-dasharray="42 15"/>
          </svg>
          {{ expired ? '已过期' : '确认创建草稿' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps({
  approval: { type: Object, default: null },
  submitting: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const emit = defineEmits(['confirm', 'cancel', 'mask-click'])

const now = ref(Date.now())
let timer = null

// expiresAt 形如 'yyyy-MM-dd HH:mm:ss'，显式按本地时间解析（避免 browsers 对空格分隔的解析差异）
const deadline = computed(() => {
  const raw = props.approval?.expiresAt
  if (!raw) return 0
  const ts = Date.parse(String(raw).replace(/-/g, '/'))
  return Number.isFinite(ts) ? ts : 0
})
const countdown = computed(() => {
  if (!deadline.value) return 999999
  return Math.max(0, Math.ceil((deadline.value - now.value) / 1000))
})
const expired = computed(() => Boolean(deadline.value) && countdown.value <= 0)

const formatCountdown = (sec) => {
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return `${m}分${String(s).padStart(2, '0')}秒`
}

// 遮罩点击不直接关闭：必须由用户明确「确认」或「取消」，否则后端断点与弹窗状态会失同步
const onMaskClick = () => emit('mask-click')

onMounted(() => {
  timer = setInterval(() => { now.value = Date.now() }, 1000)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
})
</script>
