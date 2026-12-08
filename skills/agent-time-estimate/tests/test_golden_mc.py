"""test_golden_mc.py — G10 / G11 蒙特卡洛复现（移植 `.verify/check_mc.py` 的断言）。

移植清单（PLAN §7：`.verify/` 是待审草稿，断言必须一起搬，不能只搬数字）：
  * 全部 P50/P80/P95 的 ±0.5% 比对（G10 单节点、G11 并行 DAG）；
  * **`expected_tool_p95_s` 断言**（此前从未被比较，改坏它不会变红）；
  * **`expected_pf_rejection_rate` 断言**（同上）；
  * **记账守卫**：比较过的字段数必须等于 fixture 的期望字段数；
  * `T_work` 与 `T_agent` 的宽度对照（σ_sys 主导宽度，`/N_exec` 项 <0.3%）；
  * **G11 的逐样本恒等式** `E[T_elapsed] = E[T_agent] + E[T_gate]`（闸门不乘 factor，V17）。

随机流顺序见 `sampling.py` 的模块 docstring；本文件的存在意义是：一旦有人调换
`gauss`/`betavariate`/`lognormvariate` 的消费顺序（哪怕总数一样），或者把调度挪到
闸门采样之后（会改变随机流位置），分位数立刻跑偏。
"""
from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import loader, sampling  # noqa: E402

_CACHE = {}


def _plan(case):
    inp = case["input"]
    return {
        "model": inp["model"],
        "tasks": [{"id": "n", "type": inp["type"], "size": inp["size"],
                   "depends_on": [], "gate_after": None}],
        "gates": [],
    }


def _g11_plan(params):
    """G11 的 DAG 就是 G04 的 DAG（fixture 的 `case_ref`），走产品校验拿到 dag。"""
    g04 = support.case("G04_PARALLEL_DAG_POINT")["input"]
    tasks = []
    for t in g04["tasks"]:
        task = {"id": t["id"], "type": t["type"], "size": t["size"],
                "depends_on": t.get("depends_on", [])}
        if t.get("gate_after"):
            task["gate_after"] = t["gate_after"]
        tasks.append(task)
    return loader.validate_plan({
        "schema_version": "2.0", "model": g04["model"], "tasks": tasks,
        "gates": g04["gates"],
        "parallelism": {"max_workers": g04["max_workers"],
                        "coordination_steps": g04["coordination_steps"]},
    }, params)


def run_G11(params=None) -> dict:
    key = ("G11", None)
    if key in _CACHE:
        return _CACHE[key]
    c = support.case("G11_PARALLEL_DAG_MC")
    inp = c["input"]
    params = support.params() if params is None else params
    plan = _g11_plan(params)
    out = sampling.run_mc(params, plan, seed=inp["seed"], samples=inp["N"],
                          sigma_node=inp["sigma_node"], sigma_sys=inp["sigma_sys"],
                          sigma_idio=inp["sigma_idio"],
                          dag=plan["dag"], token_overhead=inp["token_overhead"])
    _CACHE[key] = out
    return out


def run_case(case_id: str = "G10_DEBUG20_MC", seed=None, samples=None) -> dict:
    c = support.case(case_id)
    key = (case_id, seed, samples)
    if key in _CACHE:
        return _CACHE[key]
    inp = c["input"]
    out = sampling.run_mc(
        support.params(), _plan(c),
        seed=inp["seed"] if seed is None else seed,
        samples=inp["N"] if samples is None else samples,
        sigma_node=inp["sigma_node"],
        sigma_sys=inp["sigma_sys"],
        sigma_idio=inp["sigma_idio"],
    )
    _CACHE[key] = out
    return out


