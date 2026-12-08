"""sampling.py — PERT / 三角 / logit-pf / 蒙特卡洛（移植 `.verify/check_mc.py`，PLAN §3.7）。

**随机流是规范的一部分**（§3.7.4）。`run_mc()` 按下列顺序消费单一 `random.Random(seed)`：

  for iteration in range(N):
    for node in tasks（输入顺序）:
      size   : 若 {o,m,p} → rng.triangular(o,m,p)；数值 size 不消费随机流
      z_v    : rng.gauss(0,1)                        # 节点内共享 frailty
      s_nom* : PERT → rng.betavariate(alpha, beta)
      d*     : PERT（同 z_v）→ rng.betavariate
      pf*    : z_pf 初值 z_v；若 pf* > 0.8/k → z_pf = rng.gauss(0,1) 重抽（≤1000 次，超则 exit 7）
      tl*    : rng.lognormvariate(ln tl, sqrt(2 ln th))   # 只进 tool_p95，duration 用 median tl
    schedule（§3.6：无协调跑一遍 → 判重叠 → 加协调跑第二遍；**不消费任何随机流**）
    for gate in gates（输入顺序）: rng.lognormvariate(ln median_s, sigma) * count
    z_sys    : rng.gauss(0,1)
    z_idio   : rng.gauss(0,1)
    factor   = exp(sigma_sys*z_sys + sigma_idio*z_idio/sqrt(Σ n_exec))
    T_agent / T_queue / Ti / To / cost × factor；T_work 不乘（原始工作量）
    T_elapsed = T_agent·factor + T_gate           # 闸门是外部日历时间，不乘 factor
    T_human  固定 = Σ count·active_minutes·60

**调度接在所有节点采样之后、闸门采样之前，且不消费 rng**：顺序一变 G10/G11 的分位就不可
复现（S2 契约）。`p=1` 时协调开销强制为 0（§3.6.2），此时 `T_agent == T_work`，与 S1 的串行
闭式解一致。

`tool` 诊断分位：`tool_sample_s = n_exec · tl* · tc_w`。`tl` 的对数正态
（median=tl、σ=sqrt(2·ln th)）**均值已经是 tl·th**，所以绝不能再乘一次 `th`
（EVAL-2 N1 / PLAN V14）。

分位数：线性插值，`pos=(N-1)·q`。不同量的分位数不得相加。
"""
from __future__ import annotations

import math
import random

from . import model, schedule
from .loader import EXIT_INPUT, EXIT_INVARIANT, fail

QUANTILES = (0.10, 0.50, 0.80, 0.95)
QUANTILE_KEYS = ("P10", "P50", "P80", "P95")


# ---------------------------------------------------------------------------
# 分布
# ---------------------------------------------------------------------------

def pert_shape(O: float, M: float, P: float, lam: float = 4.0):
    """Beta-PERT 形状参数。M 是**众数**，不是均值（PLAN §3.7.1）。"""
    span = P - O
    if span <= 0:
        fail(EXIT_INVARIANT, "PERT 需要 P > O，收到 O=%r P=%r" % (O, P))
    alpha = 1 + lam * (M - O) / span
    beta = 1 + lam * (P - M) / span
    return alpha, beta


def pert_mean(O: float, M: float, P: float, lam: float = 4.0) -> float:
    alpha, beta = pert_shape(O, M, P, lam)
    return O + (P - O) * alpha / (alpha + beta)


def pert_draw(rng: random.Random, M: float, z: float, sigma_node: float,
              lam: float = 4.0) -> float:
    """位置参数乘 exp(sigma_node·z)，支撑仍有界；frailty 不乘在抽样值上。"""
    scale = math.exp(sigma_node * z)
    Op = 0.8 * M * scale
    Pp = 1.2 * M * scale
    Mp = min(max(M, Op), Pp)
    alpha = 1 + lam * (Mp - Op) / (Pp - Op)
    beta = 1 + lam * (Pp - Mp) / (Pp - Op)
    u = rng.betavariate(alpha, beta)
    return Op + (Pp - Op) * u


def _logit(p: float) -> float:
    return math.log(p / (1.0 - p))


def pf_draw(rng: random.Random, pf: float, k: int, z_v: float, sigma_node: float,
            max_tries: int = 1000):
    """logit 尺度扰动 + 上尾拒绝采样；返回 (pf*, 拒绝次数)。

    第一次用节点共享的 z_v；被拒绝后改用独立 z_pf 重抽（不改动 z_v）。
    拒绝采样会截掉 pf 的上尾、引入乐观偏差，因此必须报告 pf_rejection_rate。
    """
    cap = 0.8 / k
    base = _logit(pf)
    z = z_v
    for rejects in range(max_tries):
        pf_s = 1.0 / (1.0 + math.exp(-(base + sigma_node * z)))
        if pf_s <= cap:
            return pf_s, rejects
        z = rng.gauss(0.0, 1.0)
    fail(EXIT_INVARIANT, "pf 重抽超过 %d 次仍越 0.8/k=%.6g" % (max_tries, cap))


