---
name: agent-time-estimate
description: 估算 agent 任务的耗时、token 与成本，给出排期区间（P50/P80/P95）。用户问「这个功能 agent 要跑多久 / 要烧多少 token / 多少钱 / 串行还是并行 / 怎么排期」，或需要评估 AI agent 实现某个需求的工作量、写开发排期、做成本预算时使用。不用于人日或人力工时估算，也不用于已经跑完的任务的事后统计。
allowed-tools: Bash
---

# agent-time-estimate

以 **agent 墙钟时间**（不是人日）为单位的排期与 token/成本估算器。纯标准库 Python，无需安装。

单次调用耗时：核心计算约 **0.25–0.3 秒**；经 `run.sh` 约 **1 秒**（Windows/Git Bash 上多一层 MSYS 进程创建开销，不是逻辑耗时）。按 1 秒做超时预算就不会误判。

## 何时用

- 「实现这个功能 agent 要跑多久」「这个计划几天能排完」
- token 预算、美元成本区间
- 串行 vs 并行的墙钟收益对比
- 多任务 + 依赖 + 人工审批闸门的 DAG 时间线

## 何时**不**用

- 人日 / 人力工时（工具只额外输出 `T_human` 供参考，主输出不是人日）
- 已经采到真实 trace 的事后统计（那是标定/覆盖率，不是估算）
- 单条命令延迟、模型能力基准

## 调用

```bash
bash "${CLAUDE_SKILL_DIR}/run.sh" estimate --task implement:6 --task test-run:3
bash "${CLAUDE_SKILL_DIR}/run.sh" estimate --plan plan.json --format json
bash "${CLAUDE_SKILL_DIR}/run.sh" params        # 打印生效参数与参数层
bash "${CLAUDE_SKILL_DIR}/run.sh" --doctor      # 打印解析出的 pack / 解释器（排查用）
```

**如果 `${CLAUDE_SKILL_DIR}` 没有被展开**（老版本或非 skill 上下文里它是空串，命令会退化成
`bash "/run.sh"` 直接失败），改用项目内相对路径，下面这行在任何情况下都成立：

```bash
bash .claude/skills/agent-time-estimate/run.sh estimate --task implement:6 --task test-run:3
```

先试变量版；报 `No such file or directory: /run.sh` 就是没展开，直接换相对路径版，不要去找环境问题。

路径一律用 `${CLAUDE_SKILL_DIR}`，**不要** `cd` 进 skill 目录再调（会打断调用者的相对路径）。

关键参数：`--task TYPE:SIZE`（可重复；SIZE 可写 `6` 或三点 `1,3,8`）、`--plan FILE`、`--format text|json`、`--max-workers N`、`--gate-mode sync|async|overnight`、`--gate-count N`、`--samples N`（≥100）、`--seed N`、`--params FILE`（L2 标定参数）。

不要跑 `tests/`（11 秒，与估算无关）。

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

`size` 省略时用该类的三点先验（`o/m/p`），不要让用户猜时间。

## 读输出（四条硬规则）

1. **三个时钟不能相加**：`agent`（机器在跑）、`gate`（等人审批）、`calendar elapsed`（日历时间）。混加或互换是这类工具最常见的错误。
2. **P95 是区间，不是承诺**；当前参数全是先验，`confidence: LOW`，只能当量级用。
3. **`total_work` ≠ `agent_wall`**：多 worker 时总工作量是所有分支之和，墙钟被并行压缩，两者不能互相替代，也不相加成 100%。
4. **去向分解按关键链**，不是全节点求和；五项份额之和 == 100%（`llm_cp + tool_cp + coord_cp + queue_cp + gate_cp`）。工具重尾单独列（tool P95），不并入整体分位。

退出码：`0` 成功 / `2` 参数或环境 / `3` 输入非法 / `4` 发散（beta_exec ≥ 0.8，需拆分）/ `5` 漂移 / `6` 样本不足 / `7` 内部不变量 / `8` 输出超限。`json` 输出的 `status` 字段同样是 `AGENT_ESTIMATE_OK`。
