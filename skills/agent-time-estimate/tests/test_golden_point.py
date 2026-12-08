"""test_golden_point.py — 单节点点估计黄金算例（移植 `.verify/check_golden.py` 的断言）。

S1 验收的七条里，G01/G02/G03/G06/G13/G14 在这里（G10 在 test_golden_mc.py）。

移植的是**断言**而不只是数字：G03 同时用「逐段填满循环」与闭式两种算法互验，并反证
旧的 `K·L'` 公式会在 n=112 处给 0；G06 反证 `mean == (O+4M+P)/6`；G14 断言折扣后时间
严格落在「全免费」与「全价」之间。`.verify/` 只是待审草稿（PLAN §7），这些交叉断言是它的
自身错误（N1）查不出来之后补上的，必须一起搬过来。
"""
from __future__ import annotations

import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import model, sampling  # noqa: E402


def check_G01() -> str:
    return support.check_point_case("G01_DEBUG20_POINT")


def check_G02() -> str:
    """I9：半步工作率必须变成一次完整调用，且 token 不少于 c0。"""
    c = support.case("G02_EXPLORE1_POINT")
    params = support.params()
    got = model.estimate_node(params, c["input"]["model"], c["input"]["type"], c["input"]["size"])
    fails = []
    compared = support.compare(c["expected"], got, "expected", fails)
    if compared != support.leaf_count(c["expected"]):
        fails.append("记账：只比较了 %d/%d 个叶子字段" % (compared, support.leaf_count(c["expected"])))
    if got["Ti_total"] < params["work_types"]["explore"]["c0"]:
        fails.append("Ti_total %d < c0 %d（半步工作率不得低于一次完整调用的上下文）"
                     % (got["Ti_total"], params["work_types"]["explore"]["c0"]))
    if got["n_exec"] != 1:
        fails.append("n_exec=%d，半步工作率必须向上取整为 1 次完整调用" % got["n_exec"])
    if fails:
        raise AssertionError("G02 FAIL: %s" % "; ".join(fails[:8]))
    return "n_exec=%d Ti_total=%d" % (got["n_exec"], got["Ti_total"])


