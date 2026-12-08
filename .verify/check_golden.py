#!/usr/bin/env python3
"""check_golden.py — golden_cases.json 规格自验（S0 回归测试种子）。

从 fixtures/defaults.json 独立复算 G01–G16 的每个 expected 字段并比对。
- 浮点：相对误差 1e-9（fixture 自身声明 1e-10 相对 / 1e-7 绝对；此处更严以暴露手抄错误）
- 整数（token、步数、K、段长）：精确相等
- MC（G10/G11）：seed=42、N=10000，按 PLAN §3.7.4 的抽样顺序复现；容差 ±0.5%

拒绝用例：`fixtures/golden_cases.json` 的 `rejection_cases` 期望**非零退出码**，
由 `validate_plan()`（§2.2 白名单 + §3.3.1 边界的最小实现）判定，统计在单独的 `REJECT` 行，
不计入 G01–G16 的 SUMMARY。

用法:
  /c/ProgramData/miniconda3/python.exe .verify/check_golden.py [--mc] [--only G01,G11,R01]

`--mc` 开启蒙特卡洛复现（G10/G11）。未开启时这两个 case 记为 SKIP。
退出码：0 全绿；1 有 FAIL，或**记账不一致**（跑过的检查数 != 记录数，见 BOOKKEEPING 守卫）。
本脚本只做规格自验，不是产品实现（不读 plan.json，不渲染）。
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULTS = json.loads((ROOT / "fixtures" / "defaults.json").read_text(encoding="utf-8"))
GOLDEN = json.loads((ROOT / "fixtures" / "golden_cases.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in GOLDEN["cases"]}
REJECT_CASES = GOLDEN.get("rejection_cases", [])

REL_TOL = 1e-9
MC_REL_TOL = 0.005

results: list = []         # (case_id, PASS/FAIL/SKIP, detail) —— G01–G16 黄金算例
reject_results: list = []  # (case_id, PASS/FAIL, detail)     —— 拒绝用例（期望非零退出码）

# EVAL-2 N2：check_g04.py / check_mc.py 都用 `from check_golden import ...`。当本文件以
# `__main__` 运行时，那条 import 会**再执行一遍本模块**，得到第二个模块对象和第二个
# `results` 列表；`record()` 写进的是那个副本，`main()` 统计的是 `__main__` 的列表——
# 于是 MC fixture 全坏时汇总仍报 `0 FAIL`、rc=0（回归门对 G10/G11 失明）。
# 把 sys.modules["check_golden"] 指向 `__main__` 本身，保证全进程只有一个实例。
if __name__ == "__main__" and "check_golden" not in sys.modules:
    sys.modules["check_golden"] = sys.modules[__name__]


# ------------------------------------------------------------------
# 单节点点估计内核（严格按 PLAN §3.3–§3.5）
# ------------------------------------------------------------------

def node_point(model, wtype, size):
    """返回 PLAN §3.3–§3.5 的全部中间量。"""
    M = DEFAULTS["model_profiles"][model]
    P = DEFAULTS["price_profiles"][model]
    W = DEFAULTS["work_types"][wtype]
    Rp, Ro, tn = M["Rp"], M["Ro"], M["tn"]
    Wn, Sc, cs = M["W"], M["Sc"], M["cs"]
    h, wr, crt = M["h"], M["wr"], M["cache_read_time_ratio"]
    c0, d, o = W["c0"], W["d"], W["o"]
    tl, th, pf, k = W["tl"], W["th"], W["pf"], W["k"]
    r, tc_w = W["r"], W["tc_w"]

    beta = pf * k
    n_nom = W["s_nom"] * size
    n_exec = max(1, math.ceil(n_nom / (1.0 - beta)))
    L = max(1, (Wn - c0) // d)
    Lp = max(1, (Wn - Sc) // d)
    K = math.ceil(max(0, n_exec - L) / Lp)

    segs = []
    remaining = n_exec
    start, cap = c0, L
    while remaining > 0:
        ln = min(remaining, cap)
        segs.append((start, ln))
        remaining -= ln
        start, cap = Sc, Lp

    def seg_in(start_tok, ln):
        return ln * start_tok + d * ln * (ln - 1) // 2

    Ti_normal = sum(seg_in(s, ln) for s, ln in segs)
    Ti_compact = K * Wn
    Ti_total = Ti_normal + Ti_compact
    To_total = n_exec * o + K * cs

    t_pref_normal = sum(((1 - h) + h * crt) * seg_in(s, ln) for s, ln in segs) / Rp
    t_pref_compact = K * Wn / Rp
    t_fixed = n_exec * tn
    t_decode = To_total / Ro
    T_llm = t_pref_normal + t_pref_compact + t_fixed + t_decode
    T_tool = n_exec * tl * th * tc_w
    T_work = T_llm + T_tool
    T_cp = K * (Wn / Rp + cs / Ro)

    cacheable = Ti_normal
    T_cr = h * cacheable
    T_cw = wr * (cacheable - T_cr)
    T_fresh = Ti_total - T_cr - T_cw
    billable = T_fresh + P["pcw"] * T_cw + P["pcr"] * T_cr
    cost = billable * P["pi"] / 1e6 + To_total * P["po"] / 1e6

    n_rework = n_exec - n_nom
    n_retained = r * n_rework
    n_discarded = (1 - r) * n_rework
    n_net = n_nom + n_retained

    return dict(
        beta_exec=beta, n_nom=n_nom, n_exec=n_exec, L=L, Lp=Lp, K=K,
        segments=[dict(segment=i, start_tokens=s, length_steps=ln, input_tokens=seg_in(s, ln))
                  for i, (s, ln) in enumerate(segs)],
        Ti_normal=Ti_normal, Ti_compact=Ti_compact, Ti_total=Ti_total, To_total=To_total,
        T_fresh=T_fresh, T_cr=T_cr, T_cw=T_cw,
        T_llm_s=T_llm, T_tool_s=T_tool, T_work_s=T_work, T_cp_s=T_cp,
        cost_usd=cost,
        n_retained_progress_steps=n_retained,
        n_discarded_progress_steps=n_discarded,
        n_net_progress_steps=n_net,
    )


# ------------------------------------------------------------------
# 比对工具
# ------------------------------------------------------------------

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def compare(expected, actual, path, fails):
    """递归比对。expected 中的每个键必须在 actual 中存在；整数精确；浮点相对误差 REL_TOL。"""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            fails.append("%s: expected dict, got %r" % (path, type(actual).__name__))
            return
        for key, val in expected.items():
            if key not in actual:
                fails.append("%s.%s: missing in actual" % (path, key))
            else:
                compare(val, actual[key], "%s.%s" % (path, key), fails)
        return
    if isinstance(expected, list):
        if not isinstance(actual, list):
            fails.append("%s: expected list, got %r" % (path, type(actual).__name__))
            return
        if len(expected) != len(actual):
            fails.append("%s: length %d != %d" % (path, len(expected), len(actual)))
            return
        for i, (e, a) in enumerate(zip(expected, actual)):
            compare(e, a, "%s[%d]" % (path, i), fails)
        return
    if _is_int(expected):
        # 期望为 int 时：actual 必须是整数值（允许 int 或整数值 float，如 fixture 写 0 而计算得 0.0）
        ok = (_is_int(actual) and actual == expected) or \
             (isinstance(actual, float) and actual.is_integer() and actual == expected)
        if not ok:
            fails.append("%s: int %r != %r" % (path, expected, actual))
        return
    if isinstance(expected, float):
        a = float(actual)
        denom = max(abs(expected), 1e-300)
        rel = abs(a - expected) / denom
        if rel > REL_TOL and abs(a - expected) > 1e-12:
            fails.append("%s: expected %r, got %r (rel %.3e)" % (path, expected, a, rel))
        return
    if expected != actual:
        fails.append("%s: %r != %r" % (path, expected, actual))


def record(case_id, fails, detail=""):
    status = "PASS" if not fails else "FAIL"
    msg = detail if not fails else "; ".join(fails[:8]) + (" ..." if len(fails) > 8 else "")
    results.append((case_id, status, msg))
    print("[%s] %s" % (status, case_id) + (("  — " + detail) if detail and not fails else ""))
    for f in fails:
        print("        " + f)


def record_reject(case_id, fails, detail=""):
    status = "PASS" if not fails else "FAIL"
    msg = detail if not fails else "; ".join(fails[:8]) + (" ..." if len(fails) > 8 else "")
    reject_results.append((case_id, status, msg))
    print("[%s] %s" % (status, case_id) + (("  — " + detail) if detail and not fails else ""))
    for f in fails:
        print("        " + f)


def skip(case_id, why):
    results.append((case_id, "SKIP", why))
    print("[SKIP] %s  — %s" % (case_id, why))


# ------------------------------------------------------------------
# 点算例
# ------------------------------------------------------------------

def check_G01():
    c = CASES["G01_DEBUG20_POINT"]
    got = node_point(c["input"]["model"], c["input"]["type"], c["input"]["size"])
    fails = []
    for key, val in c["expected"].items():
        compare(val, got.get(key), key, fails)
    record(c["id"], fails, "Ti_total=%s n_exec=%d K=%d segs=%d" % (format(got["Ti_total"], ","), got["n_exec"], got["K"], len(got["segments"])))


def check_G02():
    c = CASES["G02_EXPLORE1_POINT"]
    got = node_point(c["input"]["model"], c["input"]["type"], c["input"]["size"])
    fails = []
    for key, val in c["expected"].items():
        compare(val, got.get(key), key, fails)
    if got["Ti_total"] < DEFAULTS["work_types"]["explore"]["c0"]:
        fails.append("Ti_total %d < c0" % got["Ti_total"])
    record(c["id"], fails, "n_exec=%d Ti_total=%d" % (got["n_exec"], got["Ti_total"]))


def check_G03():
    c = CASES["G03_COMPACTION_BOUNDARIES"]
    wt = DEFAULTS["work_types"]["debug"]
    mp = DEFAULTS["model_profiles"]["sonnet-2026"]
    Sc = mp["Sc"]
    L_in, Lp_in = c["input"]["L"], c["input"]["Lp"]
    L_calc = max(1, (mp["W"] - wt["c0"]) // wt["d"])
    Lp_calc = max(1, (mp["W"] - Sc) // wt["d"])
    fails = []
    if L_calc != L_in:
        fails.append("L: input %d, defaults %d" % (L_in, L_calc))
    if Lp_calc != Lp_in:
        fails.append("Lp: input %d, defaults %d" % (Lp_in, Lp_calc))
    L, Lp = L_calc, Lp_calc
    actual = []
    for e in c["expected"]:
        n = e["n_exec"]
        K = math.ceil(max(0, n - L) / Lp)
        # 通用「逐段填满」循环求末段
        remaining, lengths = n, []
        while remaining > 0:
            ln = min(remaining, L if not lengths else Lp)
            lengths.append(ln)
            remaining -= ln
        last_loop = lengths[-1]
        last_closed = n - L - (K - 1) * Lp
        if last_loop != last_closed:
            fails.append("n_exec=%d: loop last_length %d != closed-form(K-1) %d" % (n, last_loop, last_closed))
        # 反证：旧的 K（非 K-1）公式会在 n=112 处给出 0
        last_old = n - L - K * Lp
        last_in = last_loop * Sc + wt["d"] * last_loop * (last_loop - 1) // 2
        actual.append(dict(n_exec=n, K=K, segments=len(lengths), last_length=last_loop, last_input_tokens=last_in))
        if not (1 <= last_loop <= Lp):
            fails.append("n_exec=%d: last_length %d out of [1,%d]" % (n, last_loop, Lp))
        print("        n_exec=%d K=%d segs=%d last=%d (old K*Lp formula would give %d)" % (n, K, len(lengths), last_loop, last_old))
    compare(c["expected"], actual, "expected", fails)
    record(c["id"], fails, "L=%d Lp=%d; " % (L, Lp) + "; ".join("n=%d->K=%d segs=%d last=%d" % (a["n_exec"], a["K"], a["segments"], a["last_length"]) for a in actual))


def check_G05():
    c = CASES["G05_FANIN_BREAKDOWN"]
    durs = c["input"]["abstract_node_durations_s"]
    leaves = ["leaf1", "leaf2", "leaf3", "leaf4", "leaf5"]
    total_work = sum(durs.values())
    critical = durs["root"] + max(durs[x] for x in leaves) + durs["join"]
    gate = c["input"]["gate_after_join_s"]
    elapsed = critical + gate
    shares = [critical / elapsed, gate / elapsed]
    got = dict(total_work_s=total_work, critical_path_s=critical, T_agent_s=critical,
               T_gate_s=gate, T_elapsed_s=elapsed,
               old_invalid_sum_ratio=total_work / elapsed,
               critical_breakdown=dict(node_s=critical, gate_s=gate),
               share_sum=sum(shares))
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "work=%d cp=%d elapsed=%d ratio=%.2f" % (total_work, critical, elapsed, total_work / elapsed))


def check_G06():
    c = CASES["G06_PERT_MEAN"]
    lam = c["input"]["lambda"]
    actual = []
    for O, M, P in c["input"]["triples"]:
        alpha = 1 + lam * (M - O) / (P - O)
        beta = 1 + lam * (P - M) / (P - O)
        mean = O + (P - O) * alpha / (alpha + beta)
        actual.append(dict(O=O, M_mode=M, P=P, mean=mean, alpha=alpha, beta=beta))
    fails = []
    compare(c["expected"], actual, "expected", fails)
    # 交叉验证：mean == (O+4M+P)/6
    for a in actual:
        classic = (a["O"] + 4 * a["M_mode"] + a["P"]) / 6
        if abs(a["mean"] - classic) > 1e-12:
            fails.append("mean %r != (O+4M+P)/6 %r" % (a["mean"], classic))
    record(c["id"], fails, "; ".join("mean=%.6f" % a["mean"] for a in actual))


def check_G07():
    c = CASES["G07_LEGACY_F1"]
    i = c["input"]
    beta_legacy = i["pf"] * i["k"] * (1 - i["r"])
    n_eff = (i["steps_per_unit"] * i["size"]) / (1 - beta_legacy)
    Ti = (n_eff * i["base_k"] + i["delta_k"] * n_eff * (n_eff + 1) / 2) * 1000 + i["n_compact"] * i["W_k"] * 1000
    cur = CASES["G01_DEBUG20_POINT"]["expected"]["Ti_total"]
    got = dict(beta_legacy=beta_legacy, n_nom=i["steps_per_unit"] * i["size"], n_eff=n_eff, Ti_total=Ti,
               current_G01_Ti_total=cur, ratio_legacy_to_current=Ti / cur)
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "legacy Ti=%.0f ratio=%.4f" % (Ti, Ti / cur))


def check_G08():
    c = CASES["G08_LEGACY_F2"]
    i = c["input"]
    s = i["llm_s"] + i["tool_s"] + i["rework_s"]
    got = dict(invalid_sum_s=s, invalid_ratio=s / i["total_s"])
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "sum=%.1f ratio=%.6f" % (s, s / i["total_s"]))


def check_G09():
    c = CASES["G09_LEGACY_F9"]
    i = c["input"]
    n_eff = i["steps_per_unit"] / (1 - i["pf"] * i["k"] * (1 - i["r"]))
    t_llm = i["ttft_s"] + (i["c0_k"] + i["d_k"] * n_eff / 2) / i["Rp"] + i["o"] / i["Ro"]
    seconds = n_eff * (t_llm + i["tl"] * i["th"])
    got = dict(n_eff=n_eff, seconds=seconds)
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "n_eff=%.6f seconds=%.6f" % (n_eff, seconds))


def check_G12():
    c = CASES["G12_DAG_COUNTEREXAMPLE"]
    durs = c["input"]["durations_s"]
    cpm = max(durs["A"] + durs["B"] + durs["C"], durs["Z"])
    # 层：level0={A,Z}, level1={B}, level2={C}
    level_barrier = max(durs["A"], durs["Z"]) + durs["B"] + durs["C"]
    got = dict(CPM_s=cpm, level_barrier_s=level_barrier, must_use="resource_constrained_list_schedule")
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "CPM=%d level_barrier=%d" % (cpm, level_barrier))


def check_G13():
    c = CASES["G13_SIZE_TRIANGULAR"]
    s = c["input"]["size"]
    u = c["input"]["u"]
    F_m = (s["m"] - s["o"]) / (s["p"] - s["o"])
    if u <= F_m:
        val = s["o"] + math.sqrt(u * (s["p"] - s["o"]) * (s["m"] - s["o"]))
    else:
        val = s["p"] - math.sqrt((1 - u) * (s["p"] - s["o"]) * (s["p"] - s["m"]))
    got = dict(F_m=F_m, size_at_u_0_5=val)
    fails = []
    compare(c["expected"], got, "expected", fails)
    record(c["id"], fails, "F(m)=%.6f size=%.6f" % (F_m, val))


def check_G14():
    c = CASES["G14_CACHE_TIME"]
    i = c["input"]
    eff = (1 - i["h"]) * i["tokens"] + i["h"] * i["cache_read_time_ratio"] * i["tokens"]
    fresh = i["tokens"] / i["Rp"]
    cached = eff / i["Rp"]
    got = dict(effective_prefill_tokens=eff, fresh_only_seconds=fresh,
               cached_discounted_seconds=cached, cache_saving_s=fresh - cached)
    fails = []
    compare(c["expected"], got, "expected", fails)
    # 语义断言：折扣后时间必须严格介于「全免费」与「全价」之间
    if not (0 < cached < fresh):
        fails.append("cached_discounted_seconds %.3f must be in (0, fresh=%.3f)" % (cached, fresh))
    record(c["id"], fails, "eff=%d cached=%.3fs fresh=%.0fs saving=%.3fs" % (eff, cached, fresh, fresh - cached))


def check_G15():
    c = CASES["G15_PERFORMANCE_BUDGET"]
    e = c["expected"]
    fails = []
    # 结构性断言：预算 > 实测下界；与 PLAN §6.3 / §9.5 / S2 验收一致
    if not (e["acceptance_upper_bound_s"] > e["measured_kernel_lower_bound_s"]):
        fails.append("acceptance upper bound must exceed kernel lower bound")
    if e["acceptance_upper_bound_s"] != 15.0:
        fails.append("S2 budget must be 15 s per PLAN S2 / 9.5")
    plan = (ROOT / "PLAN.md").read_text(encoding="utf-8")
    if "15 s" not in plan:
        fails.append("PLAN.md does not state the 15 s S2 budget")
    if "1–3 s" in plan or "1-3s" in plan or "<3s" in plan:
        fails.append("PLAN.md still contains the withdrawn 1–3 s budget")
    record(c["id"], fails, "kernel=%.1fs budget=%.1fs" % (e["measured_kernel_lower_bound_s"], e["acceptance_upper_bound_s"]))


def check_G16():
    c = CASES["G16_MC_STANDARD_ERROR"]
    e = c["expected"]
    fails = []
    if not (0 < e["N_2000_relative_se"] > e["N_10000_relative_se"]):
        fails.append("SE(2000) must exceed SE(10000)")
    expected_ratio = math.sqrt(10000 / 2000)
    actual_ratio = e["N_2000_relative_se"] / e["N_10000_relative_se"]
    if abs(actual_ratio - expected_ratio) / expected_ratio > 0.05:
        fails.append("SE ratio %.3f deviates >5%% from sqrt(5)=%.3f" % (actual_ratio, expected_ratio))
    plan = (ROOT / "PLAN.md").read_text(encoding="utf-8")
    # 修订表（§0.1）里的「不再写 0.7%/1.6%」是合法引用；只查正文是否仍把旧数字当规范
    body = plan.split("## 1. 产品定义", 1)[1]
    if "0.7%" in body or "1.6%" in body:
        fails.append("PLAN.md body still contains withdrawn 0.7%/1.6% MC error figures")
    record(c["id"], fails, "SE(10000)=%.4f SE(2000)=%.4f ratio=%.3f" % (e["N_10000_relative_se"], e["N_2000_relative_se"], actual_ratio))


# ------------------------------------------------------------------
# 拒绝用例（期望非零退出码）—— PLAN §2.2 白名单 / §3.3.1 边界 / S5 退出码不复用
# ------------------------------------------------------------------

PLAN_KEYS = {"schema_version", "title", "tasks", "gates", "parallelism", "model", "seed"}
TASK_KEYS = {"id", "type", "size", "depends_on", "gate_after", "note"}
BETA_LIMIT = 0.8


def _params_for(wtype, overrides):
    """L1 defaults 深合并 L2 标定覆盖；只模拟本用例用到的标量键（pf/k/r）。"""
    base = dict(DEFAULTS["work_types"][wtype])
    base.update(overrides.get(wtype, {}))
    return base


def validate_plan(plan, param_overrides=None):
    """§2.2 字段白名单 + §3.3.1 边界的**最小可执行**实现，只为让拒绝 fixture 有判据。

    返回 (exit_code, reason)：0 通过 / 3 输入非法 / 4 `β_exec≥0.8`。
    产品实现必须完整覆盖 §2.2 的全部行；这里只实现被 fixture 触及的路径。
    """
    param_overrides = param_overrides or {}
    unknown = set(plan) - PLAN_KEYS
    if unknown:
        return 3, "schema：plan 出现未知字段 %s" % sorted(unknown)
    for t in plan.get("tasks", []):
        unknown = set(t) - TASK_KEYS
        if unknown:
            return 3, "schema：task %r 出现未知字段 %s（白名单禁止任何时长/秒数/成本字段）" % (
                t.get("id"), sorted(unknown))
        size = t.get("size")
        if _is_int(size) or isinstance(size, float):
            if size <= 0:
                return 3, "size=%r ≤ 0" % size
            if size > 1e4:
                return 3, "size=%r > 1e4" % size
        if t.get("type") not in DEFAULTS["work_types"]:
            return 3, "未知 type %r" % t.get("type")
    for t in plan.get("tasks", []):
        p = _params_for(t["type"], param_overrides)
        beta = p["pf"] * p["k"]
        if beta >= BETA_LIMIT:
            return 4, "β_exec=pf·k=%.6g·%.6g=%.6g ≥ %.1f" % (p["pf"], p["k"], beta, BETA_LIMIT)
    return 0, "ok"


def check_reject():
    for c in REJECT_CASES:
        code, reason = validate_plan(c["input"]["plan"], c["input"].get("param_overrides"))
        fails = []
        if code != c["expect_exit"]:
            fails.append("expect exit %d, got %d (%s)" % (c["expect_exit"], code, reason))
        # 判别性对照：撤掉被钉住的坏参数后必须通过——证明拒绝是参数触发的，不是恒拒
        ctrl = c.get("control")
        if ctrl:
            ccode, creason = validate_plan(ctrl["plan"], ctrl.get("param_overrides"))
            if ccode != ctrl["expect_exit"]:
                fails.append("control: expect exit %d, got %d (%s)" % (ctrl["expect_exit"], ccode, creason))
        record_reject(c["id"], fails, "exit=%d：%s" % (code, reason))


# ------------------------------------------------------------------
# main
# ------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mc", action="store_true", help="run Monte Carlo reproduction for G10/G11")
    ap.add_argument("--only", default="", help="comma-separated case ids (prefix match)")
    args = ap.parse_args()

    def case_id_of(fn):
        """`check_G14` → `G14`；--only 的前缀匹配必须比较 case id 而不是函数名（此前恒不匹配）。"""
        return fn.__name__[len("check_"):].upper()

    checks = [check_G01, check_G02, check_G03, check_G05, check_G06, check_G07,
              check_G08, check_G09, check_G12, check_G13, check_G14, check_G15, check_G16]
    if args.only:
        wanted = [w.strip().upper() for w in args.only.split(",")]
        checks = [fn for fn in checks if any(case_id_of(fn).startswith(w) for w in wanted)]
    else:
        # 顺序按编号
        order = {"G01": 1, "G02": 2, "G03": 3, "G05": 5, "G06": 6, "G07": 7, "G08": 8,
                 "G09": 9, "G12": 12, "G13": 13, "G14": 14, "G15": 15, "G16": 16}
        checks.sort(key=lambda fn: order[fn.__name__[6:9]])

    # G04 需要 schedule，单独模块
    from check_g04 import check_G04  # noqa: E402
    g04 = [check_G04]
    if args.only:
        wanted = [w.strip().upper() for w in args.only.split(",")]
        g04 = [fn for fn in g04 if any(case_id_of(fn).startswith(w) for w in wanted)]

    # 先跑 G01–G03
    for fn in checks:
        if fn.__name__ < "check_G04":
            fn()
    for fn in g04:
        fn()
    for fn in checks:
        if fn.__name__ > "check_G04":
            fn()
    mc_ran = not args.only or any(w.strip().upper().startswith(("G10", "G11"))
                                  for w in args.only.split(","))
    reject_ran = not args.only or any(w.strip().upper().startswith(("R0", "R1"))
                                      for w in args.only.split(","))

    # EVAL-3 N6：`--only` 拼错（如 G1O）时过滤后为空，记账守卫因 expect=0 恒真，
    # 会打出 "0 PASS, 0 FAIL" 并 rc=0 —— 又一个静默全绿。匹配不到任何用例直接退出 2。
    if args.only and not (checks or g04 or mc_ran or reject_ran):
        print("ERROR: --only %r matched no case (check spelling)" % args.only, file=sys.stderr)
        sys.exit(2)

    if mc_ran:
        if args.mc:
            from check_mc import check_G10, check_G11  # noqa: E402
            check_G10()
            check_G11()
        else:
            skip("G10_DEBUG20_MC", "MC not enabled; pass --mc")
            skip("G11_PARALLEL_DAG_MC", "MC not enabled; pass --mc")
    if reject_ran:
        check_reject()

    # 记账守卫（EVAL-2 N2）：跑过的检查数必须与记录数一致。若有人再次引入双导入，
    # record() 会写进另一个模块的列表，这里立刻报错而不是打一行漂亮的假汇总。
    expect_golden = len(checks) + len(g04) + (2 if mc_ran else 0)
    expect_reject = len(REJECT_CASES) if reject_ran else 0
    bookkeeping_ok = len(results) == expect_golden and len(reject_results) == expect_reject

    n_pass = sum(1 for _, s, _ in results if s == "PASS")
    n_fail = sum(1 for _, s, _ in results if s == "FAIL")
    n_skip = sum(1 for _, s, _ in results if s == "SKIP")
    r_pass = sum(1 for _, s, _ in reject_results if s == "PASS")
    r_fail = sum(1 for _, s, _ in reject_results if s == "FAIL")

    print()
    if not bookkeeping_ok:
        print("=== BOOKKEEPING ERROR: recorded %d golden / %d reject, ran %d / %d checks ==="
              % (len(results), len(reject_results), expect_golden, expect_reject))
    print("=== SUMMARY: %d PASS, %d FAIL, %d SKIP ===" % (n_pass, n_fail, n_skip))
    print("=== REJECT: %d PASS, %d FAIL (nonzero exit expected) ===" % (r_pass, r_fail))
    print("=== TOTAL: %d PASS, %d FAIL, %d SKIP ===" % (n_pass + r_pass, n_fail + r_fail, n_skip))
    for cid, st, msg in results + reject_results:
        if st == "FAIL":
            print("  FAIL %s: %s" % (cid, msg))
    if not bookkeeping_ok:
        sys.exit(1)
    sys.exit(1 if (n_fail or r_fail) else 0)


if __name__ == "__main__":
    main()
