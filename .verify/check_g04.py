"""check_g04.py — G04_PARALLEL_DAG_POINT：list schedule、关键链、并行对照的点估计复算。

被 check_golden.py 导入；依赖其 node_point / compare / record / CASES / DEFAULTS。
"""
from __future__ import annotations

from check_golden import CASES, DEFAULTS, compare, node_point, record


def _list_schedule(nodes_in, dur, p, coord_of):
    """按 PLAN §3.6.1 跑一遍 list schedule；coord_of 给出每个节点的协调开销（加在末尾）。"""
    deps = {t["id"]: list(t["depends_on"]) for t in nodes_in}
    succs = {t["id"]: [] for t in nodes_in}
    for t in nodes_in:
        for dp in t["depends_on"]:
            succs[dp].append(t["id"])
    remaining_longest = {}

    def rl(nid):
        if nid not in remaining_longest:
            remaining_longest[nid] = dur[nid] + max((rl(s) for s in succs[nid]), default=0.0)
        return remaining_longest[nid]

    for t in nodes_in:
        rl(t["id"])

    indeg = {t["id"]: len(t["depends_on"]) for t in nodes_in}
    ready = [t["id"] for t in nodes_in if indeg[t["id"]] == 0]
    workers = [0.0] * p
    finished_at, started = {}, {}
    order_index = {t["id"]: i for i, t in enumerate(nodes_in)}

    while ready:
        ready.sort(key=lambda n: (-remaining_longest[n], order_index[n]))
        nid = ready.pop(0)
        dep_ready = max((finished_at[dp] for dp in deps[nid]), default=0.0)
        wi = min(range(p), key=lambda i: (workers[i], i))
        start = max(dep_ready, workers[wi])
        end = start + dur[nid] + coord_of.get(nid, 0.0)
        workers[wi] = end
        started[nid], finished_at[nid] = start, end
        for s in succs[nid]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
    return started, finished_at


def schedule(nodes_in, node_vals, p, coord_steps, kc, t_coord):
    """PLAN §3.6.1/§3.6.2。

    协调判定（确定性，与调度顺序无关）：
      先做一次无协调 list schedule 得执行区间 [start, start+dur)；
      若 v 的执行区间与任一其他节点的执行区间重叠，则 coord(v)=coord_steps*kc*t_coord；
      然后带 coord 重跑一遍得到最终 start/finish。
    """
    dur = {nid: v["T_llm_s"] + v["T_tool_s"] for nid, v in node_vals.items()}
    s0, f0 = _list_schedule(nodes_in, dur, p, {})
    exec_end = {n: s0[n] + dur[n] for n in s0}
    coord_of = {}
    for n in s0:
        overlap = any(m != n and s0[n] < exec_end[m] and s0[m] < exec_end[n] for m in s0)
        coord_of[n] = coord_steps * kc * t_coord if overlap else 0.0
    started, finished_at = _list_schedule(nodes_in, dur, p, coord_of)
    return started, finished_at, coord_of, dur


