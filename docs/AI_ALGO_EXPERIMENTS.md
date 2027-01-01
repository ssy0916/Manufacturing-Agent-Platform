# AI 算法应用模块与三项实验

本文档对应 `fastapi/ai_algo/` 独立算法包、100 份询价单识别评测、供应商多特征排序实验与 AI 推理性能优化实验。所有实验脚本均可复现，原始结果位于 `fastapi/ai_algo/reports/`。

> **诚实口径**
> 1. **当前报告为真实模型结果**：本机已在 `fastapi/.env` 配置有效密钥并完成 live 验证，`ai_algo/reports/recognition_eval_100.*` 为 `live-llm` 模式（`--provider live`）。`--provider offline` 仍可复现**离线 LLM 适配器**基线（确定性提取 + 受控延迟），不代表真实模型。验证记录见 `fastapi/ai_algo/reports/live_api_verification.md`。
> 2. 100 份询价单是**按人工标注规范合成并经规则校验**的评测集（非真实客户数据、无隐私信息）；标注规范、难度分层与目录金标均随数据文件提供，真实人工标注集可按同一 JSON 结构替换后直接重跑。
> 3. 供应商历史质量/履约数据为演示构造数据；报价场景为固定种子合成场景，结论用于验证排序行为与权重敏感性，不代表真实采购绩效。
> 4. 性能实验的真实执行部分包括文本/PDF 解析、RAG 向量计算、缓存、并发调度、限流、SQLite 订单落库；图片 OCR、LLM 与远程 Embedding 延迟由受控异步 sleep 模拟。
> 5. 当前 DeepSeek 服务不提供 `/embeddings`（404），RAG 自动降级本地 256 维 IDF 哈希向量；如配置支持 Embeddings 的 OpenAI 兼容服务可切换远程向量。

## 1. 独立 AI 算法应用模块（`fastapi/ai_algo/`）

### 1.1 目录结构

| 文件 | 职责 |
| --- | --- |
| `ai_algo/pipeline.py` | 统一识别流水线：解析 → 规则/LLM 提取 → 可选 RAG 物料匹配 → 字段级置信度 → 缓存/single-flight |
| `ai_algo/parsing.py` | 文本 / PDF / 图片输入解析与 OCR 卸载到线程池 |
| `ai_algo/extractors.py` | 规则提取、OpenAI 兼容 LLM JSON 提取（超时/重试/稳健 JSON 解析）、离线适配器 |
| `ai_algo/material_kb.py` | 商品目录物料知识库（商品 + 别名 + 领域别名表）、批量 Embedding、RAG 召回 + 词法/语义融合匹配 |
| `ai_algo/cache.py` | 线程安全 TTL-LRU 缓存、请求指纹、异步 single-flight |
| `ai_algo/resilience.py` | 超时/指数退避重试、令牌桶限流、Semaphore 并发控制与统计 |
| `ai_algo/optimization.py` | 批量识别执行器、SQLite 订单落库、任务记录汇总 |
| `ai_algo/service.py` | 模块状态、人工反馈、准确率、报告读取 |
| `routers/ai_algo.py` | 独立 REST 路由 `/ai-algo/*` |
| `ai_algo/evaluate.py` | 识别评测与报告生成 |
| `ai_algo/dataset_builder.py` / `datasets/inquiry_eval_100.json` | 100 份标注集构造器与数据文件 |
| `ai_algo/ranking.py` / `ranking_experiment.py` | 供应商多特征排序算法与实验 |
| `experiments/ai_inference_benchmark.py` | AI 推理性能优化实验 |

### 1.2 独立接口（`/ai-algo`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/ai-algo/status` | 登录 | 模块方案、LLM 就绪状态、物料知识库、缓存与最新评测摘要 |
| POST | `/ai-algo/recognize` | 管理员 | 识单候选：`ocrText` / `contentBase64` / `pdfBase64`，`scheme=auto\|rules\|llm\|llm_rag`，`provider=auto\|live\|offline`，`useCache` |
| POST | `/ai-algo/feedback` | 管理员 | 人工接受/修正反馈；`corrected` 未传 `accuracyScore` 时按 5 字段一致率自动计算 |
| GET | `/ai-algo/accuracy` | 登录 | 人工反馈准确率 + 最新独立评测摘要 |
| GET | `/ai-algo/evaluation/latest` | 登录 | 最新三方案识别评测 JSON |
| GET | `/ai-algo/ranking/latest` | 登录 | 最新多特征排序实验 JSON |
| GET | `/ai-algo/performance/latest` | 登录 | 最新性能优化实验 JSON |
| GET | `/ai-algo/material-kb/search?q=&topK=` | 登录 | 物料知识库 Top-K 检索 |
| POST | `/ai-algo/material-kb/reindex` | 管理员 | 重建物料知识库向量 |

