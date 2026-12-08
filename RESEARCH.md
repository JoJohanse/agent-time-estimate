# Agent 耗时与 Token 成本估算 — 调研简报

> 调研执行：researcher 子 agent，2026-12-08。
> 证据等级：✅ 实际打开确认 · ⚠️ 仅搜索结果 · ❌ 打开失败

## 0. 最重要的发现

**这个概念已被一篇论文以框架形式提出**：

**ACEM: A Cost Estimation Model for Agentic Software Engineering** — arXiv:2608.02582 ✅（Mohammad El-Ramly, 2026-08, 27 页, 投稿中）

结构高度重合：
- 成本三分法：LLM token / HITL（人类在环）/ infrastructure
- 三个 "agentic 动态" 构念：
  - **Revision Factor (RF)** — 输出被拒与重试带来的 token 放大（≈ 我们的「重试」项）
  - **Context Factor (CF)** — 上下文累积导致的 token 上升（≈ 我们的「二次增长」项）
  - **HITL Intensity Score (HIS)** — 四级人类监督分级（≈ 我们的「人工闸门」）
- 把 Use Case Points / Story Points / Function Points 映射到 token，复用既有排期数据
- 明确指出 COCOMO II / FP / Story Points 假设「工作量由人力驱动」，在 agentic 场景失效

**它的弱点 = 我们的机会**：论文自述 "constants left symbolic pending empirical grounding" —— 系数全空，只给结构和标定方法。没有可运行实现、没有实测标定、没有分布估计（P50/P80/P95）、**没有墙钟时间维度**（只算成本不算时间）。

→ 定位应改为：**不是「第一个提出概念」，而是「第一个可标定、可运行、把墙钟时间与成本统一在分布模型里」**。

---

## 1. 相关项目

| 名称 | 链接 | 做什么 | 关系 |
|---|---|---|---|
| ACEM | https://arxiv.org/abs/2608.02582 ✅ | Agentic 成本估算：LLM+HITL+infra 三分法，RF/CF/HIS，点数→token | 最直接前作，结构可借鉴，无实现/无系数/无时间 |
| BAGEN | https://arxiv.org/abs/2606.00198 ✅ | 把预算当主动控制信号，每步给出剩余预算上下界区间 | 可借鉴 + 反面证据：证明区间估计形态，但实测 agent 自估很差 |
| AgentDecarbonizer | https://arxiv.org/abs/2608.20566 ✅ | 碳感知调度：给定 prompt 与 deadline 保守估计任务时长，挑可行时段 | 已有「估算 agent 时长」工程先例（为调度，不为排期） |
| COALESCE | https://arxiv.org/abs/2506.01900 ✅ | LLM agent 当劳动力市场，agent 自我竞价含成本自估与纠偏 | 可借鉴（自估偏差修正思路） |
| LiteLLM | https://docs.litellm.ai/docs/completion/token_usage ✅ | 统一网关，`token_counter` / `cost_per_token` / `completion_cost` / `model_cost` / `register_model`，`response_cost` | **强可复用**，token→美元别自己维护 |
| tokencost (AgentOps) | https://github.com/AgentOps-AI/tokencost ⚠️ | 400+ LLM 的价格估算库，支持调用前估价 | 可复用（与 LiteLLM 二选一） |
| Langfuse | https://langfuse.com/docs/model-usage-and-cost ✅ | 逐 generation 记录 usage 与 cost，`usage_details`/`cost_details` 按 usage type 拆分 | **首选标定数据源** |
| METR 数据集 | https://github.com/METR/Measuring-Early-2025-AI-on-Exp-OSS-Devs ✅ / https://github.com/METR/Measuring-Late-2025-AI-on-OSS-Devs ✅ | 逐任务人类耗时实测（57 devs / 143 repos / 800+ tasks） | **最佳公开人类侧基线** |
| Chroma context-rot | https://research.trychroma.com/context-rot ✅ / https://github.com/chroma-core/context-rot ✅ | 18 个模型上输入长度增长导致性能非线性退化 | 借鉴（长任务为何要压缩） |
| TALE | https://arxiv.org/abs/2412.18547 ✅ / https://github.com/GeniusHTX/TALE ✅ | Token-Budget-Aware Reasoning，按复杂度动态分配 token 预算 | 借鉴（预算作为 prompt 内信号） |

---

