"""check_mc.py — G10/G11 蒙特卡洛参考实现（reference sampler）与 fixture 生成/验证器。

严格按 PLAN §3.7.4「随机流规范」实现；被 check_golden.py 导入。

随机流规范（单一 random.Random(seed) 实例，按下列顺序消费）：
  for iteration in range(N):
    for node in input_order:
      size   : 若 {o,m,p} → rng.triangular(o, m, p)；数值 size 不消费
      z_v    : rng.gauss(0,1)                         # 节点共享 frailty
      s_nom* : PERT：rng.betavariate(alpha, beta)      # O'=0.8M·e^{σz_v}, P'=1.2M·e^{σz_v}, M'=clip(M,O',P')
      d*     : PERT（同 z_v）：rng.betavariate
      pf*    : z_pf 初值 z_v；若 logistic(logit(pf)+σ·z_pf) > 0.8/k → z_pf = rng.gauss(0,1) 重试，≤1000 次
      tl*    : rng.lognormvariate(ln tl, sqrt(2·ln th))  # 只用于 tool 分位；duration 用 median tl
    schedule（用 d*、s_nom*、pf* 计算的 duration；tl 取 median）
    gates  : 按输入顺序，每个 gate rng.lognormvariate(ln median_s, sigma) × count
    z_sys  : rng.gauss(0,1)
    z_idio : rng.gauss(0,1)
    factor = exp(σ_sys·z_sys + σ_idio·z_idio/sqrt(Σn_exec))
    T_agent/T_queue/Ti/To 乘 factor；T_work 不乘（原始工作量）
    T_elapsed = T_agent·factor + T_gate（闸门是外部日历时间，不乘 factor；PLAN §3.7.4）
    T_gate 不乘 factor
    T_human 固定 = Σ count·active_minutes·60

tool 诊断分位（PLAN §3.7.2）：tool_sample_s = n_exec · tl* · tc_w。
`tl` 的 lognormal 参数化**均值已经是 tl·th**（median=tl, σ=sqrt(2·ln th)），
所以这里绝不能再乘 th——否则均值变成 tl·th²（EVAL-2 N1）。
分位数：线性插值（pos=(n−1)·q）。
"""
from __future__ import annotations

import math
import random

from check_golden import CASES, DEFAULTS, MC_REL_TOL, record
from check_g04 import _list_schedule


def pert_draw(rng, M, z, sigma_node, lam=4):
    Op = 0.8 * M * math.exp(sigma_node * z)
    Pp = 1.2 * M * math.exp(sigma_node * z)
    Mp = min(max(M, Op), Pp)
    alpha = 1 + lam * (Mp - Op) / (Pp - Op)
    beta = 1 + lam * (Pp - Mp) / (Pp - Op)
    u = rng.betavariate(alpha, beta)
    return Op + (Pp - Op) * u


def pf_draw(rng, pf, k, z_v, sigma_node, max_tries=1000):
    cap = 0.8 / k
    base = math.log(pf / (1 - pf))
    z = z_v
    for rejects in range(max_tries):
        pf_s = 1.0 / (1.0 + math.exp(-(base + sigma_node * z)))
        if pf_s <= cap:
            return pf_s, rejects
        z = rng.gauss(0.0, 1.0)
    raise RuntimeError("pf rejection exceeded %d tries" % max_tries)