安全语义：

- `provider=auto`：仅当探测到**有效 ASCII 密钥**时调用真实 LLM，否则回退规则提取并在 `warnings` 中明确说明；**绝不会静默使用离线模拟**。
- `provider=offline`：仅用于离线演示/实验，响应中带明确警告，不建单、不改库存。
- 识别只产出候选与字段置信度；低置信度或未命中目录时 `requiresConfirmation=true`。

### 1.3 字段级置信度

每条明细输出 `fieldConfidence`：`material`、`spec`、`qty`、`unit`，RAG 方案额外包含 `match`。总体置信度：

- 非 RAG：`0.35×material + 0.25×spec + 0.30×qty + 0.10×unit`
- RAG 命中：`0.65×core + 0.35×match`；RAG 未命中：`core × 0.55`
- `requiresConfirmation`：未绑定目录、`match < 0.65` 或总体置信度 `< 0.72` 时为 `true`。

### 1.4 安全与兼容

- 不新增任何 AI 写工具，不修改 `fastapi/agent/permissions.py::TOOL_CAPABILITIES`；识别与反馈路由自行校验管理员身份。
- 既有 `/agent/document/recognize`、`/agent/inquiry/parse` 与比价默认行为保持不变；多特征排序通过显式参数启用。
- 新路由注册在 `routers/__init__.py::ALL_ROUTERS`，未改动鉴权中间件与 `{code,msg,data}` 响应契约。

## 2. 100 份标注询价单与三方案识别评测

### 2.1 数据集设计

数据集：`ai_algo/datasets/inquiry_eval_100.json`（`inquiry_eval_100_v1`，seed=20261231）。

| 维度 | 分布 |
| --- | --- |
| 文档数 / 标注行数 | 100 份 / 294 行（目录内 277 行、目录外长尾 17 行） |
| 难度分层 | 标准清晰 60 份、OCR 噪声 25 份（mild 20 + severe 5）、困难 15 份 |
| 输入载体分层 | 文字 70 份、PDF 15 份、图片 15 份（评测统一输入 OCR 文本，隔离 OCR 引擎差异） |
| 困难样例 | 别名/缺规格/缺单位、易混纸箱与面料、目录外长尾（气缸、变频器、同步带等） |
| 版式 | plain、numbered、x qty、无空格、Markdown 管道表、Tab 表格、分号分隔 |

**人工标注规范（`labelingGuideline` 随数据文件提供）**：

- `material` / `spec`：客户原文去 OCR 噪声后的规范写法（作为提取字段金标）；
- `canonicalMaterial` / `canonicalSpec`：商品目录主数据名称与完整规格（作为 RAG 规范化金标）；
- `qty`：正整数；`unit`：按目录单位规范化；
- `goodsId`：目录内填 `goods_id`，目录外必须为 `null`（禁止强行匹配）；
- 双人标注 + 第三人仲裁；本合成集由规则校验代替人工仲裁，`provenance` 字段明确标注 `synthetic-curated`。

生成/校验命令：

```bash
cd fastapi
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.dataset_builder
```

### 2.2 指标定义

- 行对齐：按物料名称/规格/数量/单位综合相似度做一对一二分图贪心对齐，不依赖行顺序。
- 字段级 `Precision / Recall / F1`：
  - Precision = 该字段正确且行对齐的预测行数 / 预测总行数；
  - Recall = 该字段正确的预测行数 / 标注总行数（即字段准确率口径）；
  - F1 = 两者调和平均。
- 字段接受规则：
  - 物料：等于原文金标，或等于该目录物料的目录主数据名称/已知别名；
  - 规格：等于原文规格，或**预测已绑定正确 `goodsId`** 且等于目录规范化完整规格；
  - 数量/单位/`goodsId`：规范化后精确相等。