## 2. 关键研究

### METR 三部曲

**(a) Measuring AI Ability to Complete Long Software Tasks** — https://arxiv.org/abs/2503.14499 ✅（NeurIPS 2025）
- 50%-task-completion time horizon：模型 50% 成功率完成的任务，人类专家通常需花的时间
- Claude 3.7 Sonnet ≈ 50 分钟；前沿模型 horizon 每 ~7 个月翻倍
- 归因：可靠性提升 + 纠错能力，而非单纯更聪明

> ⚠️ **设计坑**：这是**能力阈值**，不是**墙钟耗时**。它回答「agent 能不能做完 X 分钟的任务」，不回答「做 X 要多久」。当耗时预测是常见误用。只可用于「该任务是否在能力范围内」的前置检查。

**(b) Measuring Impact of Early-2025 AI on Experienced OSS Devs** — arXiv:2507.09089 ✅
- RCT，16 名资深 OSS 开发者，246 个真实 issue，自己仓库
- 结果：允许用 AI 时完成 issue **多花 19%**（CI +2%~+39%）
- 认知偏差：事前预测**快 24%**，事后仍自认为**快 20%**
- 任务规模：平均每 issue 约 2 小时（20 min ~ 4 h）；时薪 $150/h

**(c) 2026-02 更新** — https://metr.org/blog/2026-02-24-uplift-update/ ✅
- 新实验：57 devs / 143 repos / 800+ tasks，$50/hr
- 原样本子集 -18%（CI -38%~+9%）；新招募 -4%（CI -15%~+9%）
- METR 明说该估计不可靠，因选择效应（30%~50% 开发者拒交「不许用 AI」的任务）
- **对我们最有价值的一条（原文第 6 点）**：
  > "Some developers reported it was challenging to report time-spent in completing tasks when they used agentic tools, because they would often work an unrelated task while waiting for the agent to complete its work."

  → 直接印证核心论点：**agent 场景下「任务耗时」这个计量单位本身失真了**。人的时间与 agent 墙钟脱钩。这是「人日模型失效」的一手证据。

### AI Agents That Matter — https://arxiv.org/abs/2407.01502 ✅
- 批评 agent 基准只看准确率不看成本，导致 SOTA 不必要地复杂和昂贵
- 提出联合优化 accuracy 与 cost
- 是「成本必须进评测」的学术背书；但做的是**评测框架**，不是**事前估算**

### 上下文增长与压缩的系统层证据
- **Chroma Context Rot** — https://research.trychroma.com/context-rot ✅：18 个模型，任务复杂度固定只变输入长度，性能一致退化。注意这是**质量**证据不是**成本**证据。
- **Anthropic, Effective context engineering** — https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents ✅：定义 compaction（摘要后重开窗口）；Claude Code 实现是「摘要 + 最近 5 个访问文件」；提到 tool result clearing 是最轻的压缩；提到 transformer n² 成对注意力与「attention budget」
- **Slipstream** — https://arxiv.org/abs/2605.08580 ✅：compaction "runs synchronously on the critical path of agent execution"；异步化后**端到端延迟最多降 39.7%**，准确率 +8.8pp。→ 实测证明压缩本身是墙钟时间的一大块
- **Aggron** — https://arxiv.org/abs/2611.26435 ✅：上下文每步增长；摘要与在线请求争抢算力与显存 → 压缩有隐藏重算成本
- **TripleKV** — https://arxiv.org/abs/2611.25112 ✅：已有 **tool-aware latency predictor**，估计每个 tool call 何时完成，用于预取 KV block。现成的「工具等待时间预测器」概念

### 串行依赖 → 墙钟瓶颈
**B-PASTE** — https://arxiv.org/abs/2604.16469 ✅
> "LLM agents execute in an interleaved reasoning-and-action loop, where future tool calls cannot be launched until the current reasoning step completes. This serial dependency inflates end-to-end latency and leaves the model idle while waiting for tool execution."

- 用 expected critical-path reduction 作为调度排序指标；实测最多 1.4× 端到端加速
- → 「墙钟被工具等待吃掉」论点最佳学术引用；关键路径在 agent 系统里已是公认分析工具（但只用于运行时优化，没人用于排期估算）