def triangular_ppf(tri: dict, u: float) -> float:
    """三角分布分位（G13）：F(m)=(m-o)/(p-o)，两侧各用一支平方根。"""
    o, m, p = tri["o"], tri["m"], tri["p"]
    if not (0 < o <= m <= p) or p - o <= 0:
        fail(EXIT_INPUT, "三角分布参数必须满足 0<o<=m<=p，收到 %r" % (tri,))
    F_m = (m - o) / (p - o)
    if u <= F_m:
        return o + math.sqrt(u * (p - o) * (m - o))
    return p - math.sqrt((1 - u) * (p - o) * (p - m))


def triangular_draw(rng: random.Random, tri: dict) -> float:
    return rng.triangular(tri["o"], tri["m"], tri["p"])


# ---------------------------------------------------------------------------
# 分位数
# ---------------------------------------------------------------------------

def quantile(sorted_vals, q: float) -> float:
    """线性插值分位：pos=(N-1)q，lo=floor(pos)。"""
    n = len(sorted_vals)
    if n == 0:
        fail(EXIT_INVARIANT, "分位数要求非空样本")
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def quantile_table(values, qs=QUANTILES) -> dict:
    ordered = sorted(values)
    return {key: quantile(ordered, q) for key, q in zip(QUANTILE_KEYS, qs)}


# ---------------------------------------------------------------------------
# 闸门
# ---------------------------------------------------------------------------

def active_gates(tasks, gates) -> list:
    """被某个 task 的 `gate_after` 引用的闸门，按 gates 的**输入顺序**（= 随机流顺序）。

    未被任何 task 引用的闸门不挂在任何链上，因此不计入 `T_gate`/`T_human`；
    `cli.build_result` 会为它出 warning（不静默）。
    """
    referenced = {t["gate_after"] for t in tasks if t.get("gate_after")}
    return [g for g in gates if g["id"] in referenced]


# ---------------------------------------------------------------------------
# 蒙特卡洛
# ---------------------------------------------------------------------------

TRACKED = ("T_agent", "T_gate", "T_elapsed", "T_work", "T_queue", "Ti_total",
           "To_total", "T_fresh", "T_cr", "T_cw", "billable_in_weighted", "cost_usd")

# node_core 元组下标（见 model.CORE_FIELDS）
(_I_TI, _I_TO, _I_LLM, _I_TOOL, _I_FRESH, _I_CR, _I_CW, _I_BILL, _I_COST) = (
    model.CORE_FIELDS.index(name) for name in
    ("Ti_total", "To_total", "T_llm", "T_tool", "T_fresh", "T_cr", "T_cw",
     "billable_in_weighted", "cost_usd"))


def _node_specs(params, plan, calibrated):
    """把每个节点的静态参数摊平成元组列表，避免 1M 次热路径里反复做 dict 查找。

    `tl` 的对数正态参数 `(ln tl, sqrt(2 ln th))` 在这里算一次（每个节点一次，不是每个
    样本一次）；`size` 的三点与数值两种形态分开存，热路径用 `tri is not None` 判别。
    """
    mp = params["model_profiles"][plan["model"]]
    pp = params["price_profiles"][plan["model"]]
    specs = []
    for t in plan["tasks"]:
        w = params["work_types"][t["type"]]
        size = t["size"]
        tri = size if isinstance(size, dict) else None
        specs.append((
            model.node_const(mp, pp, w), tri,
            0.0 if tri is not None else size,
            w["s_nom"], w["d"], w["pf"], w["k"], w["tc_w"],
            math.log(w["tl"]), math.sqrt(2.0 * math.log(w["th"])),
            w["s_eff"] if calibrated else None,
        ))
    return specs