- 行级 `itemF1`：`material + spec + qty + unit` 四项全部正确的行级 P/R/F1。
- `orderReadyF1`（下单就绪）：正确绑定目录 `goodsId` + 规范化目录名称/规格 + 数量单位正确；目录外物料要求四项原文正确且 `goodsId=null`。
- `catalogMatchAccuracy`：标注 `goodsId` 非空的目录物料中，预测 `goodsId` 正确的比例。
- `catalogFalsePositiveRate`：目录外标注项被强行匹配到某个 `goodsId` 的比例（越低越好）。
- 延迟：单进程顺序、关闭缓存的单文档端到端耗时，报告均值、P50、P90、P95、P99。

### 2.3 三方案对比结果（真实模型 live-llm，100 份）

来源：`ai_algo/reports/recognition_eval_100.md` / `.json` / `_per_document.csv`（2027-01-01 使用本地 `.env` 有效密钥重跑，耗时约 4 分 48 秒，`provider=live-llm`）。

| 方案 | 文档准确率 | 行级 P | 行级 R | 行级 F1 | 下单就绪 F1 | 目录匹配准确率 | 长尾误匹配率 | P50 | P95 | 平均 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| OCR + 规则提取 | 5.00% | 18.52% | 11.90% | 14.49% | 0.00% | 0.00% | 0.00% | 0.4 ms | 0.6 ms | 0.5 ms |
| OCR + LLM 提取 | 64.00% | 84.01% | 84.01% | 84.01% | 5.78% | 0.00% | 0.00% | 1417.6 ms | 2048.2 ms | 1474.6 ms |
| OCR + LLM + RAG 物料匹配 | 94.00% | 97.61% | 97.28% | 97.44% | 97.44% | 99.28% | 0.00% | 1264.3 ms | 1836.6 ms | 1391.2 ms |

字段级（Recall 即字段准确率）：

| 方案 | 物料 准确率 / F1 | 规格 准确率 / F1 | 数量 准确率 / F1 | 单位 准确率 / F1 | 商品ID F1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 规则 | 15.65% / 19.05% | 16.67% / 20.29% | 61.56% / 74.95% | 62.24% / 75.77% | 6.21% |
| LLM | 95.92% / 95.92% | 88.44% / 88.44% | 97.28% / 97.28% | 97.62% / 97.62% | 5.78% |
| LLM + RAG | 99.32% / 99.49% | 99.32% / 99.49% | 97.28% / 97.44% | 99.32% / 99.49% | 99.32% / 99.49% |

分层观察：

- OCR 噪声层（25 份）：规则 F1 2.32% → LLM 80.27% → RAG 90.41%；真实模型在数量 OCR 混淆 `S0`/`Z0` 上仍漏掉 2 行（INQ-078/084），RAG 无法找回未提取的行。
- 标准层（60 份）：规则 17.28% → LLM 84.38% → RAG 99.72%；真实模型对 INQ-023 把“每日坚果混合装 750g”重复输出一次，造成多识别 1 行。
- 困难层（15 份）：规则 16.44% → LLM 89.47% → RAG 100%；真实模型对长尾物料与缺规格/缺单位别名处理良好，RAG 长尾误匹配率为 0%。
- 延迟：规则 P50 0.4ms；LLM 与 LLM+RAG 的端到端延迟由真实网络与模型推理主导（P50 分别约 1.42s / 1.26s，单次波动可达数百毫秒，不能由两方案均值差推断 RAG 快慢）；RAG 阶段（含首份知识库冷启动与一次 404 降级）平均仅 13.27ms/份，后续本地检索约 5ms。
- 对比离线适配器基线（规则 14.49% / LLM 85.37% / RAG 98.30%，文档准确率 5% / 71% / 95%）：真实模型行级 F1 略低、错误更真实；RAG 仍将目录绑定与下单就绪率提升到约 97%，且无长尾误匹配。

> 复现真实模型评测：在 `fastapi/.env` 配置有效 `LLM_API_KEY` 后执行 `python -m ai_algo.evaluate --provider live`（可先 `--limit 20` 冒烟）；离线基线执行 `--provider offline`。完整验证过程与缺陷修复见 `fastapi/ai_algo/reports/live_api_verification.md`。

## 3. 供应商比价多特征排序

