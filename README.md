**English** | [简体中文](README.zh-CN.md)

# agent-time-estimate

**A scheduler and token-cost estimator that uses agent hours (not person-days) as its unit.**

When planning tasks for AI coding agents, people still use person-days: this feature is 3 person-days, that refactor is 5 person-days.
But an agent's time is not spent on "thinking speed" — it is eaten by **tool-call latency, failed retries, context growth, and waiting for human approval**.
And token consumption grows approximately quadratically with the number of steps (the input at step N contains the full history of the previous N-1 steps), a term a person-day model simply cannot express.

This tool decomposes a task into countable units (how many files, how many defects, how many documents),
and outputs the **P50/P80/P95 interval for wall-clock time**, **token consumption**, **cost**, and a **breakdown of where the time goes**.

Status: **S0–S2 implemented and reviewed** (single node + DAG scheduling + gates).
Parameter calibration (S3), coverage backtesting (S4), and documentation (S5) are not yet complete, so all current output is tagged `confidence: LOW`.

---

## Why not person-days

| Dimension | Person-day model | Actual agent behavior |
|---|---|---|
| Time composition | Constant output rate | Tool latency + retries + compaction + waiting on humans |
| Token | Does not exist | ≈ `n·ctx₀ + Δ·n(n−1)/2` (becomes linear after compaction) |
| Parallelism | Add people | Compresses wall clock, but token rises linearly |
| Failure | Quality risk | Replays the whole context; it is an **amplifier** `1/(1−p·k)`, not an addition |
| Human time | Is the working time | **Decoupled** from the agent wall clock (the human goes off to do something else while waiting) |

The last point has empirical support: in METR's 2026 experiment, developers were asked to report task duration when using an agent,
and it turned out to be hard to report — because they went off to do other tasks while waiting for the agent.

## Positioning

A paper in the same field has already proposed a framework: **ACEM** (arXiv:2608.02582), which splits agentic cost into
a three-way breakdown of LLM token / HITL / infrastructure, and gives a retry factor and a context factor.
But it states that "all coefficients are left blank pending empirical data" — no implementation, no distribution estimates, and **no wall-clock time dimension**.

So this project does not position itself as "the first to propose the concept", but rather as:

1. **Wall-clock time as a first-class output**, including a breakdown of where the time goes
2. **Distribution intervals** (P50/P80/P95) instead of point estimates, graded by **interval coverage** rather than MAPE
3. **Three-state classification** (`llm-bound` / `tool-bound` / `gate-bound`) with a different parallelism strategy for each
4. **Agent time as the scheduling primitive**, with no person-day intermediary

## Quick start

No installation needed; it only depends on the Python 3 standard library.

```bash
# Estimate a 6-file implementation task + 3 test runs
./run.sh estimate --task implement:6 --task test-run:3

# With human approval gates (async = roughly 4 hours waiting on a human, overnight = overnight)
./run.sh estimate --task implement:6 --gate-mode async --gate-count 2

# JSON output (for downstream consumption)
./run.sh estimate --task debug:20 --format json

# Describe the DAG with a plan file (relative paths are resolved automatically)
./run.sh estimate --plan examples/plan.json

# Multiple parallel workers
./run.sh estimate --plan examples/plan.json --max-workers 4

# Self-test
./run.sh --selftest
```

`size` supports three-point estimation: `--task explore:1,3,8` (o,m,p); the point estimate takes the mode, and MC samples from a triangular distribution.

On Windows use `run.cmd`, with the same arguments.

> **Do not call bare `python` directly.**
> On Windows it may resolve to the WindowsApps stub: returns rc=49 with zero-byte output,
> and through a pipe (`| head`, `| wc`) it masquerades as success. `run.sh` / `run.cmd` validate
> each interpreter against a candidate list (rc==0 + non-empty stdout + magic token) and fail loudly otherwise.

## What the output looks like

The console sample below is kept verbatim because it is the program's real output (its labels are in Chinese):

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

The three time quantities are separate: `agent wall clock` (the machine is running), `gate wait` (humans are approving),
`calendar elapsed` (calendar time). Adding them together or conflating them is the most common mistake in this kind of tool.

## Directory layout

