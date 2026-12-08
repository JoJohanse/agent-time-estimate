"""model.py — 步数、上下文分段、token、时间、四分类成本（PLAN §3.3–§3.5、§3.8）。

全部是纯函数：给定参数与基数，返回确定性的中间量。随机性只在 sampling.py 里，
本模块不消费任何随机流，因此点估计可以逐位复现 fixture。
"""
from __future__ import annotations

import math

from .loader import BETA_LIMIT, EXIT_INVARIANT, fail


# ---------------------------------------------------------------------------
# §3.3 步数与重试
# ---------------------------------------------------------------------------

def beta_exec_of(w: dict) -> float:
    """beta_exec = pf_w * k_w（执行分支过程，不含 retention 打折）。"""
    return w["pf"] * w["k"]


def nominal_steps(w: dict, size: float) -> float:
    """n_nom = s_nom_w * size。"""
    return w["s_nom"] * size


def execution_steps(n_nom: float, beta: float) -> int:
    """n_exec = ceil(n_nom / (1 - beta))，下限 1（一次推理调用不可分割）。"""
    if beta >= BETA_LIMIT:
        fail(EXIT_INVARIANT, "beta_exec=%.6g 已越过 %.1f 硬闸，不得进入步数计算"
             % (beta, BETA_LIMIT))
    return max(1, math.ceil(n_nom / (1.0 - beta)))


def retention_split(n_nom: float, n_exec: int, r: float) -> dict:
    """§3.3.2：retention 只进净进度报告，绝不反向降低 n_exec。"""
    n_rework = n_exec - n_nom
    n_retained = r * n_rework
    n_discarded = (1.0 - r) * n_rework
    return {
        "n_rework_progress_steps": n_rework,
        "n_retained_progress_steps": n_retained,
        "n_discarded_progress_steps": n_discarded,
        "n_net_progress_steps": n_nom + n_retained,
    }


# ---------------------------------------------------------------------------
# §3.4.1 上下文分段
# ---------------------------------------------------------------------------

