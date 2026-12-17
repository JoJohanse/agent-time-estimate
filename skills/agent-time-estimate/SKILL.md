---
name: agent-time-estimate
description: 估算 agent 任务的耗时、token 与成本，给出 P50/P80/P95 排期区间。用户问「这个功能 agent 要跑多久」「要烧多少 token」「多少钱」「成本预算」「串行还是并行」「怎么排期」，或要评估 AI agent 实现某需求的工作量、写开发排期时使用；支持多任务 DAG、依赖与人工审批闸门。不用于人日/人力工时估算，也不用于已完成任务的事后统计。
allowed-tools:
  - Bash
  - Read
  - Grep
---

# agent-time-estimate

以 **agent 墙钟时间**（不是人日）为单位的排期与 token/成本估算器。纯标准库 Python，无需安装。

**耗时口径**：核心计算约 0.25–0.3 秒；经 `run.sh` 约 **1 秒**（Windows/Git Bash 多一层 MSYS 进程创建开销，不是逻辑耗时）。**按 1 秒做超时预算**，别因为 1 秒没返回就判它挂了。不要跑 `tests/`（11 秒，与估算无关）。

## 怎么调用

Alma 的 cwd 不固定，**一律用 `$SK` 定位，不要 `cd` 进 skill 目录再调**（会打断调用者的相对路径）：

```bash
SK="$HOME/.config/alma/skills/agent-time-estimate"   # 装不上时换成仓库路径
SK="${SK:-/e/work/code/agent-time-estimate/skills/agent-time-estimate}"

# 1) 估单个/多个任务（最常用）
bash "$SK/run.sh" estimate --task implement:6 --task test-run:3

# 2) 带人工审批闸门 + 并行 worker
bash "$SK/run.sh" estimate --task implement:6 --task review:2 --gate-mode sync --gate-count 1 --max-workers 2

# 3) 机器可读输出（要拿数字给别的工具用时）
bash "$SK/run.sh" estimate --task implement:6 --format json

# 4) plan 文件（多任务 + 依赖 + DAG）
bash "$SK/run.sh" estimate --plan plan.json --format json

# 5) 看当前生效参数与标定层（排查用）
bash "$SK/run.sh" params
```

`run.sh` 自带解释器守卫（裸 `python` 是本机 WindowsApps 存根，rc=49 零字节），直接 `bash "$SK/run.sh"` 即可，不要自己找 python。关键参数：`--task TYPE:SIZE`（可重复；SIZE 写 `6` 或三点 `1,3,8`）、`--plan FILE`、`--format text|json`、`--max-workers N`、`--gate-mode sync|async|overnight`、`--gate-count N`、`--samples N`、`--seed N`、`--params FILE`。

## plan.json 形状

只认白名单字段，**任何时长/秒数/成本字段都会被拒**（rc=3）：

- 顶层：`schema_version`、`title`、`tasks`、`gates`、`parallelism`、`model`、`seed`
- task：`id`、`type`、`size`、`depends_on`（数组，引用已有 id）、`gate_after`（**闸门 id 字符串**，不是 `true`）、`note`
- gate：`id`、`mode`、`count`；`parallelism`：`max_workers`、`coordination_steps`

## 参数文件（params/，L1 先验，SI 单位：秒 / 单 token / USD）

`work_types.json` 11 类工作类型的单位与三点先验（`o/m/p`）；`models.json` 模型画像（缓存命中、重试率），**不含价格**；`prices.json` 价格唯一权威（USD / 1e6 tokens）；`local.example.json` 是 L2 标定模板，`calibrate` 生成的 `params/local.json` 不入库。

`--model` 默认是 `sonnet-2026`（回归基准档）；要 2026-12 最新价格请显式加 `--model sonnet-5-5`（或 `opus-5-5` / `haiku-5-5` / `gpt-6.3-astra` / `gpt-6.1-sol` / `gemini-4-carbon` / `gemini-4-neon` / `gemini-4-hydrogen` / `deepseek-flash` / `deepseek-v4-pro` / `grok-4.7` / `qwen4-max` / `kimi-k3.1-pro` / `glm-5.4` / `doubao-seed-2.2-turbo`）。价格快照 `snapshot_date`：2026-12-17。

⚠️ `haiku-5-5` / `gpt-6.3-astra` 有长上下文分级计价（分别 >100K、>272K token 涨价），本工具只按基础档计算。`--task haiku-5-5` 且 size≥20 时成本可能低估约 4 倍，astra size≥40 时低估约 1.5 倍。要保守预算请用 `sonnet-5-5`。

## 11 类工作类型与 size 单位

| type | size 单位 | 含义 |
|---|---|---|
| `explore` | files | 读多少个文件/模块 |
| `plan` | sections | 规格章节数 |
| `implement` | files | 写/改多少个文件 |
| `test-write` | cases | 测试用例数 |
| `test-run` | suites | 跑多少套测试 |
| `debug` | defects | 待定位的缺陷数 |
| `review` | PRs | 审多少个 PR |
| `refactor` | modules | 重构模块数 |
| `docs` | pages | 文档页数 |
| `migration` | scripts | 迁移脚本数 |
| `deploy` | releases | 发布次数 |

`size` 省略时用该类三点先验，**不要让用户猜时间**。

## 读输出：四条硬规则

1. **三个时钟不能相加**：`agent`（机器在跑）、`gate`（等人审批）、`calendar elapsed`（日历时间）。
2. **P95 是区间不是承诺**；参数全是先验，`confidence: LOW`，只当量级用。
3. **`total_work` ≠ `agent_wall`**：前者是所有分支工作量之和，后者被并行压缩，不能互相替代、也不相加成 100%。
4. **去向分解按关键链**，不是全节点求和；`llm_cp + tool_cp + coord_cp + queue_cp + gate_cp` 之和必须 == 100%。

## 不要用它做

**人日 / 人力工时**（只额外输出 `T_human` 供参考，主输出不是人日）；**已完成任务的事后统计**（那是 `calibrate` / `coverage` 的标定覆盖率，不是估算）；单条命令延迟、模型能力基准。

## 出错了怎么办

| 症状 | rc | 处理 |
|---|---|---|
| `all N candidate interpreter(s) failed` | 2 | 解释器问题，设 `AGENT_ESTIMATE_PYTHON=/path/to/python.exe` 重试，别自己另写 python 调用 |
| `unrecognized arguments` / 参数拼错 | 2 | 参数名照「关键参数」抄 |
| `出现未知字段` / `引用未知节点` / `引用未知闸门` | 3 | plan.json 白名单或引用问题，见 plan 形状 |
| `beta_exec >= 0.8` 发散 | 4 | 任务太大，拆成子任务分别估 |
| 样本不足 | 6 | 加 `--samples`（≥100） |

`json` 里 `status` 成功时恒为 `AGENT_ESTIMATE_OK`，用它判成功比只看 rc 稳。

## 维护

**仓库是唯一真相源**：`~/.config/alma/skills/agent-time-estimate` 是指向
`E:\work\code\agent-time-estimate\skills\agent-time-estimate` 的目录 junction（`mklink /J`），改仓库立即生效，**不要再复制第二份**。

- 重装：`cmd //c mklink /J "%USERPROFILE%\.config\alma\skills\agent-time-estimate" "E:\work\code\agent-time-estimate\skills\agent-time-estimate"`
- junction 不可用而被迫复制时，跑 `bash claude-code-skill/verify.sh`，或手工 `diff -r <仓库路径> <安装路径>` 必须为空。