def check_G10() -> str:
    c = support.case("G10_DEBUG20_MC")
    out = run_case()
    exp = c["expected_seconds_or_tokens"]
    fails = []
    compared = support.compare(exp, out["intervals"], "intervals", fails,
                               rel_tol=support.MC_REL_TOL)
    expected_leaves = support.leaf_count(exp)
    if compared != expected_leaves:
        fails.append("记账：只比较了 %d/%d 个分位字段" % (compared, expected_leaves))

    # 诊断量：tool_p95（R5 口径）与 pf_rejection_rate（拒绝采样的乐观偏差监控）
    for key, got in (("expected_tool_p95_s", out["diagnostics"]["tool_p95_s"]),
                     ("expected_pf_rejection_rate", out["diagnostics"]["pf_rejection_rate"])):
        if key not in c:
            fails.append("%s: fixture 缺少该字段" % key)
            continue
        expected = c[key]
        if expected == 0 and got == 0:
            continue
        rel = abs(got - expected) / abs(expected) if expected else abs(got - expected)
        if rel > support.MC_REL_TOL:
            fails.append("%s: fixture %r, got %r (rel %.3e)" % (key, expected, got, rel))

    # 宽度对照（PLAN §3.7.2 / §3.7.3）：tl 不进整体分位，宽度由 σ_sys 主导
    ratio_work = out["intervals"]["T_work"]["P95"] / out["intervals"]["T_work"]["P50"]
    ratio_agent = out["intervals"]["T_agent"]["P95"] / out["intervals"]["T_agent"]["P50"]
    if not (1.30 <= ratio_work <= 1.50):
        fails.append("T_work P95/P50=%.3f 应约为 1.40（tl 不进 duration）" % ratio_work)
    if not (3.10 <= ratio_agent <= 3.60):
        fails.append("T_agent P95/P50=%.3f 应约为 3.35（σ_sys=0.70 的冷启动宽度）" % ratio_agent)
    # tool_p95 必须显著高于点估计的 T_tool（重尾在诊断量里，不在整体分位里）
    point_tool = 15000.0
    if not out["diagnostics"]["tool_p95_s"] > 2.0 * point_tool:
        fails.append("tool_p95=%.1f 未体现 tl 重尾（点估计 T_tool=%.1f）"
                     % (out["diagnostics"]["tool_p95_s"], point_tool))

    if fails:
        raise AssertionError("G10 FAIL: %s" % "; ".join(fails[:8]))
    return ("quantiles=%d tool_p95=%.1f pf_rej=%.5f work_ratio=%.3f agent_ratio=%.3f"
            % (expected_leaves, out["diagnostics"]["tool_p95_s"],
               out["diagnostics"]["pf_rejection_rate"], ratio_work, ratio_agent))


def check_G10_determinism() -> str:
    first = json.dumps(run_case()["intervals"], sort_keys=True)
    second = json.dumps(run_case(samples=10000)["intervals"], sort_keys=True)
    if first != second:
        raise AssertionError("同 seed 同输入两次 MC 结果不一致（不可复现）")
    other = json.dumps(run_case(seed=7)["intervals"], sort_keys=True)
    if other == first:
        raise AssertionError("换 seed 后分位完全不变，说明 seed 没有接入随机流")
    return "identical under seed=42, differs under seed=7"


def check_G11() -> str:
    """G11：并行 DAG 的 MC——worker 约束、协调两遍判定、闸门与 token 的联合采样。"""
    c = support.case("G11_PARALLEL_DAG_MC")
    out = run_G11()
    exp = c["expected_seconds_or_tokens"]
    fails = []
    compared = support.compare(exp, out["intervals"], "intervals", fails,
                               rel_tol=support.MC_REL_TOL)
    expected_leaves = support.leaf_count(exp)
    if compared != expected_leaves:
        fails.append("记账：只比较了 %d/%d 个分位字段" % (compared, expected_leaves))

    # 结构不变量（EVAL-2 N3）：闸门不乘 factor，所以 E[T_elapsed] = E[T_agent] + E[T_gate]；
    # 若有人把 gate 也乘了 factor，这条均值恒等式立刻失败。
    m = out["means"]
    lhs, rhs = m["T_elapsed"], m["T_agent"] + m["T_gate"]
    if abs(lhs - rhs) > 1e-9 * max(1.0, lhs):
        fails.append("mean(T_elapsed)=%r != mean(T_agent)+mean(T_gate)=%r" % (lhs, rhs))
    # 分位数不可加：P95(elapsed) 只是恰好 <= P95(agent)+P95(gate)，不是规范要求
    ints = out["intervals"]
    if ints["T_elapsed"]["P95"] > ints["T_agent"]["P95"] + ints["T_gate"]["P95"] + 1e-9:
        fails.append("T_elapsed.P95 超过了两个分项 P95 之和（闸门被重复缩放）")
    # 本 DAG 的关键链上没有 worker 等待 → T_queue 恒为 0（有等待说明调度把链排错了）
    if ints["T_queue"]["P95"] != 0.0:
        fails.append("本 DAG 的关键链不该有 worker 等待，T_queue.P95=%r"
                     % ints["T_queue"]["P95"])
    # 协调开销确实发生了（auth 与 tests 重叠），否则「两遍判定」根本没被执行
    if out["coord_seconds"] <= 0:
        fails.append("p=2 的 DAG 上 coord_seconds 必须为正")
    if fails:
        raise AssertionError("G11 FAIL: %s" % "; ".join(fails[:8]))
    return ("quantiles=%d T_elapsed.P95=%.1f <= T_agent.P95+T_gate.P95=%.1f "
            "(gate 不乘 factor)" % (expected_leaves, ints["T_elapsed"]["P95"],
                                    ints["T_agent"]["P95"] + ints["T_gate"]["P95"]))


CHECKS = {
    "G10": check_G10,
    "G10_SEED": check_G10_determinism,
    "G11": check_G11,
}


class GoldenMCTest(unittest.TestCase):
    def test_golden_mc_cases(self):
        for case_id, fn in CHECKS.items():
            with self.subTest(case=case_id):
                self.assertTrue(fn())


if __name__ == "__main__":
    unittest.main(verbosity=2)