### 架构选择对耗时的量化影响
**Robo-Reporters** — https://arxiv.org/abs/2607.10736 ✅
- 200 次受控实验，50 个难度分级任务，**同一模型 + 同一套工具**，只变架构
- 四种架构：monolithic / chain(LangChain) / multi-agent(CrewAI) / autonomous(AutoGPT)
- 耗时：F(3,196)=24.54, p<.001, **η²=.27**（架构解释 27% 耗时方差）
- 多 agent 准确率最高（84.7%）但**耗时约为其他设计的 2 倍**
- → 「并行度 p 与协调开销」参数的真实锚点

### 预算/区间估计的实测（反面证据）
**BAGEN** — https://arxiv.org/abs/2606.00198 ✅
- 渐进区间估计：每步预测剩余预算上下界，完成无望时告警
- 实测（4 环境 × 5 前沿 agent）：
  1. 强 agent ≠ 强预算感知，相关性仅 **r = 0.35**
  2. 前沿模型**系统性过度乐观**，持续在不乐观任务上烧钱而非早告警
  3. 早停在失败轨迹上省 **28%~64% token**
  4. **精确区间标定仍很难：SFT+RL 后区间覆盖率上限只有 47%**
- → **关键**：「让 agent 自己估自己的预算」走不通；工具应是**外部规划器**做估计。47% 覆盖率说明区间估计本身是未解决问题 —— 正是差异点

### 软件估算迁移
- ACEM 是唯一明确把 COCOMO II / FP / Story Points / UCP 迁移到 agentic 的工作
- 其余「LLM 用于工作量估算」文献方向是**反的**：用 LLM 估**人类**的 story point

---

## 3. 可复用组件

### 3.1 OpenTelemetry GenAI 语义约定（最大收获）

原 `opentelemetry.io/docs/specs/semconv/gen-ai/` 已 **Moved**，迁移至：
**https://github.com/open-telemetry/semantic-conventions-genai** ✅
（可用 `https://cdn.jsdelivr.net/gh/open-telemetry/semantic-conventions-genai@main/docs/gen-ai/` 读 raw markdown）

**延迟指标（Histogram，单位 s）** ✅
| 指标 | 用途 | 建议桶边界 |
|---|---|---|
| `gen_ai.client.operation.duration` | GenAI 操作耗时 | `[0.01,0.025,0.05,0.1,0.25,0.5,1,2.5,5,10,30,60]` |
| `gen_ai.server.request.duration` | 服务端请求耗时（到最后一个 token） | 同上 |
| `gen_ai.server.time_to_first_token` | TTFT | — |
| `gen_ai.server.time_per_output_token` | 每输出 token 时间 | — |
| `gen_ai.invoke_agent.duration` | agent 调用耗时 | — |

**Token 指标（Counter，单位 {token}）** ✅
- `gen_ai.client.inference.usage.input_tokens`（含 cached）
- `gen_ai.client.inference.usage.output_tokens`
- `gen_ai.client.inference.usage.cache_read.input_tokens`
- `gen_ai.client.inference.usage.cache_write.input_tokens`
- `gen_ai.client.inference.usage.reasoning.output_tokens`
- Histogram（**只用于 p95/p99 监控，不可用于总量或成本**）：`gen_ai.client.inference.operation.input_tokens` / `.output_tokens`

**Agent 维度指标 —— 直接对应我们的两个自变量** ✅
- `gen_ai.invoke_agent.duration`
- **`gen_ai.invoke_agent.inference_calls`** ← 一次 agent 调用里的 LLM 调用次数
- **`gen_ai.invoke_agent.tool_calls`** ← 一次 agent 调用里的工具调用次数

> 这两个计数器几乎就是「步数 n」，且是规范级标准字段。不需要自己发明 step 计数。

**Span 属性（`gen_ai.client.invoke_agent`）** ✅
- 身份：`gen_ai.agent.id` / `.name` / `.version` / `.description`、`gen_ai.conversation.id`
- Token：`gen_ai.usage.input_tokens` / `.output_tokens` / `.cache_read.input_tokens` / `.cache_write.input_tokens`，按模态 `gen_ai.usage.{text,image,audio}.{input,output,cache_read}.tokens`
- 模型：`gen_ai.request.model`、`gen_ai.response.model`、`gen_ai.provider.name`、`gen_ai.response.service_tier`
- 参数：`gen_ai.request.max_tokens` / `.temperature` / `.stream` / `.choice.count`
- 结果：`gen_ai.response.finish_reasons`、`error.type`

