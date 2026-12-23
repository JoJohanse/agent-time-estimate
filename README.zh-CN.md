[English](README.md) | **简体中文**

# agent-time-estimate

**以 agent 耗时（而非人日）为单位的排期与 token 成本估算器。**

给 AI 编程 agent 做任务规划时，大家还在用人日：这个功能 3 人天、那个重构 5 人天。
但 agent 的时间不是花在「思考速度」上——它被**工具调用延迟、失败重试、上下文膨胀、等待人类审批**吃掉。
而且 token 消耗对步数近似平方增长（第 N 步的输入包含前 N-1 步的完整历史），人日模型根本无法表达这一项。

这个工具把任务分解成可数的基数（几个文件、几个缺陷、几份文档），
输出**墙钟时间的 P50/P80/P95 区间**、**token 消耗**、**成本**、以及**时间去向分解**。

状态：**S0–S2 已实现并通过评审**（单节点 + DAG 调度 + 闸门）。
参数标定（S3）、覆盖率回测（S4）、文档（S5）尚未完成，因此当前所有输出都标 `confidence: LOW`。

---

## 为什么不用人日

| 维度 | 人日模型 | agent 实际 |
|---|---|---|
| 时间构成 | 产出速率恒定 | 工具延迟 + 重试 + 压缩 + 等人 |
| token | 不存在 | ≈ `n·ctx₀ + Δ·n(n−1)/2`（压缩后转线性） |
| 并行 | 加人 | 压墙钟，但 token 线性上升 |
| 失败 | 质量风险 | 重放整个上下文，是**放大器** `1/(1−p·k)` 而非加法 |
| 人的时间 | 就是工作时间 | 与 agent 墙钟**脱钩**（等 agent 时人去干别的了） |

最后一条有实证：METR 2026 的实验里，开发者被要求报告使用 agent 时的任务耗时，
结果发现很难报——因为他们一边等 agent 一边去做别的任务了。

## 定位

同领域已有一篇论文提出过框架：**ACEM**（arXiv:2608.02582），把 agentic 成本拆成
LLM token / HITL / infrastructure 三分法，并给出重试因子与上下文因子。
但它自述「系数全部留空待实证」——没有实现、没有分布估计、**没有墙钟时间维度**。

所以这个项目的定位不是「第一个提出概念」，而是：

1. **墙钟时间作为一等输出**，含时间去向分解
2. **分布区间**（P50/P80/P95）而非点估计，用**区间覆盖率**而非 MAPE 考核
3. **三态分类**（`llm-bound` / `tool-bound` / `gate-bound`）并据此给不同并行策略
4. **以 agent 时间为排期原语**，不经过人日中介

## 快速开始

无需安装，只依赖 Python 3 标准库。

```bash
# 估算一个 6 文件的实现任务 + 3 次测试运行
./run.sh estimate --task implement:6 --task test-run:3

# 带人工审批闸门（async = 人等约 4 小时，overnight = 隔夜）
./run.sh estimate --task implement:6 --gate-mode async --gate-count 2

# JSON 输出（给下游消费）
./run.sh estimate --task debug:20 --format json

# 用 plan 文件描述 DAG（相对路径自动解析）
./run.sh estimate --plan examples/plan.json

# 多 worker 并行
./run.sh estimate --plan examples/plan.json --max-workers 4

# 自检
./run.sh --selftest
```

`size` 支持三点估算：`--task explore:1,3,8`（o,m,p），点估计取众数，MC 按三角分布采样。

Windows 用 `run.cmd`，参数相同。

> **不要直接调用裸 `python`。**
> 在 Windows 上它可能解析到 WindowsApps 存根：返回 rc=49、零字节输出，
> 而且经管道（`| head`、`| wc`）会伪装成成功。`run.sh` / `run.cmd` 会按候选列表
> 逐个验证解释器（rc==0 + stdout 非空 + magic token），失败则大声报错。

## 输出长什么样

```
[2] 总工作量与墙钟（分别报告，不得相加成 100%）
  总工作量 total work : 约 5–8 小时   (P10–P95)
  agent 墙钟          : 约 2–20 小时   (P10–P95)

[3] 三时钟（agent / gate / elapsed）+ 人工注意力
  agent 时钟      : 约 2–20 小时
  gate 等待       : 约 2–10 小时
  calendar elapsed: 约 4–20 小时
  人工注意力      : 约 20 分钟

[4] 去向（关键链分解）
  llm 主导        : 25%
  tool 延迟       : 75%
  协调            : 0%
  闸门            : 0%

[5] token 与成本区间
  input token     : 约 8 M–70 M token   (P10–P95)
  output token    : 约 100 k–900 k token
  成本            : 约 $10–$90
```