def check_G03() -> str:
    """I7：恰好在段边界时不产生幻影压缩（末段 = n_exec-L-(K-1)L'，不是 K L'）。"""
    c = support.case("G03_COMPACTION_BOUNDARIES")
    params = support.params()
    w = params["work_types"]["debug"]
    mp = params["model_profiles"]["sonnet-2026"]
    fails = []

    L = max(1, (mp["W"] - w["c0"]) // w["d"])
    Lp = max(1, (mp["W"] - mp["Sc"]) // w["d"])
    if L != c["input"]["L"]:
        fails.append("L: fixture %d, defaults %d" % (c["input"]["L"], L))
    if Lp != c["input"]["Lp"]:
        fails.append("Lp: fixture %d, defaults %d" % (c["input"]["Lp"], Lp))

    actual = []
    for expected in c["expected"]:
        n = expected["n_exec"]
        geo = model.context_geometry(mp, w, n)
        if geo["K"] != expected["K"]:
            fails.append("n_exec=%d: K %d != fixture %d" % (n, geo["K"], expected["K"]))
        lengths = model.segment_lengths(geo["L"], geo["Lp"], n)
        if len(lengths) != expected["segments"]:
            fails.append("n_exec=%d: 段数 %d != fixture %d"
                         % (n, len(lengths), expected["segments"]))
        last_loop = lengths[-1]
        last_closed = model.last_segment_length(geo["L"], geo["Lp"], geo["K"], n)
        if last_loop != last_closed:
            fails.append("n_exec=%d: 循环末段 %d != 闭式末段 %d" % (n, last_loop, last_closed))
        # 反证：旧的 K*L' 公式在此处给出 0（幻影压缩）
        last_old = n - geo["L"] - geo["K"] * geo["Lp"]
        if last_loop == last_old:
            fails.append("n_exec=%d: 闭式与旧 K*L' 公式无法区分，覆盖点选得没有判别力" % n)
        last_in = model.segment_input_tokens(mp["Sc"], last_loop, w["d"])
        if not (1 <= last_loop <= geo["Lp"]):
            fails.append("n_exec=%d: 末段长度 %d 越出 [1,%d]" % (n, last_loop, geo["Lp"]))
        actual.append(dict(n_exec=n, K=geo["K"], segments=len(lengths),
                           last_length=last_loop, last_input_tokens=last_in))
    fails_cmp = []
    support.compare(c["expected"], actual, "expected", fails_cmp)
    fails.extend(fails_cmp)
    if fails:
        raise AssertionError("G03 FAIL: %s" % "; ".join(fails[:8]))
    return "; ".join("n=%d K=%d segs=%d last=%d" % (a["n_exec"], a["K"], a["segments"],
                                                    a["last_length"]) for a in actual)


def check_G06() -> str:
    """I1：M 是众数，alpha/beta 由众数位置反解；均值必须等于 (O+4M+P)/6。"""
    c = support.case("G06_PERT_MEAN")
    lam = c["input"]["lambda"]
    fails, actual = [], []
    for O, M, P in c["input"]["triples"]:
        alpha, beta = sampling.pert_shape(O, M, P, lam)
        mean = sampling.pert_mean(O, M, P, lam)
        classic = (O + lam * M + P) / (lam + 2)  # lam=4 时即 (O+4M+P)/6
        if abs(mean - classic) > 1e-12:
            fails.append("mean %r != (O+4M+P)/6 %r" % (mean, classic))
        actual.append(dict(O=O, M_mode=M, P=P, mean=mean, alpha=alpha, beta=beta))
    fails_cmp = []
    support.compare(c["expected"], actual, "expected", fails_cmp)
    fails.extend(fails_cmp)
    if fails:
        raise AssertionError("G06 FAIL: %s" % "; ".join(fails[:8]))
    return "; ".join("mean=%.6f" % a["mean"] for a in actual)


def check_G13() -> str:
    """S1：size 允许 {o,m,p}，按三角分布采样而不是精确值。"""
    c = support.case("G13_SIZE_TRIANGULAR")
    tri, u = c["input"]["size"], c["input"]["u"]
    F_m = (tri["m"] - tri["o"]) / (tri["p"] - tri["o"])
    value = sampling.triangular_ppf(tri, u)
    got = dict(F_m=F_m, size_at_u_0_5=value)
    fails = []
    support.compare(c["expected"], got, "expected", fails)
    expected = c["expected"]["size_at_u_0_5"]
    if not (tri["o"] <= expected <= tri["p"]):
        fails.append("三角分位 %r 越出支撑 [%r,%r]" % (expected, tri["o"], tri["p"]))
    if fails:
        raise AssertionError("G13 FAIL: %s" % "; ".join(fails[:8]))
    return "F(m)=%.6f size=%.6f" % (F_m, value)


def check_G14() -> str:
    """I6：缓存读时间既不是免费，也不是 fresh 全价。"""
    c = support.case("G14_CACHE_TIME")
    i = c["input"]
    eff = model.cache_effective_prefill_tokens(i["tokens"], i["h"],
                                               i["cache_read_time_ratio"])
    fresh = i["tokens"] / i["Rp"]
    cached = eff / i["Rp"]
    got = dict(effective_prefill_tokens=eff, fresh_only_seconds=fresh,
               cached_discounted_seconds=cached, cache_saving_s=fresh - cached)
    fails = []
    support.compare(c["expected"], got, "expected", fails)
    if not (0 < cached < fresh):
        fails.append("折扣后时间 %.3f 必须严格落在 (0, fresh=%.3f)" % (cached, fresh))
    if fails:
        raise AssertionError("G14 FAIL: %s" % "; ".join(fails[:8]))
    return "cached=%.3fs fresh=%.0fs" % (cached, fresh)


CHECKS = {
    "G01": check_G01,
    "G02": check_G02,
    "G03": check_G03,
    "G06": check_G06,
    "G13": check_G13,
    "G14": check_G14,
}


class GoldenPointTest(unittest.TestCase):
    def test_golden_point_cases(self):
        for case_id, fn in CHECKS.items():
            with self.subTest(case=case_id):
                detail = fn()
                self.assertTrue(detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
