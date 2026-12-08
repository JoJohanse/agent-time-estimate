"""test_schedule.py — S2 黄金算例 G04 / G05 / G12 + 调度结构不变量。

移植清单（PLAN §7：`.verify/` 是待审草稿，断言必须一起搬）：

  * **G04**（`PARALLEL_DAG_POINT`）：走**产品全链路**（`loader.validate_plan` →
    `cli.build_result`），再按 `.verify/check_g04.py` 的 `got` 形状逐字段比对。包括
    每个节点的 start/finish/coord、T_work 与 T_agent 分开、关键链、去向分解、
    分类、`r_struct`、串行/并行对照、`wall_gain`、`token_cost`。
  * **G05**（`FANIN_BREAKDOWN`）：抽象 duration 的扇入 DAG，证明
    「总工作量 800 ≠ 墙钟 500」——旧的全节点求和比是 1.6，不是 100%。
  * **G12**（`DAG_COUNTEREXAMPLE`）：CPM=10 vs 层栅栏=12。资源约束 list schedule
    必须给出 10；退回层栅栏模型会给出 12。
  * **S_S2_FIXES**：S2 评审的 S1–S6 与 N3 的回归断言（`branches` 用最大反链、
    `total_work_s` 与输入顺序无关、大环不递归、零长度区间口径、重复依赖、
    小百分比不粗化成 0%、近等长分支的 warning 措辞）。
  * **S_DAG**：把 §3.6.1/§3.6.2 的结构断言落到随机 DAG 上——
    `list_schedule` 与「每轮重排就绪集」的**逐字实现**逐位一致；
    重叠判定与 O(n²) 定义式一致；`p=1` 时 coord 恒为 0 且 makespan=Σdur；
    `p=∞` 时 makespan=CPM；关键链恒等式 `Σ(llm+tool+coord)+queue == makespan`。
"""
from __future__ import annotations

import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import cli, loader, render, schedule  # noqa: E402

# ---------------------------------------------------------------------------
# 广播式参考实现（规范逐字转写，用作被测实现的对照组）
# ---------------------------------------------------------------------------

def _ref_list_schedule(dag, dur, max_workers, coord_of=None):
    """§3.6.1 的逐字实现：每轮对就绪集 `sort(key=(-rl, 输入序))` 后取第一个。

    与被测实现的 heapq 版本应当是**逐位相同**的（不只是「差不多」）。
    """
    n = dag.n
    if n == 0:
        return [], []
    deps, succs = dag.deps, dag.succs
    rl = {}

    def remaining(i):
        if i not in rl:
            rl[i] = dur[i] + max((remaining(s) for s in succs[i]), default=0.0)
        return rl[i]

    for i in range(n):
        remaining(i)
    indeg = [len(row) for row in deps]
    ready = [i for i in range(n) if indeg[i] == 0]
    workers = [0.0] * max_workers
    started, finished = [0.0] * n, [0.0] * n
    while ready:
        ready.sort(key=lambda i: (-rl[i], i))
        i = ready.pop(0)
        dep_ready = max((finished[j] for j in deps[i]), default=0.0)
        wi = min(range(max_workers), key=lambda k: (workers[k], k))
        start = max(dep_ready, workers[wi])
        end = start + dur[i] + (coord_of[i] if coord_of else 0.0)
        workers[wi] = end
        started[i], finished[i] = start, end
        for s in succs[i]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
    return started, finished


def _ref_overlaps(dag, started, dur):
    """§3.6.2 的重叠定义式（O(n²)）：v 与 v' 重叠 ⟺ start(v)<end(v') 且 start(v')<end(v)。"""
    ends = [started[i] + dur[i] for i in range(dag.n)]
    return [any(m != v and started[v] < ends[m] and started[m] < ends[v]
                for m in range(dag.n)) for v in range(dag.n)]


def _longest_path(dag, dur):
    """CPM：最长路径长度（无限 worker 下的 makespan 下界，等于 p=∞ 的 list schedule）。"""
    fin = [0.0] * dag.n
    for i in dag.topo:
        fin[i] = dur[i] + max((fin[j] for j in dag.deps[i]), default=0.0)
    return max(fin, default=0.0)


def _brute_max_antichain(dag):
    """最大反链的**定义式**实现：枚举子集，检查两两无可达关系（只用于 n≤8 的交叉校验）。

    `schedule.Dag.max_width()` 用的是 Dilworth（n − 最大匹配），两条路径必须给出同一个数。
    """
    import itertools
    reach = schedule._reachability(dag)
    n = dag.n

    def comparable(a, b):
        return bool((reach[a] >> b) & 1) or bool((reach[b] >> a) & 1)

    best = 0
    for size in range(n, 0, -1):
        if size <= best:
            break
        for combo in itertools.combinations(range(n), size):
            if all(not comparable(a, b) for a, b in itertools.combinations(combo, 2)):
                best = size
                break
    return best


def _random_dag(rng, n, edge_prob=0.25):
    ids = ["n%d" % i for i in range(n)]
    deps = []
    for i in range(n):
        row = [ids[j] for j in range(i) if rng.random() < edge_prob]
        deps.append(row)
    return schedule.Dag.from_ids_deps(ids, deps)


# ---------------------------------------------------------------------------
# G04
# ---------------------------------------------------------------------------

def _g04_plan(params):
    c = support.case("G04_PARALLEL_DAG_POINT")
    inp = c["input"]
    plan_in = {
        "schema_version": "2.0",
        "model": inp["model"],
        "tasks": [{"id": t["id"], "type": t["type"], "size": t["size"],
                   "depends_on": t.get("depends_on", []),
                   **({"gate_after": t["gate_after"]} if t.get("gate_after") else {})}
                  for t in inp["tasks"]],
        "gates": inp["gates"],
        "parallelism": {"max_workers": inp["max_workers"],
                        "coordination_steps": inp["coordination_steps"]},
    }
    return c, inp, loader.validate_plan(plan_in, params)