def quantile(sorted_vals, q):
    n = len(sorted_vals)
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def node_from_sampled(model, wtype, size, s_nom, d, pf_s, n_reject):
    """用采样后的 s_nom/d/pf 计算 n_exec、token、时间。tl 用 median（不采样）。"""
    M = DEFAULTS["model_profiles"][model]
    W = DEFAULTS["work_types"][wtype]
    k = W["k"]
    n_exec = max(1, math.ceil(s_nom * size / (1.0 - pf_s * k)))
    Wn, Sc, cs = M["W"], M["Sc"], M["cs"]
    h, crt = M["h"], M["cache_read_time_ratio"]
    L = max(1, (Wn - W["c0"]) // d)
    Lp = max(1, (Wn - Sc) // d)
    K = math.ceil(max(0, n_exec - L) / Lp)
    remaining, start, cap = n_exec, W["c0"], L
    Ti_normal, t_pref = 0, 0.0
    while remaining > 0:
        ln = min(remaining, cap)
        seg = ln * start + d * ln * (ln - 1) // 2
        Ti_normal += seg
        t_pref += ((1 - h) + h * crt) * seg
        remaining -= ln
        start, cap = Sc, Lp
    Ti_total = Ti_normal + K * Wn
    To_total = n_exec * W["o"] + K * cs
    T_llm = t_pref / M["Rp"] + K * Wn / M["Rp"] + n_exec * M["tn"] + To_total / M["Ro"]
    T_tool = n_exec * W["tl"] * W["th"] * W["tc_w"]
    return dict(n_exec=n_exec, Ti_total=Ti_total, To_total=To_total, T_llm=T_llm, T_tool=T_tool,
                T_work=T_llm + T_tool, rejects=n_reject)


def sample_nodes(rng, tasks, model, sigma_node):
    """按随机流规范采样所有节点；返回 (sampled dict per node, tool_p95 list)。"""
    out = {}
    tool_samples = []
    for t in tasks:
        W = DEFAULTS["work_types"][t["type"]]
        size = t["size"]
        if isinstance(size, dict):
            size = rng.triangular(size["o"], size["m"], size["p"])
        z_v = rng.gauss(0.0, 1.0)
        s_nom = pert_draw(rng, W["s_nom"], z_v, sigma_node)
        d = pert_draw(rng, W["d"], z_v, sigma_node)
        pf_s, rej = pf_draw(rng, W["pf"], W["k"], z_v, sigma_node)
        tl_s = rng.lognormvariate(math.log(W["tl"]), math.sqrt(2.0 * math.log(W["th"])))
        nd = node_from_sampled(model, t["type"], size, s_nom, d, pf_s, rej)
        # tl_s 的均值已经是 tl·th（median=tl, σ=sqrt(2·ln th)），不能再乘 th。
        nd["tool_sample_s"] = nd["n_exec"] * tl_s * W["tc_w"]
        out[t["id"]] = nd
        tool_samples.append(nd["tool_sample_s"])
    return out, tool_samples


def run_G10(seed=42, N=10000, verbose=True):
    c = CASES["G10_DEBUG20_MC"]
    inp = c["input"]
    rng = random.Random(seed)
    sig_node, sig_sys, sig_idio = inp["sigma_node"], inp["sigma_sys"], inp["sigma_idio"]
    T_agent, T_work, Ti, To, tool95 = [], [], [], [], []
    total_rej = 0
    for _ in range(N):
        nd, tool_s = sample_nodes(rng, [dict(id="n", type=inp["type"], size=inp["size"])], inp["model"], sig_node)
        nd = nd["n"]
        total_rej += nd["rejects"]
        z_sys = rng.gauss(0.0, 1.0)
        z_idio = rng.gauss(0.0, 1.0)
        factor = math.exp(sig_sys * z_sys + sig_idio * z_idio / math.sqrt(nd["n_exec"]))
        T_agent.append(nd["T_work"] * factor)
        T_work.append(nd["T_work"])
        Ti.append(nd["Ti_total"] * factor)
        To.append(nd["To_total"] * factor)
        tool95.append(tool_s[0] * factor)
    out = {}
    for name, arr in [("T_agent", T_agent), ("T_work", T_work), ("Ti_total", Ti), ("To_total", To)]:
        arr.sort()
        out[name] = {"P50": quantile(arr, 0.5), "P80": quantile(arr, 0.8), "P95": quantile(arr, 0.95)}
    out["T_elapsed"] = dict(out["T_agent"])  # 单节点无闸门
    out["T_gate"] = {"P50": 0, "P80": 0, "P95": 0}
    out["T_human"] = {"P50": 0, "P80": 0, "P95": 0}
    tool95.sort()
    out["tool_p95_s"] = quantile(tool95, 0.95)
    out["pf_rejection_rate"] = total_rej / N
    if verbose:
        exp = c["expected_seconds_or_tokens"]
        for name in ("T_agent", "T_elapsed", "T_work", "Ti_total", "To_total"):
            for q in ("P50", "P80", "P95"):
                e, a = exp[name][q], out[name][q]
                print("  %-9s %s  fixture=%-14.6f actual=%-14.6f rel=%+.3f%% %s" % (
                    name, q, e, a, 100 * (a - e) / e, "OK" if abs(a - e) / e <= MC_REL_TOL else "XX"))
        print("  tool_p95=%.1f s  pf_rejection_rate=%.5f" % (out["tool_p95_s"], out["pf_rejection_rate"]))
    return out


def run_G11(seed=42, N=10000, verbose=True):
    c = CASES["G11_PARALLEL_DAG_MC"]
    inp = c["input"]
    g04 = CASES["G04_PARALLEL_DAG_POINT"]["input"]
    rng = random.Random(seed)
    sig_node, sig_sys, sig_idio = inp["sigma_node"], inp["sigma_sys"], inp["sigma_idio"]
    tasks = g04["tasks"]
    p = g04["max_workers"]
    kc = DEFAULTS["parallel"]["kc"]
    t_coord = DEFAULTS["parallel"]["t_coord_s"]
    coord_steps = g04["coordination_steps"]
    gate = g04["gates"][0]
    gm = DEFAULTS["gate_modes"][gate["mode"]]
    T_human = gate["count"] * gm["active_minutes"] * 60
    overhead = inp["token_overhead"]

    T_agent, T_gate, T_elapsed, T_work, T_queue, Ti, To = [], [], [], [], [], [], []
    for _ in range(N):
        sampled, _ = sample_nodes(rng, tasks, g04["model"], sig_node)
        dur = {n: v["T_llm"] + v["T_tool"] for n, v in sampled.items()}
        s0, f0 = _list_schedule(tasks, dur, p, {})
        exec_end = {n: s0[n] + dur[n] for n in s0}
        coord_of = {n: (coord_steps * kc * t_coord if any(m != n and s0[n] < exec_end[m] and s0[m] < exec_end[n] for m in s0) else 0.0)
                    for n in s0}
        started, finished = _list_schedule(tasks, dur, p, coord_of)
        T_agent_s = max(finished.values())
        T_work_s = sum(dur[n] + coord_of[n] for n in dur)
        # 关键链 queue
        deps = {t["id"]: list(t["depends_on"]) for t in tasks}
        end_node = max(finished, key=lambda n: finished[n])
        chain = [end_node]
        while deps[chain[-1]]:
            chain.append(max(deps[chain[-1]], key=lambda n: finished[n]))
        q = sum(max(0.0, started[n] - max((finished[dp] for dp in deps[n]), default=0.0)) for n in chain)
        gate_s = rng.lognormvariate(math.log(gm["median_s"]), gm["sigma"]) * gate["count"]
        z_sys = rng.gauss(0.0, 1.0)
        z_idio = rng.gauss(0.0, 1.0)
        n_sum = sum(v["n_exec"] for v in sampled.values())
        factor = math.exp(sig_sys * z_sys + sig_idio * z_idio / math.sqrt(n_sum))
        T_agent.append(T_agent_s * factor)
        T_gate.append(gate_s)
        # 闸门等待是外部日历时间，不乘系统因子（PLAN §3.7.4）：
        # 只有 agent 部分乘 factor，gate 原样相加。否则 gate 尾部被 lognormal 与 σ_sys 各打一次。
        T_elapsed.append(T_agent_s * factor + gate_s)
        T_work.append(T_work_s)
        T_queue.append(q * factor)
        Ti.append((sum(v["Ti_total"] for v in sampled.values()) + overhead) * factor)
        To.append(sum(v["To_total"] for v in sampled.values()) * factor)

    out = {}
    for name, arr in [("T_agent", T_agent), ("T_gate", T_gate), ("T_elapsed", T_elapsed),
                      ("T_work", T_work), ("T_queue", T_queue), ("Ti_total", Ti), ("To_total", To)]:
        arr.sort()
        out[name] = {"P50": quantile(arr, 0.5), "P80": quantile(arr, 0.8), "P95": quantile(arr, 0.95)}
    out["T_human"] = {"P50": T_human, "P80": T_human, "P95": T_human}
    # 逐样本恒等式用的均值（EVAL-2 N3）：T_elapsed == T_agent + T_gate 必须在每个样本上成立
    out["_means"] = {"T_agent": sum(T_agent) / N, "T_gate": sum(T_gate) / N,
                     "T_elapsed": sum(T_elapsed) / N}
    if verbose:
        exp = c["expected_seconds_or_tokens"]
        for name in ("T_agent", "T_gate", "T_elapsed", "T_work", "T_queue", "T_human", "Ti_total", "To_total"):
            for q in ("P50", "P80", "P95"):
                e, a = exp[name][q], out[name][q]
                if e == 0 and a == 0:
                    print("  %-9s %s  fixture=%-14s actual=%-14s OK" % (name, q, e, a))
                    continue
                print("  %-9s %s  fixture=%-14.6f actual=%-14.6f rel=%+.3f%% %s" % (
                    name, q, e, a, 100 * (a - e) / e, "OK" if abs(a - e) / e <= MC_REL_TOL else "XX"))
    return out


def _compare_mc(case_id, out, verbose_runner, extra_fails=None):
    c = CASES[case_id]
    exp = c["expected_seconds_or_tokens"]
    fails = list(extra_fails or [])
    for name, qs in exp.items():
        for q, e in qs.items():
            a = out[name][q]
            if e == 0 and a == 0:
                continue
            rel = abs(a - e) / abs(e) if e else abs(a - e)
            if rel > MC_REL_TOL:
                fails.append("%s.%s: fixture %r, got %r (rel %.3e)" % (name, q, e, a, rel))
    record(case_id, fails, "%d quantiles within ±%.1f%%" % (sum(len(v) for v in exp.values()), MC_REL_TOL * 100))


def check_G10():
    out = run_G10(verbose=False)
    c = CASES["G10_DEBUG20_MC"]
    fails = []
    # 诊断量也必须被断言：tool_p95_s（§3.7.2 的 R5 口径）与 pf_rejection_rate（§3.7.2 优化偏差监控）。
    # 之前这两个 fixture 字段从未被比较，改坏它们不会让任何门变红。
    for key, got in (("expected_tool_p95_s", out["tool_p95_s"]),
                     ("expected_pf_rejection_rate", out["pf_rejection_rate"])):
        if key not in c:
            fails.append("%s: fixture 缺少该字段" % key)
            continue
        exp = c[key]
        if exp == 0 and got == 0:
            continue
        rel = abs(got - exp) / abs(exp) if exp else abs(got - exp)
        if rel > MC_REL_TOL:
            fails.append("%s: fixture %r, got %r (rel %.3e)" % (key, exp, got, rel))
    print("        tool_p95=%.1f s (fixture %.1f)  pf_rejection_rate=%.6f (fixture %.6f)"
          % (out["tool_p95_s"], c.get("expected_tool_p95_s", float("nan")),
             out["pf_rejection_rate"], c.get("expected_pf_rejection_rate", float("nan"))))
    _compare_mc("G10_DEBUG20_MC", out, run_G10, fails)


def check_G11():
    out = run_G11(verbose=False)
    fails = []
    # 结构不变量（EVAL-2 N3）：闸门不乘 factor，因此逐样本 T_elapsed == T_agent·factor + T_gate；
    # 取均值后必须恰好相加。若有人把 gate 也乘了 factor，这条会立刻失败。
    m = out["_means"]
    lhs, rhs = m["T_elapsed"], m["T_agent"] + m["T_gate"]
    if abs(lhs - rhs) > 1e-9 * max(1.0, lhs):
        fails.append("mean(T_elapsed)=%r != mean(T_agent)+mean(T_gate)=%r" % (lhs, rhs))
    print("        T_elapsed.P95=%.1f  T_agent.P95+T_gate.P95=%.1f  (gate 不乘 factor)"
          % (out["T_elapsed"]["P95"], out["T_agent"]["P95"] + out["T_gate"]["P95"]))
    _compare_mc("G11_PARALLEL_DAG_MC", out, run_G11, fails)
