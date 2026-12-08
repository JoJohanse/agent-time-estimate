# agent-estimate — 以 agent 耗时为单位的排期与 token 估算

> 规格书 v2.2 · 2026-12-08 · Planner
> 输入：`RESEARCH.md`、`EVAL-1.md`、`EVAL-2.md`、v1.0 `PLAN.md`
> 状态：✅ 已有证据或 fixture 支撑；⚠️ 已有先验但需 trace 替换；❓ 尚未被数据验证。
> 配套数据：`fixtures/defaults.json`、`fixtures/golden_cases.json`；参考实现（**待审草稿，不是规格的裁判**）：`.verify/check_golden.py`。

---

## 0. 修订记录

### 0.0 v2.2 对 EVAL-2 的修正（本轮）

EVAL-2 的裁决是「修掉 N1–N5 后可以进入 S1」。本轮修掉 N1–N5 与进入实现前清单第 6–10 项，**每一项都有一条可以直接重跑的命令**。下表的数字全部由 `/c/ProgramData/miniconda3/python.exe` 本机实测，不是从评审报告转抄；与评审预估不一致的地方在 V15 里写明。

| # | 位置 | 问题 | 修正 |
|---|---|---|---|
| V14 | `.verify/check_mc.py` 的 `tool_sample_s` | **N1**：`tl` 的 lognormal（median=`tl`、`σ=sqrt(2·ln th)`）均值**已经是** `tl·th`，代码又乘了一次 `th`，把均值抬成 `tl·th²`（实测 38,005 s / 点估计 15,477 s = 2.456 ≈ `th`=2.5） | 删掉多余的 `·th`：`tool_sample_s = n_exec·tl*·tc_w`；用 `regen_mc_fixture.py --write` 重生成 G10/G11（**未手改任何数字**）。`expected_tool_p95_s` 191,187 → **76,474.87**（21.2 h）；重生成后诊断量均值 15,742 s 与点估计 15,000 s 同量级（旧公式是 2.5×）。连带重算 §3.7.2 的论证数字（V15） |
| V15 | PLAN §3.7.2 | **N1 连带**：论证「`tl` 不进整体分位」用的「单节点 `T_work` P95/P50=7.1×」「`T_agent` 超过 20×、P95 近 5 天」都是在双乘公式下算的；`σ=sqrt(2·ln 2.5)` 写成 1.27（真值 **1.354**） | 用**一致写法**（`T_tool=n·tl*·tc_w`）在参考实现的同一随机流上重测（seed=42、N=10000、G10 输入）：`T_work` P95/P50=**5.87×**（P50 3.11 h / P95 18.28 h）、`T_agent` P95/P50=**7.01×**（P50 3.46 h / P95 24.24 h ≈ 1 天）。论证方向不变（宽度由设计目标 3.35× 抬到 ~7×），数字改真。`σ` 改 1.354。**注**：评审预估 5.26× / 9.3× / 2.3 天；本机按上口径实测 5.87× / 7.01× / 1.0 天，差异来自「`tl` 复活后 duration 怎么算」的写入口径（评审未附可复现片段）。这里采用能由 `.verify/` 一条命令重跑的口径 |
| V16 | `.verify/check_golden.py` | **N2（阻断级，尺子坏了）**：以 `__main__` 运行时，`check_mc`/`check_g04` 的 `from check_golden import …` 会**再执行一遍本模块**，`record()` 写进第二个 `results` 列表，而 `main()` 统计的是 `__main__` 那个——MC fixture 全坏仍打印 `13 PASS, 0 FAIL`、rc=0 | `if __name__ == "__main__": sys.modules["check_golden"] = sys.modules[__name__]`，全进程单实例；另加**记账守卫**：跑过的检查数与 `len(results)`/`len(reject_results)` 不一致就 `BOOKKEEPING ERROR` + rc=1。顺手补上 `expected_tool_p95_s` 与 `expected_pf_rejection_rate` 的断言（这两个 fixture 字段此前**从未被比较**，改坏它们不会让任何门变红）。另外 `--only` 的前缀匹配比较的是函数名（`CHECK_G01`）而不是 case id，所以 `--only G01` 恒跑 0 个检查并 rc=0——同一种「假绿」，一并修掉 |
| V17 | `.verify/check_mc.py` 的 `run_G11` | **N3**：`T_elapsed=(T_agent+T_gate)·factor` 与同段「`T_gate` 不乘 factor」自相矛盾；G11 的 `T_elapsed.P95=78,221` 比分项 P95 之和 51,587 还大 51%（gate 尾部被 lognormal 和 `σ_sys` 各打一次） | 取方案 **(a) gate 是外部日历时间**：`T_elapsed = T_agent·factor + T_gate`；代码 / §3.7.4 伪代码 / 正文三处统一。重生成后 P50 15,002、P95 50,604，**P95 50,604 ≤ `T_agent`P95+`T_gate`P95 = 51,587**；`check_G11` 另断言均值恒等式 `T_elapsed == T_agent + T_gate` |
| V18 | PLAN §3.8.2 | **N5**：V6 已把标签改成 `llm/tool/gate/coord-bound`，但 `r_struct` 矛盾检测器仍绑在**改名前那个 `compute` 类标签**上——该字符串永不再出现，检测器是死的 | 改 `label=llm-bound`（工具延迟复核只在 LLM 主导时才讲得通）。验收：`grep -rniE 'compute.?bound' PLAN.md` 无结果 |
| V19 | PLAN §2.2 / `defaults.json` | **N4**：`β_exec≥0.8 → exit 4` 与 `max_output_tokens` 超限 `exit 4` 撞码，违反 S5「退出码不复用」 | `max_output_tokens` 超限改用 **exit 8**（§2.2 表新增一行）；`defaults.json` 两处 provenance 同步；`run.sh`/`run.cmd` 的业务透传区间 3..7 → **3..8**；§9.3 补行。§2.2 末尾给出完整码表，8 个码一码一义 |
| V20 | `scripts/agent_estimate.py` | 清单第 6 项：v1 草稿仍在原位，与 §7 的 `scripts/agent_estimate/` 包**同名冲突**，且带 `--human-days` 等规格禁止的参数与旧 retention 公式 | 改名 `scripts/_legacy_draft_v1.py`（保留作历史证据，`_` 前缀且不在候选/目标里）；`run.sh`/`run.cmd`/§7 的默认目标改为 `scripts/agent_estimate/__main__.py`。现在 `./run.sh estimate …` → rc=2 `target script not found`（清单允许的两种验收结果之一），且不可能静默产出旧数据 |
| V21 | `fixtures/golden_cases.json` + `check_golden.py` | 清单第 7 项：16 个 case 全是正向；I9⑤ 的 `pf=0.79/0.81` 测试被删后没有替代，「期望非零退出码」这条路径**完全没有 fixture** | 新增顶层 `rejection_cases`（**不计入 G01–G16 的 SUMMARY**，单独一行 `REJECT`）：`R01_PF_K_BOUNDARY_EXIT4`（钉住 type=debug、k=2、r=0.60、pf=0.40 → β=0.800 → exit 4）、`R02_SIZE_ZERO_EXIT3`、`R03_UNKNOWN_FIELD_MEDIAN_S_EXIT3`。每条都带 `control`（撤掉坏参数必须 exit 0），防止「恒拒」假通过；判据由 `check_golden.py` 的 `validate_plan()` 最小实现 |
| V22 | PLAN §2.2 / §4.1 / §7 | 清单第 8 项：`tool_set` 在 schema 里，但 `tl/th` 实际按 `work_types` 给、`defaults.json` 没有 `tool_latency` 表、与类参数的合成规则未定义（I11 半截） | **二选一取删除**：从 §2.2 schema 删 `tool_set`、删 §2.2 的对应拒绝行、删 §7 的 `params/tool_latency.json`、§4.1 的 L3 改为 `model/gates`。理由：§4.1 已禁止 L3 覆盖 `tl/th`，per-task 的 `tool_set` 在合法性上**没有任何途径**影响时间；要保留它就得凭空编一张带 provenance 的工具延迟表。工具延迟的唯一来源是 11 类的 `work_types.tl/th`，标定走 L2 |
| V23 | PLAN §0.1 B3 / §3.7.3 | 清单第 9 项：§0.1 的 B3 写「已修」，但实测 P95/P50 在 n=1/10/100/1000 上是 3.180/3.292/3.238/3.180——**仍然是平的**（`σ_idio=0.15` 时 `/N_exec` 项对宽度贡献 <0.3%，数值上是空操作） | 文档改成不误导：**公式已拆分；默认 `σ_idio=0.15` 下 `/N_exec` 项对宽度的贡献 <0.3%，宽度下限由 `σ_sys` 主导（有意为之，不是 CLT 失效）**。§3.7.3 同步写明这条数值事实，并指出「要宽度随规模收敛就把 `σ_idio` 提到 ≥0.5」这个开关 |
| V24 | PLAN §6.2/§8 · `run.sh` · `run.cmd` · `defaults.json` | 清单第 10 项：C3 的测试钩子名长得像生产变量；`cache_read_time_ratio` 标 `conservative_prior` 但**时间越短越乐观**，名不副实 | 钩子改名 `AGENT_ESTIMATE_TEST_CANDIDATES`，非 `--selftest` 调用时若该变量非空则 stderr 打一行警告；`defaults.json` 两处 provenance 改 `engineering_prior` 并重写 reason（保留「必须用 trace 标定」） |

**验收命令（本轮实跑）**：

```bash
/c/ProgramData/miniconda3/python.exe .verify/check_golden.py --mc      # → SUMMARY 16 PASS / REJECT 3 PASS / rc=0
/c/ProgramData/miniconda3/python.exe .verify/regen_mc_fixture.py       # → 打印参考实现当前输出（与 fixture 逐位一致）
grep -rniE 'compute.?bound' PLAN.md                                    # → 无结果（N5）
grep -rn "tool_set\|tool_latency" PLAN.md .verify run.sh run.cmd         # → 仅 §7/§2.2 的删除说明与历史行
ls scripts/                                                            # → 无 agent_estimate.py
```

**没改代码、只登记或改口径的**：