### 3.1 特征归一化

| 特征 | 归一化公式 | 业务含义 |
| --- | --- | --- |
| 价格竞争力 `price` | `min_price / quote_price`，截断到 `(0,1]`；同价均为 1.0 | 最低价为 1.0，报价高 10% 得 0.909；对倍数差异稳定，不被极端高价拉偏 |
| 交货周期 `delivery` | `(max_lead - lead) / (max_lead - min_lead)`；组内交期相同均为 1.0 | 同物料行内最短交期 1.0、最长 0.0；仅在当前报价组内比较 |
| 历史质量 `quality` | `(batches_passed + 5×0.90) / (batches_total + 5)`；无历史取 0.90 | 批次合格率的贝叶斯平滑，小样本向 0.90 先验收缩，防止 1 批 100% 击败 100 批 98% |
| 历史履约 `fulfillment` | `0.8 × (on_time_orders + 5×0.85)/(orders_total + 5) + 0.2 × max(0, 1 - avg_delay_days/15)`；无历史取 0.85 | 按期交付率为主、平均延期天数为辅，衡量长期交付稳定性 |

综合分：`totalScore = Σ(weight_i × score_i)`，权重非负且和为 1；按总分降序，平局依次按报价低、交期短、`quoteId` 小。

### 3.2 权重档位与业务含义

| 档位 | 价格 | 交期 | 质量 | 履约 | 适用场景 |
| --- | ---: | ---: | ---: | ---: | --- |
| `balanced`（默认） | 0.55 | 0.20 | 0.15 | 0.10 | 成本优先，同时为交付、质量、履约保留 45% 调节空间 |
| `cost_first` | 0.70 | 0.15 | 0.10 | 0.05 | 降本导向，标准件/非关键物料 |
| `delivery_first` | 0.40 | 0.35 | 0.15 | 0.10 | 保交付，停线风险高/急单 |
| `quality_first` | 0.35 | 0.15 | 0.35 | 0.15 | 质量敏感，关键零部件/客诉敏感物料 |

调用方式：`POST /wms/comparison/{inquiry_id}` body 可选 `{"strategy":"multi_feature","profile":"balanced"}`，或传 `weights` 自定义（必须非负且和为 1）。**不传时默认 `lowest_price`**，既有最低价推荐、价差、报价数量与订单生成零回归。

### 3.3 实验结果（72 个合成场景）

来源：`ai_algo/reports/ranking_experiment.md` / `.json`。每个场景先按物料品类限定 3~5 家候选供应商，再随机抽取 2~4 家报价，避免出现纺织厂供应轴承这类不合业务常识的组合；供应商集合仍为演示构造。

| 策略 | 相对最低价变更率 | 平均价格溢价 | 平均交期(天) | 交期变化 | 平均历史合格率 | 平均历史按期率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 最低价（基线） | 0.00% | 0.00% | 5.68 | 0.00 | 91.10% | 87.80% |
| 多特征-balanced | 51.39% | +8.39% | 3.71 | -1.97 天 | 92.50% (+1.41pp) | 88.90% (+1.12pp) |
| 多特征-cost_first | 34.72% | +3.35% | 4.29 | -1.39 天 | 92.10% (+0.98pp) | 88.70% (+0.85pp) |
| 多特征-delivery_first | 59.72% | +10.72% | 3.56 | -2.13 天 | 93.10% (+1.98pp) | 89.60% (+1.75pp) |
| 多特征-quality_first | 59.72% | +10.03% | 3.63 | -2.06 天 | 93.30% (+2.24pp) | 89.90% (+2.10pp) |

演示询价单 `XJ202612300001` 的深沟球轴承（200 个）种子回放：

- 最低价策略：推荐 7 号供应商（62.50 元 / 5 天）。
- balanced 多特征：推荐 4 号供应商（65.00 元 / 3 天），价格溢价 4.00%，综合分 0.9452；7 号虽便宜 2.50 元，但交期慢 2 天且历史质量/履约更低，交期 0.20 权重与质量/履约 0.25 权重合计抵消了 4% 价差。

### 3.4 积累真实历史数据后的排序模型扩展方向

