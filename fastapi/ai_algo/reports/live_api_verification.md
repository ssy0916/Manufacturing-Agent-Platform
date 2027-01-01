# 真实 API 验证报告

- 验证时间：2027-01-01
- 模型服务：`https://api.deepseek.com`，请求模型 `deepseek-chat`（服务端实际返回 `deepseek-flash`）
- 密钥位置：仅写入本地 `fastapi/.env`（已被 `.gitignore:*.env` 忽略，`git status` 不可见）；本报告不包含密钥、前缀或可还原片段
- 结论：**对话、视觉图片、识单提取、Agent 对话、Skill、RAG 本地降级、询价-比价-订单写入链路均验证通过**；验证中发现并修复 4 个真实问题；Embedding 远程接口因服务商不支持而按设计回退本地

## 1. 能力探测

| 能力 | 结果 | 说明 |
| --- | --- | --- |
| `/chat/completions` 文本对话 | ✅ 200，约 1.19s | 返回 `OK`，密钥有效 |
| 视觉图片输入（`image_url`） | ✅ 200，约 1.14s | 模型可读取图片内容 |
| 视觉 OCR（程序生成的 640×130 文字图） | ✅ 精确识别 `6204-2RS 20PCS`，约 1.26s | `agent.ocr.vision_ocr` 真实调用通过 |
| `/embeddings` 远程向量 | ❌ 404 Not Found | DeepSeek 未提供 Embeddings；`agent.rag` 与 `ai_algo.material_kb` 均自动回退本地 256 维 IDF 哈希向量，降级路径验证通过 |

## 2. 链路验证明细

| 链路 | 结果 | 观测 |
| --- | --- | --- |
| `/ai-algo/recognize` 规则方案 | ✅ | `extractor=rules`，3 行，约 4.9ms，符合无目录匹配定位 |
| `/ai-algo/recognize` LLM 方案 | ✅ | `extractor=llm, fallback=false`，3 行，约 1.53s |
| `/ai-algo/recognize` LLM+RAG 文本 | ✅ | `goodsId=[20,19,1]`；规范化物料/规格/单位；Embedding 失败记忆后 RAG 阶段约 5ms |
| `/ai-algo/recognize` 图片 | ✅ | `engine=vision`，OCR 文本 `6204-2RS 20PCS`，输出 `深沟球轴承 6204-2RS / 20 个 / goodsId=20`，首次约 4.16s（含知识库冷启动） |
| `/ai-algo/recognize` PDF | ✅ | `engine=pypdf`，`extractor=llm`，`goodsId=[20,19]`，约 2.40s |
| `/agent/inquiry/parse`（旧识单） | ✅ | `extractor=llm`，2 行，`goodsId=[20,19]`，约 1.60s |
| `/agent/document/recognize` 文本 / PDF | ✅ | `extractor=llm`，`structuredItems` 绑定 `goodsId=[20,19]`，签发确认令牌；PDF 走 `pypdf`，分别约 0.98s / 1.26s |
| `/agent/chat` native 引擎 | ✅ | 2.51s，调用 `query_inventory`，回答库存数量 `3`，无 error 帧 |
| `/agent/chat` LangGraph 主管 + 专家 | ✅ | 6.43s，`dispatch inventory_agent`，219 个 token 帧，`done` 帧，无 error |
| `/agent/chat` LangGraph + Skill | ✅（修复后） | 5.83s，`engine=langgraph, skill=inventory-analysis`，144 个 token 帧，`done` 帧，无 error |
| `/agent/skills/inventory-analysis/run` | ✅ | 7.71s，`status=done`，8 次授权工具调用，执行日志与评测汇总写入成功 |
| `/agent/rag/status|reindex|search` | ✅ | 10 个知识块；404 后本地降级；reindex 约 0.02s；检索返回命中 |
| `/ai-algo/material-kb/search` | ✅ | `embeddingMode=local`，查询 `深沟球轴承 6204-2RS` 首位 `goodsId=20`，score≈0.89 |
| 企微回放 → 询价 → 报价 → 多特征比价 → 订单（独立临时库） | ✅ | 回放识别 `extractor=llm`，`goodsId=[20,19]`（1.03s）；多特征比价 goods20 推荐 4 号（65.0，最低价 7 号 62.5），goods19 推荐 6 号（6.8）；生成销售单金额 2500.0、2 张采购单 |
| 100 份真实模型评测 | ✅ | 见下表，耗时约 4 分 48 秒 |

## 3. 真实模型 100 份评测结果

报告已由 `recognition_eval_100.json/.md/.csv` 更新为 `live-llm` 模式：

