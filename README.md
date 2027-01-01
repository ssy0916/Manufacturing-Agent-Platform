# Manufacturing Agent Platform

> 可工程化的多 Agent 运行时（LangGraph + 轻量 Harness + MCP + Skill）
> 以制造业智能仓储 / 采购 / 生产协同为落地场景，验证 Context Engineering、Skill/MCP 工具编排与人机确认闭环

[![CI](https://github.com/ssy0916/Manufacturing-Agent-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/ssy0916/Manufacturing-Agent-Platform/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-1C3C3C)
![MCP](https://img.shields.io/badge/MCP-official%20Python%20SDK-6B4FBB)
![Skills](https://img.shields.io/badge/Skills-SKILL.md-2E7D32)

仓库目录仍为 `D:\wms`、Git 远端已更名为 `Manufacturing-Agent-Platform`。项目以 Agent 工程能力为第一主语，把仓储、采购、生产等业务系统作为**真实验证场景**：基于 **LangChain + LangGraph + MCP + Skill 层 + DeepSeek** 构建多 Agent 自动化平台，打通「企业微信客户询价捕获 → 大模型/RAG 识单提取物料·规格·数量 → 供应商自动询价与比价 → 销售订单/采购订单 → 入库与库存管理 → 应收应付/挂账对账 → CRM 客户档案」全链路，同时在工程上落地 Harness Runtime、双执行引擎路由、上下文预算与滚动摘要、MCP 双轨工具生态、SKILL.md 技能体系、人工审批中断恢复与统一观测评测。

数据库使用 **SQLite 单文件库**（`fastapi/data/wms.db`）：无需安装数据库服务、无需配置账号/密码/IP/端口，首次启动自动建库建表并写入演示数据。

## 核心能力（对齐 Agent 工程）

- **轻量 Harness**：`HarnessRuntime` / `RuntimeDispatcher` / lifecycle / context / budget / trajectory，统一 Agent 生命周期、执行引擎调度、上下文预算、超时、Token/Step 限制与执行轨迹回放。
- **Context Engineering**：多轮会话状态、历史预算与滚动摘要、域上下文注入、RAG Top-K 业务规则注入、Skill 操作手册（任务级上下文）注入；LangGraph Checkpointer 可插拔（SQLite / PostgreSQL）。
- **MCP 工具体系**：官方 Python MCP SDK（本地 AI 侧 MCP Server + 双轨 Client）+ Spring AI MCP Server（Streamable HTTP，采购/生产/仓储业务能力）；`ToolRegistry` 统一注册、发现与调用本地 `@tool` 与远程 MCP 工具，权限矩阵与审计不因协议切换而退化。
- **Skill 工程化体系**：`SKILL.md` 规范（YAML frontmatter + Markdown 操作手册）、自动发现、结构校验、目录指纹动态热加载、本地 `@tool` 与远程 MCP 工具关联、角色权限、作用域工具白名单、执行日志（`ai_skill_execution`）与效果评估；内置库存分析、采购规划、生产计划 3 个 Skill，详见 [4.4 Skill 工程化体系](#44-skill-工程化体系)。
- **多 Agent 协同**：基于 LangGraph `StateGraph` 的 Supervisor + 专家 Agent 架构——调度主管 `main_agent`、库存/单据/预警/统计 4 位仓储专家、企业协同主管与采购/生产域专家，专家被包装为主管工具实现上下文隔离与任务协作。
- **人机闭环与安全执行**：草稿意图触发 SSE `approval` 帧 → 前端确认弹窗 → 服务端一次性令牌 → LangGraph `interrupt()/resume` 恢复；`tool guard` + 权限矩阵 + 审计，高风险动作不注册为 AI 工具，AI 写操作最多创建 `status=0` 草稿。
- **端到端场景验证**：企微询价捕获 → OCR/PDF 解析/RAG 结构化提取 → 自动询价比价 → 订单/应收应付，验证 Agent 在真实业务链路上的可用性。
- **独立 AI 算法模块与算法实验**：`ai_algo/` 独立封装解析、规则/LLM 提取、RAG 物料知识库匹配、字段级置信度、缓存/重试/限流与订单草稿生成；配套 100 份标注询价单三方案评测（字段准确率 + P/R/F1 + 延迟）、供应商四特征排序实验与 AI 推理性能优化对比实验，详见 [docs/AI_ALGO_EXPERIMENTS.md](docs/AI_ALGO_EXPERIMENTS.md)。

## Agent 工程技术栈

- 编排：LangChain 1.x `create_agent` + LangGraph 1.x `StateGraph`
- 运行时：自研轻量 Harness（runtime / dispatcher / lifecycle / context / budget / trajectory / engines）
- 工具协议：官方 Python MCP SDK + Spring AI MCP Server（Streamable HTTP）
- Skill：`SKILL.md`（YAML frontmatter + Markdown 手册）+ `SkillRegistry` + `SkillRunner`
- 模型：OpenAI 兼容协议，默认 DeepSeek；可切换
- 记忆与检索：LangGraph Checkpointer（SQLite / PostgreSQL）+ RAG（IDF 哈希 / 远程 Embeddings 自动回退）
- 人机交互：SSE 流式时间线 + 草稿确认闭环 + 一次性确认令牌
- 全栈交付：FastAPI（AI 运行时与本地业务）+ Spring Boot 3.5（业务真相源与业务 MCP Server）+ Vue 3 + SQLite / PostgreSQL 16 + Docker

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 系统架构、请求链路、Harness / 多 Agent / MCP / Skill / 人机闭环设计 |
| [docs/EXTENDING_AGENT.md](docs/EXTENDING_AGENT.md) | 如何基于 Skill / MCP 扩展一个新 Agent（含最小示例与测试方法） |
| [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md) | Harness 与纯 LangGraph 的边界、Skill vs Tool vs Agent、MCP 安全口径等设计决策 |
| [docs/AI_ALGO_EXPERIMENTS.md](docs/AI_ALGO_EXPERIMENTS.md) | 独立 AI 算法模块、100 份识单评测、供应商多特征排序与 AI 推理性能优化实验 |
| [live_api_verification.md](fastapi/ai_algo/reports/live_api_verification.md) | 真实 API 验证记录：模型/视觉/Embedding 能力探测、各链路结果、发现并修复的问题 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 开发环境、测试与提交规范、PR 流程 |
| [ROADMAP.md](ROADMAP.md) | 已完成阶段与后续演进路线 |
| [AGENTS.md](AGENTS.md) | 面向 Claude Code / Codex / OpenCode 等 AI Coding Agent 的仓库指令 |

## 业务能力全景（验证场景）

- **基础资料**：供应商、客户、商品分类、商品
- **仓库建模**：仓库 → 库区 → 库位 三级结构
- **库存业务**：入库单、出库单、移库、调整、盘点、冻结、实时库存与库存流水
- **数据统计**：出入库趋势、仓库库存分布、单据状态、库存结构
- **企微端 AI 自动化业务链路**：
  - **企业微信应用**：`GET/POST /wecom/callback` 按官方规范验签（SHA1）与 AES-256-CBC 解密，自动捕获外部客户文本/图片/文件询价资料；`POST /agent/wecom/inbound` 提供无需企微凭证的管理员回放通道，走完全相同的捕获与解析链路；
  - **AI 识单与结构化提取**：PDF 文本层（pypdf）+ 扫描页内嵌图片 OCR + 图片视觉模型/Tesseract + 文本，优先大模型按 JSON 提取物料/规格/数量，离线自动回退规则提取；结合 RAG 知识库与物料别名归一化匹配商品目录，输出字段级置信度；人工反馈落库统计识别准确率，支撑规则/知识迭代；
  - **供应商自动询价与比价**：按识别明细自动向供应商发起询价（企微应用/群聊消息或离线 mock 通道），收集报价后按物料行输出最低价、价差、报价数与推荐供应商（同价优先交期短者）；
  - **销售/采购订单与应收应付**：由比价结果一键生成销售订单与按推荐供应商合并的采购订单，自动生成应收/应付挂账单；支持收付款部分/全额核销（超额拒绝）、按期间生成客户/供应商挂账对账单与应收应付台账；实际出入库仍沿用既有审核流程与唯一库存服务，绝不直接改写库存；
  - **CRM 客户管理**：客户档案（行业/等级/授信额度/账期/负责人）、联系人（含企微外部联系人 ID 反查客户）、企微/电话/拜访跟进记录与应收余额汇总。
- **认证与权限**：用户表 + bcrypt 密码哈希 + JWT 登录/过期校验；管理员读写、普通用户只读（401 未登录 / 403 无权限）
- **AI 智能助手（多 Agent）**：
  - 调度主管 `main_agent`：理解意图、分派任务、汇总结果
  - 库存查询专家 `inventory_agent`：商品搜索 / 实时库存 / 库存流水 / 仓库结构
  - 单据管理专家 `order_agent`：查各类单据、代建入库/出库单**草稿**（仅草稿，需人工审核）
  - 预警分析专家 `analysis_agent`：低库存预警、补货建议
  - 统计分析专家 `stats_agent`：趋势与分布统计
  - 前端时间线实时展示每一步（分派 → 专家接手 → 工具调用 → 回交 → 汇总）
  - **草稿确认弹窗闭环**：草稿意图触发 SSE `approval` 帧 → 弹窗展示明细与风险边界 → 携带服务端一次性令牌 `confirmations + resume` 确认或取消 → 时间线审批步骤同步为终态；令牌过期、失效、越权与网络异常均有中文提示
- **采购协同（SpringBoot）**：供应商、采购申请、采购订单、到货预约、供应商评估、低库存补货建议；到货验收只生成仓储入库草稿，不直接改库存
- **生产协同（SpringBoot）**：BOM、生产计划、生产工单、领料、完工入库、产能建议；领料与完工只生成仓储草稿，库存扣减/增加由唯一库存服务在仓储审核执行时完成
- **跨域协同看板**：`POST /agent/enterprise/analyze` 编排「库存不足 → 采购补货建议 → 评估对生产计划的影响」

## 技术栈

| 端 | 技术 |
| --- | --- |
| 前端 | Vue 3、Vite、Pinia、Vue Router、Tailwind CSS 4、ECharts、wangeditor |
| AI 运行时 | FastAPI、SQLAlchemy 2.x、bcrypt、PyJWT、pydantic-settings |
| 业务后端 | Spring Boot 3.5.7、Java 17、Spring AI MCP Server（Streamable HTTP）、Flyway、jjwt、BCrypt |
| 数据库 | SQLite（FastAPI 过渡期，WAL + BEGIN IMMEDIATE）；PostgreSQL 16（SpringBoot 业务真相源，五 schema：system / warehouse / procurement / production / ai_platform）；Redis（compose 过渡） |
| AI | LangChain 1.x（`create_agent`）、LangGraph 1.x（`StateGraph` + `AsyncSqliteSaver` / `AsyncPostgresSaver` 可插拔 Checkpointer）、官方 Python MCP SDK、langchain-openai（OpenAI 兼容协议，默认接 DeepSeek）、RAG（IDF 哈希/远程 Embeddings）、OCR（视觉模型/Tesseract）、pypdf PDF 解析 + cryptography 企微回调加解密 |
| 企微接入 | 开放 API `gettoken` / 临时素材下载 / 应用与群聊消息推送；回调 SHA1 验签 + AES-256-CBC 解密 + XML 解析；无凭证时可通过管理员回放端点演示全流程 |

## 目录结构

```
wms/
├── fastapi/              # 后端
│   ├── main.py           # 应用入口（启动初始化、中间件、异常处理、路由注册）
│   ├── .env              # 唯一配置入口（不入库，见 .env.example）
│   ├── core/             # 配置 / SQLite 连接 / 自动建库与演示数据(init_db) / 依赖注入 / 库存原子操作
│   ├── data/             # SQLite 数据库文件（wms.db 开发库 / wms_test.db 测试库，运行时生成）
│   ├── models/           # ORM 模型（wms 业务表 + chat 会话表 + sys_user 用户表 + menu 菜单表）
│   ├── routers/          # REST 路由（/auth/* 认证 + /wms/* 业务 + /agent/* 智能助手）
│   ├── schemas/          # 请求体 / 登录身份视图对象
│   ├── alembic/          # Alembic 结构迁移（基线全量建表 + 增量版本，启动自动 upgrade head）
│   ├── tests/            # pytest 测试（独立 data/wms_test.db，自动建库与清理）
│   ├── agent/            # 多 Agent：llm / 专家组装 / 注册表 / tools 数据工具
│   │   ├── graphs/       # LangGraph StateGraph / 状态 / SQLite+PostgreSQL Checkpointer
│   │   ├── harness/      # 轻量 Harness：runtime / dispatcher / lifecycle / context / budget / trajectory / engines
│   │   ├── mcp/          # Tool Registry / 本地 AI 侧 MCP Server / 双轨 Client
│   │   ├── skills/       # Skill 工程化：SKILL.md 加载器 / 注册表 / 执行器 / 评测 + builtin 三个技能
│   │   ├── domain/       # 阶段 4 采购/生产远程工具目录与 Enterprise Supervisor
│   │   ├── rag/          # 知识库 / IDF 哈希+远程 Embeddings / 独立库向量检索
│   │   └── ocr.py        # 可插拔视觉模型 / Tesseract 图片识别
│   ├── ai_algo/          # 独立 AI 算法应用模块：解析/规则+LLM 提取/RAG 物料匹配/缓存/韧性/评测/排序/性能实验
│   │   ├── datasets/     # 100 份合成标注询价单（inquiry_eval_100.json）
│   │   ├── knowledge/    # 物料别名知识表、供应商历史演示数据
│   │   └── reports/      # 三项实验的 JSON / Markdown / CSV 报告
│   ├── experiments/      # 性能与并发对比实验（concurrency_benchmark / ai_inference_benchmark）
│   ├── core/backend_adapter.py  # 调用 SpringBoot 的唯一防腐层（按域切流 + JWT 透传）
│   ├── core/domain_routing.py / remote_contract.py / routing_dispatcher.py  # 域判定 / 契约适配 / 分发与异常映射
│   ├── core/wecom.py / automation.py  # 企微开放API与回调加解密 / 询价捕获·比价·订单·应收应付公共逻辑
│   ├── models/automation.py    # 自动化业务域 ORM（CRM/询价/报价/比价/销售采购/应收应付/对账）
│   ├── routers/wecom.py / inquiry.py / trade.py  # 企微回调与回放 / 询价比价 / CRM与财务后台
│   └── agent/document_parser.py  # PDF/图片/文字解析 + 大模型/规则结构化提取
├── springboot/           # 阶段 3/4 业务真相源 + 业务 MCP Server
│   ├── pom.xml / Dockerfile
│   └── src/main/
│       ├── java/com/wms/ # common / security / system / audit / document / warehouse / procurement / production / mcp / trade
│       └── resources/db/migration/V1__init_schemas.sql + V2__mro_trade.sql  # Flyway 五 schema 基线 + 自动化业务域
├── docs/                 # 架构说明 / Skill·MCP 扩展教程 / 设计决策
├── shared/               # 跨端契约：SSE 事件协议 / 错误码 / 防腐层与 MCP 契约
├── vue/                  # 前端
│   └── src/
│       ├── api/          # 接口封装（wms 业务 + agent 助手 + 采购/生产协同 + automation）
│       ├── views/        # 页面（wms / agent 含草稿确认弹窗 / procurement / production / dashboard / automation）
│       └── utils/        # request 封装 / auth 令牌存取
├── AGENTS.md             # AI Coding Agent 仓库指令
├── CONTRIBUTING.md       # 贡献指南
└── ROADMAP.md            # 演进路线与版本记录
```

## 快速开始

### 1. 准备数据库

**无需任何数据库安装与配置。** 后端首次启动时自动完成：

1. 创建 `fastapi/data/` 目录与 `data/wms.db` 数据库文件；
2. 通过 Alembic 迁移创建全部业务表、唯一索引与 CHECK 约束（已有老库自动增量升级，不改动数据）；
3. 空库时写入演示账号与基础数据（后续启动不会重复插入或覆盖用户数据）。

数据库文件默认位置为 `fastapi/data/wms.db`，可在 `.env` 中通过 `DB_PATH` 自定义（一般无需修改）。

### 2. 配置后端

```bash
cd fastapi
cp .env.example .env   # 然后编辑 .env 填入实际值
```

`.env` 关键配置项：

| 配置 | 说明 |
| --- | --- |
| `DB_PATH` | （可选）SQLite 数据库文件路径，默认 `./data/wms.db` |
| `TOKEN_SECRET` / `TOKEN_EXPIRE_MINUTES` | JWT 签名密钥（随机长串）与有效期（分钟） |
| `CORS_ALLOW_ORIGINS` | 跨域白名单，逗号分隔；生产收紧为实际域名 |
| `AGENT_CHAT_TIMEOUT_SECONDS` / `AGENT_MAX_STEPS` | Agent 单轮总超时（默认 120 秒）/ 最大步骤数（默认 80） |
| `LLM_API_KEY/LLM_API_BASE/LLM_NAME` | 大模型接入（默认 DeepSeek：`https://api.deepseek.com` + `deepseek-chat`） |

### 2.1 认证与初始账号

首次启动自动创建 `sys_user` 表及两个种子用户（密码均为 **bcrypt 哈希**，部署后请立即改密）：

| 用户名 | 密码 | 角色 | 权限 |
| --- | --- | --- | --- |
| `admin` | `admin123` | admin | 全部读写、审核、执行、删除 |
| `user` | `user123` | user | 全部查询接口只读，写操作返回 403 |

> 种子数据仅在空库（`sys_user` 无记录）时写入一次，重启不会重置密码或覆盖业务数据。

接口：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/auth/login` | body `{username, password}`，返回 `{token, user}`，token 为带 `exp` 的 JWT |
| GET | `/auth/me` | 需 Bearer Token，返回当前用户（角色以数据库实时值为准） |

`/wms/*` 全部要求 Bearer Token：未登录/令牌无效/过期/账号停用 → HTTP **401**；普通用户写操作 → HTTP **403**。前端不再使用 localStorage 模拟账号，登录页调用 `/auth/login`，令牌由 `utils/auth.js` 统一维护。

### 3. 启动后端

```bash
cd fastapi
python -m venv .venv && .venv/Scripts/activate   # Windows
pip install -r requirements.txt
python main.py        # 或 uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

启动时会自动初始化 SQLite 数据库（建库建表 + 空库播种演示数据），失败会直接退出并打印原因。接口文档：<http://localhost:8000/docs>

### 4. 启动前端

```bash
cd vue
npm install
npm run dev           # 默认 90 端口
```

Vite 代理：`/wms/*` 与 `/agent/*` → `http://localhost:8000`；`/springboot/*`（去前缀）→ `http://localhost:8080`。使用 `docker compose up -d --build` 可一键启动 postgres / redis / springboot / backend / frontend；两端共享 `TOKEN_SECRET` / `WMS_TOKEN_SECRET` 完成 HS256 JWT 互认。

### 4.1 按域切流配置

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `BACKEND_MODE` | `local` | `local` 全部走本地 SQLite（既有演示行为零回归）；`remote` 启用按域切流 |
| `BACKEND_REMOTE_DOMAINS` | 空 | 切流域白名单，逗号分隔（`warehouse,procurement,production,system`）；空表示全走本地 |
| `SPRINGBOOT_BASE_URL` | `http://springboot:8080` | 防腐层调用 SpringBoot 基地址 |
| `SPRINGBOOT_TIMEOUT_SECONDS` | `10` | 上游超时（秒） |
| `BACKEND_FALLBACK_TO_LOCAL` | `false` | 上游不可达时是否仅对无请求体 GET 降级本地；写请求永不降级，避免双写 |

典型灰度：`BACKEND_MODE=remote` + `BACKEND_REMOTE_DOMAINS=warehouse,procurement,production`。
执行顺序为 `CORS → rbac 鉴权 → 按域分发 → 本地路由`：

- **域归属**：`/wms/warehouse|area|location|goods|category|inventory|stockIn|stockOut|stockFreeze|stats` → `warehouse`；`/wms/supplier` → `procurement`；`/springboot/<domain>/*` → 对应域透传；`/auth/*`、`/agent/*`、`/system/menu`、`/wms/customer` 等本地专属路径永不切流。
- **契约适配**：仅 `core/remote_contract.py` 白名单内的端点翻译为 SpringBoot 路径与字段，响应还原为 FastAPI 原 `{code:200, rows, total}` / `{code:200, data}`；未登记端点安全回退本地（响应头 `X-Backend-Route: local-fallback`），保证 16 个路由与前端契约零回归。
- **认证与幂等**：服务端验签后的 JWT 经 `ContextVar` 透传给 SpringBoot，`X-Request-ID` / `requestId` 透传保持幂等。
- **异常处理**：上游 401/403 → HTTP 401/403 + `{code,msg}`；上游业务错误 → HTTP 200 + `{code,msg}`；超时/连接失败 → HTTP 503/504 + `{code:"A1005", msg}`（可选只读降级，写请求不降级）。
- **切流前置**：先执行 `python scripts/migrate_to_postgres.py --apply` 把 SQLite 演示数据幂等补录到 PostgreSQL，再启用 remote，否则切流后会查到空数据。响应头 `X-Backend-Domain` / `X-Backend-Upstream` / `X-Backend-Route` 用于灰度观测。

### 4.2 RAG / OCR

- `GET /agent/rag/status`、`POST /agent/rag/reindex`（管理员）、`GET /agent/rag/search?q=...&topK=3`；启动时幂等同步内置业务知识，主管 Agent 按问题注入 Top-K 规则片段，检索异常静默降级。
- `POST /agent/document/recognize` 保持原契约：`ocrText` 优先；为空且提供 `imageBase64` 时按 `ocr_engine=auto|vision|tesseract|none` 识别，新增可选 `pdfBase64` 支持 PDF 解析，返回新增 `ocrEngine` / `structuredItems` / `extractor` 字段；识别失败返回 400 中文提示，绝不直接建单。

### 4.3 企微端 AI 自动化业务（询价 → 比价 → 订单 → 应收应付）

默认 `WECOM_ENABLED=false`，不发起企微网络请求，首次启动已预置一条完整演示链路（企微询价 `XJ202612300001` → 识别 3 行物料 → 3 家供应商报价与比价 → 销售订单 `XS202612300001` + 2 张采购订单 → 应收/应付/核销/对账单）。开启真实企微只需在 `fastapi/.env` 配置以下项：

| 配置 | 说明 |
| --- | --- |
| `WECOM_ENABLED` | `true` 启用官方回调验签与 AES 解密，并允许调用企微消息推送 API |
| `WECOM_CORP_ID` / `WECOM_CORP_SECRET` / `WECOM_AGENT_ID` | 企业微信应用凭证（用于 `gettoken` 与消息推送） |
| `WECOM_TOKEN` / `WECOM_ENCODING_AES_KEY` | 回调 VerificationToken 与 43 位 EncodingAESKey（SHA1 验签 + AES-256-CBC） |
| `WECOM_SUPPLIER_CHAT_ID` | 供应商企微群聊 ID（可选，用于自动发起询价） |
| `INQUIRY_EXTRACT_MODE` | `auto`（默认，大模型 JSON 提取失败自动回退离线正则）/ `regex`（纯离线） |
| `PDF_MAX_BYTES` | 询价 PDF 大小上限，默认 10MB |

核心接口（均沿用 `{code,msg,data}` / `{code,msg,rows,total}`，`/wms/*` 写操作仅管理员）：

| 模块 | 接口 | 说明 |
| --- | --- | --- |
| 企微 | `GET/POST /wecom/callback` | 服务器验证与加密消息回调（验签 + 解密 + 自动捕获询价） |
| 企微 | `POST /agent/wecom/inbound`、`GET /agent/wecom/status`、`GET /agent/wecom/messages` | 管理员回放通道、配置状态、捕获消息列表 |
| 识单 | `POST /agent/inquiry/parse`、`POST /agent/inquiry/feedback`、`GET /agent/inquiry/accuracy` | PDF/图片/文字结构化提取、人工反馈与准确率统计 |
| 询价 | `GET /wms/inquiry/list`、`GET /wms/inquiry/{id}`、`POST /wms/inquiry/create`、`POST /wms/inquiry/{id}/recognize` | 询价单管理与 AI 识别 |
| 比价 | `POST /wms/inquiry/{id}/send`、`POST /wms/quotation/submit`、`GET /wms/quotation/list`、`POST /wms/comparison/{id}`、`GET /wms/comparison/list` | 自动发起询价、收集报价、按物料行比价 |
| 订单 | `POST /wms/inquiry/{id}/orders`、`GET/POST /wms/salesOrder/*`、`GET/POST /wms/purchaseOrder/*` | 由比价结果生成销售/采购订单并挂账应收应付 |
| CRM | `GET/POST /wms/crm/customers`、`GET/POST /wms/crm/contacts`、`GET/POST /wms/crm/follow-ups` | 客户档案、联系人（企微外部 ID 绑定）、跟进记录 |
| 财务 | `GET /wms/finance/bills`、`POST /wms/finance/settle`、`POST/GET /wms/finance/statement`、`GET /wms/finance/ledger` | 应收应付单据、挂账核销、对账单与台账 |

前端「AI 自动化」工作台（`vue/src/views/automation/index.vue`）集成上述链路；SpringBoot 侧 Flyway `V2__mro_trade.sql` + `/trade/**` 提供 PostgreSQL 业务真相源的同域能力。

### 4.4 Skill 工程化体系

Skill 层位于 `fastapi/agent/skills/`，把「一类业务任务的操作手册 + 工具白名单 + 权限 + 执行预算」沉淀为可发现、可热加载、可评估的 `SKILL.md`，与 `ToolRegistry`（本地 `@tool` + 远程 MCP 工具）绑定，复用同一套 Harness 权限矩阵与审计。

**内置 Skill（`fastapi/agent/skills/builtin/`）**

| Skill | 业务用途 | 关联工具（本地 / 远程 MCP） |
| --- | --- | --- |
| `inventory-analysis` | 库存分析与异常诊断：低库存、缺货、积压与结构分析 | `search_goods`、`query_inventory`、`query_inventory_log`、`query_low_stock`、`stats_inventory_structure`、`query_warehouse_structure` |
| `procurement-planning` | 采购询价与补货规划：净需求测算、在途核对、供应商推荐 | 本地：`search_goods`、`query_low_stock`、`generate_replenishment_advice`；MCP：`query_procurement_suggestions`、`query_purchase_orders` |
| `production-planning` | 生产计划与物料需求分析：工单、产能负荷、缺料风险 | 本地：`search_goods`、`query_inventory`、`query_low_stock`；MCP：`query_production_orders`、`query_capacity_advice` |

**SKILL.md 规范**（YAML frontmatter + Markdown 操作手册，最小示例见 [docs/EXTENDING_AGENT.md](docs/EXTENDING_AGENT.md)）：

```markdown
---
name: inventory-analysis          # 目录名必须一致；小写字母/数字/连字符
title: 库存分析与异常诊断
description: 识别低库存/缺货风险并输出诊断建议（只读）
version: 1.0.0
keywords: [库存分析, 库存不足, 低库存]   # Skill Discovery 关键词匹配
tools: [query_low_stock, query_inventory] # 本地 @tool 或远程 MCP 工具名
allowed_roles: [admin, user]
max_steps: 8
tags: [inventory, analysis]
---
# 库存分析与异常诊断
## 适用场景 / 输入槽位 / 执行步骤 / 输出要求 / 边界与约束 ...
```

**加载与执行链路**

1. **自动发现**：启动后首次访问即扫描内置目录 `agent/skills/builtin/` 与 `SKILLS_DIR` 配置的自定义目录（逗号分隔，相对 `fastapi/`）；
2. **结构校验 + 工具校验**：frontmatter 必填字段、目录名一致性、`allowed_roles`、`max_steps` 校验；声明的每个工具必须在 `ToolRegistry` 已注册且登记于 `TOOL_CAPABILITIES`，否则该技能不加载并在错误列表中返回；
3. **动态加载**：`get / list / match` 前按目录指纹（路径 + mtime + size）判断是否热更新，整表替换；`POST /agent/skills/reload`（管理员）可强制重扫；
4. **技能匹配**：`match()` 基于关键词确定性评分（不调用 LLM，可复现评测），按角色过滤；
5. **权限与作用域**：角色需在 `allowed_roles` 内；`SkillRunner` 只把 `tools` 声明的工具绑定给模型，模型伪造其他工具调用会直接被拒绝；每次工具调用仍经 `ToolRegistry.invoke → authorize_tool` 写入 `ai_tool_audit`；
6. **预算与日志**：`BudgetGuard(max_steps=skill.max_steps)` 限步数；每次执行（独立 `/run` 或 `/agent/chat` 指定 `skill`）写入 `ai_skill_execution`（状态 done/error/denied、工具使用、步数、耗时、traceId）；
7. **效果评估**：`GET /agent/skills/eval/summary` 与 `/{name}/stats` 聚合成功率、平均耗时、平均步数与工具使用分布。

**与 `/agent/chat` 的可选集成（默认关闭，零回归）**：`POST /agent/chat` 新增可选字段 `skill`（SKILL.md 的 `name`）。传入时固定路由到 `LangGraphEngine`（Skill = 业务 SOP，避免被探索关键词误路由到 NativeLoop），并将 SKILL.md 操作手册与关联工具注入主管提示词（Context Engineering 的任务级上下文）、在 `done` 帧返回 `skill`、执行结果写入 `ai_skill_execution`；不传时行为与旧版完全一致。独立技能执行入口 `POST /agent/skills/{name}/run` 提供严格工具白名单，适合做可评测的 Skill 效果验证。

### 4.5 独立 AI 算法模块与实验（`ai_algo/`）

`fastapi/ai_algo/` 把 OCR/PDF 解析、规则/LLM 结构化提取、RAG 物料知识库匹配、字段级置信度、人工反馈、缓存/重试/限流与订单草稿生成封装为独立模块，提供 `/ai-algo/*` 路由与三个可复现实验；完整口径、结果表与诚实声明见 [docs/AI_ALGO_EXPERIMENTS.md](docs/AI_ALGO_EXPERIMENTS.md)。

| 能力 | 入口/脚本 | 结果文件 |
| --- | --- | --- |
| 独立识单 | `GET /ai-algo/status`、`POST /ai-algo/recognize`（`scheme=auto\|rules\|llm\|llm_rag`，`provider=auto\|live\|offline`） | 只产出候选与字段置信度，不建单 |
| 反馈与准确率 | `POST /ai-algo/feedback`、`GET /ai-algo/accuracy` | 复用 `recognition_feedback`，`corrected` 按 5 字段一致率自动算分 |
| 100 份三方案识别评测 | 当前报告为 `python -m ai_algo.evaluate --provider live` 真实模型结果（本地 `.env` 已配置有效密钥）；`--provider offline` 可复现离线基线 | `ai_algo/reports/recognition_eval_100.{json,md}` |
| 真实 API 验证 | 对话/视觉 OCR/识单/Agent/Skill/RAG 降级/写入链路验证记录 | `ai_algo/reports/live_api_verification.{json,md}` |
| 供应商多特征排序 | `POST /wms/comparison/{id}` body `{"strategy":"multi_feature","profile":"balanced"}`；`python -m ai_algo.ranking_experiment` | `ai_algo/reports/ranking_experiment.{json,md}` |
| AI 推理性能优化 | `python -m experiments.ai_inference_benchmark` | `ai_algo/reports/ai_inference_benchmark.{json,md}` |

默认策略与边界：

- 比价接口**不传 body 时仍为 `lowest_price`**（最低价 + 同价优先交期短），多特征排序需显式传 `strategy=multi_feature`；权重/归一化/训练扩展见文档。
- 当前 `recognition_eval_100.*` 已用本地 `.env` 真实密钥以 `live-llm` 模式重跑（100 份 / 294 行：规则 F1 14.49%、LLM 84.01%、LLM+RAG 97.44%，目录匹配 99.28%）；`--provider offline` 仍可复现离线适配器基线。DeepSeek 不提供 `/embeddings`（404），RAG 自动降级本地向量；视觉图片与 OCR 已实测通过。详见 [live_api_verification.md](fastapi/ai_algo/reports/live_api_verification.md)。
- 测试环境（`tests/conftest.py`）强制占位密钥与本地 Embedding 并屏蔽旧 `llm_extract`，`pytest` 不访问真实 API，不受本地 `.env` 影响。
- 100 份标注集为 `synthetic-curated` 合成数据（标准 60 / OCR 噪声 25 / 困难 15，共 294 行），不含真实客户信息；真实人工标注集可按同结构替换后直接重跑。
- 性能实验外部 OCR/LLM/Embedding 延迟用受控 sleep 模拟；解析、RAG、并发调度、缓存、限流与 SQLite 订单落库为真实执行，结果用于机制对比而非生产容量承诺。
- 前端「AI 自动化业务工作台」新增「AI 识别评测」「排序与性能实验」页签，并在比价页支持策略选择与得分明细。

## 多 Agent 架构说明

```
用户提问
   │
   ▼
main_agent（调度主管，每轮请求动态构建）
   │  按职责边界分派（专家被包装成主管的工具，上下文隔离）
   ├──► inventory_agent ──► search_goods / query_inventory / query_inventory_log / query_warehouse_structure
   ├──► order_agent ──────► query_stock_in / query_stock_out / query_other_orders / get_order_detail
   │                        create_stock_in_draft / create_stock_out_draft（仅有的两个写操作，只建草稿）
   ├──► analysis_agent ───► query_low_stock / generate_replenishment_advice
   └──► stats_agent ──────► stats_in_out_trend / stats_warehouse_stock / stats_order_status / stats_inventory_structure
   │
   ▼
主管汇总 → SSE 流式返回（step 步骤帧 / token 文本帧 / done 汇总帧）
```

- 专家内部每步（接手、工具调用开始/完成、回交）通过 `asyncio.Queue` 实时冒泡为 SSE 事件，前端渲染成时间线。
- 聊天记录（含步骤时间线 JSON）落库 `chat_session` / `chat_message` 两张表，支持多轮记忆与历史回放。
- Agent 团队的接口定义在 `routers/agent.py`（前缀 `/agent`），需 `Authorization: Bearer <JWT>`。

### 平台演进状态（已落地阶段 0~4 + Skill 工程化层 + 草稿确认弹窗闭环）

- **阶段 0 边界整理**：`core/backend_adapter.py`（按域切流防腐层）、`shared/` 事件与接口契约；现有 16 个路由与 SQLite 事务行为不变。
- **阶段 1 LangGraph 化**：主管改造为 `StateGraph`（`plan / supervise / approval_gate / finalize` + 条件边 + `AsyncSqliteSaver` SQLite Checkpointer，独立库 `data/ai_checkpoint.db`）；`interrupt()`/`resume` 与 `ai_confirm.py` 人工确认令牌打通；专家仍复用 `create_agent` 子图与 16 个 `@tool`，`asyncio.Queue → SSE` 帧格式不变。
- **阶段 2 MCP + 轻量 Harness**：`HarnessRuntime` 统一管生命周期、上下文预算与滚动摘要、步数/Token 预算、轨迹与评测；`RuntimeDispatcher` 自动路由 `LangGraphEngine` / `NativeLoopEngine`；`ToolRegistry` 统一本地 `@tool` 与远程 MCP 工具；本地 AI 侧 MCP Server 暴露文档识别预览与只读统计聚合。
- **草稿确认弹窗闭环**：SSE 新增 `approval` 帧（含服务端一次性令牌、草稿摘要、风险提示与过期时间），前端 `DraftApprovalDialog.vue` 覆盖触发、展示、确认、取消、时间线状态同步与异常提示；取消令牌置 2、确认令牌核销置 1，过期/越权/重复确认一律拒绝并给出中文提示。
- **阶段 3 SpringBoot + PostgreSQL**：`springboot/` 按 `common / security / system / audit / document / warehouse / procurement / production / mcp` 分域；Flyway 五 schema 基线；共享 HS256 JWT 与 ThreadLocal 身份透传；唯一库存服务（条件 UPDATE + version 乐观锁 + `request_id` 幂等 + 库存/流水/审计同事务）；统一单据状态机；Spring AI MCP Server 暴露业务工具；FastAPI 经防腐层自动透传服务端 JWT 按域切流；`docker-compose.yml` 增补 postgres / redis / springboot。
- **阶段 4 采购/生产域与跨域协同**：采购（申请/订单/供应商/到货预约/评估/补货建议）与生产（BOM/计划/工单/领料/完工入库/产能建议）全链路；到货验收、领料与完工只生成 status=0 仓储草稿，库存真相仍唯一；新增 6 个远程 MCP 工具与权限矩阵项、Enterprise Supervisor 跨域链路 `POST /agent/enterprise/analyze`，以及前端采购/生产/协同看板视图。
- **阶段 3/4 遗留收尾（已落地）**：
  - Checkpointer 可插拔：`CHECKPOINT_BACKEND=sqlite|postgres` 与 `CHECKPOINT_POSTGRES_URL`，postgres 模式使用 `AsyncPostgresSaver` 并自动 `setup()`；
  - 旧库迁移与一致性核对：`scripts/migrate_to_postgres.py`（默认只读 `--check`，`--apply` 经 SpringBoot `/warehouse/migrate/import` 幂等补录，绝不覆盖 PG 已有真相），配合 `/warehouse/reconcile` 快照核对仓库/商品/库存/流水/单据；
  - 统一监控与执行审计：`/agent/observability/summary`、`/agent/observability/traces/{trace_id}`（管理员），前端协同看板内展示成功率、引擎分布、权限拒绝与轨迹详情。
- **RAG/OCR 与向量检索（已落地）**：`agent/rag/` 内置 10 条业务规则知识块、IDF 加权本地哈希向量（离线零依赖）+ OpenAI 兼容远程 Embeddings 自动回退，独立库 `data/ai_rag.db`；主管 Agent 按问题检索并注入 `system_prompt`；`agent/ocr.py` 支持视觉模型 / Tesseract 图片识别，接入 `/agent/document/recognize`（`ocrText` 优先，零回归），识别后仍走物料匹配与人工确认闭环。
- **按域切流后端适配（已落地）**：`core/domain_routing.py` + `core/remote_contract.py` + `core/routing_dispatcher.py` + `core/backend_adapter.py`，详见上方「按域切流配置」；默认 `BACKEND_MODE=local` 零回归。
- **企微端 AI 自动化业务域（已落地）**：`core/wecom.py`（官方回调验签与 AES 加解密、access_token、素材下载、供应商询价推送）、`agent/document_parser.py`（PDF/图片/文字 + 大模型/规则结构化提取）、`core/automation.py` 与 `routers/wecom.py|inquiry.py|trade.py`、`models/automation.py`（Alembic `0002`）、SpringBoot `V2__mro_trade.sql` + `TradeController`、Vue「AI 自动化」工作台；详见「4.3 企微端 AI 自动化业务」。
- **真实 PostgreSQL 并发压测**：`scripts/pg_concurrency_benchmark.py` 已提供（库存竞态、幂等、吞吐、psycopg 直连核对）；本机无 Docker/psql 时无法实跑真 PG，SpringBoot 侧以 H2 PostgreSQL 兼容模式完成自动化验证。
- **Skill 工程化层（已落地）**：`agent/skills/`（`models / loader / registry / runner / evaluation` + `builtin/*/SKILL.md`）；`SKILL.md` 自动发现、结构校验、目录指纹热加载、本地工具与远程 MCP 工具绑定、角色权限、作用域工具白名单、`ai_skill_execution` 执行日志与效果评估；`/agent/skills/*` 接口与 `/agent/chat` 可选 `skill` 参数；`ai_platform_db.py` 增量建表不改 Alembic 基线。
- **当前双轨过渡**：`POST /agent/chat` 主链路仍默认走本地 16 个 `@tool` 直调，采购/生产跨域工具经防腐层调用 SpringBoot。

### 主要接口（/agent 前缀）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/agent/` | 服务探活 |
| GET | `/agent/agents` | Agent 团队清单 |
| POST | `/agent/chat` | SSE 流式聊天（body: `{sessionId, message, confirmations?, mode?, approvalRequired?, resume?, skill?}`；事件帧 `step / token / approval / done / error`；`skill` 可选，传 SKILL.md 的 `name` 即启用 Skill 上下文并固定走 LangGraph） |
| POST | `/agent/enterprise/analyze` | Enterprise Supervisor 跨域协同分析（库存 → 采购 → 生产影响） |
| GET | `/agent/sessions` | 当前用户会话列表 |
| GET | `/agent/messages?sessionId=` | 会话内全部消息（含步骤时间线） |
| DELETE | `/agent/session/{id}` | 删除会话及消息 |
| GET | `/agent/observability/summary` | 运行监控汇总（管理员） |
| GET | `/agent/observability/traces/{trace_id}` | 单轮轨迹与步骤时间线复现（管理员） |
| GET | `/agent/rag/status` | RAG 知识库状态（块数、向量模式） |
| POST | `/agent/rag/reindex` | 管理员重建/同步知识库向量 |
| GET | `/agent/rag/search?q=&topK=` | 业务规则 Top-K 语义检索 |
| POST | `/agent/document/recognize` | 识别单据图片或 OCR 文本，返回物料候选与一次性确认令牌 |
| GET | `/agent/skills` | 登录用户查看 Skill 清单（元信息、工具绑定、当前角色是否可用、加载错误） |
| GET | `/agent/skills/{name}` | Skill 详情（含 SKILL.md 操作手册与 local/mcp 工具绑定） |
| POST | `/agent/skills/match` | Skill Discovery：按问题关键词匹配 Top-K 技能 |
| POST | `/agent/skills/reload` | 管理员强制重新扫描 SKILL.md（动态热加载） |
| POST | `/agent/skills/{name}/run` | 按 Skill 约束执行（角色权限 + 工具白名单 + 权限矩阵 + 预算），写执行日志 |
| GET | `/agent/skills/eval/summary` | 管理员查看 Skill 执行效果评估（成功率/耗时/步数/工具使用，可按 skill 过滤） |
| GET | `/agent/skills/executions` | 管理员查看最近 Skill 执行日志 |
| GET | `/agent/skills/{name}/stats` | 管理员查看单个 Skill 的评估统计 |

## 可靠性设计

- **request_id 幂等**：写接口支持 `X-Request-ID` / body `requestId`，数据库唯一约束 + 事务保证重试不重复建单，已处理请求返回首次结果；`version` 乐观锁冲突返回 409 且不覆盖。
- **仓库级库存真相**：`warehouse_inventory(warehouse_id, goods_id)` 唯一；入/出/移/调整/盘点统一走 `core/stock_service.py`；台账支持期初 + 入库 - 出库 + 其他变动 = 期末。
- **AI 权限矩阵**：Agent 仅低风险查询与 `status=0` 草稿；草稿工具需人工确认令牌；调用按真实用户身份审计，高风险动作不注册为工具。
- **识单入口**：`/agent/document/recognize` 只返回物料候选与置信度，`/agent/document/confirm` 人工确认后幂等生成草稿。
- 入库/出库/调整/移库/盘点底层统一走 `core/stock.py::change_inventory`：
  - 扣减用 `UPDATE ... WHERE qty - frozen_qty + delta >= 0` 条件更新 + `rowcount` 校验，冻结库存不可出库，并发下不会超卖；
  - 增加用 SQLite `INSERT ... ON CONFLICT DO UPDATE`（唯一键 `uk_inv`）原子累加，避免并发首次入库唯一键冲突；
  - 写事务以 **BEGIN IMMEDIATE** 开始（`core/database.py` 的 `begin` 事件钩子），写操作在 SQLite 内串行执行（等价于行级锁语义）；再配合 `UPDATE ... WHERE status=2 AND version=:v` 条件流转校验行数，重复提交只生效一次；
  - `busy_timeout=15000` + WAL 模式：写锁竞争时等待锁释放而非立即报错，读写不互斥；纯查询走独立**只读引擎/只读 Session**（延迟 BEGIN + `PRAGMA query_only=ON` 强制只读），读事务不占用写锁，误用于写入会被数据库直接拒绝；
  - 任一条明细失败抛异常让 `engine.begin()` **整体回滚**，库存与流水在同一事务内一致；
  - 数据库层保留 `qty >= 0`、`frozen_qty >= 0`、`frozen_qty <= qty` CHECK 约束与唯一索引（由 ORM 模型 `__table_args__` 声明，建库时自动创建）。
- Agent 写操作仅创建**草稿单**（status=0），不直接改动库存；带总超时、最大步数、参数边界钳制，SSE 断开会取消后台任务并清理会话连接；聊天会话按 `user_id` 隔离，越权返回业务异常。

## 测试

测试使用独立的 SQLite 测试库 `fastapi/data/wms_test.db`（`tests/conftest.py` 自动建库、播种并在会话结束清理），不依赖任何数据库服务，不会改动开发库 `data/wms.db`：

```bash
cd fastapi
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -q   # 125 个用例（含 SQLite 并发、LangGraph 断点恢复与步数预算回归、Harness 评测、审批闭环、按域切流与契约适配、PG 压测脚本、RAG/OCR、企微回调与 AI 自动化业务链路、防腐层、迁移核对与监控审计、Skill 工程化、独立 AI 算法模块/评测/排序/缓存与性能组件测试）
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -q --cov=. --cov-report=term-missing --cov-fail-under=35
ruff check fastapi
```

AI 算法实验复现（详见 [docs/AI_ALGO_EXPERIMENTS.md](docs/AI_ALGO_EXPERIMENTS.md)）：

```bash
cd fastapi
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.dataset_builder          # 重建 100 份合成标注集
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider offline   # 三方案评测（离线适配器）
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider live --limit 20  # 有效密钥后真实模型冒烟
PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.ranking_experiment      # 供应商多特征排序实验
PYTHONPATH=. .venv/Scripts/python.exe -m experiments.ai_inference_benchmark  # 性能优化实验
```
SpringBoot 业务后端（H2 PostgreSQL 兼容模式验证 Flyway 迁移、JWT 互认、唯一库存原子性、采购/生产链路与旧库迁移幂等性）：

```bash
cd springboot && mvn test   # 10 个用例（含 V2 迁移、CRM/比价/销售订单/应收核销与对账）
```

Linux 服务器部署（自动跑测试、构建并启动 compose，幂等不清理数据卷）：

```bash
bash scripts/deploy.sh
```

旧库迁移与一致性核对（只读核对为默认，`--apply` 仅补录缺失数据）：

```bash
python scripts/migrate_to_postgres.py --check --username admin --password <pwd>
python scripts/migrate_to_postgres.py --apply --token <JWT> --json-out migration-report.json
```

真实 PostgreSQL + SpringBoot 并发压测（库存竞态、幂等、吞吐与 PG 直连一致性核对）：

```bash
python scripts/pg_concurrency_benchmark.py --check-only --token <JWT> --pg-dsn postgresql://wms:wms@localhost:5432/wms
python scripts/pg_concurrency_benchmark.py --username admin --password <pwd> \
  --pg-dsn postgresql://wms:wms@localhost:5432/wms --buyers 20 --stock 10 --workers 20 \
  --json-out pg-benchmark-report.json
```

启用本地 hooks：`bash .githooks/install-hooks.sh`。固定 SHA 验收：`python scripts/check_ci_green.py --target-sha <完整40位SHA> --json`。

## 数据库结构升级（Alembic）

启动时自动执行 `alembic upgrade head`：新库由基线 `0001` 全量建表，老库按版本增量升级（基线对已有表自动跳过，仅登记版本号），无需手工操作。

日常开发变更表结构：

```bash
cd fastapi
# 1. 修改 models/ 中的 ORM 模型后，生成增量迁移（SQLite 下自动用批量模式重建表）
alembic revision --autogenerate -m "变更说明"
# 2. 检查 alembic/versions/ 下生成的脚本并提交，下次启动自动应用
# 常用查看命令：
alembic current   # 当前库结构版本
alembic check     # 检查 ORM 模型与库结构是否有差异
```

## 数据库备份

数据库就是单个文件 `fastapi/data/wms.db`，备份方式任选：

```bash
# 方式一：停止后端后直接复制文件（最简单）
cp fastapi/data/wms.db fastapi/data/wms.db.bak

# 方式二：在线备份（不停止服务，使用 SQLite 备份 API，自动处理 WAL）
python -c "import sqlite3; src=sqlite3.connect('fastapi/data/wms.db'); dst=sqlite3.connect('wms_backup.db'); src.backup(dst); dst.close(); src.close()"
```

恢复：停止后端，用备份文件替换 `fastapi/data/wms.db`（同时删除残留的 `wms.db-wal` / `wms.db-shm`），再重启即可。

## 安全说明

- **`.env` 已被 `.gitignore` 忽略**，真实密码/密钥只存在于本地；仓库中只提交 `.env.example` 模板。
- 如果 `.env` 曾经进入过 Git 历史或被分享过，请**立即轮换 API 密钥**（改 `.gitignore` 无法清除历史）。
- 初始账号密码为演示值，生产部署前务必改密或停用种子账号；`TOKEN_SECRET` 变更后所有旧令牌立即失效。
- 登出由前端清除令牌；服务端 JWT 到期自动失效，账号停用会令未过期令牌立即失效。

## 贡献与开源运营

- **贡献指南**：[CONTRIBUTING.md](CONTRIBUTING.md)（开发环境、分支与提交规范、测试要求、PR 检查清单）。
- **Issue / PR 模板**：`.github/ISSUE_TEMPLATE/` 提供缺陷与需求模板，`.github/PULL_REQUEST_TEMPLATE.md` 提供变更说明与自测清单。
- **CI（GitHub Actions）**：Python 侧 Ruff + pytest（覆盖率门槛 35%，结果写入 Job Summary）+ SpringBoot 侧 `mvn test`（H2 PostgreSQL 兼容模式）+ Vue 侧 `npm run build`；状态见仓库顶部 CI 徽章。
- **扩展教程**：[docs/EXTENDING_AGENT.md](docs/EXTENDING_AGENT.md) 说明如何新增一个 Skill / MCP 工具 / 专家 Agent；[docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md) 记录 Harness、Context Engineering、MCP 安全与 Skill 边界的设计取舍。
- **路线图**：[ROADMAP.md](ROADMAP.md) 记录已完成阶段（0~4 + Skill 工程化）与后续计划。
- **AI Coding Agent 协作**：根目录 [AGENTS.md](AGENTS.md) 约束 Claude Code / Codex / OpenCode 等工具按仓库约定读取上下文、运行测试与修改代码。

> 诚实口径：真实 PostgreSQL 并发压测脚本 `scripts/pg_concurrency_benchmark.py` 已提供，但开发机未实际运行真实 PG 压测，README 不将其包装为已验证的生产级压测结果；SpringBoot 侧以 H2 PostgreSQL 兼容模式完成自动化验证。

## 已知待办

- SQLite 为单写者模型：写事务串行执行（BEGIN IMMEDIATE + busy_timeout），适合中小规模部署；高并发写入场景建议迁移到客户端-服务器型数据库（切流至 SpringBoot + PostgreSQL 后由唯一库存服务承载）。
- 企业微信真实回调需企业凭证（`WECOM_CORP_ID` / `WECOM_CORP_SECRET` / `WECOM_TOKEN` / `WECOM_ENCODING_AES_KEY`）及公网可达回调地址；未配置时可通过 `/agent/wecom/inbound` 回放同一链路，不会伪造企微发送回执。
- 扫描版 PDF 的页内嵌图片 OCR 依赖视觉模型或本机 Tesseract（`chi_sim+eng`）；纯文本 PDF 离线零依赖。
- 生产部署建议：`DOCS_ENABLED=false`、CORS 白名单收紧为实际域名、拆分前后端静态托管、轮换数据库/API 密钥并停用演示种子账号。