def context_geometry(model_prof: dict, w: dict, n_exec: int) -> dict:
    """L/L'/K 的闭式解。K 是压缩次数，段数是 K+1。"""
    W, Sc = model_prof["W"], model_prof["Sc"]
    c0, d = w["c0"], w["d"]
    L = max(1, (W - c0) // d)
    Lp = max(1, (W - Sc) // d)
    K = math.ceil(max(0, n_exec - L) / Lp)
    return {"L": int(L), "Lp": int(Lp), "K": int(K)}


def segment_lengths(L: int, Lp: int, n_exec: int) -> list:
    """逐段填满：段 0 用 c0 起、容量 L；后续段从 Sc 起、容量 L'。"""
    lengths, remaining, cap = [], n_exec, L
    while remaining > 0:
        n = min(remaining, cap)
        lengths.append(int(n))
        remaining -= n
        cap = Lp
    return lengths


def last_segment_length(L: int, Lp: int, K: int, n_exec: int) -> int:
    """末段闭式：(K-1)*L'，不是 K*L'（否则恰好填满时给出 0，见 G03 的 n=112）。"""
    if K == 0:
        return int(n_exec)
    return int(n_exec - L - (K - 1) * Lp)


def segment_input_tokens(start_tokens: int, length: int, d: int) -> int:
    """seg_in(j) = len_j*start_j + d*len_j*(len_j-1)/2。"""
    return start_tokens * length + d * length * (length - 1) // 2


def segment_table(model_prof: dict, w: dict, n_exec: int) -> dict:
    geo = context_geometry(model_prof, w, n_exec)
    lengths = segment_lengths(geo["L"], geo["Lp"], n_exec)
    if len(lengths) != geo["K"] + 1:
        fail(EXIT_INVARIANT, "段数 %d != K+1 (%d)" % (len(lengths), geo["K"] + 1))
    last = last_segment_length(geo["L"], geo["Lp"], geo["K"], n_exec)
    if lengths[-1] != last:
        fail(EXIT_INVARIANT,
             "末段长度不闭式一致：循环 %d vs 闭式 %d（n_exec=%d）" % (lengths[-1], last, n_exec))
    if not (1 <= last <= geo["Lp"]):
        fail(EXIT_INVARIANT, "末段长度 %d 不在 [1, L'=%d]" % (last, geo["Lp"]))
    rows, start = [], w["c0"]
    for i, n in enumerate(lengths):
        rows.append({
            "segment": i,
            "start_tokens": int(start),
            "length_steps": int(n),
            "input_tokens": segment_input_tokens(int(start), int(n), w["d"]),
        })
        start = model_prof["Sc"]
    return dict(geo, last_segment_length=last, segments=rows)


# ---------------------------------------------------------------------------
# §3.4.2 / §3.4.3 token 与时间
# ---------------------------------------------------------------------------

def cache_effective_prefill_tokens(tokens: int, h: float, cache_read_time_ratio: float) -> float:
    """G14：缓存命中物理上跳过 prefill，因此时间侧按 cache_read_time_ratio 折价。"""
    return (1.0 - h) * tokens + h * cache_read_time_ratio * tokens


# ---------------------------------------------------------------------------
# 标量内核（点估计与 MC 共用同一条数值路径）
# ---------------------------------------------------------------------------

#: `node_core()` 返回元组的字段顺序（MC 热路径按位置解包，见 sampling.run_mc）
CORE_FIELDS = ("L", "Lp", "K", "Ti_normal", "Ti_compact", "Ti_total", "To_total",
               "T_llm", "T_tool", "T_cp", "T_fresh", "T_cr", "T_cw",
               "billable_in_weighted", "cost_usd")


def segment_totals(c0: int, d: float, Sc: int, L: int, Lp: int, K: int, n_exec: int):
    """`Ti_normal` 的闭式：段 0 满 L、中间 K−1 段满 L'、末段 `n_exec−L−(K−1)L'`。

    与 `context_geometry()` + 逐段求和**逐位一致**（每段的
    `d·len·(len−1)//2` 里 `len·(len−1)` 必为偶数，所以 `//2` 不引入取整误差），
    但不需要建段表——MC 的 100×10000 热路径靠这一条把调用成本从「建 dict 列表」
    降到「几次乘加」，见 `tests/test_units.py::KernelEquivalenceTest`。
    """
    if n_exec <= L:
        return c0 * n_exec + d * n_exec * (n_exec - 1) // 2
    total = c0 * L + d * L * (L - 1) // 2                       # 段 0
    if K > 1:
        middle = Sc * Lp + d * Lp * (Lp - 1) // 2
        total += (K - 1) * middle
    last = n_exec - L - (K - 1) * Lp                            # 末段（§3.4.1 闭式）
    total += Sc * last + d * last * (last - 1) // 2
    return total


#: 一个节点的静态常数（模型档 + 价格档 + 该类先验），与 duration/size 无关
CONST_FIELDS = ("W", "Sc", "cs", "c0", "o", "tl", "th", "tc_w", "Rp", "Ro", "tn",
                "pref_factor", "h", "wr", "pcw", "pcr", "pi", "po")


def node_const(model_prof: dict, price_prof: dict, w: dict) -> tuple:
    """把与样本无关的常数提出来。MC 的 1M 次调用因此不再做 dict 查找。"""
    h, crt = model_prof["h"], model_prof["cache_read_time_ratio"]
    return (model_prof["W"], model_prof["Sc"], model_prof["cs"], w["c0"], w["o"],
            w["tl"], w["th"], w["tc_w"], model_prof["Rp"], model_prof["Ro"],
            model_prof["tn"], (1.0 - h) + h * crt, h, model_prof["wr"],
            price_prof["pcw"], price_prof["pcr"], price_prof["pi"], price_prof["po"])


def core_arith(const: tuple, n_exec: int, d: float) -> tuple:
    """§3.4.2/§3.4.3/§3.5 的标量内核，返回 `CORE_FIELDS` 顺序的元组。

    `const` 来自 `node_const()`。**不含**段表（只给 JSON 消费者用）、不含 retention
    报告、不含任何校验：点估计 (estimate_node) 与 MC (sampling.run_mc) 都走这一个函数，
    因此两条路径不会漂移。
    """
    (W, Sc, cs, c0, o, tl, th, tc_w, Rp, Ro, tn,
     pref_factor, h, wr, pcw, pcr, pi, po) = const
    L = int(max(1, (W - c0) // d))
    Lp = int(max(1, (W - Sc) // d))
    K = int(math.ceil(max(0, n_exec - L) / Lp))

    Ti_normal = segment_totals(c0, d, Sc, L, Lp, K, n_exec)
    Ti_compact = K * W
    Ti_total = Ti_normal + Ti_compact
    To_total = n_exec * o + K * cs

    # 缓存折扣因子对每段相同，因此可以先折 Ti_normal 再除 Rp（逐段折价与整体折价等价）
    t_pref_normal = pref_factor * Ti_normal / Rp
    t_pref_compact = K * W / Rp
    t_fixed = n_exec * tn
    t_decode = To_total / Ro
    T_llm = t_pref_normal + t_pref_compact + t_fixed + t_decode
    # 乘法顺序与 §3.4.3 的 `n_exec·tl·th·tc_w` 一致，保持与参考实现逐位相同
    T_tool = n_exec * tl * th * tc_w
    T_cp = K * (W / Rp + cs / Ro)

    cacheable = Ti_normal
    T_cr = h * cacheable
    T_cw = wr * (cacheable - T_cr)
    T_fresh = Ti_total - T_cr - T_cw
    billable = T_fresh + pcw * T_cw + pcr * T_cr
    cost = billable * pi / 1e6 + To_total * po / 1e6
    return (L, Lp, K, Ti_normal, Ti_compact, Ti_total, To_total,
            T_llm, T_tool, T_cp, T_fresh, T_cr, T_cw, billable, cost)


def node_core(model_prof: dict, price_prof: dict, w: dict, n_exec: int, d: float) -> tuple:
    """便捷入口：给定参数字典走 `core_arith`（点估计路径用，每次调用都建常数）。"""
    return core_arith(node_const(model_prof, price_prof, w), n_exec, d)


def point_size(size):
    """三角 size 在点估计路径取众数 m（与 PERT 的 M 语义一致，PLAN §2.3 / §3.7.1）。

    MC 路径由 `sampling.triangular_draw` 真实抽样；点估计没有随机流，必须有一个
    确定的代表值。取众数 m 而不是均值 (o+m+p)/3：规格里 M 到处是「众数」语义
    （`pert_shape` 的注释、§3.7.1），且 `plan.json` 的三点就是规划者给的最可能值。
    """
    if isinstance(size, dict):
        return float(size["m"])
    return size


def estimate_node(params: dict, model_name: str, wtype: str, size,
                  *, s_nom: float | None = None, d: float | None = None,
                  pf: float | None = None, tl: float | None = None,
                  s_eff: float | None = None) -> dict:
    """单节点估计（PLAN §3.3–§3.5、§3.8）。

    sampling.py 用 s_nom/d/pf 覆盖走同一条代码路径，因此点估计与 MC 不会漂移。
    `tl` 默认取 median（PLAN §3.7.2：duration 用 median tl，重尾只进 tool_p95 诊断）。
    `s_eff` 是已标定模式（§3.3.3）：每交付单位的实测推理调用数，已含重试，不再乘放大器。
    `size` 可以是数值或 `{o,m,p}` 三点；三点在这里取 `point_size()` 的众数，节点结果里
    保留原始 size（`build_result` 负责回填三点，供 JSON 消费者读）。
    """
    size = point_size(size)
    M = params["model_profiles"][model_name]
    P = params["price_profiles"][model_name]
    w = params["work_types"][wtype]

    s_nom_eff = w["s_nom"] if s_nom is None else float(s_nom)
    d_eff = w["d"] if d is None else float(d)
    pf_eff = w["pf"] if pf is None else float(pf)
    tl_eff = w["tl"] if tl is None else float(tl)
    k = w["k"]

    beta = pf_eff * k
    if beta >= BETA_LIMIT:
        fail(EXIT_INVARIANT,
             "beta_exec=pf*k=%.6g*%d=%.6g 越过 %.1f 硬闸" % (pf_eff, k, beta, BETA_LIMIT))

    if s_eff is not None:
        n_nom = float(s_eff) * size
        n_exec = max(1, math.ceil(n_nom))
    else:
        n_nom = s_nom_eff * size
        n_exec = execution_steps(n_nom, beta)

    w_eff = dict(w, d=d_eff, tl=tl_eff)
    seg = segment_table(M, w_eff, n_exec)
    core = dict(zip(CORE_FIELDS, node_core(M, P, w_eff, n_exec, d_eff)))
    K = core["K"]
    Ti_normal = core["Ti_normal"]
    # 段表（逐段填满）与闭式必须是同一条数值路径：不一致说明分段几何被改坏了。
    # 这条断言顺带把「点估计」变成闭式的常驻交叉校验（§3.4.1 的末段闭式）。
    loop_total = sum(row["input_tokens"] for row in seg["segments"])
    if abs(loop_total - Ti_normal) > 1e-9 * max(1.0, abs(Ti_normal)):
        fail(EXIT_INVARIANT,
             "逐段 Ti_normal=%r 与闭式 %r 不一致（n_exec=%d, K=%d）"
             % (loop_total, Ti_normal, n_exec, K))
    if (seg["L"], seg["Lp"], seg["K"]) != (core["L"], core["Lp"], core["K"]):
        fail(EXIT_INVARIANT,
             "分段几何不一致：段表 (L=%r,L'=%r,K=%r) vs 闭式 (L=%r,L'=%r,K=%r)"
             % (seg["L"], seg["Lp"], seg["K"], core["L"], core["Lp"], core["K"]))
    Ti_compact = core["Ti_compact"]
    Ti_total = core["Ti_total"]
    To_total = core["To_total"]
    T_llm = core["T_llm"]
    T_tool = core["T_tool"]
    T_work = T_llm + T_tool
    T_cp = core["T_cp"]
    T_fresh, T_cr, T_cw = core["T_fresh"], core["T_cr"], core["T_cw"]
    billable = core["billable_in_weighted"]
    cost = core["cost_usd"]

    if abs((T_fresh + T_cr + T_cw) - Ti_total) > 1e-6 * max(1.0, Ti_total):
        fail(EXIT_INVARIANT,
             "四分类不变量失败：T_fresh+T_cr+T_cw=%r != Ti_total=%r"
             % (T_fresh + T_cr + T_cw, Ti_total))

    out = {
        "id": None,
        "type": wtype,
        "unit": w["unit"],
        "size": size,
        "beta_exec": beta,
        "n_nom": n_nom,
        "n_exec": n_exec,
        "L": seg["L"],
        "Lp": seg["Lp"],
        "K": K,
        "last_segment_length": seg["last_segment_length"],
        "segments": seg["segments"],
        "Ti_normal": Ti_normal,
        "Ti_compact": Ti_compact,
        "Ti_total": Ti_total,
        "To_total": To_total,
        "T_fresh": T_fresh,
        "T_cr": T_cr,
        "T_cw": T_cw,
        "billable_in_weighted": billable,
        "T_llm_s": T_llm,
        "T_tool_s": T_tool,
        "T_work_s": T_work,
        "T_cp_s": T_cp,
        "cost_usd": cost,
        "tc_w": w["tc_w"],
        "r_struct": 1.0 / w["tc_w"],
    }
    out.update(retention_split(n_nom, n_exec, w["r"]))
    return out


# ---------------------------------------------------------------------------
# §3.8 分类与结构信号
# ---------------------------------------------------------------------------

def classify(llm_cp: float, tool_cp: float, coord_cp: float, gate_cp: float,
             T_elapsed: float, T_agent: float, queue_cp: float = 0.0) -> dict:
    """份额统一以 T_elapsed 为分母；前两名差 < 0.10 记 mixed(a/b)。

    `queue_cp` 是 §3.6.4 引入的第五项（关键链上的 worker 等待）。§3.8.1 的四个份额
    写在 `queue_cp` 之前，`queue_cp>0` 时四项之和 < 1（p=1 的 G04 只有 0.455，
    55% 去向不明），`dominant_share` 与 `mixed(a/b)` 都建立在**不完整**份额上
    （S2 评审 N2）。因此 `s_queue = queue_cp / T_elapsed` 与它一起参与排序与判定，
    标签名为 `queue-bound`；`agent_shares`（分母 `T_agent`）同样补上 queue 项。
    §3.8.1 已同步成五项（PLAN V25）——此前那四份额是规格落后于 §3.6.4 的残留。

    两项恒等式因此都变成「份额和 == 1」：
    `llm+tool+coord+queue+gate == T_elapsed`、`llm+tool+coord+queue == T_agent`。
    """
    if T_elapsed <= 0:
        return {"label": "undefined-zero-duration", "shares": {}, "agent_shares": {}}
    shares = {
        "llm": llm_cp / T_elapsed,
        "tool": tool_cp / T_elapsed,
        "coord": coord_cp / T_elapsed,
        "gate": gate_cp / T_elapsed,
        "queue": queue_cp / T_elapsed,
    }
    ranking = sorted(shares.items(), key=lambda kv: -kv[1])
    top_name, top = ranking[0]
    second_name, second = ranking[1]
    label = "%s-bound" % top_name
    if top - second < 0.10:
        label = "mixed(%s/%s)" % (top_name, second_name)
    agent_shares = {}
    if T_agent > 0:
        agent_shares = {"llm": llm_cp / T_agent, "tool": tool_cp / T_agent,
                        "coord": coord_cp / T_agent, "queue": queue_cp / T_agent}
    return {
        "label": label,
        "shares": shares,
        "agent_shares": agent_shares,
        "dominant_share": top,
    }


def r_struct_review(label: str, r_struct: float) -> str | None:
    """§3.8.2：llm-bound 却几乎不调工具 → tc_w 先验与 tl/th 不自洽。"""
    if label == "llm-bound" and r_struct < 0.5:
        return ("r_struct=%.3f < 0.5：分类为 llm-bound 却几乎不调用工具，"
                "tc_w 先验与该类的 tl/th 不自洽，需工具延迟复核" % r_struct)
    return None
