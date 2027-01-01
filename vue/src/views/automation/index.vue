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
          <select v-model="quote.strategy" class="h-8 px-2 rounded border border-gray-200 text-xs">
            <option value="lowest_price">最低价策略（默认）</option>
            <option value="multi_feature">多特征排序实验</option>
          </select>
          <select v-if="quote.strategy === 'multi_feature'" v-model="quote.profile"
                  class="h-8 px-2 rounded border border-gray-200 text-xs">
            <option value="balanced">balanced（价格55/交期20/质量15/履约10）</option>
            <option value="cost_first">cost_first（成本优先）</option>
            <option value="delivery_first">delivery_first（交付优先）</option>
            <option value="quality_first">quality_first（质量优先）</option>
          </select>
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
        <div v-if="lastComparison.length && lastComparison[0].strategy === 'multi_feature'" class="mt-4 rounded-lg border border-gray-200 bg-gray-50 p-3">
          <div class="text-xs font-semibold mb-2">
            多特征得分明细
            <span class="ml-2 font-normal text-gray-400">
              策略 {{ lastComparison[0].strategy }} · 档位 {{ lastComparison[0].profile || '-' }}
            </span>
          </div>
          <table class="w-full text-xs text-left">
            <thead class="text-gray-500">
              <tr><th class="p-1.5">商品</th><th class="p-1.5">排名</th><th class="p-1.5">供应商</th><th class="p-1.5">单价</th>
                <th class="p-1.5">交期(天)</th><th class="p-1.5">价格分</th><th class="p-1.5">交期分</th>
                <th class="p-1.5">质量分</th><th class="p-1.5">履约分</th><th class="p-1.5">综合分</th></tr>
            </thead>
            <tbody class="divide-y divide-gray-200">
              <template v-for="row in lastComparison" :key="row.goodsId">
                <tr v-for="q in row.quotes" :key="`${row.goodsId}-${q.supplierId}`">
                  <td class="p-1.5">{{ row.goodsName || row.goodsId }}</td>
                  <td class="p-1.5">{{ q.rank || 1 }}</td>
                  <td class="p-1.5">{{ q.supplierName }}</td>
                  <td class="p-1.5">{{ q.unitPrice }}</td>
                  <td class="p-1.5">{{ q.leadDays }}</td>
                  <td class="p-1.5">{{ q.scores ? q.scores.price : '-' }}</td>
                  <td class="p-1.5">{{ q.scores ? q.scores.delivery : '-' }}</td>
                  <td class="p-1.5">{{ q.scores ? q.scores.quality : '-' }}</td>
                  <td class="p-1.5">{{ q.scores ? q.scores.fulfillment : '-' }}</td>
                  <td class="p-1.5">{{ q.totalScore ?? '-' }}</td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 独立 AI 算法模块与识别评测 -->
      <div v-if="tab === 'algo'">
        <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-4 text-xs">
          <div class="rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div class="text-gray-400">模型提供方</div>
            <div class="mt-1 font-semibold" :class="algoStatus && algoStatus.providers.liveReady ? 'text-green-600' : 'text-amber-600'">
              {{ algoStatus && algoStatus.providers.liveReady ? '真实大模型已就绪' : '未配置有效密钥（auto 回退规则）' }}
            </div>
          </div>
          <div class="rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div class="text-gray-400">物料知识库</div>
            <div class="mt-1 font-semibold">{{ algoStatus ? algoStatus.materialKnowledgeBase.documents : '-' }} 个物料 · {{ algoStatus ? algoStatus.materialKnowledgeBase.embeddingMode : '-' }}</div>
          </div>
          <div class="rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div class="text-gray-400">识别方案</div>
            <div class="mt-1 font-semibold">规则 / LLM / LLM + RAG</div>
          </div>
          <div class="rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div class="text-gray-400">本次进程缓存</div>
            <div class="mt-1 font-semibold">命中 {{ algoStatus ? algoStatus.cache.hits : 0 }} · 未命中 {{ algoStatus ? algoStatus.cache.misses : 0 }}</div>
          </div>
        </div>

        <div class="rounded-lg border border-gray-200 p-3 mb-4">
          <div class="text-xs font-semibold mb-2">独立识单试跑（/ai-algo/recognize，只产出候选，不建单）</div>
          <textarea v-model="algoForm.ocrText" rows="3"
                    class="w-full rounded border border-gray-200 p-2 text-xs focus:outline-none"
                    placeholder="输入询价文本，例如：深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷"></textarea>
          <div class="flex items-center gap-2 mt-2 flex-wrap">
            <select v-model="algoForm.scheme" class="h-8 px-2 rounded border border-gray-200 text-xs">
              <option value="llm_rag">OCR + LLM + RAG 物料匹配</option>
              <option value="llm">OCR + LLM 提取</option>
              <option value="rules">OCR + 规则提取</option>
            </select>
            <select v-model="algoForm.provider" class="h-8 px-2 rounded border border-gray-200 text-xs">
              <option value="offline">offline（离线演示适配器）</option>
              <option value="auto">auto（live 可用则 live，否则回退规则）</option>
            </select>
            <button @click="doAlgoRecognize" :disabled="busy"
                    class="h-8 px-3 rounded-lg text-xs text-white bg-[var(--color-primary)]">执行识别</button>
            <span v-if="algoResult" class="text-[11px] text-gray-400">
              提取器 {{ algoResult.extractor }} · 耗时 {{ algoResult.latencyMs }} ms · 缓存 {{ algoResult.cacheStatus }}
            </span>
          </div>
          <div v-if="algoResult && algoResult.warnings && algoResult.warnings.length" class="mt-2 text-[11px] text-amber-600">
            {{ algoResult.warnings.join('；') }}
          </div>
          <table v-if="algoResult" class="w-full text-xs text-left mt-3">
            <thead class="bg-gray-50 text-gray-500">
              <tr><th class="p-2">原始物料</th><th class="p-2">规范化物料</th><th class="p-2">规格</th><th class="p-2">数量</th>
                <th class="p-2">商品ID</th><th class="p-2">总体置信度</th><th class="p-2">字段置信度</th><th class="p-2">需确认</th></tr>
            </thead>
            <tbody class="divide-y divide-gray-100">
              <tr v-for="(it, idx) in algoResult.items" :key="idx">
                <td class="p-2">{{ it.extractedMaterial || it.material }}</td>
                <td class="p-2">{{ it.material }}</td>
                <td class="p-2">{{ it.spec || '-' }}</td>
                <td class="p-2">{{ it.qty }}{{ it.unit || '' }}</td>
                <td class="p-2">{{ it.goodsId ?? '未匹配' }}</td>
                <td class="p-2">{{ it.confidence }}</td>
                <td class="p-2 text-[11px] text-gray-500">
                  物料{{ it.fieldConfidence.material }} / 规格{{ it.fieldConfidence.spec }} / 数量{{ it.fieldConfidence.qty }} / 单位{{ it.fieldConfidence.unit }}<span v-if="it.fieldConfidence.match !== undefined"> / 匹配{{ it.fieldConfidence.match }}</span>
                </td>
                <td class="p-2" :class="it.requiresConfirmation ? 'text-amber-600' : 'text-green-600'">{{ it.requiresConfirmation ? '是' : '否' }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="rounded-lg border border-gray-200 p-3">
          <div class="flex items-center justify-between mb-2">
            <div class="text-xs font-semibold">100 份标注集识别评测（三方案对比）</div>
            <span v-if="evaluation" class="text-[11px] px-2 py-0.5 rounded"
                  :class="evaluation.dataset.provider === 'offline-simulated' ? 'bg-amber-50 text-amber-700' : 'bg-green-50 text-green-700'">
              {{ evaluation.dataset.provider === 'offline-simulated' ? '离线模拟 LLM 适配器（非真实模型实测）' : 'live 真实模型评测' }}
            </span>
          </div>
          <div v-if="evaluation" class="text-[11px] text-gray-500 mb-2">
            {{ evaluation.dataset.name }} · {{ evaluation.dataset.documentsEvaluated }} 份 / {{ evaluation.dataset.totalItems }} 行 ·
            {{ evaluation.dataset.provenance }}
          </div>
          <table v-if="evaluation" class="w-full text-xs text-left">
            <thead class="bg-gray-50 text-gray-500">
              <tr><th class="p-2">方案</th><th class="p-2">文档准确率</th><th class="p-2">行级 P</th><th class="p-2">行级 R</th>
                <th class="p-2">行级 F1</th><th class="p-2">下单就绪 F1</th><th class="p-2">目录匹配准确率</th>
                <th class="p-2">长尾误匹配率</th><th class="p-2">P50(ms)</th><th class="p-2">P95(ms)</th></tr>
            </thead>
            <tbody class="divide-y divide-gray-100">
              <tr v-for="r in evaluation.results" :key="r.scheme">
                <td class="p-2 font-medium">{{ r.label }}</td>
                <td class="p-2">{{ pct(r.metrics.documentAccuracy) }}</td>
                <td class="p-2">{{ pct(r.metrics.itemPrecision) }}</td>
                <td class="p-2">{{ pct(r.metrics.itemRecall) }}</td>
                <td class="p-2">{{ pct(r.metrics.itemF1) }}</td>
                <td class="p-2">{{ pct(r.metrics.orderReadyF1) }}</td>
                <td class="p-2">{{ pct(r.metrics.catalogMatchAccuracy) }}</td>
                <td class="p-2">{{ pct(r.metrics.catalogFalsePositiveRate) }}</td>
                <td class="p-2">{{ r.latency.p50Ms }}</td>
                <td class="p-2">{{ r.latency.p95Ms }}</td>
              </tr>
            </tbody>
          </table>
          <div v-if="!evaluation" class="text-xs text-gray-400">尚未生成评测报告，请运行 python -m ai_algo.evaluate</div>
        </div>
      </div>

      <!-- 排序与性能实验 -->
      <div v-if="tab === 'experiments'">
        <div class="text-xs font-semibold mb-2">供应商多特征排序实验（合成报价场景）</div>
        <div v-if="rankingReport" class="text-[11px] text-gray-500 mb-2">{{ rankingReport.caveat }}</div>
        <table v-if="rankingReport" class="w-full text-xs text-left mb-5">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">策略</th><th class="p-2">相对最低价变更率</th><th class="p-2">平均价格溢价</th>
              <th class="p-2">平均交期(天)</th><th class="p-2">交期变化</th><th class="p-2">历史合格率</th><th class="p-2">历史按期率</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="row in rankingRows" :key="row.key">
              <td class="p-2 font-medium">{{ row.label }}</td>
              <td class="p-2">{{ pct(row.data.changedRate) }}</td>
              <td class="p-2">{{ row.data.avgPricePremiumPct }}%</td>
              <td class="p-2">{{ row.data.avgSelectedLeadDays }}</td>
              <td class="p-2">{{ row.data.avgLeadDaysDeltaVsLowest }}</td>
              <td class="p-2">{{ pct(row.data.avgSelectedQualityPassRate) }}</td>
              <td class="p-2">{{ pct(row.data.avgSelectedOnTimeRate) }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="rankingReport" class="text-[11px] text-gray-500 mb-5 leading-5">
          <div v-for="(desc, key) in rankingReport.featureNormalization" :key="key">· {{ key }}：{{ desc }}</div>
        </div>
        <div v-if="!rankingReport" class="text-xs text-gray-400 mb-5">尚未生成排序实验报告，请运行 python -m ai_algo.ranking_experiment</div>

        <div class="text-xs font-semibold mb-2">AI 推理性能优化实验（文字 / PDF / 图片询价单）</div>
        <div v-if="performanceReport" class="text-[11px] text-gray-500 mb-2">{{ performanceReport.caveat }}</div>
        <table v-if="performanceReport" class="w-full text-xs text-left mb-3">
          <thead class="bg-gray-50 text-gray-500">
            <tr><th class="p-2">场景</th><th class="p-2">总耗时(s)</th><th class="p-2">吞吐(份/s)</th><th class="p-2">受理等待(ms)</th>
              <th class="p-2">平均时延(ms)</th><th class="p-2">P95(ms)</th><th class="p-2">排队等待(ms)</th>
              <th class="p-2">Embedding调用</th><th class="p-2">缓存命中</th><th class="p-2">订单落库</th></tr>
          </thead>
          <tbody class="divide-y divide-gray-100">
            <tr v-for="r in performanceReport.scenarios" :key="r.scenario">
              <td class="p-2 font-medium">{{ r.label }}</td>
              <td class="p-2">{{ r.totalSeconds }}</td>
              <td class="p-2">{{ r.throughputPerSecond }}</td>
              <td class="p-2">{{ r.avgAcceptWaitMs }}</td>
              <td class="p-2">{{ r.avgLatencyMs }}</td>
              <td class="p-2">{{ r.p95LatencyMs }}</td>
              <td class="p-2">{{ r.avgQueueWaitMs }}</td>
              <td class="p-2">{{ r.embeddingCalls ?? '-' }}</td>
              <td class="p-2">{{ r.cacheHits }}/{{ r.tasks }}</td>
              <td class="p-2">{{ r.orderRows ?? '-' }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="performanceReport" class="grid grid-cols-1 lg:grid-cols-3 gap-3 text-xs">
          <div class="rounded-lg bg-gray-50 border border-gray-200 p-3">
            <div class="text-gray-400 mb-1">重复请求延迟</div>
            <div>无缓存均值：{{ performanceReport.repeatedRequest.freshNoCache.meanMs }} ms</div>
            <div>缓存命中均值：{{ performanceReport.repeatedRequest.cacheHit.meanMs }} ms</div>
            <div>加速：{{ performanceReport.repeatedRequest.cacheHitSpeedup }}×</div>
          </div>
          <div class="rounded-lg bg-gray-50 border border-gray-200 p-3">
            <div class="text-gray-400 mb-1">超时与重试（注入 4 个瞬时 503）</div>
            <div>无重试成功率：{{ pct(performanceReport.resilience.noRetry.successRate) }}</div>
            <div>最多 3 次重试成功率：{{ pct(performanceReport.resilience.withRetry.successRate) }}</div>
            <div>超时：{{ performanceReport.resilience.timeout.attempts }} 次尝试 / {{ performanceReport.resilience.timeout.elapsedMs }} ms</div>
          </div>
          <div class="rounded-lg bg-gray-50 border border-gray-200 p-3">
            <div class="text-gray-400 mb-1">令牌桶限流</div>
            <div>12 请求 @ 20 rps：{{ performanceReport.resilience.rateLimit.elapsedMs }} ms</div>
            <div>有效速率：{{ performanceReport.resilience.rateLimit.effectiveRps }} rps</div>
            <div>累计等待：{{ performanceReport.resilience.rateLimit.sumClientWaitMs }} ms</div>
          </div>
        </div>
        <div v-if="!performanceReport" class="text-xs text-gray-400">尚未生成性能实验报告，请运行 python -m experiments.ai_inference_benchmark</div>
      </div>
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
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from '@/utils/toast'
import * as api from '@/api/automation'

const tabs = [
  { key: 'inquiry', label: '企微询价与 AI 识单' },
  { key: 'comparison', label: '供应商询价与比价' },
  { key: 'algo', label: 'AI 识别评测' },
  { key: 'experiments', label: '排序与性能实验' },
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
const lastComparison = ref([])
const crmCustomers = ref([])
const salesOrders = ref([])
const purchaseOrders = ref([])
const bills = ref([])
const statements = ref([])
const accuracy = reactive({ accuracyRate: 0, total: 0 })
const billSide = ref('receivable')
const replay = reactive({ customerId: 4, externalUserId: 'wmExtUser004', content: '深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷' })
const quote = reactive({ inquiryId: 1, supplierIds: '4,6,7', supplierId: 4, goodsId: 20, unitPrice: 60, leadDays: 2, strategy: 'lowest_price', profile: 'balanced' })
const settle = reactive({ billId: null, amount: null })
const statement = reactive({ partnerId: 4 })

const algoForm = reactive({
  ocrText: '深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷; PD快充头 20W 10个',
  scheme: 'llm_rag',
  provider: 'offline',
})
const algoStatus = ref(null)
const algoResult = ref(null)
const evaluation = ref(null)
const rankingReport = ref(null)
const performanceReport = ref(null)

const pct = (v) => `${(Number(v || 0) * 100).toFixed(2)}%`
const rankingLabels = {
  lowest_price: '最低价（基线）',
  balanced: '多特征-balanced（默认）',
  cost_first: '多特征-cost_first',
  delivery_first: '多特征-delivery_first',
  quality_first: '多特征-quality_first',
}
const rankingRows = computed(() => Object.entries(rankingReport.value?.summary || {}).map(([key, data]) => ({
  key, label: rankingLabels[key] || key, data,
})))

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

const loadReports = async () => {
  const [statusRes, evalRes, rankRes, perfRes] = await Promise.allSettled([
    api.getAiAlgoStatus(), api.getAiEvaluation(), api.getAiRankingReport(), api.getAiPerformanceReport(),
  ])
  if (statusRes.status === 'fulfilled' && statusRes.value?.code === 200) algoStatus.value = statusRes.value.data
  if (evalRes.status === 'fulfilled' && evalRes.value?.code === 200) evaluation.value = evalRes.value.data
  if (rankRes.status === 'fulfilled' && rankRes.value?.code === 200) rankingReport.value = rankRes.value.data
  if (perfRes.status === 'fulfilled' && perfRes.value?.code === 200) performanceReport.value = perfRes.value.data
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
    await Promise.all([loadBills(), loadReports()])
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
const doCompare = async () => {
  const multi = quote.strategy === 'multi_feature'
  const body = multi ? { strategy: 'multi_feature', profile: quote.profile } : { strategy: 'lowest_price' }
  const res = await run(() => api.runComparison(quote.inquiryId, body), multi ? '多特征排序比价完成' : '比价完成')
  if (res?.code === 200) lastComparison.value = res.data || []
}
const doAlgoRecognize = async () => {
  error.value = ''
  busy.value = true
  try {
    const res = await api.recognizeAiAlgo({ ...algoForm, useCache: true })
    if (res.code !== 200) {
      error.value = res.msg || '识别失败'
      algoResult.value = null
    } else {
      algoResult.value = res.data
      ElMessage.success('识别完成')
    }
  } catch (e) {
    error.value = e.message || '识别请求失败'
  } finally {
    busy.value = false
  }
}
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