1. **数据积累（0~6 个月）**：打通采购订单、入库验收、质检不合格、到货时间、退货/索赔与报价成交记录，按 `supplier_id + goods_id + 时间` 落库；目标每供应商 30+ 笔成交、100+ 批验收。标签包括成交选择、按期/合格结果、总拥有成本（TCO）与停线损失。
2. **离线学习排序（6~12 个月）**：以“同一询价单同一物料行的多个报价”为组，训练 LambdaMART / ListNet / Pairwise RankNet；特征扩展到价格、交期、历史质量、履约、产能利用率、账期、运费/距离、品类专长、报价有效期、季节性；用 NDCG@1、MRR、成交后履约合格率评估，按时间切分防泄漏。
3. **在线校准与闭环（12 个月+）**：用逻辑回归/Platt 校准为可解释概率，与单源/多源、框架协议、配额等规则融合；影子模式或 A/B 对比加权基线，监控推荐变更率、采购降本率、按期交付率、来料合格率；冷启动供应商用先验/相似品类迁移，定期增量训练。

## 4. AI 推理性能优化实验

### 4.1 链路与优化点

链路：客户发送文字/PDF/图片询价单 → 解析/OCR → 规则/LLM 结构化提取 → 物料知识检索（RAG 向量 + 匹配）→ 生成销售订单草稿并落实验库 `data/ai_perf_experiment.db`。

| 优化点 | 实现 |
| --- | --- |
| 异步化任务受理 | 提交只入队/创建协程，后台 worker 处理；`ConcurrencyController` + `AsyncRateLimiter` |
| 多文件并发 | asyncio 工作池 + `Semaphore`，外部 I/O 等待期间处理其他文档；扫描并发 2/4/8 |
| Embedding 批量计算 | 汇总全部物料查询文本，按 `batch_size=16` 调用 `/embeddings`，再统一匹配 |
| 大模型超时与重试 | 单次超时 + 指数退避（抖动）+ 最大尝试次数；429/5xx 可重试；失败回退规则 |
| 结果缓存 | 请求指纹 → TTL-LRU（256/128 容量、300s）；并发同 key single-flight 只计算一次；命中不重复落单 |
| 限流与并发控制 | Semaphore 限制活跃处理数，令牌桶 40 rps / burst 32 控制接入速率 |

### 4.2 实验设置

- 任务：24 份询价单 = 文字 14 + PDF 5（真实 `pypdf` 解析 ASCII 文本层）+ 图片 5（模拟 OCR 120ms 返回对应文本）。
- 外部延迟模型：LLM 基础 420ms + 45ms/行（±10% 抖动）；远程 Embedding 35ms/次；OCR 120ms。
- 真实执行：解析、离线提取逻辑、RAG 向量计算与匹配、并发调度、限流、缓存、SQLite 订单落库。
- 指标：总耗时、吞吐（份/s）、平均受理等待、平均端到端时延、P50/P95、平均排队等待、峰值并发、Embedding 调用次数、缓存命中、订单落库数。

### 4.3 主结果

来源：`ai_algo/reports/ai_inference_benchmark.md` / `.json` / `_summary.csv`。

| 场景 | 总耗时(s) | 吞吐(份/s) | 平均受理等待(ms) | 平均端到端时延(ms) | P95(ms) | 平均排队(ms) | 峰值并发 | Embedding 调用 | 订单落库 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 单任务顺序处理 | 15.929 | 1.51 | 663.70 | 663.7 | 807.6 | 0.0 | 1 | 24 | 24 |
| 异步任务处理（单工作协程） | 15.857 | 1.51 | 0.00 | 8200.2 | 15019.0 | 7539.1 | 1 | 24 | 24 |
| 并发文档处理（并发=2） | 8.162 | 2.94 | 0.00 | 4241.9 | 7584.0 | 3584.5 | 2 | 24 | 24 |
| 并发文档处理（并发=4） | 4.324 | 5.55 | 0.00 | 2292.0 | 3909.2 | 1632.0 | 4 | 24 | 24 |
| 并发文档处理（并发=8） | 2.209 | 10.86 | 0.00 | 1309.3 | 2172.2 | 652.1 | 8 | 24 | 24 |
| 批量 Embedding（并发=4） | 4.557 | 5.27 | 0.00 | 4373.1 | 4538.9 | 1468.1 | 4 | 5 | 24 |
| 缓存优化-首次批次（并发=4） | 4.350 | 5.52 | 0.00 | 2308.3 | 3909.9 | 1646.7 | 4 | 24 | 24 |
| 缓存优化-重复批次（并发=4） | 0.004 | 5769.51 | 0.00 | 2.4 | 3.9 | 0.0 | 1 | 0 | 0 |