def check_G04() -> str:
    c = support.case("G04_PARALLEL_DAG_POINT")
    inp = c["input"]
    params = support.params()
    _c, _inp, plan = _g04_plan(params)

    # 并行 token 参数只有一个来源：defaults 的 `parallel` 段（§3.6.5）。
    # fixture 的 `parallel_token_overhead` 只是把生效值写出来，产品不得手抄第二份。
    pto = inp["parallel_token_overhead"]
    par = params["parallel"]
    fails = []
    for key in ("ctx_shared", "d_msg", "messages_per_branch"):
        if par[key] != pto[key]:
            fails.append("defaults.parallel.%s=%r != fixture %r"
                         % (key, par[key], pto[key]))

    res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["test"])
    bd = res["breakdown"]
    pts = res["parallel"]["serial"]
    gots = res["parallel"]["parallel"]
    got = dict(
        nodes={n["id"]: dict(n_exec=n["n_exec"], Ti=n["Ti_total"], To=n["To_total"],
                             llm_s=n["T_llm_s"], tool_s=n["T_tool_s"], coord_s=n["coord_s"],
                             start_s=n["start_s"], finish_s=n["finish_s"])
               for n in res["nodes"]},
        T_work_s=res["point"]["total_work_s"],
        T_agent_s=res["point"]["agent_wall_s"],
        T_gate_s=res["point"]["T_gate_s"],
        T_elapsed_s=res["point"]["T_elapsed_s"],
        T_human_s=res["point"]["T_human_s"],
        critical_chain=res["critical_chain"],
        critical_breakdown=dict(llm_s=bd["llm_cp_s"], tool_s=bd["tool_cp_s"],
                                coord_s=bd["coord_cp_s"], queue_s=bd["queue_cp_s"],
                                gate_s=bd["gate_cp_s"]),
        classification=res["classification"]["label"],
        r_struct=res["diagnostics"]["r_struct"],
        serial_comparison=dict(T_agent_s=pts["T_agent_s"], Ti_total=pts["Ti_total"],
                               To_total=pts["To_total"], coord_s=pts["coord_s"],
                               parallel_token_overhead=res["parallel"]["parallel_token_overhead"]),
        parallel_comparison=dict(Ti_total=gots["Ti_total"], To_total=gots["To_total"]),
        wall_gain=res["parallel"]["wall_gain"],
        token_cost=res["parallel"]["token_cost"],
    )
    support.compare(c["expected"], got, "expected", fails)

    # 结构断言（不能只靠数值比对）：
    # * 两个分支同时启动、互相重叠 → 各付 8 s；关键链上只有 auth → coord_cp=8
    nodes = {n["id"]: n for n in res["nodes"]}
    if nodes["auth"]["coord_s"] != 8.0 or nodes["tests"]["coord_s"] != 8.0:
        fails.append("auth/tests 各应付 8 s 协调开销，实际 %r/%r"
                     % (nodes["auth"]["coord_s"], nodes["tests"]["coord_s"]))
    if nodes["auth"]["start_s"] != nodes["tests"]["start_s"]:
        fails.append("auth 与 tests 必须同时启动（并行分支）")
    if bd["coord_cp_s"] != 8.0:
        fails.append("关键链上只有 auth 带协调开销，coord_cp 应为 8，实际 %r"
                     % bd["coord_cp_s"])
    for key in ("llm_cp_s", "tool_cp_s", "coord_cp_s", "queue_cp_s", "gate_cp_s"):
        if key not in bd:
            fails.append("breakdown 缺 %s" % key)
    total = sum(bd[k] for k in ("llm_cp_s", "tool_cp_s", "coord_cp_s",
                                "queue_cp_s", "gate_cp_s"))
    if abs(total - res["point"]["T_elapsed_s"]) > 1e-9 * res["point"]["T_elapsed_s"]:
        fails.append("恒等式 llm+tool+coord+queue+gate=%r != T_elapsed=%r"
                     % (total, res["point"]["T_elapsed_s"]))
    # 总工作量与墙钟必须分别报告，且墙钟 < 总工作量（并行确实压掉了时间）
    if not res["point"]["total_work_s"] > res["point"]["agent_wall_s"]:
        fails.append("并行下 total_work(%r) 必须 > agent_wall(%r)"
                     % (res["point"]["total_work_s"], res["point"]["agent_wall_s"]))
    if fails:
        raise AssertionError("G04 FAIL: %s" % "; ".join(fails[:8]))
    return ("T_work=%.3f T_agent=%.3f chain=%s label=%s r_struct=%.6f coord_cp=%.1f"
            % (res["point"]["total_work_s"], res["point"]["agent_wall_s"],
               res["critical_chain"], res["classification"]["label"],
               res["diagnostics"]["r_struct"], bd["coord_cp_s"]))


# ---------------------------------------------------------------------------
# G05
# ---------------------------------------------------------------------------

def check_G05() -> str:
    c = support.case("G05_FANIN_BREAKDOWN")
    inp = c["input"]
    durs = inp["abstract_node_durations_s"]
    ids = list(durs)
    dag = schedule.Dag.from_edges(ids, [tuple(e) for e in inp["edges"]])
    dur = [float(durs[i]) for i in ids]
    gate = float(inp["gate_after_join_s"])

    sched = schedule.schedule_plan(dag, dur, dag.n, 0.0)      # p=∞
    total_work = float(sum(dur))
    critical_path = sched.agent_wall
    elapsed = critical_path + gate
    node_s = sum(dur[i] for i in sched.chain)
    shares = [node_s / elapsed, gate / elapsed]
    got = dict(total_work_s=total_work, critical_path_s=critical_path,
               T_agent_s=sched.agent_wall, T_gate_s=gate, T_elapsed_s=elapsed,
               old_invalid_sum_ratio=total_work / elapsed,
               critical_breakdown=dict(node_s=node_s, gate_s=gate),
               share_sum=sum(shares))
    fails = []
    support.compare(c["expected"], got, "expected", fails)
    # 决定性语义：总工作量 800 与墙钟 500 是两个数，不能相加成 100%
    if abs(got["old_invalid_sum_ratio"] - 1.0) < 0.3:
        fails.append("total_work/elapsed=%.3f 太接近 1，这条用例没有判别力"
                     % got["old_invalid_sum_ratio"])
    if abs(sum(shares) - 1.0) > 1e-12:
        fails.append("去向份额之和必须为 1，实际 %r" % sum(shares))
    if fails:
        raise AssertionError("G05 FAIL: %s" % "; ".join(fails[:8]))
    return ("work=%d cp=%d elapsed=%d ratio=%.2f"
            % (total_work, critical_path, elapsed, total_work / elapsed))


# ---------------------------------------------------------------------------
# G12
# ---------------------------------------------------------------------------

def _level_barrier(dag, dur):
    """层栅栏模型（已删除的错误模型）：按拓扑层求和 max(duration)。"""
    level = {}
    for i in dag.topo:
        level[i] = 1 + max((level[j] for j in dag.deps[i]), default=-1)
    per_level = {}
    for i, lv in level.items():
        per_level[lv] = max(per_level.get(lv, 0.0), dur[i])
    return sum(per_level.values())


def check_G12() -> str:
    c = support.case("G12_DAG_COUNTEREXAMPLE")
    inp = c["input"]
    durs = inp["durations_s"]
    ids = list(durs)
    dag = schedule.Dag.from_edges(ids, [tuple(e) for e in inp["edges"]])
    dur = [float(durs[i]) for i in ids]

    cpm = _longest_path(dag, dur)
    barrier = _level_barrier(dag, dur)
    makespan = schedule.schedule_plan(dag, dur, dag.n, 0.0).agent_wall
    serial = schedule.schedule_plan(dag, dur, 1, 0.0).agent_wall

    got = dict(CPM_s=cpm, level_barrier_s=barrier,
               must_use="resource_constrained_list_schedule")
    fails = []
    support.compare(c["expected"], got, "expected", fails)
    if schedule.MODE != "list_schedule":
        fails.append("调度模式必须是资源约束 list schedule，实际 %r" % schedule.MODE)
    if makespan != cpm:
        fails.append("p=∞ 的 makespan=%r 必须等于 CPM=%r（层栅栏会给 %r）"
                     % (makespan, cpm, barrier))
    if makespan == barrier:
        fails.append("makespan 与层栅栏 %r 相同，这条反例没有判别力" % barrier)
    if serial == cpm:
        fails.append("p=1 的串行结果 %r 不该等于 CPM %r（否则用例区分不出资源约束）"
                     % (serial, cpm))
    if fails:
        raise AssertionError("G12 FAIL: %s" % "; ".join(fails[:8]))
    return "CPM=%d makespan=%d barrier=%d serial=%d" % (cpm, makespan, barrier, serial)


# ---------------------------------------------------------------------------
# S_DAG：§3.6.1/§3.6.2 的结构不变量（随机 DAG）
# ---------------------------------------------------------------------------