1. `sigma_sys_cold` provenance 的「P95/P50 约 3.16」是设计**目标**而非数据，已在 `defaults.json` 的 reason 里注明（V24 一并改）。
2. G16 的 SE 数字偏保守 1.8×（实测 0.84%/1.79% vs 写 1.49%/3.21%），作为**门槛**无害，不改。
3. **`.verify/` 的地位**按 EVAL-2 C1 降级：它只证明「实现与规格一致」，不证明「规格正确」——N1 就是它自己算错、而它自己查不出来的例子。本文件里凡是引用 `.verify/` 的结论，都标了口径和重跑命令。
4. 评审的一条根因判断需要修正：**N2 的双导入只解释了一半**。`expected_tool_p95_s` / `expected_pf_rejection_rate` 这两个 fixture 字段在 `_compare_mc()` 里**根本没有被比较过**，所以即使没有双导入，把 G10 的 `tool_p95` 改坏也不会变红。本轮两处都修了；验收时我用「同时改坏 G10 的 `tool_p95` 与 G11 的 `T_elapsed.P95`」来一次证明两条路径都通。

### 0.0b v2.2 S2 收尾：实现倒逼的规格同步 + 一条 breaking change（V25）

S2（DAG、调度、闸门）实现完成、评测确认可进 S3 之后，只剩一处**规格落后于实现**：§3.8.1 的份额公式写于 §3.6.4 引入 `queue_cp` 之前，所以它还是四项，而实现按 §3.6.4 报第五项。这不是新增口径，是让 §3.8.1 追上 §3.6.4 已经定下的口径。

| # | 位置 | 问题 | 修正 |
|---|---|---|---|
| V25 | PLAN §3.8.1 | **S2 评审 N2 的残留**：份额公式仍是 `s_llm/s_tool/s_gate/s_coord` 四项，agent 内部分布只有 `llm/tool` 两项；但 §3.6.4 已明文引入 `queue_cp`、实现也已报第五项。`queue_cp>0` 时四项之和 <1（p=1 的 G04 只有 0.455，**55% 去向不明**），而「最大项 → 标签」与 `mixed(a/b)` 都建立在这套份额上——`dominant_share` 是残缺份额上的断言 | 份额公式加 `s_queue = queue_cp / T_elapsed`（五项之和 ≡1，与 §3.6.4 的恒等式一致）；agent 内部分布补 `coord`/`queue`（四项之和 ≡1，闸门不是 agent 内部时间）；命名表补 `queue-bound`；并写明 `dominant_share` 随 `label/shares/agent_shares` 一起输出（它是 `mixed` 与首位之间 margin 的唯一可见量）。**理由是时序**：§3.8.1 写于 §3.6.4 引入 `queue_cp` 之前，此处只补齐，不改任何公式的含义 |

**同一轮登记的一条 breaking change（S5）**：`depends_on` 含重复项（如 `["a","a"]`）从「静默接受」改为 **exit 3**。这是**不兼容变更**：历史 plan 里写了重复依赖的，过去 rc=0、现在 rc=3，排期结果不再产出。理由：重复项要么是笔误、要么表达了一个 DAG 里不存在的语义，静默去重会让报告的入度/关键链与 plan 写下来的东西不一致；显式拒绝才能让作者改对。实现侧仍保留结构层的去重（`Dag` 对程序化调用方把 `["a","a"]` 记作入度 1），`validate_plan()` 在入口处 exit 3。这条已补进拒绝用例表（`tests/test_reject.py` 的 §9.3 行，与 `test_schedule.py::S_S2_FIXES` 的回归断言）。

**验收命令（本轮实跑）**：

```bash
grep -c "s_queue" PLAN.md                                              # → 4（§3.8.1 五项份额）
grep -n "queue-bound" PLAN.md                                          # → §3.8.1 命名表（+ 本条 V25）
grep -n "V25" PLAN.md                                                  # → 仅 §0.0b 与 §3.8.1 的交叉引用
```

### 0.0a v2.1 自验修正（历史）

v2.0 收尾时连接中断，fixture 已落盘但未完成自验。本轮用 `.verify/check_golden.py` 从 `defaults.json` 独立复算全部 16 个 case，发现并修正以下问题。**每一条都是 fixture 或正文的真实错误，不是格式调整。**