重复请求延迟（同一文字询价单）：

| 口径 | 平均(ms) | P50(ms) | P95(ms) |
| --- | ---: | ---: | ---: |
| 无缓存重复 5 次 | 669.07 | 669.53 | 670.44 |
| 缓存首次未命中 | 678.28 | - | - |
| 缓存命中 5 次 | 0.20 | 0.19 | 0.23 |

缓存命中相对无缓存加速约 **3345×**；重复批次 24 份任务全部命中，不重复生成订单（首次落库 24 张，重复批次新增 0 张）。

超时/重试与限流微实验：

| 项目 | 结果 |
| --- | --- |
| 20 个任务注入 4 个首次瞬时 503，无重试 | 成功 16/20（80%），耗时 0.309s |
| 最多 3 次重试 + 指数退避 | 成功 20/20（100%），重试 4 次，退避 80ms，耗时 0.495s |
| 单次调用 250ms、超时 20ms、最多 2 次 | 尝试 2 次，77.2ms 后 `TimeoutError` 有界失败 |
| 12 请求 @ 20 rps、桶容量 1 | 561.0ms，有效 21.4 rps，客户端累计等待 453.5ms |

### 4.4 结果分析

- **异步化**：单 worker 下总耗时与顺序处理接近（15.86s vs 15.93s），但受理等待从 663.7ms 降至 0ms；批任务集中提交时端到端时延包含排队（平均 8.2s），说明异步解决的是“受理阻塞”，吞吐仍需并发或扩容。
- **并发文档处理**：并发 4 相对顺序处理加速 3.7×（4.32s），并发 8 达 10.86 份/s、P95 2.17s；测试范围内并发越高吞吐越好，但峰值并发达到 8，继续提升会加大对下游 LLM/OCR 的压力，需要与令牌桶、超时重试和下游容量一起配置。
- **批量 Embedding**：调用次数 24→5（减少 79%）；在 35ms/次且并发池已掩盖延迟的配置下，总耗时反而 +0.23s，平均时延因全局汇总屏障升高。它的核心价值是降低调用次数、计费与限流压力；当 Embedding 延迟更高或下游 QPS 受限时才会转化为总耗时收益（报告中已如实标注）。
- **缓存优化**：重复批次 4.35s → 0.004s，重复请求 669ms → 0.20ms；single-flight 防止缓存击穿，命中不重复落单。
- **超时与重试**：超时避免请求无限悬挂；重试把注入的瞬时故障恢复率从 80% 提升到 100%，代价是 4 次退避与约 +0.19s 总耗时。
- **限流与并发控制**：Semaphore 保证峰值活跃不超过配置并发；令牌桶将 12 个突发请求平滑到约 20 rps，以排队等待换取下游稳定。

## 5. 复现命令

```bash
cd fastapi
# 1) 生成 100 份标注集并运行三方案评测
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.dataset_builder
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider offline   # 离线适配器基线
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider live      # 真实模型（当前报告来源；可先加 --limit 20 冒烟）

# 2) 供应商多特征排序实验
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.ranking_experiment

# 3) AI 推理性能优化实验
PYTHONPATH=. .venv/Scripts/python.exe -m experiments.ai_inference_benchmark

# 全量测试与静态检查
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -o addopts="" -q
ruff check .
```

## 6. 产出文件

- `fastapi/ai_algo/reports/recognition_eval_100.{json,md}`、`recognition_eval_100_per_document.csv`（当前为 live-llm 真实模型结果）
- `fastapi/ai_algo/reports/live_api_verification.{json,md}`（真实 API 验证记录、能力探测与修复的 4 个问题）
- `fastapi/ai_algo/reports/ranking_experiment.{json,md}`、`ranking_experiment_summary.csv`
- `fastapi/ai_algo/reports/ai_inference_benchmark.{json,md}`、`ai_inference_benchmark_summary.csv`
- 前端「AI 自动化业务工作台」新增「AI 识别评测」「排序与性能实验」页签及比价策略选择/得分明细。