def check_schedule_structure() -> str:
    rng = random.Random(20261208)
    fails = []
    checked = 0
    queue_trials = 0
    for trial in range(60):
        n = 2 + trial % 9
        dag = _random_dag(rng, n)
        dur = [rng.uniform(1.0, 120.0) for _ in range(n)]
        p = 1 + trial % 4

        # 1. 与被测实现逐字一致的参考实现逐位相同
        for workers in (1, p, dag.n):
            mine = schedule.list_schedule(dag, dur, workers, None)
            ref = _ref_list_schedule(dag, dur, workers, None)
            if mine != ref:
                fails.append("trial %d p=%d: list_schedule 与逐字实现不一致\n mine=%r\n ref=%r"
                             % (trial, workers, mine, ref))
                break

        # 2. 重叠判定 == O(n²) 定义式
        sched1 = schedule.schedule_plan(dag, dur, p, 8.0)
        s0, _f0 = schedule.list_schedule(dag, dur, p, None)
        if p > 1:
            mine_ov = schedule.overlapping_exec(dag, s0, dur)
            ref_ov = _ref_overlaps(dag, s0, dur)
            if mine_ov != ref_ov:
                fails.append("trial %d: 重叠判定与定义式不一致 %r vs %r"
                             % (trial, mine_ov, ref_ov))

        # 3. coord(v)>0 ⟺ 与至少一个其它节点重叠（§9.2）
        if p == 1:
            if any(c > 0 for c in sched1.coord):
                fails.append("trial %d: p=1 时 coord 必须为 0" % trial)
            if abs(sched1.agent_wall - sum(dur)) > 1e-9 * max(1.0, sum(dur)):
                fails.append("trial %d: p=1 的 makespan 必须等于 Σdur" % trial)
        else:
            for i in range(n):
                if (sched1.coord[i] > 0) != _ref_overlaps(dag, s0, dur)[i]:
                    fails.append("trial %d: node %d 的 coord 与重叠判定不符" % (trial, i))
                    break

        # 4. 关键链恒等式：Σ链(llm+tool+coord) + queue == makespan
        chain_sum = sum(dur[i] + sched1.coord[i] for i in sched1.chain) + sched1.queue_cp
        if abs(chain_sum - sched1.agent_wall) > 1e-9 * max(1.0, sched1.agent_wall):
            fails.append("trial %d: 关键链 Σ(dur+coord)+queue=%r != makespan=%r"
                         % (trial, chain_sum, sched1.agent_wall))
        if sched1.queue_cp > 0:
            queue_trials += 1

        # 5. p=∞ 且无协调时 makespan == CPM（资源不构成约束）。协调开销加在节点末尾，
        #    所以有 coord 时 makespan = CPM + 链上 coord，这里取 coord=0 比较纯 CPM。
        free = schedule.schedule_plan(dag, dur, dag.n, 0.0)
        cpm = _longest_path(dag, dur)
        if abs(free.agent_wall - cpm) > 1e-9 * max(1.0, cpm):
            fails.append("trial %d: p=∞ makespan=%r != CPM=%r"
                         % (trial, free.agent_wall, cpm))
        # 5b. p≥n 必须识别为「worker 不构成约束」：`p·T_agent` 对 p=∞ 没有意义，
        #     worker_idle 记 0（§3.6.3 的公式只对有限 p 成立）。
        if not free.unbounded:
            fails.append("trial %d: max_workers=%d ≥ n=%d 时必须标记 unbounded"
                         % (trial, dag.n, dag.n))
        if free.worker_idle(dag.n) != 0.0:
            fails.append("trial %d: p=∞ 的 worker_idle 必须是 0，实际 %r"
                         % (trial, free.worker_idle(dag.n)))
        expect_idle = (0.0 if p >= dag.n
                       else max(0.0, float(p) * sched1.agent_wall - sched1.total_work))
        if abs(sched1.worker_idle(p) - expect_idle) > 1e-9 * max(1.0, expect_idle):
            fails.append("trial %d: worker_idle=%r != p·T_agent−T_work=%r（p=%d, n=%d）"
                         % (trial, sched1.worker_idle(p), expect_idle, p, dag.n))
        # 并行重叠：max(0, T_work − T_agent)，与 worker_idle 不得相加成 100%（§3.6.3）
        if abs(sched1.parallel_overlap() - (sched1.total_work - sched1.agent_wall)) > 1e-9:
            fails.append("trial %d: parallel_overlap 不等于 T_work−T_agent" % trial)

        # 6. 工作守恒：总工作量 = Σdur + Σcoord；worker_idle/overlap 不自相矛盾
        if abs(sched1.total_work - (sum(dur) + sum(sched1.coord))) > 1e-9 * sched1.total_work:
            fails.append("trial %d: total_work != Σdur+Σcoord" % trial)
        if p > 1 and sched1.worker_idle(p) < 0:
            fails.append("trial %d: worker_idle 为负" % trial)
        checked += 1
    # queue_cp 分支必须被真的走到（否则「queue 恒为 0」的实现也能过）
    if queue_trials == 0:
        fails.append("这组随机 DAG 一次都没产生 worker 等待（queue_cp>0），"
                     "queue 分支零覆盖")
    if fails:
        raise AssertionError("S_DAG FAIL: %s" % "; ".join(fails[:6]))
    return ("%d 个随机 DAG：list schedule/重叠判定/关键链恒等式/CPM 一致，"
            "%d 个出现 queue_cp>0" % (checked, queue_trials))


def check_coord_order_independence() -> str:
    """§3.6.2：协调判定与出列顺序无关——交换输入顺序不改变每个节点的 coord。

    两个同时启动、互相重叠的分支，无论谁先出列，都必须**各付**一份协调开销；
    如果判定用的是「出列时谁已经在跑」这种顺序相关写法，交换输入顺序就会翻转结果。
    """
    fails = []
    # 3 个并行分支 + 1 个 join：交换 auth/tests 的输入顺序，coord 集合必须不变
    ids_a = ["root", "auth", "tests", "join"]
    deps_a = [[], ["root"], ["root"], ["auth", "tests"]]
    ids_b = ["root", "tests", "auth", "join"]
    deps_b = [[], ["root"], ["root"], ["tests", "auth"]]
    dur_a = [10.0, 100.0, 40.0, 5.0]
    dur_b = [10.0, 40.0, 100.0, 5.0]
    sa = schedule.schedule_plan(schedule.Dag.from_ids_deps(ids_a, deps_a), dur_a, 2, 8.0)
    sb = schedule.schedule_plan(schedule.Dag.from_ids_deps(ids_b, deps_b), dur_b, 2, 8.0)
    coord_a = dict(zip(ids_a, sa.coord))
    coord_b = dict(zip(ids_b, sb.coord))
    for name in ("root", "auth", "tests", "join"):
        if coord_a[name] != coord_b[name]:
            fails.append("节点 %r 的 coord 随输入顺序变化：%r vs %r"
                         % (name, coord_a[name], coord_b[name]))
    if coord_a["auth"] != 8.0 or coord_a["tests"] != 8.0:
        fails.append("重叠的两分支应各付 8 s，实际 %r/%r"
                     % (coord_a["auth"], coord_a["tests"]))
    if coord_a["root"] != 0.0 or coord_a["join"] != 0.0:
        fails.append("不重叠的 root/join 不该付协调开销：%r/%r"
                     % (coord_a["root"], coord_a["join"]))
    # 收窄到 1 个 worker 后不再有并发区间 → coord 全为 0
    s1 = schedule.schedule_plan(schedule.Dag.from_ids_deps(ids_a, deps_a), dur_a, 1, 8.0)
    if any(c > 0 for c in s1.coord):
        fails.append("p=1 时 coord 必须强制为 0")
    if fails:
        raise AssertionError("COORD_ORDER FAIL: %s" % "; ".join(fails[:6]))
    return "auth/tests 各付 8 s，与出列顺序无关；p=1 时全为 0"