**`gen_ai.operation.name` 枚举** ✅ 里有专为此场景准备的：`plan`、`invoke_agent`、`invoke_workflow`、`invoke_runner`、`execute_tool`、`chat`、`embeddings`、`retrieval`

> 规范专门警告：**不要跨所有 span 直接 sum `gen_ai.usage.*`**，同一批 token 会同时出现在 agent span 和 inference span（双重计数）。必须按 `gen_ai.operation.name` 过滤。

### 3.2 LiteLLM（成本换算层）✅
`token_counter(model, messages)` · `cost_per_token(model, prompt, completion)` · `completion_cost(response)` · `model_cost`（`input_cost_per_token`/`output_cost_per_token`/`max_tokens`） · `register_model` · `_hidden_params["response_cost"]`
价格表：https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json

### 3.3 Langfuse（数据模型）✅
- 每条 generation/embedding 两个并行结构：`usage_details`（按 usage type 记单位数）、`cost_details`（按 usage type 记美元）
- 成本来源优先级：**ingested > inferred**
- 已**不再**从 input/output 文本反推 token 数 → 别指望它替你做估算
- 价格维护：随版本发布 + 每日审计 GitHub Action

### 3.4 Temporal 超时分类法（建议借为时间分解词汇）✅
https://docs.temporal.io/encyclopedia/detecting-activity-failures

| Temporal | 计量 | 映射到我们 |
|---|---|---|
| Schedule-To-Start | 入队 → worker 领取 | 排队/资源等待 |
| Start-To-Close | 单次 attempt 执行时长 | 单步 compute |
| Schedule-To-Close | 首次调度到最终 closed（含 retry） | 含重试的总墙钟 |
| Heartbeat | 执行中报活 | 长任务存活探测 |

> 天然把「排队等待」和「执行」分开 —— gate-bound vs compute-bound 区分的成熟先例。Temporal 明确**没有预估时长原语，只有静态 timeout**。

---

## 4. 空白分析

### 4.1 别人已做好，别重复造

| 能力 | 谁解决 | 我们怎么做 |
|---|---|---|
| token→美元换算、价格表维护 | LiteLLM `model_cost`、tokencost、Langfuse | 直接依赖 |
| 逐次调用 usage/latency 采集存储 | Langfuse、LangSmith、OTel GenAI semconv | 直接对齐 OTel 字段名，不自造 schema |
| agent 级步数/工具调用计数 | `gen_ai.invoke_agent.inference_calls` / `.tool_calls` | 直接读，不自己埋点 |
| 成本三分法 + 点数→token 桥接 | **ACEM 已完整提出** ✅ | 引用，创新点放别处 |
| 上下文退化与压缩必要性论证 | Chroma context rot、Anthropic | 引用即可 |
| 运行时压缩/关键路径优化 | Slipstream、Aggron、B-PASTE、TripleKV | **不做系统优化**，只用其数据 |

### 4.2 真空白

**(1) 分布估计与区间标定 —— 最大空白，且有反面证据**
ACEM 是点估计框架（系数空缺）。BAGEN 证明区间估计是正确形态但没人做好（覆盖率上限 47%），且它做的是 agent **自我估计**（r=0.35，过度乐观）。
→ 空白：**外部规划器侧的 P50/P80/P95 预测区间，并用覆盖率而非 MAPE 标定**。这个考核指标几乎现成、可量化、新颖。

**(2) 墙钟时间作为一等输出，含时间去向分解**
ACEM 完全不算时间。AgentDecarbonizer 估时长但只为调度、不分解。Slipstream/B-PASTE/TripleKV 在系统层优化延迟但不产出估算。
→ 空白：把「LLM 推理 / 工具等待 / 重试 / 上下文压缩 / 人工闸门」作为可加分解项，输出墙钟预算表。没人把这五项做成估算模型的输出结构。

**(3) compute-bound vs gate-bound 显式分类，并据此改变并行策略**
Temporal 有形似超时分类但无分类决策逻辑；B-PASTE 有「serial dependency 让模型 idle」观察但无分类器。
→ 空白：用 `inference_calls` vs `tool_calls` 比例 + `invoke_agent.duration` 分布，判定 compute-bound / tool-bound / gate-bound，给出不同并行化建议（compute-bound 该 fork；tool-bound 该 speculative 预取；gate-bound 该批量攒闸门）。