| # | 位置 | 问题 | 判定 | 修正 |
|---|---|---|---|---|
| V1 | G03 `last_length` | 用了 `n_exec−L−K·Lp`，off-by-one；n=112 时给 0 而非 38 | fixture 错 | 改为 `(K−1)·Lp`；**根因是 I7 同类错误的残留**。全文复查：正文 §3.4.1 用「后续段 min(remaining, L')」叙述，无 `K·Lp` 字样，无需改 |
| V2 | G04 `coord_s` | `auth` 与 `tests` 同时启动却只给 `tests` 8 s | 规格缺口 | §3.6.2 补「执行区间重叠、与出列顺序无关」的两遍判定；两节点各付 8 s |
| V3 | G04 `critical_breakdown.coord_s` | 写 16（全节点求和），关键链上只有 `auth` | fixture 错 | 改 8；恒等式 `354.49+152.02+8+0+14400=14914.51=T_elapsed` 现在成立 |
| V4 | G04 `serial/parallel.To_total` | 写 30900；逐节点 1400+4500+13200+5400+2400=26900 | fixture 错 | 改 26900 |
| V5 | G04 `wall_gain` | 0.200909 与自身 `serial=643.838/parallel=514.508` 不自洽 | fixture 错 | 改 0.2008735773；§3.6.5 正文同步为 20.087% |
| V6 | G04 `classification` | fixture 写 `gate-bound`，正文 §3.8.1 未定义标签字符串 | 规格缺口 | §3.8.1 补命名表 `llm/tool/gate/coord-bound`、`mixed(a/b)` |
| V7 | G07 `beta_legacy` | 写 0.81（用了 `r`），与自身 `n_eff=80/(1−β)=173.9` 不自洽 | fixture 错 | 改 0.54（`pf·k·(1−r)`） |
| V8 | G08 `invalid_ratio` | 1.2346849 ≠ 1552/1257 | fixture 错 | 改 1.2346857597454257 |
| V9 | G14 `cached_full_price_seconds` | 写 31.25，漏了 75000 个折价 cache-read token；字段名语义反向 | fixture 错 | 改为 `cached_discounted_seconds=40.625`、`fresh_only_seconds=125`、`cache_saving_s=84.375` |
| V10 | G10/G11 全部分位 | 上一轮生成器已丢失，且消融实验证明其**未采样 `tl`**（关闭 `tl` 后 T_work P80/P50=1.180 vs fixture 1.179；全采样为 2.684），与 v2.0 §3.7.2「`tl` 对数正态」矛盾 | fixture + 规格双错 | 规格明确「`tl` 只进 `tool_p95`，不进整体分位」（§3.7.2 给出理由与数字）；§3.7.4 写成可复现的随机流规范；用 `.verify/check_mc.py` 重新生成 fixture，旧值备份于 `.verify/backup/` |
| V11 | G11 `T_work` | 写 491.5；点估计 659.8，合理 P50≈640 | fixture 错 | 随 V10 重新生成 |
| V12 | §3.7.4 伪代码 | `draw s_nom, d, pf, tl` 未说明随机流顺序、`pf` 重抽用哪个 z、`T_work/T_gate` 是否乘因子 | 规格缺口 | 重写为逐行随机流规范；明确 `pf` 重抽用独立 `z_pf`、`T_work/T_gate/T_human` 不乘因子 |
| V13 | B8 落地物 | v2.0 只描述了 `run.sh/run.cmd` 规格，文件不存在 | 交付缺失 | 新增 `run.sh`、`run.cmd`、`scripts/selftest.py`、`scripts/_probe.py`；Bash 工具实测 S0 七项通过（§8 S0 表）。`run.cmd` 踩到三个 cmd.exe 坑并写入 §6.2：非 ASCII 注释被切、`%~dp0` 尾反斜杠转义引号、`call :sub` 内多行 `if` 块误解析 |

**未掩盖的事实**：V10 意味着 v2.0 的 G10/G11 数字是在一个与规格不符的简化采样器下产生的。本轮没有试图逆向还原该采样器（已丢失，不可能逐位复现），而是把规格写精确、用参考实现重新生成。`sigma_sys_cold=0.70` 的 provenance「P95/P50 约 3.16」与新生成的 `T_agent P95/P50≈3.35` 一致，证明「`tl` 不进整体分位」是原设计意图而非事后合理化。

### 0.1 v2.0 对 EVAL-1 的处理状态（历史记录）

以下为 v2.0 对 EVAL-1 各项的处理；v2.1 在此基础上做了 §0.0 的自验修正。

| 项 | 状态 | 处理 |
|---|---|---|
| B1 | 已修 | 黄金值改为当前先验下的 fixture G01：`Ti=20,500,000 token`；断言 fixture，不手抄旧 17.49M。 |
| B2 | 已修 | 拆为 `β_exec=pf·k` 与净进度 retention；11 类先验全部满足 `β_exec<0.8`，debug 为 0.5。 |
| B3 | 已修（公式）/ ⚠️ 数值上是空操作（v2.2 据实改口） | 公式已拆分为 `σ_total²=σ_sys²+σ_idio²/n_exec`；**但在默认 `σ_idio=0.15` 下 `/N_exec` 项对宽度的贡献 <0.3%，宽度下限由 `σ_sys` 主导（有意为之，不是 CLT 失效）**。实测 P95/P50 在 `N_exec=1/10/100/1000` 上为 3.180/3.292/3.238/3.180，**基本是平的**——不要把它当「宽度会随规模收敛」的依据，详见 §3.7.3。 |
| B4 | 已修 | `pf` 在 logit 尺度扰动并在 `pf≤0.8/k` 处拒绝重抽；PERT 支撑保持有界；删除未定义的 `σ_i`。 |
| B5 | 已修 | 并行 token 只计共享前置上下文与消息；两侧都用分段模型；发布 `ctx_shared/d_msg/messages_per_branch`；示例换成真实分支 DAG。 |
| B6 | 已修 | 分别输出 total work 与 wall clock；去向按关键链分解，不要求总工作量之和等于墙钟。 |
| B7 | 已修 | `defaults.json` 发布两档模型、11 类全参数、三种闸门、active minutes 与 provenance。 |
| B8 | 已修 | 守卫移到 `run.sh/run.cmd`；显式解释器候选、rc/stdout/magic token 三断言；S0 由 Bash 工具直接验收。**v2.1 已落盘并实测 7/8 通过**（§8 S0 表；第 8 项 `c0="8k"→exit 3` 依赖 S1 loader）。 |
| I1 | 已修 | `M` 明确为众数；`α/β` 由众数位置计算，均值由 Beta 分布计算；删除错误的 `−1` 方差公式。 |
| I2 | 已修 | 删除层栅栏调度；统一为依赖就绪 + worker 最早空闲的 list schedule，`p=1` 时协调为 0。 |
| I3 | 已修 | 分位数只在样本层相加；输出补齐 token P50/P80/P95 与 cost P50/P80/P95。 |
| I4 | 已修 | 新增 `tc_w`，`r_struct=1/tc_w`；G04 给出非退化值。 |
| I5 | 已修 | 分类统一以 `T_elapsed` 为分母；另报 agent 内部分布。 |
| I6 | 已修 | 时间侧对 cache read 使用 `cache_read_time_ratio`；不再与成本侧矛盾。 |
| I7 | 已修 | `K=ceil(max(0,n_exec−L)/L')`；G03 覆盖边界。 |
| I8 | 已修 | 删除“压缩后仍 `∝n²`”；分段后只声明未压缩段二次、压缩后渐近线性。 |
| I9 | 已修 | 整数步下限、合法 `pf` fixture、trace 采集阶段、唯一覆盖率区间、R1 不再触发锐度失败。 |
| I10 | 已修 | 性能预算改为 G15 的 15 s；MC 标准误采用 G16 的评测口径，不再写 0.7%/1.6%。 |
| I11 | 已修 | 输入改为字段白名单；删除 `tool_override.median_s` 与 `custom`；工具由 `tool_set` 查实测延迟表。 |
| I12 | 已修 | 全局锚点拆成 time/token/rate 三锚；`pf` 不缩放。 |
| I13 | 已修 | 删除虚构“调研硬约束 6 约 0.1×”；附录 C 对齐 RESEARCH §5.2；Robo-Reporters 只支撑耗时协调；统一 11 类。 |
| I14 | 已修 | 加载边界强制 SI 单位；新增单位单元测试与 `k` 后缀拒绝。 |
| S1 | 采纳 | `size` 允许 `{o,m,p}`，按三角分布采样。 |
| S2 | 采纳 | 所有本文出现的算例均指向 G01–G16；历史草稿数字也提供 legacy fixture。 |
| S3 | 采纳 | 插入 S2.5 数据采集阶段；总工期由 9.5 天改为 14 天，代码拆模块。 |
| S4 | 采纳 | `prices.json` 是唯一价格权威；`models.json` 不保存价格。 |
| S5 | 采纳 | exit code 不复用；`size=0` 明确拒绝。 |
| S6 | 采纳 | LOW 置信只给粗化区间，不给单点值与任务级点估计。 |
| S7 | 采纳 | `T_gate` 统一为关键链上的闸门等待；总闸门工作量另报。 |
| S8 | 采纳 | 给出 `σ_sys(n_obs)` 的收敛公式。 |

### 0.2 骨架保留范围

保留 v1.0 的产品形态、三个入口、反人日四闸、文件职责边界与阶段顺序。§3 模型层、§8 实施、§9 验收和附录 B/C 已重写。v1.0 中所有无 fixture 的手算值均不再作为规范数字。

---

## 1. 产品定义

### 1.1 要造的东西

一个 Alma skill，由两部分组成：

1. `SKILL.md`：教 agent 拆分 DAG、选择类型、输入可数基数、识别闸门、读区间与触发重拆。
2. 确定性计算器：把 DAG 与可数基数变成 agent 墙钟、人工等待、日历时间、人类注意力、token 与成本区间。

核心分工不变：

> agent 擅长结构，不擅长尺寸。agent 只输入可数基数；时间与 token 由参数表与计算器推出。参数只从 trace 采集，不接受自报秒数。

### 1.2 交付边界

- 输出单位是 agent wall-clock、token 与 USD，不输出 person-days、speedup 或“比人快 N 倍”。
- 若必须给人日，只能由 `T_human/8h` 得到；不得由 `T_elapsed/8h` 得到。
- 冷启动输出是结构正确的粗估，不是可信预测。
- 本工具估“按当前计划执行需要多久”，不估“需求本身需要多久”。

### 1.3 与草稿错误的关系

v1.0 对草稿 F1/F2/F3/F4/F5/F9/F10 的机制判断仍成立，但当前规范只使用新的 fixture：

- F1：G07 复现草稿 `79,979,584.12 token`，当前 G01 为 `20,500,000 token`。
- F2：G08 复现 `300.3+956.7+295.0=1552.0 > 1257.0`。
- F9：G09 复现不足一步的探索；当前 G02 强制为 1 次完整调用。
- F5：不再声称区间随 DAG 自动收敛；见 §3.6。

---

## 2. 产品形态

### 2.1 三个入口

```bash
./run.sh estimate --plan plan.json
./run.sh estimate --task implement:6 --task test-run:3 --gate-mode async
./run.sh calibrate --obs traces.jsonl --out params/local.json
./run.sh coverage  --obs holdout.jsonl --params params/local.json
./run.sh params    [--params params/local.json]
./run.sh --selftest
```

前两条依赖 §7 的 `scripts/agent_estimate/` 包（S1 交付）。**在 S1 落地前它们返回 rc=2 `target script not found`**——这是明确失败，不是静默回落（v1 草稿已改名为 `scripts/_legacy_draft_v1.py`，见 V20）。`--selftest` 现在即可用。

`run.cmd` 提供同等 Windows 入口。**SKILL.md 禁止出现裸 `python` 命令。**

### 2.2 输入 schema（字段白名单）

```jsonc
{
  "schema_version": "2.0",
  "title": "optional",
  "tasks": [{
    "id": "auth-rework",
    "type": "implement",
    "size": 6,                    // 或 {"o":4,"m":6,"p":10}
    "depends_on": ["schema"],
    "gate_after": "review-1",
    "note": "为什么归这一类"
    // 注意：没有 tool_set。工具延迟只有一个来源——work_types[type] 的 tl/th（§4.1 不允许 L3 覆盖它）
  }],
  "gates": [{"id":"review-1","mode":"async","count":1}],
  "parallelism": {"max_workers":2,"coordination_steps":1},
  "model": "sonnet-2026",
  "seed": 42
}
```

每个对象只允许 schema 中列出的键。未知键、`custom`、任何秒数或时长字段直接 exit 3。

| 拒绝项 | exit | 原因 |
|---|---:|---|
| 未知字段、`custom`、时间/时长/成本字段 | 3 | 防止 agent 自报尺寸 |
| `size≤0`、数值 `size>1e4`、三点不满足 `0<o≤m≤p` | 3 | 基数无意义 |
| `depends_on` 成环或引用未知节点 | 3 | CPM 无定义 |
| `β_exec≥0.8` | 4 | 模型进入发散区 |
| 模型版本与 `local.json` 不一致 | 5 | 参数漂移 |
| 样本不足以计算覆盖率 | 6 | 拒绝伪造健康度 |
| 内部不变量失败 | 7 | 计算器自身错误 |
| 单次输出超过模型档 `max_output_tokens` | 8 | 输出上限超限；**与 4 分开**，不再复用 |

退出码不复用，8 个码一码一义：

| 码 | 含义 | 谁产出 |
|---:|---|---|
| 0 | 成功（stdout 含 `AGENT_ESTIMATE_OK`） | 产品 / `selftest.py` |
| 1 | 回归 fixture 不符 | 仅 `.verify/check_golden.py`，**不是产品退出码** |
| 2 | 环境守卫失败（无可用解释器 / 目标脚本失败 / 缺 magic token） | `run.sh`、`run.cmd` |
| 3 | 输入非法（schema、白名单、size、环） | 产品 |
| 4 | `β_exec≥0.8`，模型进入发散区 | 产品 |
| 5 | 模型/参数版本漂移 | 产品 |
| 6 | 样本不足，拒绝计算覆盖率 | 产品 |
| 7 | 内部不变量失败（含 `pf` 重抽超过 1000 次） | 产品 |
| 8 | 单次输出超过 `max_output_tokens` | 产品 |

`run.sh`/`run.cmd` 把 3–8 视为业务拒绝并原样透传。

### 2.3 可数基数

| type | unit |
|---|---|
| explore | files |
| plan | sections |
| implement | files |
| test-write | cases |
| test-run | suites |
| debug | defects |
| review | PRs |
| refactor | modules |
| docs | pages |
| migration | scripts |
| deploy | releases |

`size` 可为整数/小数，也可为 `{o,m,p}`。三点值按三角分布采样，不把规划期的不确定性藏在 `s_nom` 里。

### 2.4 输出形态

人读输出固定包含：

1. 生效模型、参数层、置信等级、样本量；
2. 总工作量与墙钟分开；
3. 三时钟：agent、gate、elapsed；另报 human attention；
4. 去向关键链分解；
5. token 的 P50/P80/P95 与 cost 的 P50/P80/P95；
6. 分类与建议；
7. 并行对照；
8. 风险与失效边界。

LOW 置信时：

- 不输出任务级点估计；
- 不输出三位有效数字的成本；
- 所有数值只显示量级与区间，例如 `约 1–3 小时`；
- 必须显示 `cold-start / not a commitment`。

JSON 输出必须包含 `status: "AGENT_ESTIMATE_OK"`，供启动器验证 stdout。

---

## 3. 估算模型

### 3.1 加载边界与单位

**规范单位**：

- token：单个 token，整数；
- 时间：秒；
- 价格：USD / 1e6 tokens；
- 概率与比例：无量纲；
- `k tokens` 只允许在渲染层出现。

加载器拒绝 `8k`、`200_000k` 等字符串，并拒绝 token 非整数。单元测试必须覆盖：

```text
c0=8000       -> 8000 tokens
c0="8k"       -> exit 3
W=200000      -> 200000 tokens
W="200k"      -> exit 3
```

### 3.2 参数表

完整值与 provenance 在 `fixtures/defaults.json`，包括：

- 两档模型，每档 15 项；
- 11 类，每类 `unit/s_nom/c0/d/o/tl/th/pf/k/r/tc_w/size_prior`；
- 三种闸门分布与 `active_minutes`；
- 并行参数、采样参数、能力闸门。

模型价格不存于 `models.json`。价格只读 `prices.json`，因此不存在两个价格源。

**11 类先验**：

| type | s_nom | c0 | d | o | tl | th | pf | k | r | tc_w | β_exec |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| explore | 0.5 | 8000 | 2000 | 700 | 2 | 1.6 | 0.05 | 1 | 0.70 | 1.0 | 0.05 |
| plan | 1.0 | 10000 | 3000 | 1500 | 1 | 1.2 | 0.08 | 1 | 0.65 | 0.7 | 0.08 |
| implement | 2.0 | 14000 | 3500 | 1100 | 5 | 1.8 | 0.15 | 2 | 0.50 | 1.2 | 0.30 |
| test-write | 0.8 | 12000 | 3000 | 900 | 5 | 1.8 | 0.10 | 1 | 0.55 | 0.9 | 0.10 |
| test-run | 1.0 | 12000 | 2000 | 300 | 90 | 2.2 | 0.30 | 1 | 0.20 | 2.0 | 0.30 |
| debug | 5.0 | 18000 | 5000 | 1300 | 20 | 2.5 | 0.25 | 2 | 0.60 | 1.5 | 0.50 |
| review | 2.0 | 15000 | 3000 | 800 | 3 | 1.5 | 0.08 | 1 | 0.60 | 1.0 | 0.08 |
| refactor | 3.0 | 16000 | 4000 | 1200 | 8 | 2.0 | 0.15 | 2 | 0.45 | 1.3 | 0.30 |
| docs | 1.0 | 10000 | 2500 | 1500 | 2 | 1.2 | 0.05 | 1 | 0.70 | 0.6 | 0.05 |
| migration | 3.0 | 16000 | 4000 | 1000 | 30 | 2.2 | 0.20 | 2 | 0.40 | 1.4 | 0.40 |
| deploy | 1.5 | 12000 | 2500 | 400 | 60 | 2.5 | 0.20 | 1 | 0.30 | 1.8 | 0.20 |

所有类都处于安全区。`r` 只用于净进度报告，绝不进入执行成本。

### 3.3 步数与重试

#### 3.3.1 执行步数

```text
β_exec = pf_w · k_w
n_nom  = s_nom_w · size
n_exec = ceil(n_nom / (1 − β_exec))
```

一次推理调用不可分割，所以向上取整。`n_exec` 下限为 1。

硬闸是 `β_exec<0.8`。它检查的是**执行分支过程**，不是 retention 打折后的数。

#### 3.3.2 retention 只进入净进度

```text
n_rework   = n_exec − n_nom
n_retained = r_w · n_rework
n_discarded= (1 − r_w) · n_rework
n_net      = n_nom + n_retained
```

`n_net` 是“累计进度（含失败尝试中保留下来的成果）”，不是 token/时间成本，也不得反向降低 `n_exec`。G01 中 debug/20 的 `n_exec=200`，而 `n_net=160` 只用于报告。

#### 3.3.3 两种标定模式

- 冷启动：`s_nom` 来自先验，必须乘 `1/(1−β_exec)`。
- 已标定：`s_eff` 是每交付单位的实测推理调用数，已含重试，不再乘放大器。

模式由参数文件的 `calibration_mode` 显式声明，禁止同时使用 `s_nom` 与 `s_eff`。

### 3.4 单步时间与压缩

#### 3.4.1 上下文分段

```text
L  = max(1, floor((W − c0_w) / d_w))
L' = max(1, floor((W − Sc) / d_w))
K  = ceil(max(0, n_exec − L) / L')
```

段 0 从 `c0` 开始，长度 `min(n_exec,L)`；后续段从 `Sc` 开始，长度 `min(remaining,L')`。不存在零长度幻影压缩。

**末段闭式**（实现者常用，但极易写错）：

```text
段数      = K + 1                                   (K=0 时只有段 0)
末段长度  = n_exec − L − (K − 1)·L'   当 K ≥ 1     # 是 (K−1)·L'，不是 K·L'
末段长度  = n_exec                     当 K = 0
不变量    : 1 ≤ 末段长度 ≤ L'
```

写成 `K·L'` 会在恰好填满边界时给 0（G03 的 n=112 即此例），进而产生零长度段。G03 同时用「逐段填满循环」与闭式两种算法互验。

#### 3.4.2 token

```text
seg_in(j) = len_j·start_j + d·len_j·(len_j−1)/2
Ti_normal = Σ seg_in(j)
Ti_compact= K·W
Ti_total  = Ti_normal + Ti_compact
To_total  = n_exec·o + K·cs
```

压缩后的上下文归零重涨。未压缩段 token 对 `n_exec` 二次增长；压缩后总体渐近线性，**全文不再使用 `Ti∝n_exec²`**。

#### 3.4.3 时间

对每个正常段输入 token：

```text
t_prefill_normal = Σ[(1−h) + h·cache_read_time_ratio]·seg_in(j) / Rp
t_prefill_compact= K·W / Rp          # 压缩读入按 miss
t_fixed          = n_exec·tn
t_decode         = To_total / Ro
T_llm            = t_prefill_normal + t_prefill_compact + t_fixed + t_decode
T_tool           = n_exec·tl·th·tc_w
T_cp             = K·(W/Rp + cs/Ro)  # T_llm 的子切片
T_work           = T_llm + T_tool
```

缓存命中物理上跳过 prefill，因此时间侧使用 `cache_read_time_ratio`，不再收 fresh 全价。G14 给出单位 million token 的对照。

`cache_read_time_ratio` 是模型档参数，不是 token 价；默认 0.10 是先验，需由 trace 标定。

### 3.5 四分类计费

```text
cacheable = Ti_normal
T_cr      = h·cacheable
T_cw      = wr·(cacheable − T_cr)
T_fresh   = Ti_total − T_cr − T_cw
```

不变量：`T_fresh+T_cr+T_cw==Ti_total`（相对误差 <1e-6）。

```text
billable_in_weighted = T_fresh + pcw·T_cw + pcr·T_cr
cost = billable_in_weighted·pi/1e6 + To_total·po/1e6
```

`billable_in_weighted` 是计价等权 token，不是物理 token 数，JSON 中必须这样命名。

`pcr=0.10` 的依据是 Anthropic 公开 cache-read 价格语义；**RESEARCH.md 没有“约 0.1× 价”这条硬约束**，本文不再这样引用。

### 3.6 调度、并行与分解

#### 3.6.1 资源约束 list schedule

统一算法：

1. Kahn 拓扑排序；剩余入度非零即 exit 3。
2. 就绪节点按“剩余最长依赖路径”降序，同序按输入顺序。
3. 节点开始时间 = `max(所有依赖完成, 最早空闲 worker)`。
4. 节点结束时间 = 开始 + `T_llm+T_tool+coord`。
5. 闸门作为完成后的资源无关等待，附加在关键链上。
6. `p=∞` 用无限 worker 的同一算法；`p=1` 等价于串行，且 `coord=0`。

删除层栅栏模型。G12 证明 `sum(max(level))` 与 CPM 不等价。

#### 3.6.2 协调开销

协调判定必须**与调度出列顺序无关**，否则同时启动的两个分支谁先出列决定谁付费，结果不确定。定义：

```text
第一遍：coord=0 跑一次 list schedule，得执行区间 E(v)=[start(v), start(v)+T_llm(v)+T_tool(v))
重叠：  v 与 v' 重叠 ⟺ v≠v' 且 start(v) < end_exec(v') 且 start(v') < end_exec(v)
coord(v) = coordination_steps · kc · t_coord_s   若 v 与任一其他节点重叠，否则 0
第二遍：带 coord 重跑同一 list schedule，得最终 start/finish
```

`coord` 加在节点末尾，不计入执行区间。`p=1` 时强制为 0。`kc` 与 `t_coord_s` 在 defaults 中给出；它们由 trace 标定，不由 agent 输入。G04 中 `auth` 与 `tests` 同时启动、互相重叠，**各付 8 s**；关键链 `repo→spec→auth→review` 上只有 `auth`，故 `coord_cp=8`。

Robo-Reporters 的 2× 是**耗时**证据，只支撑“协调不可忽略”，不支撑“并行必然放大 token”。

#### 3.6.3 墙钟与总工作量

```text
T_work_total = Σ_v (T_llm(v)+T_tool(v)+coord(v))
T_agent      = max_v finish(v)             # 不含闸门
T_gate       = 关键链闸门等待
T_elapsed    = T_agent + T_gate
T_human      = Σ_g count_g·active_minutes_g·60
```

分别输出：

- `total_work_s`：所有节点与协调工作量；
- `agent_wall_s`：资源约束后的墙钟；
- `worker_idle_s=max(0,p·T_agent−T_work_total)`；
- `parallel_overlap_s=max(0,T_work_total−T_agent)`。

后两者不得相加成 100%。

#### 3.6.4 去向分解口径

去向分解采用**关键链**，不是全节点求和：

```text
llm_cp + tool_cp + coord_cp + gate_cp == T_elapsed
```

若调度产生关键链上的 worker 等待，增加 `queue_cp`；恒等式仍成立。子切片：

- `T_cp ⊆ llm_cp`；
- `T_retry ⊆ llm_cp+tool_cp`；
- 不把子切片再加入合计。

G05 给出 `total_work=800 s`、`critical_path=400 s`、`gate=100 s`，因此墙钟 500 s；旧的全节点求和比是 1.6，不是 100%。

#### 3.6.5 并行 token

并行不重复装载子任务 `c0`，而重复装载共享前置上下文 `ctx_shared`，并增加协调消息：

```text
Ti_parallel = Ti_serial
            + (branches−1)·ctx_shared
            + (branches−1)·messages_per_branch·d_msg
```

默认值：

- `ctx_shared=12000 token`；
- `d_msg=1500 token`；
- `messages_per_branch=2`。

`branches` 来自真实 DAG 的并发分支组，不等于 `max_workers`。G04 的两分支 token 增量为 `15000 token`，token 成本 `+2.392%`，墙钟收益 `20.087%`；以 fixture 为准，不再写“+85%”。

### 3.7 分布与蒙特卡洛

#### 3.7.1 Beta-PERT

`M` 是**众数**，不是均值：

```text
α = 1 + λ·(M−O)/(P−O)
β = 1 + λ·(P−M)/(P−O)
λ = 4
mean = O + (P−O)·α/(α+β)
```

对 `O/M/P` 使用 M 位置后，`mean=(O+4M+P)/6`。G06 覆盖对称与左偏三点。

删除 `λ=(μ−O)(P−μ)/σ²−1`。该近似在强偏态下可能给出非法形状，不能作为规范。

#### 3.7.2 参数分布与定义域

| 参数 | 分布/处理 |
|---|---|
| `s_nom`、`d` | Beta-PERT；`O=0.8·M`、`P=1.2·M`，位置参数乘 `exp(σ_node·z_v)` |
| `tl` | 对数正态，median=`tl`，`σ=sqrt(2·ln(th))`；**只进入 `tool_p95` 诊断分位，不进入 `T_work/T_agent/T_elapsed` 的 MC 样本**（duration 用 median `tl`），原因见下 |
| `pf` | logit 正态扰动，`σ_node·z_v`；拒绝上尾 |
| `size` | 数值固定；三点值用三角分布 |
| `Rp/Ro/tn` | 固定；方差由模型档另行标定 |
| 闸门 | 对数正态，median/sigma 来自 defaults |

**`tl` 的对数正态参数化**：`median=tl`、`σ=sqrt(2·ln th)`。注意这条分布的**均值恰好是 `tl·th`**，正是点估计 `T_tool = n_exec·tl·th·tc_w` 用的那个均值；实现时**不要再乘一次 `th`**（v2.1 的 `check_mc.py` 犯过这个错，均值被抬成 `tl·th²`，见 V14）。`debug` 的 `th=2.5` 给出 `σ=sqrt(2·ln 2.5)=1.354`。

**为什么 `tl` 不进入整体分位**：`debug` 类 `T_tool` 占 `T_work` 的 75%（点估计 15,000/19,993），若 `tl` 进入 duration（一致写法 `T_tool=n_exec·tl*·tc_w`），参考实现实测（seed=42、N=10000、G10 输入）：单节点 `T_work` 的 `P95/P50` 达 **5.87×**（P50 3.11 h、P95 18.28 h），再叠加 `σ_sys=0.70` 后 `T_agent` 的 `P95/P50` 达 **7.01×**（P50 3.46 h、P95 24.24 h ≈ 1 天）。而 `defaults.json` 的 `sigma_sys_cold` provenance 明确设计意图是整体 `P95/P50≈3.16`。宽度差一倍以上，区间会失去决策价值。因此 `tl` 的重尾以 `tool_p95` 单独输出（R5），不污染整体分位。这是刻意的口径选择，不是遗漏；G10 同时断言 `tool_p95_s=76,474.9`（诊断量，21.2 h）与 `T_agent P95/P50=3.35`（3.16 设计目标的实现值）。

口径标注：上面两个倍数由 `.verify/` 的同一随机流实测（`T_tool=n_exec·tl*·tc_w`，不乘 `σ_sys` 之外任何东西）。v2.1 曾给出「9.3× / 2.3 天」——那是**在 `tool_sample_s` 双乘 `th` 的缺陷公式下算出来的**（该缺陷已于 V14 修复），不是口径差异，现予废弃。本机实测 5.87× / 7.01×（P95 ≈ 1.0 天）为唯一有效值，可由 `.verify/` 一条命令重跑。

节点内共享 `z_v~N(0,1)`：

```text
O' = 0.8·M·exp(σ_node·z_v)
P' = 1.2·M·exp(σ_node·z_v)
M' = clip(M, O', P')
```

然后从 `[O',P']` 上的 PERT 抽样。frailty 作用于位置参数，**不乘在抽样值上**，因此支撑仍有界。

`pf`：

```text
logit(pf*) = logit(pf) + σ_node·z_pf       # z_pf 初值 = z_v
若 pf* > 0.8/k：z_pf ← N(0,1) 新抽样，重算；最多 1000 次；超过则 exit 7
```

第一次尝试使用节点共享的 `z_v`；被拒绝后改用**独立**的 `z_pf` 重抽（不改动 `z_v`，因此已抽完的 `s_nom/d` 不受影响）。拒绝采样会把 `pf` 的上尾截掉，引入**乐观偏差**；输出必须报告 `pf_rejection_rate`，超过 1% 时降低置信等级。

#### 3.7.3 系统风险与可分散风险

```text
σ_total² = σ_sys² + σ_idio² / N_exec
N_exec   = Σ_v n_exec(v)
```

其中：

- `σ_sys`：需求理解错、架构返工等不可分散风险；
- `σ_idio`：可被多节点平均的风险。

冷启动 `σ_sys=0.70`、`σ_idio=0.15`。节点内 `σ_node=0.15` 还会加厚单节点尾部，但不贡献跨节点平均。

**这条公式的实际数值效果（不要高估它）**：公式确实拆成了「不可分散 + 可分散」两项，但在默认 `σ_idio=0.15` 下，`σ_idio²/N_exec = 0.0225/N_exec` 对总宽度的贡献在 **`N_exec≥10` 时 <0.3%**（`N_exec=1` 时约 2.27%，`N_exec=10` 时 0.23%，`N_exec=12` 时 `sqrt(0.49+0.0019)/0.70=1.0013`）。实测 P95/P50 在 `N_exec=1/10/100/1000` 上是 **3.180/3.292/3.238/3.180**——**基本是平的**。也就是说：**宽度下限由 `σ_sys` 主导，`/N_exec` 这一项在当前先验下几乎是数值上的空操作。这是有意为之（冷启动必须诚实），不是 CLT 失效，也不要把「宽度会随规模收敛」当成本方案的性质。** 若要让宽度真的随规模收缩，把 `σ_idio` 提到 ≥0.5（N_exec 12→1000 收缩约 30%）或 ≥1.0（收缩约 2.35×），那是标定阶段的产品决策，不是改公式。

`σ_sys` 收敛公式：

```text
σ_sys(n_obs) = sqrt(σ_floor² + τ²/(n_obs+κ))
σ_floor=0.30, τ²=0.40, κ=5
```

无观测时为 0.70；观测增加时趋近 0.30，永不归零。

#### 3.7.4 采样顺序与随机流规范

**随机流是规范的一部分**。实现者必须按下列顺序消费单一 `random.Random(seed)` 实例，否则不能复现 G10/G11。参考实现：`.verify/check_mc.py`；fixture 由 `.verify/regen_mc_fixture.py` 生成。

```text
rng = random.Random(seed)                       # 唯一实例；不使用全局 random
for iteration in range(N):
  for node in tasks（输入顺序）:
    if size is {o,m,p}: size ← rng.triangular(o, m, p)     # 数值 size 不消费随机流
    z_v    ← rng.gauss(0, 1)
    s_nom* ← PERT(rng, s_nom, z_v)                # 消费 rng.betavariate(alpha, beta) 一次
    d*     ← PERT(rng, d,     z_v)                # 消费 rng.betavariate 一次
    pf*:    z_pf = z_v
            loop: pf* = logistic(logit(pf) + σ_node·z_pf)
                  if pf* ≤ 0.8/k: break
                  z_pf ← rng.gauss(0, 1)          # 每次拒绝消费一次 gauss
            超过 1000 次 → exit 7
    tl*    ← rng.lognormvariate(ln tl, sqrt(2·ln th))   # 仅用于 tool_p95；duration 用 median tl
    n_exec = ceil(s_nom*·size / (1 − pf*·k))
    tokens/time 用 d*、s_nom*、pf*、median tl
  schedule（无协调 → 判重叠 → 加协调 → 重跑，见 §3.6.2）
  for gate in gates（输入顺序）:
    T_gate ← rng.lognormvariate(ln median_s, sigma) · count
  z_sys  ← rng.gauss(0, 1)
  z_idio ← rng.gauss(0, 1)
  factor = exp(σ_sys·z_sys + σ_idio·z_idio / sqrt(Σ_v n_exec(v)))
  T_agent, T_queue, Ti_total, To_total ← 各自 × factor
  T_gate 不乘 factor（闸门等待是外部日历时间，独立采样）
  T_elapsed = T_agent·factor + T_gate        # 只有 agent 部分受系统风险影响
  T_work 不乘 factor（原始工作量，见下）
  T_human 固定 = Σ count·active_minutes·60（不采样）
```

**PERT 抽样定义**（与 G06 一致）：

```text
O' = 0.8·M·exp(σ_node·z_v);  P' = 1.2·M·exp(σ_node·z_v);  M' = clip(M, O', P')
α = 1 + 4·(M'−O')/(P'−O');  β = 1 + 4·(P'−M')/(P'−O')
u = rng.betavariate(α, β);   value = O' + (P'−O')·u
```

**`T_work` 不乘全局因子**：`T_work` 是「按计划执行所需的原始工作量」，`T_agent/T_elapsed` 是叠加了需求理解错（`σ_sys`）与节点间不可平均风险（`σ_idio`）之后的墙钟。两者在 MC 样本里**故意不相等**；点估计里单节点无闸门时相等。G10 断言 `T_work P95/P50≈1.40`，而 `T_agent P95/P50≈3.35`。

**`T_elapsed` 里 gate 不乘因子**（v2.2 澄清，见 V17）：闸门等待是**外部日历时间**（等评审、等隔夜窗口），不随 agent 侧的系统风险缩放。因此逐样本恒等式是

```text
T_elapsed = T_agent·factor + T_gate        # 只有 agent 部分乘 factor
```

v2.1 写成 `(T_agent+T_gate)·factor`，于是 G11 的 `T_elapsed.P95` 比分项 P95 之和还高 51%——gate 的尾部被 lognormal 和 `σ_sys` 各打了一次。修正后 G11 的 `T_elapsed` P50 15,002 s、P95 50,604 s，**P95 50,604 ≤ `T_agent`P95+`T_gate`P95 = 51,587**；`check_G11` 还断言均值恒等式 `E[T_elapsed]=E[T_agent]+E[T_gate]`。判据是**逐样本恒等式**，不是分位数的比较：分位数不可加（I3），`P95(T_elapsed) ≤ P95(T_agent)+P95(T_gate)` 只是这条恒等式在当前数据下的结果，不作为规范要求。

**分位数**：线性插值，`pos=(N−1)·q`，`lo=floor(pos)`，`value=x[lo]·(1−frac)+x[lo+1]·frac`。输出每个量的经验 P10/P50/P80/P95。**先采样、后调度、再取分位；不同量的分位数不得相加。**

必须输出的区间：

- `T_agent/T_gate/T_elapsed/T_human`；
- `total_work`；
- `Ti_total/To_total`；
- `T_fresh/T_cr/T_cw`；
- `billable_in_weighted`；
- `cost_usd`；
- `tool_p95`（诊断量，含 `tl` 重尾；不进入上述任何合计）。

G10/G11 是固定 seed 的 MC fixture，由参考实现逐位生成；容差 ±0.5% 只用于跨 Python 版本的 RNG 实现差异。

### 3.8 分类与结构信号

#### 3.8.1 分类

所有份额统一以 `T_elapsed` 为分母。**共五项**（`queue` 是 §3.6.4 的 `queue_cp`，见 V25）：

```text
s_llm  = llm_cp / T_elapsed
s_tool = tool_cp / T_elapsed
s_gate = gate_cp / T_elapsed
s_coord= coord_cp / T_elapsed
s_queue= queue_cp / T_elapsed
```

五项之和恒为 1：`llm_cp + tool_cp + coord_cp + gate_cp + queue_cp == T_elapsed`（§3.6.4）。少了 `s_queue`，`queue_cp>0` 时四项之和 <1（p=1 的 G04 只有 0.455，55% 去向不明），而「最大项」与 `mixed(a/b)` 的判定都建立在这套份额上——`dominant_share` 会是一个**残缺**份额上的断言。

标签取最大项，命名为 `llm-bound` / `tool-bound` / `gate-bound` / `coord-bound` / `queue-bound`；前两名差 <0.10 时为 `mixed(a/b)`，`a/b` 按份额降序。`dominant_share`（最大项份额本身）随 `label`/`shares`/`agent_shares` 一起输出，`mixed` 与首位之间的 margin 只有它能看出来。

另报 agent 内部分布（分母 `T_agent`，闸门不是 agent 内部时间，故不含 `gate`），四项之和恒为 1：

```text
llm_agent  = llm_cp / T_agent
tool_agent = tool_cp / T_agent
coord_agent= coord_cp / T_agent
queue_agent= queue_cp / T_agent
```

若 `T_elapsed=0`，输出 `undefined-zero-duration`，不除零。

#### 3.8.2 结构信号

```text
tc_w    = tool_calls / inference_calls
r_struct= inference_calls / tool_calls = 1/tc_w
```

默认 `tc_w` 来自 defaults。标定时从 trace 计算。若 `label=llm-bound` 且 `r_struct<0.5`，触发工具延迟复核：`tc_w` 先验与该类的 `tl/th` 不自洽——推理主导却几乎不调工具，说明工具延迟或工具次数被低估。（v2.2 修正：此前这里写的是 V6 之前那个 `compute` 类标签，而 §3.8.1 的标签集已是 `llm/tool/gate/coord-bound`——旧字符串永远不会出现，检测器永不触发。）

### 3.9 OTel 对齐

输出字段继续使用 OTel GenAI semconv，字段映射与双计数规则见附录 A。总量只用 `usage.*` counter；histogram 只做分位监控。

---

## 4. 参数来源与标定

### 4.1 三层合并

```text
L1 fixtures/defaults.json  发布先验
L2 params/local.json       标定产物
L3 plan.json model/gates
```

L3 只能覆盖 schema 白名单字段，不能覆盖 `s_nom/c0/d/o/tl/th/pf/k/r/tc_w` 的数值。深合并仅用于 L1/L2。**工具延迟只有一个来源**：`work_types[type].tl/th`（11 类）。schema 里没有 per-task 的 `tool_set`——L3 既然不能覆盖 `tl/th`，那样的字段就没有任何合法途径影响时间（V22）。

### 4.2 先验的 provenance

每个默认值都有 provenance：

- `public_document`：公开价格/缓存语义；
- `reverse_engineered_prior`：从早期示例反推；
- `engineering_prior`：工程经验；
- `conservative_prior`：刻意保守。

这不是“待标定”占位。所有先验都可运行，但 confidence 不得高于 LOW，直到被 trace 替换。

### 4.3 分维度锚点

不再使用单个全局 A。

```text
A_time = median(duration_obs / duration_pred)
A_tok  = median(Ti_obs / Ti_pred)
A_rate = median(steps_obs / steps_pred)
```

- `A_time` 只缩放 `tl/tn`；
- `A_tok` 只缩放 `c0/d/o/cs`；
- `A_rate` 只缩放 `s_nom`；
- `pf` 用 Beta 共轭后验，不缩放；
- `Rp/Ro` 由 latency trace 直接估计，不缩放。

缩放后重新检查 `c0<W`、`d>0`、`β_exec<0.8`。

### 4.4 标定流程

1. 按 `gen_ai.operation.name=="invoke_agent"` 取 agent 层。
2. 丢弃未恢复失败轨迹，单独统计。
3. 检查 `Σinference.usage≈invoke_agent.usage`，容差 5%。
4. 提取 `n_inference/n_tool/duration/usage.*/execute_tool duration/error.type`。
5. 人工只标注可数 `size` 或 `{o,m,p}`。
6. 计算 `s_eff/c0/d/o/tl/th/tc_w`；`pf` 用 `Σfail/Σinference`。
7. `s_eff` 已含重试，模式设为 calibrated。
8. 以 `P10/P50/P90` 作为参数 O/M/P。
9. 用留出集拟合 `σ_sys/σ_idio`。
10. 层级收缩并写 `local.json`。

层级收缩：

```text
θ_post=(w·θ_prior+n_w·θ_data)/(w+n_w)
w=5
```

`pf` 用 `Beta(a+fail,b+success)`。

### 4.5 数据量

| 目标 | 最小样本 |
|---|---:|
| 时间锚点 | 3 |
| token 锚点 | 3 |
| 单类 `s_eff` | 10 |
| `σ_sys` | 30 |
| 覆盖率报告 | 30 条留出 trace |

S2.5 负责真实采集，目标 60–150 次带 OTel 埋点的运行。合成 trace 只能做单元测试，不能替代 S4。

### 4.6 漂移与价格

- `gen_ai.response.model` 变化：exit 5，拒绝沿用旧参数。
- `prices.json` 是价格唯一权威；记录快照日期与 URL。
- `models.json` 不含 `pi/po/pcr/pcw`。

---

## 5. 反人日机制

### 5.1 四道闸

1. **输入闸**：字段白名单，无时间/成本字段。
2. **输出闸**：三时钟分离，人日只允许 `T_human/8h`。
3. **speedup 闸**：不输出 speedup；METR RCT 是“允许用 AI 时多花 19%，开发者自认快 20%”。
4. **能力闸**：METR horizon 只回答“是否在能力范围”，不预测耗时。

能力闸内部：

```text
human_equiv_proxy = T_agent / 3
if human_equiv_proxy > horizon(model)·0.5: warn
```

`3` 与 `0.5` 只用于该警告，不进入交付数字。

### 5.2 输出固定声明

```text
UNITS: agent wall-clock + token. NOT person-days.
若必须给人日，只能用 T_human/8h。
```

---

## 6. 技术选型与运行守卫

### 6.1 Python 纯 stdlib

使用 `json/math/random/statistics/argparse/unittest`。`random.betavariate`、`lognormvariate`、`statistics.quantiles` 在目标 3.13 可用。

不依赖 numpy/scipy/LiteLLM。`prices.json` 使用 LiteLLM 兼容 schema，但运行时只读快照。

### 6.2 解释器守卫必须在解释器外

已确认本机事实：

- 裸 `python` 是 WindowsApps 存根，Git Bash 下 rc=49、零字节；
- 管道会吞掉失败 rc；
- PATH 上还有 LibreOfficePortable Python 3.13.17；
- MSYS 与 Win32 CreateProcess 的别名解析上下文不同。

因此“脚本内自检”不可达。`run.sh` 的算法（v2.1 已实现并实测通过，见 §8 S0）：

```text
candidates = [
  $AGENT_ESTIMATE_PYTHON（若设置）,
  /c/ProgramData/miniconda3/python.exe,
  /c/Program Files/LibreOfficePortable/program/python.exe,
  /c/Users/admin/AppData/Local/LibreOfficePortable/program/python.exe
]
for candidate:
  跳过不存在且 PATH 不可解析的候选
  run candidate scripts/_probe.py > PROBE_OUT          # 不经管道
  require rc==0, PROBE_OUT 非空, 以 "AE_PROBE_OK " 开头
  require 解析出的 sys.executable 不在 *WindowsApps* 下
  run candidate TARGET "$@" > OUT 2> ERR                # stdout/stderr 都落盘
  if rc in 3..8: cat OUT; exit rc                       # 业务拒绝透传，不再试下一候选
  require rc==0, OUT 非空, OUT 含 AGENT_ESTIMATE_OK
  cat ERR >&2; cat OUT; exit 0
otherwise:
  stderr 列出尝试过的候选与修复提示
  exit 2
```

`TARGET` 默认 `scripts/agent_estimate/__main__.py`（§7 的包入口）；`--selftest` 时为 `scripts/selftest.py`（只打印 magic token 与环境可见性，不含估算逻辑，S0 可独立验收）。可用 `AGENT_ESTIMATE_TARGET` 覆盖。包在 S1 落地前，`./run.sh estimate …` 会得到 rc=2 `target script not found`——这是明确失败，不是静默回落。

`AGENT_ESTIMATE_TEST_CANDIDATES`（冒号分隔）**仅用于 S0 验收**「临时移走全部候选」的等价测试：真实移走 miniconda 风险太高，用测试钩子把候选指向不存在的路径即可得到相同的 `exit 2` 路径。名字带 `TEST_`，且 `run.sh`/`run.cmd` 在**非 `--selftest`** 调用且该变量非空时向 stderr 打一行 `run.sh: WARNING AGENT_ESTIMATE_TEST_CANDIDATES is set (test hook; unset it in production)`。生产环境不得设置。

不得把 stdout 直接管道给 `head/wc/sed`。`run.cmd` 使用同一候选、同一 `_probe.py`、同一三断言与同一退出码语义；**批处理文件必须纯 ASCII + CRLF**（cmd.exe 用系统代码页读文件，UTF-8 中文注释会被切成命令），且 `call :sub` 内的 `if` 块必须单行（多行括号块在 delayed expansion 下会被误解析）。`%~dp0` 以反斜杠结尾会转义闭合引号，`cd /d "%~dp0."` 加点规避。`find`/`findstr` 用 `%SystemRoot%\System32\` 显式路径，避免 Git Bash 的 `/usr/bin/find` 抢占。

脚本内 `--selftest` 只是附加信息，不是环境守卫。

### 6.3 性能

评测员实测纯 stdlib 内核、100 节点×10000 次为 6.7 s，尚不含 CPM、闸门与记账。S2 的完整端到端门槛改为 15 s；`--samples 2000` 的门槛为 5 s。G15/G16 记录该评测口径。

---

## 7. 交付结构

```text
skills/agent-time-estimate/
├── SKILL.md
├── run.sh
├── run.cmd
├── scripts/
│   ├── selftest.py        # S0：只打印 magic token 与环境可见性（已交付）
│   ├── _probe.py          # S0：解释器 probe，run.sh/run.cmd 共用（已交付）
│   ├── _legacy_draft_v1.py   # v1 草稿，历史证据；不参与运行，`_` 前缀避免与下面的包同名
│   └── agent_estimate/
│       ├── __main__.py
│       ├── cli.py
│       ├── loader.py          # SI 单位、schema 白名单、三层合并
│       ├── model.py           # 步数、分段、token、时间
│       ├── schedule.py        # list schedule 与关键链
│       ├── sampling.py        # PERT/三角/logit/MC（移植 .verify/check_mc.py）
│       ├── calibrate.py
│       ├── coverage.py
│       └── render.py
├── params/
│   ├── work_types.json       # 含 11 类的 tl/th：工具延迟的唯一来源
│   ├── models.json
│   ├── prices.json
│   └── local.example.json
├── references/
│   ├── MODEL.md
│   ├── OTEL.md
│   ├── CALIBRATION.md
│   └── HUMAN_TIME.md
└── tests/
    ├── fixtures/defaults.json
    ├── fixtures/golden_cases.json
    ├── test_units.py
    ├── test_golden_point.py    # 移植 .verify/check_golden.py + check_g04.py
    ├── test_golden_mc.py       # 移植 .verify/check_mc.py
    ├── test_reject.py          # 移植 check_golden.py 的 validate_plan + rejection_cases
    ├── test_schedule.py
    └── test_invariants.py
```

`params/work_types.json` 与 `params/models.json` 由 `fixtures/defaults.json` 发布；两者不得手抄第二份。工具延迟的唯一来源是 `work_types[type].tl/th`（11 类），不再有 `tool_latency.json`——schema 里已没有 `tool_set`（V22）。`scripts/_legacy_draft_v1.py` 是 v1 草稿（`--human-days`、旧 retention 公式），**不参与运行、不被任何入口引用**，只作历史证据保留。

规格侧（`outputs/agent-time-estimate/`，不在 skill 包内）另有 `.verify/`：`check_golden.py`、`check_g04.py`、`check_mc.py`、`regen_mc_fixture.py`，以及 `backup/golden_cases.before_mc_regen.json`（v2.0 的 G10/G11 旧值，仅作审计证据）。

**`.verify/` 的定位**（EVAL-2 C1）：它是**待审草稿**，不是规格的裁判。它能证明「实现与规格一致」，不能证明「规格正确」——N1 就是它自己算错、自己又查不出来的例子，所以移植到 `tests/` 时必须连同本轮的断言一起移植（`tool_p95`/`pf_rejection_rate`/记账守卫/拒绝用例），不要只搬数字。

---

## 8. 分阶段实施

### S0 — 外部启动器与数据发布（0.5 天）

- `run.sh/run.cmd` 解释器解析与三断言；✅ v2.1 已交付
- `scripts/selftest.py`、`scripts/_probe.py`；✅ v2.1 已交付
- UTF-8 输出；✅ 实测 `中文✓` 往返正常
- SI 单位加载器与字段白名单；⏳ S1
- 复制/生成 `defaults.json` 的模型档与 11 类表；✅ v2.0 已发布
- 黄金 fixture 加载；✅ v2.2 已自验 **16/16 黄金 + 3/3 拒绝**（`.verify/check_golden.py --mc` → `SUMMARY: 16 PASS, 0 FAIL` / `REJECT: 3 PASS, 0 FAIL`，rc=0；故意改坏 G10/G11 后 rc=1、FAIL=2）

**验收（必须由 Bash 工具直接测量，v2.1 实测记录）**：

| # | 断言 | run.sh | run.cmd |
|---|---|---|---|
| 1 | `--selftest` → rc=0，stdout 非空且含 `AGENT_ESTIMATE_OK` | ✅ rc=0，234 B | ✅ rc=0，234 B |
| 2 | 候选全部不可用 → rc=2，stderr 列出候选并给出修复提示 | ✅ `AGENT_ESTIMATE_TEST_CANDIDATES=/nonexistent/a:/nonexistent/b` → rc=2（v2.2 改名；v2.1 实测用的是旧名） | ✅ 同左（分号分隔） |
| 3 | 候选是 WindowsApps 存根 → rc=2 | ✅ probe 拦截 `rc=49 空 stdout` | ✅ 同左 |
| 4 | 不调用裸 `python` | ✅ 静态 grep 仅命中注释/提示文本 | ✅ 同左 |
| 5 | 目标 stdout 缺 magic → rc=2，且继续尝试下一候选 | ✅ miniconda→LibreOffice 均试过后 rc=2 | ✅ 同左 |
| 6 | 目标 stdout 为空 → rc=2 | ✅ | ✅ 同左 |
| 7 | 目标业务 rc=3 → 原样透传 3，不再试下一候选 | ✅（假目标脚本；v2.2 复测 rc=3/7/8 均原样透传） | ✅ 同左（v2.2 复测 rc=8 → 8） |
| 8 | 传入 `"c0":"8k"` → rc=3 | ⏳ 需要 S1 的 loader；S1 完成后用 `estimate --plan bad.json` 复测 | ⏳ 同左 |

第 8 项是 S0 验收里唯一依赖产品代码的一条；S0 其余 7 项已全部由 Bash 工具实测通过。**不要用 `subprocess` 自测**：评测员实测同一 WindowsApps 别名经 Win32 CreateProcess 能解析到可用解释器，会给出假阳性。

### S1 — 单节点 MVP（2 天）

- 冷启动步数与整数取整；
- 分段 token、时间、四分类成本；
- PERT、三角 size、logit pf、系统/特质风险；
- 三时钟与 token/cost 区间；
- LOW 粗化渲染。

**验收**：G01、G02、G03、G06、G10、G13、G14 全绿；固定 seed 可复现；token 四分类不变量成立。

### S2 — DAG、调度与闸门（2 天）

- Kahn、list schedule、关键链；
- 协调、并行 token、三种闸门、active minutes；
- critical-chain 去向分解；
- `r_struct`。

**验收**：G04、G05、G11、G12 全绿；100 节点×10000 样本 ≤15 s；total work 与 wall clock 分别输出。

### S2.5 — 真实数据采集（3 天）

- 在真实 agent 运行中启用 OTel GenAI 埋点；
- 采集 60–150 次运行，覆盖 11 类；
- 人工标注可数 `size` 或 `{o,m,p}`；
- 保存 trace、模型版本、工具组、闸门记录；
- 不生成合成 trace 冒充真实数据。

**验收**：至少 60 条可用 trace；每类至少 3 条；30 条可留出；双重计数检查通过。若无法获得真实运行，停止在 S2，不进入 S4。

### S3 — 标定闭环（2.5 天）

- 清洗、特征提取、分维度锚点、层级收缩；
- `pf` 池化、Beta 后验；
- 模型漂移检测；
- `local.json` 元数据与 provenance。

**验收**：合成 trace 恢复误差 <10%；真实 trace 标定可复现；模型变化 exit 5；参数层报告正确。

### S4 — 覆盖率与区间评分（2 天）

- 留出回测；
- 80% 中心区间覆盖率；
- P95 超限率；
- interval score 与锐度；
- 置信等级。

**唯一验收口径**：

- 样本 ≥30；
- `[P10,P90]` 实测覆盖率 ∈ `[0.70,0.92]`；
- P95 超限率 ≤0.08；
- calibrated、non-exploratory 的 `median((P90−P10)/P50)≤2.5`；
- exploratory 样本不参与锐度门槛，只能得到 LOW/INCONCLUSIVE。

### S5 — 硬化与文档（2 天）

- 全量测试、拒绝用例、JSON OTel 字段；
- 四份 reference；
- SKILL.md 决策树、重拆触发与失效边界；
- 端到端 launcher 回归。

**验收**：全部测试绿；SKILL.md 无公式；MODEL.md 无流程；`run.sh` 是唯一调用入口。

**总工期：14 天。MVP=S0+S1+S2（4.5 天），可用=+S2.5+S3（10 天），可信=+S4（12 天），硬化=+S5（14 天）。**

---

## 9. 验收标准

### 9.0 规格自验（S0 回归种子）

`outputs/agent-time-estimate/.verify/check_golden.py` 是本规格的**参考实现与回归测试种子**，从 `defaults.json` 独立复算全部 16 个 golden case：

```bash
cd outputs/agent-time-estimate/.verify
/c/ProgramData/miniconda3/python.exe check_golden.py --mc
```

- 不带 `--mc` 时 G10/G11 记 SKIP；带 `--mc` 时按 §3.7.4 随机流复现 MC 分位。
- 文件：`check_golden.py`（主脚本与点算例内核）、`check_g04.py`（list schedule 与关键链）、`check_mc.py`（MC 参考实现）、`regen_mc_fixture.py`（重新生成 G10/G11）。
- 任何 `FAIL` 都意味着 `PLAN.md` 正文、`fixtures/defaults.json`、`fixtures/golden_cases.json` 三者之一与参考实现不一致，**必须先修规格再写产品代码**。
- 产品实现的 `tests/test_golden_point.py` / `test_golden_mc.py` 应移植本脚本的断言，不得另写一套手抄常数。

### 9.1 黄金断言

测试只读 `fixtures/golden_cases.json`：

- 点算例：绝对误差 1e-7 或相对误差 1e-10；
- token：整数精确；
- MC：N=10000、seed=42，分位相对误差 ≤0.5%；参考实现须与 fixture **逐位一致**，±0.5% 只吸收跨 Python 版本的 RNG 差异；
- legacy fixture 只用于证明旧错误，不得被当前模型使用。

### 9.2 不变量

```text
T_fresh + T_cr + T_cw == Ti_total
llm_cp + tool_cp + coord_cp + queue_cp + gate_cp == T_elapsed
T_elapsed == T_agent + T_gate                 # 逐样本成立（MC 里 gate 不乘 factor，§3.7.4）
T_cp <= llm_cp
T_retry <= llm_cp + tool_cp
n_exec >= 1
beta_exec < 0.8
K == ceil(max(0,n_exec-L)/L')
1 <= last_segment_length <= L'          # last = n_exec-L-(K-1)L' when K>=1; = n_exec when K==0
coord(v) > 0 ⟺ v 的执行区间与至少一个其他节点重叠（与出列顺序无关）
```

### 9.3 拒绝用例

| 场景 | 期望 |
|---|---|
| `size=0` | exit 3 |
| `size={o:0,m:2,p:1}` | exit 3 |
| `size>1e4` | exit 3 |
| 未知字段 `median_s/duration_s/secs/t_step` | exit 3 |
| 未知 type | exit 3，列出 11 类 |
| `custom` | exit 3 |
| 环 | exit 3 |
| 空 tasks | exit 3 |
| `c0="8k"` | exit 3 |
| 模型漂移 | exit 5 |
| trace <30 | coverage exit 6 |
| 单次输出 > `max_output_tokens` | exit 8 |

其中三条已落成**可执行 fixture**（`fixtures/golden_cases.json` 的 `rejection_cases`，由 `check_golden.py` 的 `record_reject()` 统计，不计入 G01–G16 的 SUMMARY）：

| fixture | 钉住的输入 | 期望 | 对照（必须 exit 0） |
|---|---|---:|---|
| `R01_PF_K_BOUNDARY_EXIT4` | type=`debug`、k=2、r=0.60、pf=0.40 → `β_exec=0.800` | exit 4 | 同 plan、默认 pf=0.25/k=2 → `β_exec=0.50` 通过 |
| `R02_SIZE_ZERO_EXIT3` | `size=0` | exit 3 | `size=1` 通过 |
| `R03_UNKNOWN_FIELD_MEDIAN_S_EXIT3` | task 含 `median_s: 3600` | exit 3 | 删掉 `median_s` 通过 |

`pf=0.79/0.81` 的旧测试（I9⑤）不再实现：`β_exec=pf·k` 的拒绝阈值钉在 0.8，`pf` 单侧写成 0.79/0.81 会与 `k` 耦合、不可执行。取而代之的是上表 R01——它在 `β_exec` 上恰好取 0.800，且带对照组证明拒绝确由参数触发。

### 9.4 区间质量

```text
coverage_80 = #{y in [P10,P90]}/N
exceedance_95 = #{y > P95}/N
IS_0.2 = (u-l) + 10(l-y)1{y<l} + 10(y-u)1{y>u}
sharpness = median((P90-P10)/P50)
```

必须同时报告覆盖率、超限率、interval score 与锐度，禁止只报覆盖率。

### 9.5 可复现与性能

- 同 seed、同输入，两次 JSON 逐字节相同；
- 100 节点×10000 样本 ≤15 s；
- `--samples 2000` ≤5 s；
- 输出必须含 `AGENT_ESTIMATE_OK`。

---

## 10. 风险与失效边界

### 10.1 风险

| # | 风险 | 处理 |
|---|---|---|
| R1 | 探索范围不可知 | `size:{o,m,p}`；`exploratory:true` 时 σ_sys≥1.0、confidence=INCONCLUSIVE，且不参与锐度门槛 |
| R2 | debug 双峰 | 先复现再估；双峰模型未实现前不得给 HIGH |
| R3 | 能力边界 | METR horizon 只做能力闸 |
| R4 | 新领域 | 无 local 参数时 LOW |
| R5 | 工具重尾 | lognormal；单独输出 tool P95 |
| R6 | 并发争用 | `--load-factor`，默认 1 |
| R7 | 模型升级 | exit 5 |
| R8 | size 语义漂移 | `{o,m,p}` + 项目级标定 |

### 10.2 结构性局限

1. `σ_sys` 是标量，抓不住“需求理解错”这种分布变化。
2. 文件数是粗代理；大文件与小文件不等价。
3. CPM 不建模跨节点学习。
4. 压缩触发点由框架策略决定，`W` 是有效窗口先验。
5. P95 不是承诺；任务可能无法完成。
6. 调度假设节点独立、worker 同质。

### 10.3 自我警示

每次输出必须包含：

- confidence 与 n_obs；
- 参数层与 provenance；
- `extrapolating`；
- 最大关键链节点占比；
- `pf_rejection_rate`；
- 分类与 `r_struct` 矛盾；
- cold-start 粗化规则。

---

## 附录 A — OTel 映射

| 本方案 | OTel 字段 | 用途 |
|---|---|---|
| inference steps | `gen_ai.invoke_agent.inference_calls` | `s_eff` |
| tool calls | `gen_ai.invoke_agent.tool_calls` | `tc_w/r_struct` |
| agent duration | `gen_ai.invoke_agent.duration` | 真值 |
| input | `gen_ai.usage.input_tokens` | `T_fresh` |
| output | `gen_ai.usage.output_tokens` | `To` |
| cache read | `gen_ai.usage.cache_read.input_tokens` | `T_cr` |
| cache write | `gen_ai.usage.cache_write.input_tokens` | `T_cw` |
| reasoning | `gen_ai.usage.reasoning.output_tokens` | `o` |
| model | `gen_ai.response.model` | 漂移 |
| tool duration | `execute_tool` span | `tl/th` |
| error | `error.type` | `pf` |
| TTFT | `gen_ai.server.time_to_first_token` | `tn` 校验 |
| output latency | `gen_ai.server.time_per_output_token` | `Ro` 校验 |

规则：

1. 按 `gen_ai.operation.name` 过滤，禁止跨 agent/inference span 求和。
2. 总量只用 `usage.*` counter；operation histogram 只做 p95/p99。

---

## 附录 B — 断言状态

### ✅ 已确定

| 断言 | 证据 |
|---|---|
| 分段后上下文从 `Sc` 重置 | G01/G03 |
| `K=ceil((n_exec−L)/L')`，末段长 `n_exec−L−(K−1)L'∈[1,L']`，无零长度末段 | G03（v2.1 修正 off-by-one，见 §0.0 V1） |
| 重试成本全额进入 `n_exec` | §3.3、G01 |
| retention 不打折成本 | §3.3.2、G01 |
| 压缩时间是 LLM 子切片 | §3.4.3 |
| 四分类互斥且 `T_fresh+T_cr+T_cw==Ti_total` | §3.5、G01 |
| 缓存读时间按 `cache_read_time_ratio` 折价，既非免费也非全价 | G14（`40.625 ∈ (0,125)`） |
| 协调判定与调度出列顺序无关；同时启动的分支各付协调 | §3.6.2、G04 |
| 并行 token 增量为共享上下文与消息 | G04 |
| total work 与 wall clock 不相等；去向分解用关键链 | G05、G04 |
| PERT 的 M 是众数 | G06 |
| `pf` 采样不越 `0.8/k` | §3.7.2、G10（`pf_rejection_rate=0`） |
| 三时钟分离 | §3.6.3、G11 |
| 冷启动宽度含不可分散系统风险：`T_work P95/P50≈1.40` 而 `T_agent P95/P50≈3.35`（宽度下限由 `σ_sys` 主导，`/N_exec` 项 <0.3%，见 §3.7.3） | §3.7.3、G10 |
| `tl` 重尾只进 `tool_p95`，不污染整体分位；G10 的 `tool_p95_s=76,474.9`（21.2 h）与 `T_agent P95/P50=3.35` 同时成立 | §3.7.2、G10 |
| 随机流规范可逐位复现 MC fixture | §3.7.4、`.verify/check_mc.py` |
| 纯 stdlib API 可用 | 目标 Python 3.13 |
| 裸 python 不能作为守卫 | 评测环境事实 + S0 |

### ⚠️ 已有先验、需 trace 替换

所有条目在 `defaults.json` 中有数值与 provenance：11 类行为参数、模型速率与窗口、闸门分布、并行上下文与消息、σ 参数、协调参数、能力闸参数。

### ❓ 待数据验证

| 假设 | 验证 |
|---|---|
| 工具延迟为对数正态 | QQ plot |
| `cache_read_time_ratio=0.10` | trace 回归 |
| `ctx_shared=12000` | 并行/串行 token 对照 |
| `σ_sys` 收敛公式 | 留出覆盖率 |
| debug 双峰 | 混合分布 AIC |
| `r_struct` 与时间分类一致 | 混淆矩阵 |

**已撤回的断言**：区间宽度随 DAG 规模无条件收敛、压缩后 token 仍 `∝n²`、并行必然放大 token、Robo-Reporters 支撑 token 放大、单个全局锚点可标定全部维度。

---

## 附录 C — RESEARCH §5.2 十个坑逐条对照

| RESEARCH 坑 | 本方案落点 |
|---|---|
| 1. METR horizon 当耗时预测 | §5.1 闸 4，仅能力检查 |
| 2. 信任自报耗时 | §2.2 白名单、§4.4 trace |
| 3. 让 agent 自估预算 | §1.1 外部计算器 |
| 4. 跨 span sum token | §3.9、附录 A |
| 5. histogram 算总量 | 附录 A |
| 6. 压缩当免费 | §3.4、§3.4.3 |
| 7. 静态 timeout 当估算 | 本估算层 |
| 8. 点估计当交付 | §3.7、§9 |
| 9. 忽略并行 token trade-off | §3.6.5；公式已重做 |
| 10. 假设重试是加法 | §3.3 放大器、子切片 |

附录编号与 RESEARCH 原始编号一致，不再重编。

---

## 附录 D — 与 ACEM 的边界

不重复 ACEM 的成本三分法、UCP/FP/Story Point 桥接与 RF/CF/HIS 命名。独占方向仍为：

- 墙钟作为一等输出；
- total work / wall clock / gate / human 四类量分离；
- 关键链去向分解；
- P50/P80/P95 与覆盖率；
- 以 agent 时间而非人日为排期原语。

“可运行实现”是本 skill 的交付目标，不是当前已完成事实；S0 完成前不得对外声称已实现。

---

*文档结束。实现前先运行 `./run.sh --selftest`；任何黄金断言均以 `fixtures/golden_cases.json` 为准。*