三个时间量是分开的：`agent 墙钟`（机器在跑）、`gate 等待`（人在审批）、
`calendar elapsed`（日历时间）。强行相加或混用是这类工具最常见的错误。

## 目录结构

```
PLAN.md                 工程规格书（v2.2，含 V1–V25 修订记录）
RESEARCH.md             前期调研：竞品、论文、可复用基础设施
EVAL-1.md / EVAL-2.md   两轮独立评审报告（含被驳回的错误判断）

fixtures/               评审基线：16 个黄金算例 + 3 个拒绝用例 + 默认参数表
.verify/                参考实现（用于交叉验证产品代码，不参与运行）

skills/agent-time-estimate/
├── run.sh / run.cmd    启动器（解释器守卫）
├── scripts/
│   ├── agent_estimate/ 产品代码
│   │   ├── loader.py   SI 单位、schema 白名单、三层参数合并、校验
│   │   ├── model.py    步数、分段、token、时间、成本
│   │   ├── schedule.py Kahn 拓扑、list schedule、关键链、协调判定
│   │   ├── sampling.py PERT / 三角 / logit-pf / 蒙特卡洛
│   │   ├── render.py   文本与 JSON 输出、LOW 置信粗化
│   │   └── cli.py      装配与退出码
│   ├── publish_params.py  defaults.json → params/*.json（唯一写者）
│   └── selftest.py
├── params/             11 类工作参数、模型档、价格表（由 defaults 发布）
└── tests/              88 个测试 / 1914 个断言
```

## 模型要点

完整推导见 `PLAN.md` §3，这里只列三条最容易搞错的：

**1. token 的二次项与压缩后的线性化**

```
未压缩：  Ti = n·ctx₀ + Δ·n(n−1)/2       ← 对步数二次
压缩后：  每 L 步重置上下文               ← 退化为线性
```
`L` 由 `(W − ctx₀)/Δ` 决定，`W` 是有效上下文窗口。压缩本身也是成本项
（Slipstream 实测它在关键路径上，异步化能省 39.7% 端到端延迟）。

**2. 重试是放大器，不是加法**

```
n_exec = n_nominal / (1 − p·k)     p = 每步失败概率，k = 每次失败重做的步数
```
重试重放的是完整上下文，所以时间和 token 都被放大。`p·k ≥ 1` 时期望发散——
这不是数值问题，是这个任务本身需要拆分或加人工闸门。

**3. 并行压墙钟但抬 token**

```
Ti_parallel = Ti_serial + (branches−1)·ctx_shared + (branches−1)·messages·d_msg
```
`branches` 取 `min(max_workers, 最大反链)`。用最大反链而不是拓扑层宽，是因为
同时执行的节点两两之间不可能有依赖路径，所以并发集必然是反链（Dilworth）——
层宽只是反链的**下界**，把它当上界会低估。

## 它算不准的地方

这工具不是预言机，以下几点是它的诚实边界：

- **冷启动参数是工程先验，不是实测。** 所有 `provenance` 为 `engineering_prior` /
  `conservative_prior` 的数值都需要用真实 trace 替换（S3 的活）。
- **区间宽度下限由系统风险主导。** `σ_sys = 0.70` 意味着即使 100 个节点，
  区间也不会收敛到很窄——因为你可能理解错了需求。这是有意为之，不是 CLT 失效。
- **探索型任务的 size 在规划期常常不可知。** 方案 `R1` 在这种情况下只给
  `INCONCLUSIVE` 标签，不假装能算。
- **它不做运行时优化。** 延迟优化是 Slipstream / B-PASTE / TripleKV 那些系统论文的事，
  这里只借用它们的实测数据。

## 参考

- ACEM: A Cost Estimation Model for Agentic Software Engineering — [arXiv:2608.02582](https://arxiv.org/abs/2608.02582)
- BAGEN: Are LLM Agents Budget-Aware? — [arXiv:2606.00198](https://arxiv.org/abs/2606.00198)
- Measuring AI Ability to Complete Long Software Tasks (METR) — [arXiv:2503.14499](https://arxiv.org/abs/2503.14499)
- Effective context engineering for AI agents (Anthropic) — [anthropic.com](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- OpenTelemetry GenAI semantic conventions — [GitHub](https://github.com/open-telemetry/semantic-conventions-genai)

## License

MITNC-1.0 (MIT + NO CLAUDE) — see [LICENSE](LICENSE).