| 方案 | 文档准确率 | 行级 P | 行级 R | 行级 F1 | 下单就绪 F1 | 目录匹配准确率 | 长尾误匹配率 | P50 | P95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| OCR + 规则提取 | 5.00% | 18.52% | 11.90% | 14.49% | 0.00% | 0.00% | 0.00% | 0.4 ms | 0.6 ms |
| OCR + LLM 提取 | 64.00% | 84.01% | 84.01% | 84.01% | 5.78% | 0.00% | 0.00% | 1417.6 ms | 2048.2 ms |
| OCR + LLM + RAG | 94.00% | 97.61% | 97.28% | 97.44% | 97.44% | 99.28% | 0.00% | 1264.3 ms | 1836.6 ms |

真实模型的具体失误（已保留在报告与原始输出中）：

- INQ-023：模型把“每日坚果混合装 750g”重复输出了一次，导致多识别一行；
- INQ-078 / INQ-084：OCR 把数量写成 `S0`、`Z0` 时，模型漏掉该行，导致数量召回下降、目录少匹配 2 项；
- 合计预测 293 行（标注 294 行），物料/规格/单位/商品 ID 字段准确率 99.32%，数量 97.28%，长尾误匹配率 0%。

对比离线适配器基线（规则 14.49% / LLM 85.37% / RAG 98.30%）：真实模型的 F1 略低于离线模拟值，更贴近真实波动；RAG 仍将目录绑定与下单就绪率提升到约 97%。真实延迟 P50 约 1.3s，RAG 阶段平均仅 13.27ms/份（含首次知识库构建与一次 404 降级）。

## 4. 验证中发现并修复的问题

1. **LangGraph 步数预算误计流式 token 分片（真实 Bug）**
   - 现象：`/agent/chat` 使用 `skill`/LangGraph 时，长回答超过 80 个 token 分片后输出部分内容，随后报“Agent 步骤数超限”，且无 `done` 帧。
   - 根因：`supervisor_graph.py` 对 `astream` 的每个 `messages` 分片调用 `BudgetGuard.allow_step()`，把 token chunk 当步骤。
   - 修复：只按“主管推理轮次 + 新专家分派次数”计步；流式 token 不消耗步数。修复后同一请求完整输出 144 个 token 帧并返回 `done`。
   - 回归测试：`test_supervisor_step_budget_counts_turns_not_token_chunks`、`test_supervisor_step_budget_still_blocks_excess_dispatches`（位于 `tests/test_langgraph_flow.py`）。

2. **远程 Embedding 不可用时每次 RAG 查询重复 404**
   - 现象：`BatchEmbedder` 的 auto 模式在 `/embeddings` 404 后，每次查询仍重复请求并回退，RAG 识单额外增加约 2 秒。
   - 修复：`ai_algo/material_kb.py` 在同一实例 auto 模式首次失败后记住降级；后续直接走本地向量（RAG 阶段约 5ms）。
   - 回归：`tests/test_ai_algo.py` 的 RAG 匹配测试与全部 125 个测试通过。

3. **纯型号行被真实 LLM 丢弃**
   - 现象：输入 `6204-2RS 20pcs` 时模型返回 `material=""`，提取逻辑丢弃该行。
   - 修复：强化 `ai_algo/extractors.py` 系统提示词，要求只有型号/规格的行仍输出，并把型号填入 `material` 同时保留 `spec`；复测两行纯型号 PDF 文本提取出 2 行并正确绑定商品。

4. **测试套件未与真实密钥隔离**
   - 修复：`tests/conftest.py` 在导入应用前设置占位密钥、本地 Embedding，并把旧 `llm_extract` 替换为立即回退；`pytest` 不再发起任何外部请求，也不受本地 `.env` 影响。

## 5. 未验证或受限于外部条件

- **企业微信真实开放 API**：`WECOM_ENABLED=false` 且未提供企微 CorpID/Secret/Token/AESKey，无法验证验签回调解密、素材下载与真实消息推送；已通过 `/agent/wecom/inbound` 管理回放验证同一捕获与解析链路。
- **远程 Embedding 成功路径**：DeepSeek 未提供 `/embeddings`，只验证了 404 后自动回退本地；如需远程向量，可在 `.env` 配置支持 Embeddings 的 OpenAI 兼容服务。
- **SpringBoot / 真实 PostgreSQL / 远程业务 MCP**：本机未启动这些服务，本轮未做端到端联调；其 H2 自动化测试仍在仓库中可运行。

## 6. 验证后状态

- 本地 `fastapi/.env` 已保存真实密钥（未提交，Git 忽略）。
- 报告文件：`recognition_eval_100.{json,md,csv}`（live-llm）、`live_api_verification.{json,md}`。
- 自动化验证：后端 `125 passed`、`ruff check fastapi` 通过、`npm run build` 通过。