**(4) 以 agent 耗时为单位，而非人日**
METR 用人类时间**定义**任务长度（作为能力标尺），但没人用 agent 自身墙钟作为**排期单位**。ACEM 输入仍是 story point / FP / UCP —— 仍是人类工作量代理。
→ **真空白：不再经过人日中介的排期原语**。检索中完全没命中，最干净。METR 2026 那句「开发者一边等 agent 一边干别的活，没法报时间」正是这个空白的实证理由。

**(5) CPM / PERT 三点估算用在 agent DAG 上**
arXiv `abs:"critical path" AND abs:"LLM agents"`（9 条结果）✅ 全是系统/硬件/性能论文（KV cache、compaction、FPGA P&R、乱序核心），**没有一篇**把 CPM/PERT 用作 agent 任务耗时估算。项目管理三点估算 + 蒙特卡洛 + 关键路径，在 agent 排期上是空白。
→ 三点估算 (O/M/P) → Beta-PERT 天然产出 P50/P80/P95，正好接 (1)。

**(6) compaction 作为一等成本项的可参数化模型**
Anthropic/Langfuse 描述机制，Slipstream 量化其占关键路径比例，Aggron 指出重算开销。但**没人把它表达成「压缩频次 × 每次摘要成本」的可估算参数**。

### 4.3 风险判断
ACEM 与我们重叠约 60%。如果只做「token 成本估算」，就是在补论文的空缺常数 —— 价值不足以独立成 skill。差异化必须落在：**墙钟时间 + 三态分解 + 分布区间 + 覆盖率标定 + 以 agent 时间为排期单位**。这五项 ACEM 一个都没有。

---

## 5. 对设计的启示

### 5.1 模型必备要素

**输入层（放弃人日）**
- 任务 DAG：节点 = 步骤/子任务，边上不放时间，放**依赖类型**
- 每节点三类参数：
  - `n_steps`（预期推理-行动循环次数，可由 inference_calls/tool_calls 先验）
  - `ctx0`（初始上下文 token）+ `Δ`（每步净增 token）
  - `tool_mix`（工具调用占比与各工具延迟分布）
- 全局：并行度 `p`、闸门位置与每次闸门等待分布、重试策略

**token 层（二次项来源）**
- 第 i 步输入 ≈ `ctx0 + (i-1)·Δ`
- 累计输入 ≈ `n·ctx0 + Δ·n(n-1)/2` → 明确写出二次项
- 必须区分计费口径：`input` / `output` / `cache_read`（折扣）/ `cache_write`（更贵），对齐 OTel 字段
- 压缩建模：每 `k` 步触发，成本 = 当前上下文×摘要比例×输入单价 + 摘要输出×输出单价；触发后上下文重置但 Δ 继续增长
- 重试放大：`expected_attempts = 1/(1-p_fail)`；重试会**重放整个上下文**，所以 token 与时间都是放大器而非加法项

**时间层（墙钟 = 关键路径）**
```
wall_clock = Σ_{critical path} ( t_llm(step) + t_tool(step) )
           + t_compaction_total
           + t_gate_wait_total
           + t_retry_overhead
```
- `t_llm` = TTFT + `time_per_output_token × output_tokens`
- `t_tool` 用分布不用常数（参考 TripleKV tool-aware latency predictor）
- 并行度 `p` 只压缩关键路径，**同时线性放大 token** —— 这个 trade-off 必须显式输出
- **METR 结构性提醒**：agent 跑时人类会去干别的活，所以「日历时间」「agent 墙钟」「人类在环时间」是三个不同的量，输出要分开

**输出层**
- 每任务：P50/P80/P95 墙钟、P50/P80/P95 token（input/output/billable）、成本
- 时间去向条形：LLM 推理 % / 工具等待 % / 重试 % / 压缩 % / 人工闸门 %
- 任务类型标签：`compute-bound` / `tool-bound` / `gate-bound` + 对应建议
- 区间覆盖率自评：有历史则报告名义区间 vs 实测覆盖率

### 5.2 必须避开的坑