def check_G04():
    c = CASES["G04_PARALLEL_DAG_POINT"]
    inp = c["input"]
    model = inp["model"]
    nodes_in = inp["tasks"]
    kc = DEFAULTS["parallel"]["kc"]
    t_coord = DEFAULTS["parallel"]["t_coord_s"]
    p = inp["max_workers"]

    node_vals = {t["id"]: node_point(model, t["type"], t["size"]) for t in nodes_in}
    started, finished_at, coord_of, dur = schedule(nodes_in, node_vals, p, inp["coordination_steps"], kc, t_coord)

    T_work_total = sum(dur[n] + coord_of[n] for n in dur)
    T_agent = max(finished_at.values())
    gate = inp["gates"][0]
    T_gate = gate["count"] * DEFAULTS["gate_modes"][gate["mode"]]["median_s"]
    T_human = gate["count"] * DEFAULTS["gate_modes"][gate["mode"]]["active_minutes"] * 60
    T_elapsed = T_agent + T_gate

    # 关键链回溯
    deps = {t["id"]: list(t["depends_on"]) for t in nodes_in}
    end_node = max(finished_at, key=lambda n: finished_at[n])
    chain = [end_node]
    while deps[chain[-1]]:
        chain.append(max(deps[chain[-1]], key=lambda n: finished_at[n]))
    chain.reverse()

    llm_cp = sum(node_vals[n]["T_llm_s"] for n in chain)
    tool_cp = sum(node_vals[n]["T_tool_s"] for n in chain)
    coord_cp = sum(coord_of[n] for n in chain)
    queue_cp = 0.0
    for n in chain:
        ready_at = max((finished_at[dp] for dp in deps[n]), default=0.0)
        queue_cp += max(0.0, started[n] - ready_at)

    # 分类（以 T_elapsed 为分母；标签格式见 PLAN §3.8.1：xxx-bound / mixed(a/b)）
    shares = dict(llm=llm_cp / T_elapsed, tool=tool_cp / T_elapsed, gate=T_gate / T_elapsed, coord=coord_cp / T_elapsed)
    top_key = max(shares, key=shares.get)
    top = sorted(shares.values(), reverse=True)
    if top[0] - top[1] < 0.10:
        a, b = sorted(shares, key=shares.get, reverse=True)[:2]
        label = "mixed(%s/%s)" % (a, b)
    else:
        label = top_key + "-bound"

    total_steps = sum(v["n_exec"] for v in node_vals.values())
    total_tc = sum(v["n_exec"] * DEFAULTS["work_types"][t["type"]]["tc_w"] for t in nodes_in for v in [node_vals[t["id"]]])
    r_struct = total_steps / total_tc

    ser_T_agent = sum(dur[n] for n in dur)
    serial_Ti = sum(v["Ti_total"] for v in node_vals.values())
    serial_To = sum(v["To_total"] for v in node_vals.values())
    pto = inp["parallel_token_overhead"]
    overhead = (pto["fork_branches"] - 1) * (pto["ctx_shared"] + pto["messages_per_branch"] * pto["d_msg"])

    got = dict(
        nodes={n: dict(n_exec=node_vals[n]["n_exec"], Ti=node_vals[n]["Ti_total"], To=node_vals[n]["To_total"],
                       llm_s=node_vals[n]["T_llm_s"], tool_s=node_vals[n]["T_tool_s"], coord_s=coord_of[n],
                       start_s=started[n], finish_s=finished_at[n]) for n in [t["id"] for t in nodes_in]},
        T_work_s=T_work_total, T_agent_s=T_agent, T_gate_s=T_gate, T_elapsed_s=T_elapsed, T_human_s=T_human,
        critical_chain=chain,
        critical_breakdown=dict(llm_s=llm_cp, tool_s=tool_cp, coord_s=coord_cp, queue_s=queue_cp, gate_s=T_gate),
        classification=label,
        r_struct=r_struct,
        serial_comparison=dict(T_agent_s=ser_T_agent, Ti_total=serial_Ti, To_total=serial_To, coord_s=0,
                               parallel_token_overhead=overhead),
        parallel_comparison=dict(Ti_total=serial_Ti + overhead, To_total=serial_To),
        wall_gain=(ser_T_agent - T_agent) / ser_T_agent,
        token_cost=overhead / serial_Ti,
    )

    fails = []
    compare(c["expected"], got, "expected", fails)
    # 不变量 §9.2
    inv = llm_cp + tool_cp + coord_cp + queue_cp + T_gate
    if abs(inv - T_elapsed) > 1e-6 * max(1.0, T_elapsed):
        fails.append("invariant: breakdown %.6f != T_elapsed %.6f" % (inv, T_elapsed))
    print("        schedule: " + " | ".join("%s %.1f->%.1f c=%.0f" % (n, started[n], finished_at[n], coord_of[n]) for n in [t["id"] for t in nodes_in]))
    record(c["id"], fails, "T_work=%.3f T_agent=%.3f chain=%s label=%s r_struct=%.6f" % (T_work_total, T_agent, chain, label, r_struct))