def check_cycle_is_exit3() -> str:
    """§3.6.1 第 1 步：Kahn 剩余入度非零 → exit 3（不是 7，也不是死循环）。"""
    fails = []
    try:
        schedule.Dag.from_ids_deps(["a", "b"], [["b"], ["a"]])
        fails.append("成环的 DAG 没有抛 CycleError")
    except schedule.CycleError as exc:
        if not exc.path or exc.path[0] != exc.path[-1]:
            fails.append("CycleError 的路径没有闭合：%r" % (exc.path,))
    params = support.params()
    code = 0
    try:
        loader.validate_plan({"schema_version": "2.0",
                              "tasks": [{"id": "a", "type": "plan", "size": 1,
                                         "depends_on": ["b"]},
                                        {"id": "b", "type": "plan", "size": 1,
                                         "depends_on": ["a"]}]}, params)
    except loader.EstimateError as exc:
        code = exc.code
    if code != loader.EXIT_INPUT:
        fails.append("环必须以 exit 3 拒绝，实际 %d" % code)
    # 自环也要拦住
    code = 0
    try:
        loader.validate_plan({"schema_version": "2.0",
                              "tasks": [{"id": "a", "type": "plan", "size": 1,
                                         "depends_on": ["a"]}]}, params)
    except loader.EstimateError as exc:
        code = exc.code
    if code != loader.EXIT_INPUT:
        fails.append("自环必须以 exit 3 拒绝，实际 %d" % code)
    if fails:
        raise AssertionError("CYCLE FAIL: %s" % "; ".join(fails[:6]))
    return "环/自环 → CycleError → exit 3"


def check_gate_modes_and_active_minutes() -> str:
    """三种闸门（sync/async/overnight）都来自 defaults，`active_minutes` 进 T_human。"""
    params = support.params()
    fails = []
    modes = ("sync", "async", "overnight")
    for mode in modes:
        gm = params["gate_modes"].get(mode)
        if gm is None:
            fails.append("gate_modes 缺 %s" % mode)
            continue
        plan = loader.validate_plan({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "a", "type": "implement", "size": 2, "gate_after": "g"}],
            "gates": [{"id": "g", "mode": mode, "count": 2}],
            "parallelism": {"max_workers": 2},
        }, params)
        res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["test"])
        if res["point"]["T_gate_s"] != gm["median_s"] * 2:
            fails.append("%s: T_gate=%r != median_s*count=%r"
                         % (mode, res["point"]["T_gate_s"], gm["median_s"] * 2))
        if res["point"]["T_human_s"] != gm["active_minutes"] * 60.0 * 2:
            fails.append("%s: T_human=%r != active_minutes*60*count=%r"
                         % (mode, res["point"]["T_human_s"], gm["active_minutes"] * 60.0 * 2))
        # MC 侧的人工注意力是**固定值**（不采样、不乘 factor），必须与点估计同值
        mc_human = res["intervals"]["T_human"]
        for q in ("P10", "P50", "P95"):
            if mc_human[q] != gm["active_minutes"] * 60.0 * 2:
                fails.append("%s: intervals.T_human.%s=%r != active_minutes*60*count"
                             % (mode, q, mc_human[q]))
        if res["point"]["T_gate_s"] <= 0:
            fails.append("%s: 闸门等待必须为正" % mode)
    # §3.6.3：T_gate 是**关键链**闸门等待。挂在非关键分支上的闸门不得计入 elapsed，
    # 但必须出 warning（不静默丢）。
    plan = loader.validate_plan({
        "schema_version": "2.0", "model": "sonnet-2026",
        "tasks": [{"id": "root", "type": "plan", "size": 2},
                  {"id": "long", "type": "implement", "size": 20, "depends_on": ["root"]},
                  {"id": "short", "type": "docs", "size": 1, "depends_on": ["root"],
                   "gate_after": "g"},
                  {"id": "join", "type": "review", "size": 1,
                   "depends_on": ["long", "short"]}],
        "gates": [{"id": "g", "mode": "async", "count": 1}],
        "parallelism": {"max_workers": 2},
    }, params)
    res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["test"])
    if res["point"]["T_gate_s"] != 0.0:
        fails.append("挂在非关键分支上的闸门不得计入 T_gate，实际 %r"
                     % res["point"]["T_gate_s"])
    # MC 侧也要按键链过滤（否则每个样本都把闸门加进去了）
    if res["intervals"]["T_gate"]["P50"] != 0.0:
        fails.append("MC 的 T_gate.P50 应为 0（闸门不在关键链上），实际 %r"
                     % res["intervals"]["T_gate"]["P50"])
    if "long" not in res["critical_chain"]:
        fails.append("关键链应包含长分支 long，实际 %s" % res["critical_chain"])
    if not any("'g'" in w for w in res["warnings"]):
        fails.append("非关键链闸门必须出 warning：%s" % res["warnings"])

    # N1（S2 评审）：§3.6.3 写的是 `T_human = Σ_g count_g·active_minutes_g·60`，
    # **没有**「关键链」限定词——闸门挂在多长的分支上，人都得等它。点估计此前与
    # `T_gate` 共用 `chain_gates`，于是非关键链闸门上给出 T_human=0，而 MC（按
    # `active_gates`）给出 1800 s：点估计与 MC 口径不一致。
    gm = params["gate_modes"]["async"]
    expect_human = gm["active_minutes"] * 60.0 * 1     # count=1
    if res["point"]["T_human_s"] != expect_human:
        fails.append("非关键链闸门的人工注意力必须计入 T_human：点估计 %r != Σ count·active_minutes·60 = %r"
                     % (res["point"]["T_human_s"], expect_human))
    for q in ("P10", "P50", "P95"):   # MC 侧 T_human 是固定值，四档全等
        if res["point"]["T_human_s"] != res["intervals"]["T_human"][q]:
            fails.append("点估计 T_human=%r 与 intervals.T_human.%s=%r 口径不一致"
                         % (res["point"]["T_human_s"], q, res["intervals"]["T_human"][q]))
    # 但 `T_gate` 仍是**关键链**闸门等待（§3.6.3 明写），上面已断言它必须是 0——
    # 两条公式不得因为「统一口径」而被合并成同一个闸门集合。

    # N3（S2 评审）：非关键链闸门的 warning 不能写死「它不拉长日历 elapsed」——
    # MC 每样本的关键链会随 duration 抽样翻转，该闸门会进部分样本的 elapsed。
    warn_g = [w for w in res["warnings"] if "'g'" in w]
    if warn_g:
        w = warn_g[0]
        if "不拉长日历" in w:
            fails.append("warning 不能说闸门『不拉长日历 elapsed』（MC 里它会进部分样本）：%s" % w)
        if "逐样本翻转" not in w or "部分样本" not in w:
            fails.append("warning 必须说明 MC 中关键链逐样本翻转、闸门进部分样本的 elapsed：%s" % w)

    # control：把闸门挂到关键链的末端，T_gate 必须计入（防止上面靠「恒 0」通过）
    plan2 = loader.validate_plan({
        "schema_version": "2.0", "model": "sonnet-2026",
        "tasks": [{"id": "root", "type": "plan", "size": 2},
                  {"id": "long", "type": "implement", "size": 20, "depends_on": ["root"],
                   "gate_after": "g"}],
        "gates": [{"id": "g", "mode": "async", "count": 1}],
        "parallelism": {"max_workers": 2},
    }, params)
    res2 = cli.build_result(params, plan2, seed=42, samples=200, params_layers=["test"])
    if res2["point"]["T_gate_s"] != params["gate_modes"]["async"]["median_s"]:
        fails.append("关键链上的闸门必须计入 T_gate，实际 %r" % res2["point"]["T_gate_s"])
    if fails:
        raise AssertionError("GATE_MODES FAIL: %s" % "; ".join(fails[:6]))
    return "sync/async/overnight 的 median_s 与 active_minutes 全部生效；非关键链闸门不计入"