| 坑 | 证据 | 应对 |
|---|---|---|
| 把 METR time horizon 当耗时预测 | 它是 50% 成功率能力阈值 | 只做「是否在能力范围内」前置检查 |
| 信任人类/agent 自报耗时 | METR 实测慢 19% 但自认快 20%；BAGEN r=0.35 | **只从 trace 采集** |
| 让 agent 自己估预算 | BAGEN 覆盖率上限 47% | 估计放**外部规划器** |
| 跨 span 直接 sum token | OTel 警告双重计数 | 按 `gen_ai.operation.name` 过滤 |
| 用 operation-level token histogram 算总量 | OTel：那两个直方图只用于 p95/p99 | 总量用 `usage.*` counter |
| 把压缩当免费 | Aggron 争抢算力；Slipstream 异步化省 39.7% | 压缩独立时间与 token 预算 |
| 用静态 timeout 当估算 | Temporal 只有静态超时；OTel 无估算字段 | 自建估算层 |
| 点估计当交付 | ACEM 系数全空、无分布 | 交付区间，用覆盖率考核 |
| 忽略并行对 token 的放大 | Robo-Reporters 多 agent 耗时 2× | `p` 输出必须同时给墙钟降多少/token 涨多少 |
| 假设重试是加法 | 重试重放完整上下文 | 用放大器 `1/(1-p_fail)` |

### 5.3 建议的标定方法论
1. **先验**：延迟参数用 OTel 桶边界作分位先验；token 参数用 `ctx0/Δ` 行业常识区间
2. **三点估算**：每节点给 (O, M, P) → Beta-PERT → 蒙特卡洛到 DAG 关键路径 → P50/P80/P95
3. **在线更新**：每条真实 trace（inference_calls、tool_calls、duration、usage.*）更新一次参数后验
4. **自评**：报告「名义 80% 区间」的实测覆盖率，作为模型健康度指标

---

## 6. 标定数据源

| 数据源 | 链接 | 有什么 | 难度 |
|---|---|---|---|
| 自跑基线 + OTel 埋点 | OTel GenAI semconv | inference_calls、tool_calls、duration、usage.*、ttft | ★☆☆ **最推荐**：20–50 代表性任务 × 3 次重复即可拟合四组参数 |
| METR 公开数据集 | 见上 | 逐任务人类实测耗时，含 issue 类型与难度 | ★☆☆ 人类侧基线 |
| Langfuse / LangSmith trace | langfuse docs ✅ | usage_details、cost_details、observation 时长 | ★★☆ 需已有部署 |
| LiteLLM 价格表 | model_prices_and_context_window.json ✅ | 每模型 input/output/cache 单价 | ★☆☆ 价格真值 |
| BAGEN rollout-replay | https://ragen-ai.github.io/bagen/ ⚠️ | 预算区间评分方法与失败轨迹 | ★★☆ 区间评测框架 |
| Robo-Reporters 架构×耗时 | arXiv:2607.10736 ✅ | 4 架构 200 实验 | ★★☆ p 与协调开销先验 |

**最快落地路径**：用 OTel 字段名在自家 agent 埋点 → 跑 20–50 个代表性任务基线 → 拟合 `ctx0`、`Δ`、`t_llm`、`t_tool` 四组分布 → 用 METR 数据集做人类侧交叉验证 → 输出区间并用覆盖率自评。

---

## 附：证据完整性

- **实际打开确认 ✅**：arXiv 2503.14499、2507.09089、METR 两篇 2026 blog、arXiv 2407.01502、2412.18547、2608.02582、2606.00198、2608.20566、2607.10736、2604.16469、2605.08580、2611.25112、2611.26435、2506.01900；OTel GenAI semconv metrics/token-metrics/client-invoke-agent 三份 raw md；LiteLLM token_usage 文档；Langfuse cost 文档；Temporal detecting-activity-failures；Chroma context-rot；Anthropic context engineering
- **未逐页确认 ⚠️**：tokencost API 细节、LangSmith 成本字段、BAGEN project page、「LLM 估算人类 story point」文献方向
- **打开失败 ❌**：Arize Phoenix cost-tracking（404）
- **D 方向诚实声明**：只直接验证了 Temporal。LangGraph/CrewAI/AutoGen/Prefect/Dagster/Airflow 官方文档在本环境被 JS 渲染/反爬阻断。从 OTel 规范「完全无估算字段」可间接推断编排生态只有 timeout/retry/limit 静态原语，但这属推断，若写进对外材料需逐个核实 `max_execution_time`、`recursion_limit`、`execution_timeout` 参数名。