def run_mc(params: dict, plan: dict, *, seed: int | None = None,
           samples: int | None = None, sigma_node: float | None = None,
           sigma_sys: float | None = None, sigma_idio: float | None = None,
           dag: schedule.Dag | None = None,
           token_overhead: float = 0.0) -> dict:
    """按 §3.7.4 随机流跑 N 次；返回分位表、诊断量、不变量误差与点估计用的均值。

    调度在「全部节点采样完」与「闸门采样」之间，且**不消费随机流**（S2 契约）。
    `T_work` 不乘 factor（原始工作量），`T_queue`/`T_agent`/`Ti`/`To`/cost 乘 factor，
    `T_gate` 不乘（闸门是外部日历时间，§3.7.4 / V17）。

    `token_overhead` 是 §3.6.5 的并行 token 增量
    `(branches−1)·(ctx_shared + messages_per_branch·d_msg)`：它是 **plan 级结构量**
    （并发分支组来自 DAG，不是每样本重抽），由调用方按点估计调度算好后传入，
    逐样本加到 `Ti_total` 上再乘 factor——与 `.verify/check_mc.py` 的 G11 口径一致。
    """
    sampling = params["sampling"]
    seed = int(sampling["seed"] if seed is None else seed)
    samples = int(sampling["samples"] if samples is None else samples)
    sigma_node = float(sampling["sigma_node"] if sigma_node is None else sigma_node)
    sigma_sys = float(sampling["sigma_sys_cold"] if sigma_sys is None else sigma_sys)
    sigma_idio = float(sampling["sigma_idio"] if sigma_idio is None else sigma_idio)
    lam = float(sampling["pert_lambda"])
    tasks = plan["tasks"]
    calibrated = params.get("calibration_mode", "cold_start") == "calibrated"

    if dag is None:
        dag = schedule.Dag.from_tasks(tasks)
    max_workers = int(plan.get("max_workers", 1) or 1)
    coord_steps = int(plan.get("coordination_steps", 1) or 0)

    par = params.get("parallel") or {}
    kc = float(par.get("kc", 1.0))
    t_coord = float(par.get("t_coord_s", 0.0))
    # §3.6.2：p=1 强制 coord=0（串行没有并发区间，也就不存在协调开销）
    coord_seconds = 0.0 if max_workers <= 1 else coord_steps * kc * t_coord

    gates = active_gates(tasks, plan["gates"])
    gate_specs = [(params["gate_modes"][g["mode"]]["median_s"],
                   params["gate_modes"][g["mode"]]["sigma"], g["count"]) for g in gates]
    # 人工注意力按闸门计数（同一闸门被多个 task 引用时只算一次，§3.6.3 的 Σ_g）
    T_human_fixed = sum(params["gate_modes"][g["mode"]]["active_minutes"] * 60.0 * g["count"]
                        for g in gates)
    gate_index = {g["id"]: i for i, g in enumerate(gates)}
    gate_of_node = [gate_index.get(t.get("gate_after"), -1) for t in tasks]

    specs = _node_specs(params, plan, calibrated)
    n_tasks = len(tasks)
    i_ti, i_to, i_llm, i_tool = _I_TI, _I_TO, _I_LLM, _I_TOOL
    i_fresh, i_cr, i_cw, i_bill, i_cost = _I_FRESH, _I_CR, _I_CW, _I_BILL, _I_COST
    nonzero_gate = bool(gate_specs)

    rng = random.Random(seed)
    gauss = rng.gauss
    betavariate = rng.betavariate
    lognormvariate = rng.lognormvariate
    triangular = rng.triangular
    exp = math.exp
    sqrt = math.sqrt
    log = math.log
    ceil = math.ceil
    core = model.core_arith
    schedule_plan = schedule.schedule_plan

    acc = {name: [] for name in TRACKED}
    tool_samples = []
    total_rejects = 0
    max_elapsed_id_err = 0.0
    max_four_class_err = 0.0

    for _ in range(samples):
        dur = [0.0] * n_tasks
        n_exec_arr = [0] * n_tasks
        sum_ti = sum_to = sum_fresh = sum_cr = sum_cw = sum_bill = sum_cost = 0.0
        sum_n_exec = 0
        tool_sum = 0.0
        for idx in range(n_tasks):
            (const, tri, num_size, s_nom0, d0, pf0, k, tc_w,
             ln_tl, sig_tl, s_eff) = specs[idx]
            if tri is not None:
                size = triangular(tri["o"], tri["m"], tri["p"])
            else:
                size = num_size
            z_v = gauss(0.0, 1.0)
            scale = exp(sigma_node * z_v)
            # s_nom 的 PERT（内联 pert_draw，位置参数共用同一个 z_v 的 exp）
            M0, Op, Pp = s_nom0, 0.8 * s_nom0 * scale, 1.2 * s_nom0 * scale
            if M0 < Op:
                M0 = Op
            elif M0 > Pp:
                M0 = Pp
            u = betavariate(1 + lam * (M0 - Op) / (Pp - Op), 1 + lam * (Pp - M0) / (Pp - Op))
            s_nom = Op + (Pp - Op) * u
            # d 的 PERT（同 z_v）
            M0, Op, Pp = d0, 0.8 * d0 * scale, 1.2 * d0 * scale
            if M0 < Op:
                M0 = Op
            elif M0 > Pp:
                M0 = Pp
            u = betavariate(1 + lam * (M0 - Op) / (Pp - Op), 1 + lam * (Pp - M0) / (Pp - Op))
            d_s = Op + (Pp - Op) * u
            # pf：logit 扰动 + 上尾拒绝（第一次用 z_v，被拒后用独立 z_pf 重抽）
            cap = 0.8 / k
            base = log(pf0 / (1.0 - pf0))
            z_pf = z_v
            rejects = 0
            pf_s = 1.0 / (1.0 + exp(-(base + sigma_node * z_pf)))
            while pf_s > cap:
                z_pf = gauss(0.0, 1.0)
                rejects += 1
                if rejects >= 1000:
                    fail(EXIT_INVARIANT,
                         "pf 重抽超过 1000 次仍越 0.8/k=%.6g" % cap)
                pf_s = 1.0 / (1.0 + exp(-(base + sigma_node * z_pf)))
            total_rejects += rejects
            tl_s = lognormvariate(ln_tl, sig_tl)
            if s_eff is not None:
                n_exec = max(1, ceil(float(s_eff) * size))
            else:
                n_exec = max(1, ceil(s_nom * size / (1.0 - pf_s * k)))
            c = core(const, n_exec, d_s)
            n_exec_arr[idx] = n_exec
            sum_n_exec += n_exec
            dur[idx] = c[i_llm] + c[i_tool]
            sum_ti += c[i_ti]
            sum_to += c[i_to]
            sum_fresh += c[i_fresh]
            sum_cr += c[i_cr]
            sum_cw += c[i_cw]
            sum_bill += c[i_bill]
            sum_cost += c[i_cost]
            # tl 的 lognormal 均值已经是 tl*th，绝不再乘 th（V14）
            tool_sum += n_exec * tl_s * tc_w

        sched = schedule_plan(dag, dur, max_workers, coord_seconds)
        T_work = sched.total_work
        T_agent_raw = sched.agent_wall
        T_queue_raw = sched.queue_cp

        # 闸门：**总是**按 gates 输入顺序消费随机流（与关键链无关，保证每样本流长固定），
        # 然后只把挂在关键链节点上的闸门计入本样本的 T_gate（§3.6.3「关键链闸门等待」）。
        on_chain = {gate_of_node[i] for i in sched.chain if gate_of_node[i] >= 0}
        gate_s = 0.0
        if nonzero_gate:
            if len(gate_specs) == 1:
                gm, gs, gc = gate_specs[0]
                sampled = lognormvariate(log(gm), gs) * gc
                if 0 in on_chain:
                    gate_s = sampled
            else:
                sampled_all = [lognormvariate(log(gm), gs) * gc
                               for gm, gs, gc in gate_specs]
                for gi in sorted(on_chain):
                    gate_s += sampled_all[gi]

        z_sys = gauss(0.0, 1.0)
        z_idio = gauss(0.0, 1.0)
        factor = exp(sigma_sys * z_sys + sigma_idio * z_idio / sqrt(sum_n_exec))

        T_agent = T_agent_raw * factor
        T_elapsed = T_agent + gate_s          # 闸门不乘 factor（V17）

        acc["T_agent"].append(T_agent)
        acc["T_gate"].append(gate_s)
        acc["T_elapsed"].append(T_elapsed)
        acc["T_work"].append(T_work)
        acc["T_queue"].append(T_queue_raw * factor)
        acc["Ti_total"].append((sum_ti + token_overhead) * factor)
        acc["To_total"].append(sum_to * factor)
        acc["T_fresh"].append(sum_fresh * factor)
        acc["T_cr"].append(sum_cr * factor)
        acc["T_cw"].append(sum_cw * factor)
        acc["billable_in_weighted"].append(sum_bill * factor)
        acc["cost_usd"].append(sum_cost * factor)
        tool_samples.append(tool_sum * factor)

        err = abs(T_elapsed - (T_agent + gate_s)) / max(1.0, abs(T_elapsed))
        if err > max_elapsed_id_err:
            max_elapsed_id_err = err
        four = sum_fresh * factor + sum_cr * factor + sum_cw * factor
        rel4 = abs(four - sum_ti * factor) / max(1.0, abs(sum_ti * factor))
        if rel4 > max_four_class_err:
            max_four_class_err = rel4

    intervals = {name: quantile_table(acc[name]) for name in TRACKED}
    intervals["T_human"] = {key: T_human_fixed for key in QUANTILE_KEYS}
    tool_samples.sort()
    return {
        "seed": seed,
        "samples": samples,
        "sigma_node": sigma_node,
        "sigma_sys": sigma_sys,
        "sigma_idio": sigma_idio,
        "schedule_mode": schedule.MODE,
        "max_workers": max_workers,
        "coord_seconds": coord_seconds,
        "intervals": intervals,
        "diagnostics": {
            "tool_p95_s": quantile(tool_samples, 0.95),
            "pf_rejection_rate": total_rejects / samples if samples else 0.0,
        },
        "identity": {
            "max_elapsed_rel_error": max_elapsed_id_err,
            "max_four_class_rel_error": max_four_class_err,
        },
        "means": {name: sum(acc[name]) / samples for name in TRACKED} if samples else {},
    }
