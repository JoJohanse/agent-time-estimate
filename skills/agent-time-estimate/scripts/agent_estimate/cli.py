"""cli.py — 命令行入口与结果装配（PLAN §2.1 / §2.4 / §9.2）。

S1 只实现 `estimate` 与 `params`；`calibrate`（S3）与 `coverage`（S4）明确失败而不是回落
（exit 3「输入非法：本阶段没有这条子命令」，绝不用 2——2 是启动器的环境守卫码）。

退出码一码一义（§2.2）：0 成功 / 2 环境或用法守卫 / 3 输入非法 / 4 beta_exec≥0.8 /
5 模型漂移 / 6 样本不足 / 7 内部不变量失败 / 8 单次输出超过 max_output_tokens。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from . import loader, model, render, sampling, schedule
from .loader import EstimateError, EXIT_ENV_GUARD, EXIT_INVARIANT, fail

TOOL_NAME = "agent-time-estimate"


# ---------------------------------------------------------------------------
# 结果装配
# ---------------------------------------------------------------------------

def _active_gates(params: dict, plan: dict) -> list:
    """被某个 task 的 `gate_after` 引用的闸门（gates 输入顺序）。"""
    return sampling.active_gates(plan["tasks"], plan["gates"])


def _chain_gates(plan: dict, chain_ids) -> list:
    """挂在**关键链**节点上的闸门（gates 输入顺序，按 id 去重）。

    §3.6.3：`T_gate` 是「关键链闸门等待」——挂在非关键分支上的闸门不拉长 elapsed。
    同一闸门被链上多个 task 引用时只算一次（Σ_g 是按闸门计的）。
    """
    chain = set(chain_ids)
    referenced = {t["gate_after"] for t in plan["tasks"]
                  if t["id"] in chain and t.get("gate_after")}
    return [g for g in plan["gates"] if g["id"] in referenced]


def point_gate_seconds(params: dict, gates) -> float:
    """闸门等待的点估计 = Σ median_s · count（对数正态的中位数就是 median_s）。"""
    total = 0.0
    for g in gates:
        total += params["gate_modes"][g["mode"]]["median_s"] * g["count"]
    return total


def point_human_seconds(params: dict, gates) -> float:
    """§3.6.3：`T_human = Σ_g count_g·active_minutes_g·60`，`Σ_g` 遍历**所有被引用的
    闸门**（= MC 侧 `sampling.active_gates` 的集合），不是只遍历关键链闸门。"""
    total = 0.0
    for g in gates:
        total += params["gate_modes"][g["mode"]]["active_minutes"] * 60.0 * g["count"]
    return total


def coordination_seconds(params: dict, plan: dict) -> float:
    """`coordination_steps · kc · t_coord_s`；`p=1` 时强制为 0（§3.6.2）。"""
    if plan["max_workers"] <= 1:
        return 0.0
    par = params["parallel"]
    return float(plan["coordination_steps"]) * float(par["kc"]) * float(par["t_coord_s"])


def build_result(params: dict, plan: dict, *, seed: int, samples: int,
                 params_layers: list) -> dict:
    """点估计 + MC + 分解 + 分类，装配成渲染层唯一的输入。"""
    calibrated = loader.calibration_mode(params) == "calibrated"
    nodes = []
    for t in plan["tasks"]:
        s_eff = params["work_types"][t["type"]]["s_eff"] if calibrated else None
        # 点估计：三角 size 取众数 m（model.point_size，与 PERT 的 M 同义）
        node = model.estimate_node(params, plan["model"], t["type"], t["size"], s_eff=s_eff)
        # 但 JSON 消费者要看到原始三点，别让点估计把它降维成一个数
        node["size"] = t["size"]
        node["id"] = t["id"]
        node["depends_on"] = list(t["depends_on"])
        node["gate_after"] = t["gate_after"]
        nodes.append(node)

    # --- §3.6 调度：资源约束 list schedule + 协调两遍判定 -------------------
    dag = plan.get("dag") or schedule.Dag.from_tasks(plan["tasks"])
    durations = [n["T_llm_s"] + n["T_tool_s"] for n in nodes]
    coord_seconds = coordination_seconds(params, plan)
    sched = schedule.schedule_plan(dag, durations, plan["max_workers"], coord_seconds)
    for i, node in enumerate(nodes):
        node["coord_s"] = sched.coord[i]
        node["start_s"] = sched.started[i]
        node["finish_s"] = sched.finished[i]

    chain_ids = dag.chain_ids(sched.chain)
    chain_gates = _chain_gates(plan, chain_ids)
    gate_s = point_gate_seconds(params, chain_gates)
    # §3.6.3 的两个公式口径**不同**，不能共用同一个闸门集合：
    #   `T_gate  = 关键链闸门等待`——非关键分支上的闸门不拉长日历 elapsed；
    #   `T_human = Σ_g count_g·active_minutes_g·60`——**没有**「关键链」限定词：
    #   闸门挂在哪条分支上，人都得等它，人工注意力因此按**所有被引用的闸门**求和。
    # 此前两条都用了 `chain_gates`，`T_human` 在非关键链闸门上给出 0，而 MC 侧
    # （`sampling` 用 `active_gates`）给 1800 s——点估计与 MC 口径不一致（S2 评审 N1）。
    human_s = point_human_seconds(params, _active_gates(params, plan))

    # --- §3.6.4 去向分解按关键链（不是全节点求和）---------------------------
    llm_cp = math.fsum(nodes[i]["T_llm_s"] for i in sched.chain)
    tool_cp = math.fsum(nodes[i]["T_tool_s"] for i in sched.chain)
    coord_cp = math.fsum(sched.coord[i] for i in sched.chain)
    queue_cp = sched.queue_cp
    total_work_s = sched.total_work
    T_agent = sched.agent_wall
    T_elapsed = T_agent + gate_s

    if abs((llm_cp + tool_cp + coord_cp + queue_cp + gate_s) - T_elapsed) > 1e-6 * max(1.0, T_elapsed):
        fail(EXIT_INVARIANT,
             "去向分解不闭合：llm_cp+tool_cp+coord_cp+queue_cp+gate_cp=%r != T_elapsed=%r"
             % (llm_cp + tool_cp + coord_cp + queue_cp + gate_s, T_elapsed))

    classification = model.classify(llm_cp, tool_cp, coord_cp, gate_s, T_elapsed, T_agent,
                                   queue_cp)
    shares = classification["shares"] or {"llm": 0.0, "tool": 0.0, "coord": 0.0,
                                          "gate": 0.0, "queue": 0.0}

    # --- §3.6.5 并行 token：并行不重复装载子任务 c0，而重复装载共享上下文 ---
    par = params["parallel"]
    branches = sched.fork_branches()
    token_overhead = (branches - 1) * (par["ctx_shared"]
                                       + par["messages_per_branch"] * par["d_msg"])
    # 与 `schedule_plan` 的 `total_work` 同理：逐项 `+=` 对输入顺序敏感，
    # `math.fsum` 的结果与顺序无关（S2 评审）。
    serial_T_agent = math.fsum(durations)
    serial_Ti = 0
    serial_To = 0
    for n in nodes:
        serial_Ti += n["Ti_total"]
        serial_To += n["To_total"]

    mc = sampling.run_mc(params, plan, seed=seed, samples=samples, dag=dag,
                         token_overhead=token_overhead)
    if mc["identity"]["max_elapsed_rel_error"] > 1e-9:
        fail(EXIT_INVARIANT,
             "逐样本恒等式 T_elapsed == T_agent + T_gate 失败（最大相对误差 %.3e）"
             % mc["identity"]["max_elapsed_rel_error"])
    if mc["identity"]["max_four_class_rel_error"] > 1e-6:
        fail(EXIT_INVARIANT,
             "四分类不变量在 MC 样本上失败（最大相对误差 %.3e）"
             % mc["identity"]["max_four_class_rel_error"])

    r_struct = plan_r_struct(nodes)
    max_node_share = max((n["T_work_s"] for n in nodes), default=0.0) / T_elapsed if T_elapsed else 0.0
    warnings = []
    if sched.unbounded and plan["max_workers"] > 1:
        warnings.append("max_workers=%d ≥ 节点数 %d：worker 不构成约束，等价 p=∞"
                        % (plan["max_workers"], dag.n))
    if plan["max_workers"] == 1 and len(plan["tasks"]) > 1:
        warnings.append("p=1 等于串行，按 §3.6.2 强制 coord=0，因此没有协调开销")
    if queue_cp > 0:
        # 不在 warning 里写原始秒数：LOW 置信的人读输出只允许量级（§4.2），
        # 精确值走 JSON 的 breakdown.queue_cp_s 与渲染层的粗化格式。
        warnings.append("关键链上存在 worker 等待（见 breakdown.queue_cp_s）："
                        "并行收益被资源约束吃掉，墙钟高于关键路径")
    # 孤儿闸门：声明了但没有 task 的 gate_after 引用它 → 计 0 等待，必须明说而不是静默
    active_gate_ids = {g["id"] for g in _active_gates(params, plan)}
    chain_gate_ids = {g["id"] for g in chain_gates}
    for g in plan["gates"]:
        if g["id"] not in active_gate_ids:
            warnings.append("闸门 %r 声明在 gates 里但没有任何 task 的 gate_after 引用它："
                            "T_gate 未计入该闸门（若本意是要等它，请把它挂到某个 task 上）"
                            % g["id"])
        elif g["id"] not in chain_gate_ids:
            # 措辞必须准确（S2 评审 N3）：点估计里这个闸门确实不在关键链上、T_gate 计 0，
            # 但 MC 的每样本关键链会随 duration 抽样翻转——两条近似等长的分支实测
            # 49%/51% 地轮流成为关键链，于是这个闸门落在一半样本的 elapsed 里。
            # 旧文案写死「它不拉长日历 elapsed」，对那 51% 的样本是**假话**，
            # 而 P95 反映的正是那些样本。
            warnings.append("闸门 %r 在点估计中不在关键链上：点估计的 T_gate 未计入该闸门"
                            "（§3.6.3 只计关键链闸门等待）。"
                            "MC 中若该闸门所在分支与其它分支长度相近，关键链会逐样本翻转，"
                            "该闸门会被计入**部分样本**的 elapsed——"
                            "看 T_gate/T_elapsed 的 P95 而不是只看点估计。"
                            "（人工注意力 T_human 不受此影响：它按所有被引用的闸门计，"
                            "与闸门在哪条分支上无关，§3.6.3）" % g["id"])
    defaulted_size = [t["id"] for t in plan["tasks"]
                      if t.get("size_source") == "size_prior"]
    if defaulted_size:
        warnings.append("任务 %s 未给 size：已回落到该类的 size_prior 三点先验"
                        "（§2.3，不要求 agent 猜基数）" % ", ".join(defaulted_size))
    review = model.r_struct_review(classification["label"], r_struct)
    if review:
        warnings.append(review)
    if mc["diagnostics"]["pf_rejection_rate"] > 0.01:
        warnings.append("pf 拒绝采样率 %.3f%% > 1%%，pf 上尾被截断，区间偏乐观"
                        % (100 * mc["diagnostics"]["pf_rejection_rate"]))

    confidence = "LOW"  # PLAN §4.2：先验未经 trace 替换时不得高于 LOW（S4 才分级）

    point = {
        "total_work_s": total_work_s,
        "agent_wall_s": T_agent,
        "T_gate_s": gate_s,
        "T_elapsed_s": T_elapsed,
        "T_human_s": human_s,
        "coord_s": math.fsum(sched.coord),
        "queue_s": queue_cp,
        "Ti_total": serial_Ti,
        "To_total": serial_To,
        # 浮点求和一律 `math.fsum`：与 tasks 的输入顺序无关（S2 评审）
        "T_fresh": math.fsum(n["T_fresh"] for n in nodes),
        "T_cr": math.fsum(n["T_cr"] for n in nodes),
        "T_cw": math.fsum(n["T_cw"] for n in nodes),
        "billable_in_weighted": math.fsum(n["billable_in_weighted"] for n in nodes),
        "cost_usd": math.fsum(n["cost_usd"] for n in nodes),
        "n_exec_total": sum(n["n_exec"] for n in nodes),
        # §3.6.3：worker 空闲与并行重叠都不与总工作量凑 100%
        "worker_idle_s": sched.worker_idle(plan["max_workers"]),
        "parallel_overlap_s": sched.parallel_overlap(),
        "max_workers": plan["max_workers"],
        "workers_unbounded": sched.unbounded,
        "coordination_steps": plan["coordination_steps"],
        "coord_per_node_s": coord_seconds,
        "schedule_passes": sched.passes,
    }

    parallel_block = {
        "serial": {
            "T_agent_s": serial_T_agent,
            "Ti_total": serial_Ti,
            "To_total": serial_To,
            "coord_s": 0.0,
        },
        "parallel": {
            "T_agent_s": T_agent,
            "Ti_total": serial_Ti + token_overhead,
            "To_total": serial_To,
            "coord_s": math.fsum(sched.coord),
        },
        "fork_branches": branches,
        # 结构最大宽度（与样本无关的并发上界）：branches = min(max_workers, 本值)
        "struct_width": dag.max_width(),
        "parallel_token_overhead": token_overhead,
        "wall_gain": (serial_T_agent - T_agent) / serial_T_agent if serial_T_agent else 0.0,
        "token_cost": token_overhead / serial_Ti if serial_Ti else 0.0,
    }

    result = {
        "status": render.MAGIC_TOKEN,
        "tool": TOOL_NAME,
        "schema_version": "2.0",
        "stage": "S2-dag-scheduling",
        "title": plan["title"],
        "model": plan["model"],
        "mode": params.get("calibration_mode", "cold_start"),
        "confidence": confidence,
        "n_obs": params.get("n_obs", 0),
        "extrapolating": True,
        "params_layers": params_layers,
        "seed": seed,
        "samples": samples,
        "schedule_mode": schedule.MODE,
        "plan": {
            "tasks": [{"id": t["id"], "type": t["type"], "size": t["size"],
                       "size_source": t.get("size_source", "explicit"),
                       "depends_on": t["depends_on"], "gate_after": t["gate_after"]}
                      for t in plan["tasks"]],
            "gates": plan["gates"],
            "max_workers": plan["max_workers"],
            "coordination_steps": plan["coordination_steps"],
        },
        "nodes": [{k: n[k] for k in (
            "id", "type", "unit", "size", "beta_exec", "n_nom", "n_exec", "L", "Lp", "K",
            "last_segment_length", "segments", "Ti_normal", "Ti_compact", "Ti_total",
            "To_total", "T_fresh", "T_cr", "T_cw", "billable_in_weighted", "T_llm_s",
            "T_tool_s", "T_work_s", "T_cp_s", "cost_usd", "tc_w", "r_struct",
            "depends_on", "gate_after", "coord_s", "start_s", "finish_s",
            "n_retained_progress_steps", "n_discarded_progress_steps",
            "n_net_progress_steps")} for n in nodes],
        "point": point,
        "intervals": mc["intervals"],
        "critical_chain": chain_ids,
        "breakdown": {
            "llm_cp_s": llm_cp,
            "tool_cp_s": tool_cp,
            "coord_cp_s": coord_cp,
            "queue_cp_s": queue_cp,
            "gate_cp_s": gate_s,
            "T_cp_s": sum(nodes[i]["T_cp_s"] for i in sched.chain),
            "shares": shares,
            "identity_ok": True,
        },
        "parallel": parallel_block,
        "classification": {
            "label": classification["label"],
            "shares": shares,
            "agent_shares": classification.get("agent_shares", {}),
            # 首位份额本身也要透传：`model.classify()` 的注释说「`dominant_share` 与
            # `mixed(a/b)` 都建立在完整份额上」，此前只复制了 label/shares/agent_shares，
            # 读者会以为它就在输出里（S2 收尾 F4）。它也是 `mixed` 判定的诊断量：
            # 与次位差 < 0.10 时的 margin 只有 (top−second) 能看出来。
            "dominant_share": classification.get("dominant_share"),
        },
        "diagnostics": {
            "tool_p95_s": mc["diagnostics"]["tool_p95_s"],
            "pf_rejection_rate": mc["diagnostics"]["pf_rejection_rate"],
            "r_struct": r_struct,
            "max_node_share": max_node_share,
            "sigma_node": mc["sigma_node"],
            "sigma_sys": mc["sigma_sys"],
            "sigma_idio": mc["sigma_idio"],
        },
        "warnings": warnings,
    }

    _assert_invariants(result)
    return result


def plan_r_struct(nodes) -> float:
    """§3.8.2 结构信号，**plan 级**：`r_struct = Σ inference_calls / Σ tool_calls`。

    单节点的 `1/tc_w` 只在同类型时等价；跨类型 DAG 必须按调用数加权
    （G04：Σn_exec=26、Σn_exec·tc_w=26.9 → r_struct=0.9665）。
    """
    calls = 0
    tools = 0.0
    for n in nodes:
        calls += n["n_exec"]
        tools += n["n_exec"] * n["tc_w"]
    return calls / tools if tools else 0.0


def _assert_invariants(result: dict) -> None:
    """PLAN §9.2 的不变量，在点估计层逐条校验；违反即 exit 7。"""
    pt = result["point"]
    total = pt["T_fresh"] + pt["T_cr"] + pt["T_cw"]
    if abs(total - pt["Ti_total"]) > 1e-6 * max(1.0, pt["Ti_total"]):
        fail(EXIT_INVARIANT, "T_fresh+T_cr+T_cw=%r != Ti_total=%r" % (total, pt["Ti_total"]))
    bd = result["breakdown"]
    bsum = bd["llm_cp_s"] + bd["tool_cp_s"] + bd["coord_cp_s"] + bd["queue_cp_s"] + bd["gate_cp_s"]
    if abs(bsum - pt["T_elapsed_s"]) > 1e-6 * max(1.0, pt["T_elapsed_s"]):
        fail(EXIT_INVARIANT,
             "llm+tool+coord+queue+gate=%r != T_elapsed=%r" % (bsum, pt["T_elapsed_s"]))
    if abs((pt["agent_wall_s"] + pt["T_gate_s"]) - pt["T_elapsed_s"]) > 1e-9 * max(1.0, pt["T_elapsed_s"]):
        fail(EXIT_INVARIANT, "T_elapsed != T_agent + T_gate")
    # 关键链的第二个恒等式：链上的 llm+tool+coord + queue == T_agent
    # （关键链的定义就是这么来的；queue 是链上节点的 worker 等待，§3.6.4）
    chain_sum = bd["llm_cp_s"] + bd["tool_cp_s"] + bd["coord_cp_s"] + bd["queue_cp_s"]
    if abs(chain_sum - pt["agent_wall_s"]) > 1e-9 * max(1.0, pt["agent_wall_s"]):
        fail(EXIT_INVARIANT,
             "关键链不闭合：llm_cp+tool_cp+coord_cp+queue_cp=%r != T_agent=%r"
             % (chain_sum, pt["agent_wall_s"]))
    if bd["T_cp_s"] > bd["llm_cp_s"] + 1e-6 * max(1.0, bd["llm_cp_s"]):
        fail(EXIT_INVARIANT, "T_cp=%r 超过 llm_cp=%r" % (bd["T_cp_s"], bd["llm_cp_s"]))
    # §3.8.1 + §3.6.4：五项份额（llm/tool/coord/gate/**queue**）以 T_elapsed 为分母，
    # 和恒为 1；agent_shares 的 four 项以 T_agent 为分母，和也恒为 1。
    # 少任何一项都会让 `dominant_share` / `mixed(a/b)` 建立在残缺份额上（S2 评审 N2）。
    for name, shares, denom in (("shares", result["classification"]["shares"],
                                 pt["T_elapsed_s"]),
                                ("agent_shares", result["classification"]["agent_shares"],
                                 pt["agent_wall_s"])):
        if not shares:
            continue
        stot = math.fsum(shares.values())
        if abs(stot - 1.0) > 1e-9:
            fail(EXIT_INVARIANT, "%s 之和 %r != 1（分母 T=%r）" % (name, stot, denom))
    # §9.2：coord(v) > 0 ⟺ v 的执行区间与至少一个其它节点重叠（p=1 时恒为 0）
    coord_nodes = [n for n in result["nodes"] if n["coord_s"] > 0]
    if coord_nodes and pt["max_workers"] <= 1:
        fail(EXIT_INVARIANT, "p=1 时 coord 必须为 0，但 %d 个节点带协调开销"
             % len(coord_nodes))
    # 总工作量与墙钟必须分开且自洽：T_work_total ≥ T_agent（重叠掉的只是 worker 时间）
    if pt["total_work_s"] + 1e-9 < pt["agent_wall_s"]:
        fail(EXIT_INVARIANT, "总工作量 %r < 墙钟 %r（墙钟不可能超过总工作量）"
             % (pt["total_work_s"], pt["agent_wall_s"]))
    for node in result["nodes"]:
        if node["n_exec"] < 1:
            fail(EXIT_INVARIANT, "节点 %r: n_exec=%d < 1" % (node["id"], node["n_exec"]))
        if node["beta_exec"] >= loader.BETA_LIMIT:
            fail(EXIT_INVARIANT, "节点 %r: beta_exec=%.6g >= %.1f"
                 % (node["id"], node["beta_exec"], loader.BETA_LIMIT))
        if not (1 <= node["last_segment_length"] <= node["Lp"]):
            fail(EXIT_INVARIANT, "节点 %r: 末段长度 %d 不在 [1,%d]"
                 % (node["id"], node["last_segment_length"], node["Lp"]))


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------

def _parse_task_spec(spec: str) -> dict:
    if ":" not in spec:
        fail(loader.EXIT_INPUT, "--task 需要 type:size 形式，例如 implement:6 或 plan:1,3,6 收到 %r" % spec)
    wtype, raw = spec.split(":", 1)
    wtype = wtype.strip()
    raw = raw.strip()
    if not wtype:
        fail(loader.EXIT_INPUT, "--task %r 缺少 type" % spec)
    if "," in raw:
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) != 3:
            fail(loader.EXIT_INPUT, "--task %r: 三点 size 必须写成 o,m,p（如 1,3,8）" % spec)
        try:
            o, m, p = (float(x) for x in parts)
        except ValueError:
            fail(loader.EXIT_INPUT, "--task %r: size 三点必须是数字" % spec)
        return {"type": wtype, "size": {"o": o, "m": m, "p": p}}
    try:
        size = float(raw)
    except ValueError:
        fail(loader.EXIT_INPUT, "--task %r: size 必须是数字或 o,m,p，收到 %r" % (spec, raw))
    if size.is_integer():
        size = int(size)
    return {"type": wtype, "size": size}


def _plan_from_args(args) -> dict:
    if args.plan:
        plan = loader.load_plan_file(args.plan)
        if args.task:
            fail(loader.EXIT_INPUT, "--plan 与 --task 不能同时使用")
        return plan
    if not args.task:
        fail(loader.EXIT_INPUT, "需要 --plan <file> 或至少一个 --task type:size")
    tasks = []
    for i, spec in enumerate(args.task, start=1):
        parsed = _parse_task_arg_spec(spec, i)
        tasks.append(parsed)
    gates = []
    if args.gate_mode:
        gates.append({"id": "gate-1", "mode": args.gate_mode, "count": args.gate_count})
        tasks[-1]["gate_after"] = "gate-1"
    plan = {
        "schema_version": "2.0",
        "tasks": tasks,
        "gates": gates,
        "model": args.model,
        "parallelism": {"max_workers": args.max_workers},
    }
    if args.coordination_steps is not None:
        plan["parallelism"]["coordination_steps"] = args.coordination_steps
    if args.seed is not None:
        plan["seed"] = args.seed
    return plan


def _parse_task_arg_spec(spec: str, index: int) -> dict:
    task = _parse_task_spec(spec)
    task["id"] = "task-%d" % index
    task["depends_on"] = ["task-%d" % (index - 1)] if index > 1 else []
    return task


def cmd_estimate(args) -> int:
    params = loader.load_defaults()
    layers = ["L1 params/{work_types,models,prices}.json"]
    local_path = Path(args.params) if args.params else None
    if local_path is not None:
        if not local_path.is_file():
            fail(loader.EXIT_INPUT, "L2 参数文件不存在：%s" % local_path)
        local = loader.load_json_file(local_path, "L2 参数文件")
        params = loader.merge_local(params, local)
        layers.append("L2 %s" % local_path)
    else:
        default_local = loader.PARAMS_DIR / "local.json"
        if default_local.is_file():
            local = loader.load_json_file(default_local, "L2 参数文件")
            params = loader.merge_local(params, local)
            layers.append("L2 %s" % default_local)

    # --param-override 的内联覆盖必须在计算前真正合并进参数层（S1 评审 N2）：
    # 只在校验里用它、却拿原始 L1 去算，会让覆盖静默失效。
    override = getattr(args, "param_override", None)
    if override:
        params = loader.apply_param_overrides(params, override)
        layers.append("L3 --param-override %s"
                      % json.dumps(override, ensure_ascii=False, sort_keys=True))

    plan = _plan_from_args(args)
    plan = loader.validate_plan(plan, params)

    seed = args.seed if args.seed is not None else (
        plan["seed"] if plan["seed"] is not None else params["sampling"]["seed"])
    samples = args.samples if args.samples is not None else params["sampling"]["samples"]
    if samples < 100:
        fail(loader.EXIT_INPUT, "--samples 至少 100 才有意义，收到 %d" % samples)

    result = build_result(params, plan, seed=int(seed), samples=int(samples),
                          params_layers=layers)
    if args.format == "json":
        print(render.render_json(result))
    else:
        print(render.render_text(result))
    return loader.EXIT_OK


def cmd_params(args) -> int:
    params = loader.load_defaults()
    layers = ["L1 params/{work_types,models,prices}.json"]
    if args.params:
        path = Path(args.params)
        if not path.is_file():
            fail(loader.EXIT_INPUT, "L2 参数文件不存在：%s" % path)
        params = loader.merge_local(params, loader.load_json_file(path, "L2 参数文件"))
        layers.append("L2 %s" % path)
    doc = {
        "status": render.MAGIC_TOKEN,
        "layers": layers,
        "schema_version": params["schema_version"],
        "calibration_mode": params.get("calibration_mode", "cold_start"),
        "n_obs": params.get("n_obs", 0),
        "models": {name: {k: v for k, v in prof.items() if k != "provenance"}
                   for name, prof in params["model_profiles"].items()},
        "prices": params["price_profiles"],
        "work_types": {name: {k: v for k, v in w.items() if k not in ("provenance", "size_prior")}
                       for name, w in params["work_types"].items()},
        "sampling": {k: v for k, v in params["sampling"].items() if k != "provenance"},
        "gate_modes": {name: {k: v for k, v in g.items() if k != "provenance"}
                       for name, g in params["gate_modes"].items()},
        "parallel": {k: v for k, v in params["parallel"].items() if k != "provenance"},
    }
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return loader.EXIT_OK


def cmd_unimplemented(args) -> int:
    """未实现的子命令是**输入非法**（本阶段没有这条命令），不是环境故障。

    绝不能用 2：§2.2 规定 2 由 `run.sh`/`run.cmd` 产出（环境守卫），
    产品产出 2 会让启动器把它当成「解释器坏了」，遍历完候选后报
    "all N candidate interpreter(s) failed"，把软件缺口说成环境问题（S1 评审 N4）。
    """
    stage = {"calibrate": "S3", "coverage": "S4"}.get(args.command, "后续阶段")
    print("agent-estimate: 子命令 %r 尚未实现（属 %s），本版本只提供 estimate / params。"
          % (args.command, stage), file=sys.stderr)
    return loader.EXIT_INPUT


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="agent_estimate",
        description="以 agent 耗时为单位的排期与 token 估算（S1：单节点 MVP）")
    sub = ap.add_subparsers(dest="command")

    est = sub.add_parser("estimate", help="估算一个 plan 或一组 --task")
    est.add_argument("--plan", help="plan.json 路径")
    est.add_argument("--task", action="append", default=[],
                     metavar="TYPE:SIZE", help="可重复，例如 implement:6 或 plan:1,3,6")
    est.add_argument("--gate-mode", choices=("sync", "async", "overnight"), default=None)
    est.add_argument("--gate-count", type=int, default=1)
    est.add_argument("--model", default="sonnet-2026")
    est.add_argument("--max-workers", type=int, default=1)
    est.add_argument("--coordination-steps", type=int, default=None)
    est.add_argument("--seed", type=int, default=None)
    est.add_argument("--samples", type=int, default=None)
    est.add_argument("--format", choices=("text", "json"), default="text")
    est.add_argument("--params", help="L2 标定参数文件（params/local.json）")
    est.add_argument("--param-override", default=None,
                     help="测试用：内联 L2 覆盖，形如 {\"debug\":{\"pf\":0.4}}")

    par = sub.add_parser("params", help="打印生效参数与参数层")
    par.add_argument("--params", help="L2 标定参数文件")

    # S3/S4 的子命令现在只做到 cmd_unimplemented；参数占位必须声明，
    # 否则 argparse 会在到达那里之前用 rc=2 拒掉 `calibrate --obs x`（S1 评审 N11）。
    cal = sub.add_parser("calibrate", help="S3：从 trace 标定")
    cal.add_argument("--obs", help="trace 文件（S3）")
    cal.add_argument("--out", help="标定产物输出路径（S3）")
    cal.add_argument("--params", help="L2 参数文件")
    cov = sub.add_parser("coverage", help="S4：留出集覆盖率")
    cov.add_argument("--obs", help="留出集文件（S4）")
    cov.add_argument("--params", help="L2 参数文件")
    return ap


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:  # argparse 用法错误统一为 2（环境/用法守卫）
        return int(exc.code or 0)
    if not args.command:
        ap.print_help(sys.stderr)
        return EXIT_ENV_GUARD
    if args.command == "estimate" and args.param_override:
        try:
            args.param_override = json.loads(args.param_override)
        except json.JSONDecodeError as exc:
            print("agent-estimate: --param-override 不是合法 JSON（%s）" % exc, file=sys.stderr)
            return loader.EXIT_INPUT
    try:
        if args.command == "estimate":
            return cmd_estimate(args)
        if args.command == "params":
            return cmd_params(args)
        return cmd_unimplemented(args)
    except EstimateError as exc:
        print("agent-estimate: %s" % exc.message, file=sys.stderr)
        return exc.code
    except Exception as exc:  # noqa: BLE001 - 计算器自身出错，绝不能泄漏成 rc=1
        # rc=1 是 `.verify/check_golden.py` 的回归码，产品永不产出；而且 1 会被
        # run.sh 当成「解释器故障」，把软件缺陷说成环境问题，甚至一路滚成 0/2。
        # 未预期异常属于「内部不变量失败」（§2.2 的 7），带栈以满足可诊断性。
        import traceback
        traceback.print_exc()
        print("agent-estimate: 内部错误（%s: %s）→ exit %d（§2.2「内部不变量失败」）"
              % (type(exc).__name__, exc, EXIT_INVARIANT), file=sys.stderr)
        return EXIT_INVARIANT