def check_classification() -> str:
    """§3.8.1：所有份额以 `T_elapsed` 为分母，另报 agent 内部分布（分母 `T_agent`）。

    标签本身对分母不敏感（四个份额同比例缩放不改变排序），所以**必须断言份额数值**，
    否则把分母换成 T_agent 也不会有任何测试变红。
    """
    from agent_estimate import model
    params = support.params()
    plan = loader.validate_plan({
        "schema_version": "2.0", "model": "sonnet-2026",
        "tasks": [{"id": "a", "type": "implement", "size": 4, "gate_after": "g"},
                  {"id": "b", "type": "test-run", "size": 2, "depends_on": ["a"]}],
        "gates": [{"id": "g", "mode": "sync", "count": 1}],
        "parallelism": {"max_workers": 2},
    }, params)
    res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["test"])
    bd = res["breakdown"]
    el = res["point"]["T_elapsed_s"]
    ag = res["point"]["agent_wall_s"]
    shares = res["classification"]["shares"]
    agent_shares = res["classification"]["agent_shares"]
    fails = []
    for key, cp in (("llm", bd["llm_cp_s"]), ("tool", bd["tool_cp_s"]),
                    ("coord", bd["coord_cp_s"]), ("gate", bd["gate_cp_s"]),
                    ("queue", bd["queue_cp_s"])):
        if key not in shares:
            fails.append("shares 缺 %r 项（§3.6.4 的 queue_cp 必须进份额）" % key)
            continue
        if abs(shares[key] - cp / el) > 1e-12:
            fails.append("shares[%r]=%r != cp/T_elapsed=%r" % (key, shares[key], cp / el))
        # agent 内部分布只对 agent 覆盖的四项定义（闸门不是 agent 内部时间，§3.8.1）
        if key != "gate" and abs(agent_shares[key] - cp / ag) > 1e-12:
            fails.append("agent_shares[%r]=%r != cp/T_agent=%r"
                         % (key, agent_shares[key], cp / ag))

    # N2（S2 评审）：§3.8.1 的四项份额写在 §3.6.4 的 `queue_cp` 之前，`queue_cp>0`
    # 时份额和 < 1（p=1 的 G04 只有 0.4553，**55% 去向不明**），而 `dominant_share`
    # 与 `mixed(a/b)` 都建立在这套不完整份额上。加上 s_queue 后两处恒等式都要求 ==1：
    #   llm+tool+coord+queue+gate == T_elapsed（shares）
    #   llm+tool+coord+queue      == T_agent （agent_shares）
    tot = sum(shares.values())
    if abs(tot - 1.0) > 1e-9:
        fails.append("shares 之和必须为 1（相对误差 <1e-9），实际 %r" % tot)
    atot = sum(agent_shares.values())
    if abs(atot - 1.0) > 1e-9:
        fails.append("agent_shares 之和必须为 1（相对误差 <1e-9），实际 %r" % atot)
    # control：默认参数下 queue=0，份额和也必须仍然是 1（不能靠 queue 项凑数）
    if abs(bd["llm_cp_s"] + bd["tool_cp_s"] + bd["coord_cp_s"] + bd["queue_cp_s"]
           + bd["gate_cp_s"] - el) > 1e-9 * max(1.0, el):
        fails.append("五项分解不闭合")

    # 真正能测到 queue 份额的场景：p=1 的 G04——单 worker 下 auth 挡住 tests，
    # 关键链上出现 350 s 的自旋，queue 是**最大**份额，标签必须是 queue-bound。
    _c, g04_inp, _p2 = _g04_plan(params)
    plan_p1 = loader.validate_plan({
        "schema_version": "2.0", "model": g04_inp["model"],
        "tasks": [{"id": t["id"], "type": t["type"], "size": t["size"],
                   "depends_on": t.get("depends_on", [])} for t in g04_inp["tasks"]],
        "gates": g04_inp["gates"],
        "parallelism": {"max_workers": 1},
    }, params)
    p1 = cli.build_result(params, plan_p1, seed=42, samples=200, params_layers=["test"])
    bd1, s1 = p1["breakdown"], p1["classification"]["shares"]
    if bd1["queue_cp_s"] <= 0:
        fails.append("p=1 的 G04 必须产生 worker 等待（否则测不到 queue 份额）")
    if abs(s1.get("queue", -1) - bd1["queue_cp_s"] / p1["point"]["T_elapsed_s"]) > 1e-12:
        fails.append("p=1：shares[queue]=%r != queue_cp/T_elapsed=%r"
                     % (s1.get("queue"), bd1["queue_cp_s"] / p1["point"]["T_elapsed_s"]))
    if abs(sum(s1.values()) - 1.0) > 1e-9:
        fails.append("p=1：shares 之和必须为 1，实际 %r" % sum(s1.values()))
    if abs(sum(p1["classification"]["agent_shares"].values()) - 1.0) > 1e-9:
        fails.append("p=1：agent_shares 之和必须为 1，实际 %r"
                     % sum(p1["classification"]["agent_shares"].values()))
    if p1["classification"]["label"] != "queue-bound":
        fails.append("p=1 的 G04 里 queue 是最大份额，标签必须是 queue-bound，实际 %r"
                     % p1["classification"]["label"])
    # F4（S2 收尾）：`model.classify()` 的 `dominant_share` 必须透传到 JSON。
    # 它是 mixed(a/b) 判定的诊断量（与次位差 <0.10 才 mixed），只复制
    # label/shares/agent_shares 会让读者以为它在输出里而其实没有。
    dom = p1["classification"].get("dominant_share")
    if dom is None:
        fails.append("F4: classification 缺 dominant_share（classify() 有返回却没透传）")
    elif abs(dom - max(s1.values())) > 1e-12:
        fails.append("F4: dominant_share=%r != max(shares)=%r" % (dom, max(s1.values())))
    elif abs(dom - p1["classification"]["shares"]["queue"]) > 1e-12:
        fails.append("F4: dominant_share 必须是首位（queue）的份额，实际 %r" % dom)

    # mixed(a/b)：前两名差 <0.10。用 tl 覆盖把 tool 调到与 llm 相等，制造一个真实平局。
    node = model.estimate_node(params, "sonnet-2026", "implement", 1)
    w = params["work_types"]["implement"]
    tl_even = node["T_llm_s"] / (node["n_exec"] * w["th"] * w["tc_w"])
    tuned = loader.merge_local(params, {"work_types": {"implement": {"tl": tl_even}}})
    plan2 = loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                  "tasks": [{"id": "a", "type": "implement", "size": 1}]},
                                 tuned)
    one = cli.build_result(tuned, plan2, seed=42, samples=200, params_layers=["test"])
    label = one["classification"]["label"]
    if not (label.startswith("mixed(") and "llm" in label and "tool" in label):
        fails.append("T_llm≈T_tool 时应为 mixed(llm/tool)，实际 %r" % label)
    # control：默认参数下 implement 明显偏 tool → 必须是 xxx-bound，不是 mixed
    default = model.classify(10.0, 90.0, 0.0, 0.0, 100.0, 100.0)["label"]
    if default != "tool-bound":
        fails.append("control：llm=10/tool=90 应为 tool-bound，实际 %r" % default)
    # §3.8.1：T_elapsed=0 时输出 undefined-zero-duration，不除零
    zero = model.classify(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    if zero["label"] != "undefined-zero-duration":
        fails.append("T_elapsed=0 时应为 undefined-zero-duration，实际 %r" % zero["label"])

    # 「**任意 DAG** 下份额和 ≈ 1」：随机结构 × 随机 worker 数 × 有/无闸门，
    # 相对误差 <1e-9。这是 N2 的验收条件，必须扫过各种 queue_cp>0 的组合，
    # 而不是只在一条手工 plan 上成立。
    rng = random.Random(4242)
    types = sorted(params["work_types"])
    modes = sorted(params["gate_modes"])
    for trial in range(20):
        n = 3 + trial % 6
        ids = ["t%d" % i for i in range(n)]
        deps = [[ids[j] for j in range(i) if rng.random() < 0.3] for i in range(n)]
        tasks = [{"id": ids[i], "type": types[i % len(types)], "size": 1 + i % 5,
                  "depends_on": deps[i]} for i in range(n)]
        gates = []
        if trial % 2 == 0:
            gates.append({"id": "g", "mode": modes[trial % len(modes)],
                          "count": 1 + trial % 2})
            tasks[-1]["gate_after"] = "g"
        plan_r = loader.validate_plan({
            "schema_version": "2.0", "model": "sonnet-2026", "tasks": tasks,
            "gates": gates, "parallelism": {"max_workers": 1 + trial % 4}}, params)
        rr = cli.build_result(params, plan_r, seed=42, samples=100, params_layers=["t"])
        for name in ("shares", "agent_shares"):
            sh = rr["classification"][name]
            if not sh:
                continue
            tot_r = sum(sh.values())
            if abs(tot_r - 1.0) > 1e-9:
                fails.append("随机 DAG %d（p=%d）：%s 之和 %r != 1"
                             % (trial, 1 + trial % 4, name, tot_r))
    if fails:
        raise AssertionError("CLASSIFY FAIL: %s" % "; ".join(fails[:6]))
    return "份额分母=T_elapsed / agent 份额分母=T_agent / mixed(a/b) / 零时长 全部符合"


def check_parallel_token_overhead() -> str:
    """§3.6.5：并行 token 增量由**真实 DAG 的并发分支组**决定，不是 `max_workers`。

    两个方向都要钉住：
      * 串行链（p 再大也只有 1 个分支）→ `branches=1`、增量为 0；
      * 两个并行分支 → `branches=2`、增量 `(2−1)·(ctx_shared + messages_per_branch·d_msg)`。
    """
    params = support.params()
    par = params["parallel"]
    fails = []

    chain_tasks = [{"id": "a", "type": "implement", "size": 3},
                   {"id": "b", "type": "review", "size": 1, "depends_on": ["a"]},
                   {"id": "c", "type": "docs", "size": 1, "depends_on": ["b"]}]
    chain_plan = loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                       "tasks": chain_tasks,
                                       "parallelism": {"max_workers": 4}}, params)
    chain = cli.build_result(params, chain_plan, seed=42, samples=200, params_layers=["t"])
    if chain["parallel"]["fork_branches"] != 1:
        fails.append("串行链的并发分支组应为 1，实际 %r" % chain["parallel"]["fork_branches"])
    if chain["parallel"]["parallel_token_overhead"] != 0:
        fails.append("串行链的并行 token 增量应为 0，实际 %r"
                     % chain["parallel"]["parallel_token_overhead"])
    if chain["parallel"]["serial"]["Ti_total"] != chain["parallel"]["parallel"]["Ti_total"]:
        fails.append("没有并发分支时并行 Ti 必须等于串行 Ti（不该凭空加 token）")

    fan_plan = loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                     "tasks": [{"id": "root", "type": "plan", "size": 2},
                                               {"id": "x", "type": "implement", "size": 8,
                                                "depends_on": ["root"]},
                                               {"id": "y", "type": "test-write", "size": 8,
                                                "depends_on": ["root"]}],
                                     "parallelism": {"max_workers": 2}}, params)
    fan = cli.build_result(params, fan_plan, seed=42, samples=200, params_layers=["t"])
    expect = (par["ctx_shared"] + par["messages_per_branch"] * par["d_msg"])
    if fan["parallel"]["fork_branches"] != 2:
        fails.append("两个并行分支的并发分支组应为 2，实际 %r"
                     % fan["parallel"]["fork_branches"])
    if fan["parallel"]["parallel_token_overhead"] != expect:
        fails.append("并行 token 增量应为 %r，实际 %r"
                     % (expect, fan["parallel"]["parallel_token_overhead"]))
    if fan["parallel"]["parallel"]["Ti_total"] != (fan["parallel"]["serial"]["Ti_total"]
                                                   + expect):
        fails.append("并行 Ti = 串行 Ti + 增量 必须成立")
    # 并行只重复装载共享上下文，不重复装载子任务 c0：增量必须远小于串行 Ti
    if expect >= fan["parallel"]["serial"]["Ti_total"] / 2:
        fails.append("并行 token 增量 %r 不应达到串行 token 的一半（口径可疑）" % expect)
    if fails:
        raise AssertionError("S_PARALLEL FAIL: %s" % "; ".join(fails[:6]))
    return ("串行链 branches=1/增量 0；两分支 branches=2/增量 %d（来自 DAG 而非 max_workers）"
            % expect)