```
PLAN.md                 Engineering spec (v2.2, including the V1–V25 revision log)
RESEARCH.md             Prior research: competitors, papers, reusable infrastructure
EVAL-1.md / EVAL-2.md   Two independent review reports (including rejected judgments)

fixtures/               Review baseline: 16 golden cases + 3 rejection cases + default parameter table
.verify/                Reference implementation (used to cross-check the product code, not used at runtime)

skills/agent-time-estimate/
├── run.sh / run.cmd    Launcher (interpreter guard)
├── scripts/
│   ├── agent_estimate/ Product code
│   │   ├── loader.py   SI units, schema whitelist, three-layer parameter merge, validation
│   │   ├── model.py    Steps, segments, token, time, cost
│   │   ├── schedule.py Kahn topological order, list schedule, critical chain, coordination decision
│   │   ├── sampling.py PERT / triangular / logit-pf / Monte Carlo
│   │   ├── render.py   Text and JSON output, LOW-confidence coarsening
│   │   └── cli.py      Wiring and exit codes
│   ├── publish_params.py  defaults.json → params/*.json (the only writer)
│   └── selftest.py
├── params/             11 work-type parameter sets, model tiers, price table (published from defaults)
└── tests/              88 tests / 1914 assertions
```

## Model essentials

The full derivation is in `PLAN.md` §3; here are just the three easiest things to get wrong:

**1. The quadratic token term, and its linearization after compaction**

```
Uncompacted:  Ti = n·ctx₀ + Δ·n(n−1)/2       ← quadratic in the number of steps
Compacted:    context is reset every L steps  ← degrades to linear
```
`L` is determined by `(W − ctx₀)/Δ`, where `W` is the effective context window. Compaction is itself a cost item
(Slipstream's measurements put it on the critical path; making it asynchronous saves 39.7% of end-to-end latency).

**2. Retries are an amplifier, not an addition**

```
n_exec = n_nominal / (1 − p·k)     p = per-step failure probability, k = steps redone per failure
```
A retry replays the full context, so both time and token are amplified. When `p·k ≥ 1` the expectation diverges —
this is not a numerical problem; the task itself needs to be split or given a human gate.

**3. Parallelism compresses wall clock but raises token**

```
Ti_parallel = Ti_serial + (branches−1)·ctx_shared + (branches−1)·messages·d_msg
```
`branches` is `min(max_workers, maximum antichain)`. The maximum antichain is used rather than the topological level width because
two nodes executing at the same time cannot have a dependency path between them, so the concurrent set must be an antichain (Dilworth) —
level width is only a **lower bound** on the antichain, and treating it as an upper bound underestimates.

## Where it is inaccurate

This tool is not an oracle; the following are its honest limits:

- **Cold-start parameters are engineering priors, not measurements.** Every value whose `provenance` is `engineering_prior` /
  `conservative_prior` needs to be replaced with real traces (that is the S3 work).
- **The lower bound on interval width is dominated by system risk.** `σ_sys = 0.70` means that even with 100 nodes
  the interval will not converge to anything narrow — because you may have misunderstood the requirements. This is deliberate, not a failure of the CLT.
- **The size of exploratory tasks is often unknown at planning time.** In that case option `R1` only returns
  the `INCONCLUSIVE` label instead of pretending it can compute.
- **It does not do runtime optimization.** Latency optimization is the business of systems papers like Slipstream / B-PASTE / TripleKV;
  this project only borrows their measured data.

## References

- ACEM: A Cost Estimation Model for Agentic Software Engineering — [arXiv:2608.02582](https://arxiv.org/abs/2608.02582)
- BAGEN: Are LLM Agents Budget-Aware? — [arXiv:2606.00198](https://arxiv.org/abs/2606.00198)
- Measuring AI Ability to Complete Long Software Tasks (METR) — [arXiv:2503.14499](https://arxiv.org/abs/2503.14499)
- Effective context engineering for AI agents (Anthropic) — [anthropic.com](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- OpenTelemetry GenAI semantic conventions — [GitHub](https://github.com/open-telemetry/semantic-conventions-genai)

## License

MITNC-1.0 (MIT + NO CLAUDE) — see [LICENSE](LICENSE).