def check_s2_review_fixes() -> str:
    """S2 评审的 S1–S6 + N3：每一项都有一条能被变异打红的断言。

    * **S1** `branches = min(max_workers, DAG 结构最大宽度)`——与样本无关的**上界**；
    * **S2** `total_work_s` 与 tasks 顺序无关（逐位）；
    * **S3** 1500 节点闭环 → `CycleError` → exit 3（不是 `RecursionError` → exit 7）；
    * **S4** 零长度区间与 `max_concurrency` 口径一致；
    * **S5** `depends_on` 重复项不再被静默接受；
    * **S6** 小于半格的份额不粗化成 `0%`；
    * **N3** 分支近等长时点估计 `T_gate=0` 而 MC 把闸门计入部分样本的 elapsed。
    """
    params = support.params()
    fails = []
    notes = []

    # --- S1：branches = min(max_workers, 结构最大宽度)，且是真实并发上界 ------
    rng = random.Random(20261208)
    s1_trials = s1_draws = 0
    for trial in range(60):
        n = 2 + trial % 9
        dag = _random_dag(rng, n, edge_prob=0.35)
        width = dag.max_width()
        mw = 1 + trial % 4
        dur = [rng.uniform(1.0, 120.0) for _ in range(n)]
        sched = schedule.schedule_plan(dag, dur, mw, 0.0)
        branches = sched.fork_branches()
        if branches != min(mw, width):
            fails.append("trial %d: branches=%d != min(max_workers=%d, 结构宽度=%d)"
                         % (trial, branches, mw, width))
        if branches > width:
            fails.append("trial %d: branches=%d 超过结构最大宽度 %d" % (trial, branches, width))
        if branches > mw:
            fails.append("trial %d: branches=%d 超过 max_workers=%d" % (trial, branches, mw))
        # 结构宽度必须覆盖**任意** duration 抽样下的真实并发，否则它不是上界
        for _ in range(30):
            d2 = [rng.uniform(0.5, 200.0) for _ in range(n)]
            st, _f = schedule.list_schedule(dag, d2, mw, None)
            conc = schedule.max_concurrency(st, d2)
            if conc > width:
                fails.append("trial %d: 实际并发 %d > 结构最大宽度 %d（宽度不是上界）"
                             % (trial, conc, width))
            if conc > branches:
                fails.append("trial %d: 实际并发 %d > branches=%d（branches 低估 token 增量）"
                             % (trial, conc, branches))
            s1_draws += 1
        s1_trials += 1
    # 最大反链的实现（位集闭包 + 匹配）与「枚举子集」的定义式逐位一致（小 DAG 可暴力）
    brute_bad = 0
    rng_b = random.Random(11)
    for trial in range(40):
        dag_b = _random_dag(rng_b, 2 + trial % 6, edge_prob=0.3)
        if dag_b.max_width() != _brute_max_antichain(dag_b):
            brute_bad += 1
            fails.append("trial %d: max_width=%d != 暴力枚举最大反链 %d"
                         % (trial, dag_b.max_width(), _brute_max_antichain(dag_b)))
    # 判别力用例 1：两分支扇出 —— branches 必须是 2（不是 max_workers，也不是 1）
    dag_fan = schedule.Dag.from_ids_deps(["r", "a", "b", "j"],
                                         [[], ["r"], ["r"], ["a", "b"]])
    sched_fan = schedule.schedule_plan(dag_fan, [1.0, 100.0, 1.0, 2.0], 8, 0.0)
    if sched_fan.fork_branches() != 2:
        fails.append("两分支 DAG 的 branches 必须是 2，实际 %d" % sched_fan.fork_branches())
    # 判别力用例 2：同一组点估计 duration 下「真实并发」可能只有 3 路，结构宽度是 4——
    # 换成别的 duration（右图那组）同一 DAG 就能跑出 4 路。旧实现（点估计 duration 下的
    # 并发数）会给出 3，于是 4 路的样本上 token 增量被低估。
    dag_lw = schedule.Dag.from_ids_deps(
        ["n0", "n1", "n2", "n3", "n4", "n5"],
        [[], [], [], ["n2"], ["n2"], ["n1", "n4"]])
    dur_eq = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
    dur_lw = [3.0, 5.0, 1.0, 5.0, 5.0, 3.0]
    st_eq, _f = schedule.list_schedule(dag_lw, dur_eq, dag_lw.n, None)
    st_lw, _f = schedule.list_schedule(dag_lw, dur_lw, dag_lw.n, None)
    conc_eq = schedule.max_concurrency(st_eq, dur_eq)
    conc_lw = schedule.max_concurrency(st_lw, dur_lw)
    if (conc_eq, conc_lw) != (3, 4):
        fails.append("判别力用例 2 失效：两组 duration 的真实并发应为 (3, 4)，实际 %r"
                     % ((conc_eq, conc_lw),))
    if dag_lw.max_width() != 4:
        fails.append("判别力用例 2 失效：最大反链应为 4，实际 %d" % dag_lw.max_width())
    if schedule.schedule_plan(dag_lw, dur_eq, dag_lw.n, 0.0).fork_branches() != 4:
        fails.append("判别力用例 2 失效：branches 必须是结构宽度 4（旧口径会给 3）")
    # 判别力用例 3：**「拓扑分层后每层节点数取最大」不是上界**——这是 S1 评审括号里
    # 给的定义，上面这条 DAG 就是反例：层宽 3，真实并发 4。
    if dag_lw.level_width() != 3:
        fails.append("判别力用例 3 失效：层宽应为 3，实际 %d" % dag_lw.level_width())
    if dag_lw.level_width() >= conc_lw:
        fails.append("判别力用例 3 失效：层宽本应被真实并发越过（%d vs %d）"
                     % (dag_lw.level_width(), conc_lw))
    notes.append("S1 %d 个随机 DAG × %d 组 duration：branches = min(p, 最大反链) "
                 "且从未被真实并发越过（层宽则会被越过）" % (s1_trials, s1_draws))

    # --- S2：total_work_s 与 tasks 输入顺序无关（逐位） ---------------------
    g04_case = support.case("G04_PARALLEL_DAG_POINT")
    g04_inp = g04_case["input"]

    def _plan_with(tasks_in):
        return loader.validate_plan({
            "schema_version": "2.0", "model": g04_inp["model"],
            "tasks": [{"id": t["id"], "type": t["type"], "size": t["size"],
                       "depends_on": t.get("depends_on", []),
                       **({"gate_after": t["gate_after"]} if t.get("gate_after") else {})}
                      for t in tasks_in],
            "gates": g04_inp["gates"],
            "parallelism": {"max_workers": g04_inp["max_workers"],
                            "coordination_steps": g04_inp["coordination_steps"]},
        }, params)

    base = cli.build_result(params, _plan_with(g04_inp["tasks"]),
                            seed=42, samples=100, params_layers=["test"])
    base_repr = repr(base["point"]["total_work_s"])
    variants = [list(reversed(g04_inp["tasks"]))]
    shuffled = list(g04_inp["tasks"])
    for _ in range(4):                       # 再抽 4 个乱序（固定种子，可复现）
        rng.shuffle(shuffled)
        variants.append(list(shuffled))
    for k, tasks_v in enumerate(variants):
        got = cli.build_result(params, _plan_with(tasks_v),
                               seed=42, samples=100, params_layers=["test"])
        if repr(got["point"]["total_work_s"]) != base_repr:
            fails.append("S2: 第 %d 个排列的 total_work_s=%r != %r（逐位必须相同）"
                         % (k, got["point"]["total_work_s"], base_repr))
    notes.append("S2 5 个 tasks 排列的 total_work_s 全部逐位相同（%s）" % base_repr)

    # --- S3：1500 节点闭环 → CycleError，且经 CLI 是 exit 3 -----------------
    big_n = 1500
    big_ids = ["n%d" % i for i in range(big_n)]
    big_deps = [["n%d" % ((i - 1) % big_n)] for i in range(big_n)]
    try:
        schedule.Dag.from_ids_deps(big_ids, big_deps)
        fails.append("S3: %d 节点闭环没有抛 CycleError" % big_n)
    except schedule.CycleError as exc:
        if len(exc.path) != big_n + 1 or exc.path[0] != exc.path[-1]:
            fails.append("S3: 环路径应闭合且长度 %d，实际 %d（%s…）"
                         % (big_n + 1, len(exc.path), exc.path[:3]))
    except RecursionError:
        fails.append("S3: %d 节点闭环触发 RecursionError（_find_cycle 必须改迭代 DFS）"
                     % big_n)
    import contextlib
    import io
    import json as _json
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "cycle_plan.json")
        with open(path, "w", encoding="utf-8") as fh:
            _json.dump({"schema_version": "2.0",
                        "tasks": [{"id": "n%d" % i, "type": "plan", "size": 1,
                                   "depends_on": ["n%d" % ((i - 1) % big_n)]}
                                  for i in range(big_n)]}, fh)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            rc = cli.main(["estimate", "--plan", path, "--samples", "100"])
        # 报错文案必须截断：1500 节点的环不该往 stderr 倒 1500 个 id
        if len(buf.getvalue()) > 400:
            fails.append("S3: 环的报错文案没有截断（%d 字节）" % len(buf.getvalue()))
    if rc != loader.EXIT_INPUT:
        fails.append("S3: %d 节点闭环经 CLI 必须是 exit 3，实际 %d" % (big_n, rc))
    notes.append("S3 %d 节点环 → CycleError → exit 3" % big_n)

    # --- S4：零长度区间在重叠判定与并发统计上口径一致 -----------------------
    dag_pair = schedule.Dag.from_ids_deps(["a", "b"], [[], []])
    if schedule.overlapping_exec(dag_pair, [5.0, 0.0], [0.0, 10.0]) != [False, False]:
        fails.append("S4: [5,5) 与 [0,10) 不得判重叠（零长度区间不占时间）")
    if schedule.max_concurrency([5.0, 0.0], [0.0, 10.0]) != 1:
        fails.append("S4: [5,5) 与 [0,10) 的并发数必须是 1")
    # control：正长度的重叠仍然要判出来（防止靠「恒 False」通过）
    if schedule.overlapping_exec(dag_pair, [0.0, 5.0], [10.0, 10.0]) != [True, True]:
        fails.append("S4 control: [0,10) 与 [5,15) 必须判重叠")
    if schedule.max_concurrency([0.0, 5.0], [10.0, 10.0]) != 2:
        fails.append("S4 control: [0,10) 与 [5,15) 的并发数必须是 2")
    notes.append("S4 零长度区间既不重叠也不并发，正长度仍判重叠")

    # --- S5：depends_on 重复项 ---------------------------------------------
    code = 0
    try:
        loader.validate_plan({"schema_version": "2.0",
                              "tasks": [{"id": "a", "type": "plan", "size": 1},
                                        {"id": "b", "type": "plan", "size": 1,
                                         "depends_on": ["a", "a"]}]}, params)
        fails.append("S5: duplicate depends_on=[\"a\",\"a\"] 未被拒绝")
    except loader.EstimateError as exc:
        code = exc.code
    if code != loader.EXIT_INPUT:
        fails.append("S5: 重复依赖必须以 exit 3 拒绝，实际 %d" % code)
    # 结构层也要去重（程序化调用方不走 validate_plan）：
    # 入度必须是 1，而不是被 `["a","a"]` 抬成 2 再减两次。
    d_dup = schedule.Dag.from_ids_deps(["a", "b"], [[], ["a", "a"]])
    if d_dup.deps != [[], [0]]:
        fails.append("S5: Dag 层没有去重 depends_on，实际 %r" % (d_dup.deps,))
    st_dup, fi_dup = schedule.list_schedule(d_dup, [10.0, 5.0], 2, None)
    if st_dup != [0.0, 10.0] or fi_dup != [10.0, 15.0]:
        fails.append("S5: 去重后调度应仍是 a→b 串行，实际 %r/%r" % (st_dup, fi_dup))
    notes.append("S5 重复依赖 → exit 3；Dag 层同时去重")

    # --- S6：小百分比不得粗化成 0% -----------------------------------------
    if render.coarse_share(0.0) != "0%":
        fails.append("S6: 真 0 必须印 0%%，实际 %r" % render.coarse_share(0.0))
    if render.coarse_share(0.005) != "<1%":
        fails.append("S6: 0.5%% 应粗化为 <1%%，实际 %r" % render.coarse_share(0.005))
    for small in (0.0239234, 0.0123):        # G04 的 token_cost 就是 2.39%
        got = render.coarse_share(small)
        if got == "0%":
            fails.append("S6: %r 被粗化成 0%%（假的 0，真值 %.2f%%）" % (small, small * 100))
    if render.coarse_share(0.7481) != "75%":
        fails.append("S6: 0.7481 应仍为 75%%，实际 %r" % render.coarse_share(0.7481))
    text = render.render_text(base)
    if "占串行 token 0%" in text:
        fails.append("S6: 文本渲染仍把非零的并行 token 增量印成 0%")
    if "占串行 token %s" % render.coarse_share(base["parallel"]["token_cost"]) not in text:
        fails.append("S6: 文本里的并行 token 占比与 coarse_share 不一致")
    notes.append("S6 2.39%% → %r（不是 0%%）" % render.coarse_share(0.0239234))

    # --- N3：分支近等长 → 点估计 T_gate=0，MC 把闸门计入部分样本的 elapsed --
    # 两个等长 implement 分支，闸门挂 b1；join 的 depends_on 把 b2 排在前，
    # 于是点估计的关键链走 b2（不含闸门）→ T_gate=0。
    plan_eq = loader.validate_plan({
        "schema_version": "2.0", "model": "sonnet-2026",
        "tasks": [{"id": "root", "type": "plan", "size": 1},
                  {"id": "b1", "type": "implement", "size": 2, "depends_on": ["root"],
                   "gate_after": "g"},
                  {"id": "b2", "type": "implement", "size": 2, "depends_on": ["root"]},
                  {"id": "join", "type": "review", "size": 1,
                   "depends_on": ["b2", "b1"]}],
        "gates": [{"id": "g", "mode": "sync", "count": 1}],
        "parallelism": {"max_workers": 2},
    }, params)
    r_eq = cli.build_result(params, plan_eq, seed=42, samples=1000, params_layers=["test"])
    if r_eq["point"]["T_gate_s"] != 0.0:
        fails.append("N3: 这条用例的闸门必须在点估计的关键链之外（T_gate=0），实际 %r"
                     % r_eq["point"]["T_gate_s"])
    if r_eq["intervals"]["T_gate"]["P95"] <= 0:
        fails.append("N3: MC 里该闸门必须被计入部分样本的 elapsed，否则用例没有判别力")
    warn_eq = [w for w in r_eq["warnings"] if "'g'" in w]
    if not warn_eq:
        fails.append("N3: 非关键链闸门必须出 warning")
    else:
        w = warn_eq[0]
        if "不拉长日历" in w:
            fails.append("N3: warning 仍在说闸门『不拉长日历 elapsed』（对 MC 的部分样本是假话）")
        if "逐样本翻转" not in w or "部分样本" not in w:
            fails.append("N3: warning 必须写明 MC 中关键链逐样本翻转、闸门进部分样本：%s" % w)
    notes.append("N3 点估计 T_gate=0 / MC T_gate.P95=%.0f → warning 措辞已改"
                 % r_eq["intervals"]["T_gate"]["P95"])

    if fails:
        raise AssertionError("S2_FIXES FAIL: %s" % "; ".join(fails[:8]))
    return "；".join(notes)


CHECKS = {
    "G04": check_G04,
    "S_CLASSIFY": check_classification,
    "S_PARALLEL": check_parallel_token_overhead,
    "S_S2_FIXES": check_s2_review_fixes,
    "G05": check_G05,
    "G12": check_G12,
    "S_DAG": check_schedule_structure,
    "S_COORD": check_coord_order_independence,
    "S_CYCLE": check_cycle_is_exit3,
    "S_GATE_MODES": check_gate_modes_and_active_minutes,
}


class GoldenScheduleTest(unittest.TestCase):
    def test_golden_schedule_cases(self):
        for case_id, fn in CHECKS.items():
            with self.subTest(case=case_id):
                self.assertTrue(fn())


if __name__ == "__main__":
    unittest.main(verbosity=2)
