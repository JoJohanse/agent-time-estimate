"""test_units.py — SI 单位加载器、schema 白名单、三层合并、退出码（PLAN §2.2 / §3.1 / §4.1）。

这是 S0 第 8 项（`"c0":"8k"` → rc=3）的单元层验收：单位只在 JSON 加载边界处强制，
`k` 后缀只允许出现在人读渲染层。
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import loader  # noqa: E402


class TokenUnitsTest(unittest.TestCase):
    def test_integer_tokens_accepted(self):
        self.assertEqual(loader.parse_token_count(8000, "c0"), 8000)
        self.assertEqual(loader.parse_token_count(200000, "W"), 200000)
        self.assertEqual(loader.parse_token_count(8000.0, "c0"), 8000)

    def test_k_suffix_rejected(self):
        for bad in ("8k", "200_000k", "8K", "8000 tokens"):
            with self.subTest(value=bad):
                with self.assertRaises(loader.EstimateError) as ctx:
                    loader.parse_token_count(bad, "c0")
                self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)

    def test_non_integer_and_bool_rejected(self):
        for bad in (8000.5, True, None, -1, [8000]):
            with self.subTest(value=bad):
                with self.assertRaises(loader.EstimateError) as ctx:
                    loader.parse_token_count(bad, "c0")
                self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)

    def test_seconds_and_ratio_units(self):
        self.assertEqual(loader.parse_seconds(20, "tl"), 20.0)
        with self.assertRaises(loader.EstimateError):
            loader.parse_seconds("20s", "tl")
        self.assertEqual(loader.parse_ratio(0.75, "h"), 0.75)
        with self.assertRaises(loader.EstimateError):
            loader.parse_ratio(1.5, "h")


class PlanSchemaTest(unittest.TestCase):
    def setUp(self):
        self.params = support.params()

    def _reject(self, plan, code=loader.EXIT_INPUT):
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.validate_plan(plan, self.params)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)
        return ctx.exception

    def _ok(self, plan):
        return loader.validate_plan(plan, self.params)

    def test_minimal_plan_ok(self):
        out = self._ok({"schema_version": "2.0", "model": "sonnet-2026",
                        "tasks": [{"id": "impl", "type": "implement", "size": 2}]})
        self.assertEqual(out["model"], "sonnet-2026")
        self.assertEqual(out["tasks"][0]["size"], 2.0)
        self.assertEqual(out["max_workers"], 1)

    def test_unknown_fields_rejected(self):
        for extra in ({"c0": "8k"}, {"median_s": 3600}, {"duration_s": 10},
                      {"custom": {"x": 1}}, {"cost_usd": 3}):
            with self.subTest(extra=extra):
                plan = {"tasks": [{"id": "a", "type": "implement", "size": 1}]}
                plan.update(extra)
                self._reject(plan)
        plan = {"tasks": [{"id": "a", "type": "implement", "size": 1, "median_s": 3600}]}
        self._reject(plan)

    def test_size_bounds(self):
        for size in (0, -1, 1e4 + 1, {"o": 0, "m": 2, "p": 1}, {"o": 1, "m": 2},
                     {"o": 1, "m": 2, "p": 3, "q": 4}, "6"):
            with self.subTest(size=size):
                self._reject({"tasks": [{"id": "a", "type": "implement", "size": size}]})
        self._ok({"tasks": [{"id": "a", "type": "implement", "size": {"o": 1, "m": 3, "p": 8}}]})

    def test_unknown_type_lists_eleven_classes(self):
        exc = self._reject({"tasks": [{"id": "a", "type": "nope", "size": 1}]})
        for wtype in self.params["work_types"]:
            self.assertIn(wtype, exc.message)
        self.assertEqual(len(self.params["work_types"]), 11)

    def test_empty_tasks_and_bad_edges(self):
        self._reject({"tasks": []})
        self._reject({})
        self._reject({"tasks": [{"id": "a", "type": "plan", "size": 1},
                                {"id": "b", "type": "plan", "size": 1, "depends_on": ["zzz"]}]})
        self._reject({"tasks": [{"id": "a", "type": "plan", "size": 1, "depends_on": ["b"]},
                                {"id": "b", "type": "plan", "size": 1, "depends_on": ["a"]}]})

    def test_gates_and_parallelism(self):
        base = {"tasks": [{"id": "a", "type": "plan", "size": 1}]}
        self._ok(dict(base, gates=[{"id": "g", "mode": "async", "count": 1}]))
        self._reject(dict(base, gates=[{"id": "g", "mode": "nope"}]))
        self._reject(dict(base, gates=[{"id": "g", "mode": "async", "count": 0}]))
        self._reject(dict(base, parallelism={"max_workers": 0}))
        self._reject(dict(base, parallelism={"max_workers": 2, "extra": 1}))
        self._reject({"tasks": [{"id": "a", "type": "plan", "size": 1, "gate_after": "missing"}]})

    def test_beta_exec_gate_is_exit_4(self):
        plan = {"tasks": [{"id": "dbg", "type": "debug", "size": 3}]}
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.validate_plan(plan, self.params, {"debug": {"pf": 0.4, "k": 2}})
        self.assertEqual(ctx.exception.code, loader.EXIT_DIVERGENCE)

    def test_output_cap_is_exit_8_not_4(self):
        plan = {"tasks": [{"id": "dbg", "type": "debug", "size": 3}]}
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.validate_plan(plan, self.params, {"debug": {"o": 70000}})
        self.assertEqual(ctx.exception.code, loader.EXIT_OUTPUT_CAP)
        self.assertNotEqual(ctx.exception.code, loader.EXIT_DIVERGENCE)

    def test_model_drift_is_exit_5(self):
        local = {"calibration_mode": "cold_start", "model": "gpt-2026"}
        merged = loader.merge_local(self.params, local)
        plan = {"model": "sonnet-2026", "tasks": [{"id": "a", "type": "plan", "size": 1}]}
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.validate_plan(plan, merged)
        self.assertEqual(ctx.exception.code, loader.EXIT_DRIFT)


class LayersTest(unittest.TestCase):
    def setUp(self):
        self.params = support.params()

    def test_l2_token_override_is_si_checked(self):
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.merge_local(self.params, {"work_types": {"debug": {"c0": "8k"}}})
        self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)

    def test_l2_deep_merge(self):
        merged = loader.merge_local(self.params, {"work_types": {"debug": {"pf": 0.10}}})
        self.assertEqual(merged["work_types"]["debug"]["pf"], 0.10)
        self.assertEqual(merged["work_types"]["debug"]["c0"],
                         self.params["work_types"]["debug"]["c0"])
        # 原 dict 不被就地改写
        self.assertEqual(self.params["work_types"]["debug"]["pf"], 0.25)

    def test_l2_cannot_touch_prices(self):
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.merge_local(self.params, {"price_profiles": {"sonnet-2026": {"pi": 0.01}}})
        self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)

    def test_l2_unknown_keys(self):
        with self.assertRaises(loader.EstimateError):
            loader.merge_local(self.params, {"work_types": {"nope": {"pf": 0.1}}})
        with self.assertRaises(loader.EstimateError):
            loader.merge_local(self.params, {"work_types": {"debug": {"unknown": 1}}})
        with self.assertRaises(loader.EstimateError):
            loader.merge_local(self.params, {"mystery": 1})

    def test_calibrated_mode_requires_s_eff(self):
        merged = loader.merge_local(self.params, {"calibration_mode": "calibrated"})
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.calibration_mode(merged)
        self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)
        ok = loader.merge_local(self.params, {"calibration_mode": "cold_start"})
        self.assertEqual(loader.calibration_mode(ok), "cold_start")

    def test_local_example_is_loadable_and_calibrated(self):
        """params/local.example.json 必须开箱可用，且 s_eff 路径不乘 1/(1-beta) 放大器。"""
        import json

        from agent_estimate import model
        path = os.path.join(ROOT, "params", "local.example.json")
        with open(path, encoding="utf-8") as fh:
            local = json.load(fh)
        merged = loader.merge_local(self.params, local)
        self.assertEqual(loader.calibration_mode(merged), "calibrated")
        for name, w in merged["work_types"].items():
            self.assertIn("s_eff", w, "%s 缺少 s_eff，calibrated 模式不完整" % name)
        node = model.estimate_node(merged, "sonnet-2026", "debug", 2,
                                   s_eff=merged["work_types"]["debug"]["s_eff"])
        import math
        self.assertEqual(node["n_exec"],
                         max(1, math.ceil(merged["work_types"]["debug"]["s_eff"] * 2)))
        cold = model.estimate_node(self.params, "sonnet-2026", "debug", 2)
        self.assertGreater(cold["n_exec"], node["n_exec"],
                           "冷启动必须比已标定多算重试放大器")

    def test_l2_rejects_nonsense_scalars(self):
        """S1 评审 N10：L2 过去只做类型转换不做语义校验，以下每条都曾被放行。"""
        rows = [
            ("tl=0 会让 T_tool 恒为 0", {"work_types": {"debug": {"tl": 0}}}),
            ("tl 不能为负", {"work_types": {"debug": {"tl": -5}}}),
            ("th<=1 进不了 sqrt(2·ln th)", {"work_types": {"debug": {"th": 0.5}}}),
            ("pf=1.0 越过 logit 定义域", {"work_types": {"debug": {"pf": 1.0}}}),
            ("pf=0 同样越界", {"work_types": {"debug": {"pf": 0.0}}}),
            ("r 超过 1", {"work_types": {"debug": {"r": 1.4}}}),
            ("tc_w<=0", {"work_types": {"debug": {"tc_w": 0}}}),
            ("k=0", {"work_types": {"debug": {"k": 0}}}),
            ("unit 必须是字符串", {"work_types": {"debug": {"unit": 123}}}),
            ("size_prior 必须 0<o<=m<=p",
             {"work_types": {"debug": {"size_prior": {"o": 5, "m": 1, "p": 2}}}}),
            ("size_prior 必须是 o/m/p",
             {"work_types": {"debug": {"size_prior": {"o": 1, "m": 2, "p": 3, "q": 4}}}}),
            ("size_prior 类型非法", {"work_types": {"debug": {"size_prior": "偏大"}}}),
            ("sigma 不能为负", {"sampling": {"sigma_sys_cold": -1.0}}),
        ]
        for name, local in rows:
            with self.subTest(case=name):
                with self.assertRaises(loader.EstimateError) as ctx:
                    loader.merge_local(self.params, local)
                self.assertEqual(ctx.exception.code, loader.EXIT_INPUT, name)

    def test_l2_accepts_valid_scalars(self):
        """control：合法的 L2 覆盖仍然必须通过（防止上面那组靠「恒拒」蒙混）。"""
        merged = loader.merge_local(self.params, {
            "work_types": {"debug": {"tl": 40.0, "th": 3.0, "pf": 0.10, "r": 0.5,
                                     "tc_w": 2.0, "unit": "defects"}},
            "sampling": {"sigma_sys_cold": 0.5},
        })
        self.assertEqual(merged["work_types"]["debug"]["tl"], 40.0)
        self.assertEqual(merged["work_types"]["debug"]["unit"], "defects")
        self.assertEqual(merged["sampling"]["sigma_sys_cold"], 0.5)

    def test_l2_c0_must_stay_below_context_window(self):
        """PLAN §4.5：数值被 L2 改过之后必须重新检查 c0<W。"""
        plan = {"tasks": [{"id": "dbg", "type": "debug", "size": 3}]}
        with self.assertRaises(loader.EstimateError) as ctx:
            loader.validate_plan(plan, self.params, {"debug": {"c0": 300000}})
        self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)
        # control：原值仍通过
        loader.validate_plan(plan, self.params)

    def test_param_override_shape_is_strict(self):
        """`--param-override` 的形状错误必须是 exit 3，而不是静默忽略。"""
        for bad in ({"nosuchtype": {"pf": 0.1}}, {"work_types": {"nosuchtype": {}}},
                    [("debug", {"pf": 0.1})]):
            with self.subTest(override=bad):
                with self.assertRaises(loader.EstimateError) as ctx:
                    loader.apply_param_overrides(self.params, bad)
                self.assertEqual(ctx.exception.code, loader.EXIT_INPUT)
        self.assertEqual(
            loader.apply_param_overrides(self.params, None)["work_types"]["debug"]["pf"],
            self.params["work_types"]["debug"]["pf"])

    def test_exit_code_table_has_eight_codes(self):
        self.assertEqual(set(loader.EXIT_CODES), {0, 2, 3, 4, 5, 6, 7, 8})
        self.assertNotIn(loader.RESERVED_REGRESSION_CODE, loader.EXIT_CODES)


class SizePriorDefaultTest(unittest.TestCase):
    """S2：`size` 缺省时回落到该类的 `size_prior` 三点，而不是拒绝或猜数。

    这条让 `size_prior` 不再是死数据（此前 11 类都带着它，产品从不读）。
    """

    def setUp(self):
        self.params = support.params()

    def test_missing_size_uses_size_prior(self):
        out = loader.validate_plan({"tasks": [{"id": "a", "type": "debug"}]}, self.params)
        task = out["tasks"][0]
        self.assertEqual(task["size_source"], "size_prior")
        prior = self.params["work_types"]["debug"]["size_prior"]
        self.assertEqual(task["size"], {"o": float(prior["o"]), "m": float(prior["m"]),
                                        "p": float(prior["p"])})

    def test_explicit_size_wins(self):
        out = loader.validate_plan({"tasks": [{"id": "a", "type": "debug", "size": 3}]},
                                   self.params)
        self.assertEqual(out["tasks"][0]["size_source"], "explicit")
        self.assertEqual(out["tasks"][0]["size"], 3.0)

    def test_defaulted_size_reaches_the_pipeline(self):
        """缺省 size 必须真的进计算（点估计取众数 m），而不只是填进 plan。"""
        from agent_estimate import cli, model
        plan = loader.validate_plan({"tasks": [{"id": "a", "type": "explore"}]}, self.params)
        prior = self.params["work_types"]["explore"]["size_prior"]
        node = model.estimate_node(self.params, "sonnet-2026", "explore", prior)
        res = cli.build_result(self.params, plan, seed=42, samples=200, params_layers=["t"])
        self.assertEqual(res["nodes"][0]["n_exec"], node["n_exec"])
        self.assertTrue(any("size_prior" in w for w in res["warnings"]),
                        "缺省 size 必须出现在 warnings 里：%s" % res["warnings"])

    def test_plan_carries_prebuilt_dag(self):
        """拓扑只算一次：validate_plan 产出 dag，下游复用（§3.6.1 第 1 步）。"""
        out = loader.validate_plan({"tasks": [{"id": "a", "type": "plan", "size": 1},
                                              {"id": "b", "type": "plan", "size": 1,
                                               "depends_on": ["a"]}]}, self.params)
        from agent_estimate import schedule
        self.assertIsInstance(out["dag"], schedule.Dag)
        self.assertEqual(out["dag"].topo, [0, 1])


class KernelEquivalenceTest(unittest.TestCase):
    """闭式内核 == 逐段段表：MC 热路径（无段表）与点估计（有段表）不能有第二套数值。"""

    def test_closed_form_matches_segment_loop(self):
        from agent_estimate import model
        params = support.params()
        mp = params["model_profiles"]["sonnet-2026"]
        import random
        rng = random.Random(7)
        fails = []
        for wtype, w in params["work_types"].items():
            for n_exec in list(range(1, 130)) + [200, 400, 1000]:
                # d 在点估计里是整数；MC 里是采样后的浮点，两种都要覆盖
                for d in (w["d"], w["d"] * (0.8 + 0.4 * rng.random())):
                    core = model.node_core(mp, params["price_profiles"]["sonnet-2026"],
                                           dict(w, d=d), n_exec, d)
                    seg = model.segment_table(mp, dict(w, d=d), n_exec)
                    loop = sum(row["input_tokens"] for row in seg["segments"])
                    if abs(loop - core[3]) > 1e-9 * max(1.0, abs(loop)):
                        fails.append("%s n_exec=%d d=%r: 段表 %r vs 闭式 %r"
                                     % (wtype, n_exec, d, loop, core[3]))
                    if core[0] != seg["L"] or core[1] != seg["Lp"] or core[2] != seg["K"]:
                        fails.append("%s n_exec=%d: 几何不一致" % (wtype, n_exec))
        self.assertEqual(fails, [], "; ".join(fails[:5]))

    def test_sampled_node_matches_estimate_node(self):
        """用同一组 (s_nom,d,pf) 覆盖走两条路径，标量必须一致（estimate_node 只是多段表）。"""
        from agent_estimate import model
        params = support.params()
        fails = []
        for wtype in params["work_types"]:
            w = params["work_types"][wtype]
            s_nom, d, pf = w["s_nom"] * 1.13, w["d"] * 0.91, w["pf"] * 1.07
            node = model.estimate_node(params, "sonnet-2026", wtype, 3.0,
                                       s_nom=s_nom, d=d, pf=pf)
            const = model.node_const(params["model_profiles"]["sonnet-2026"],
                                     params["price_profiles"]["sonnet-2026"], w)
            n_exec = max(1, model.math.ceil(s_nom * 3.0 / (1.0 - pf * w["k"])))
            core = model.core_arith(const, n_exec, d)
            pairs = [("n_exec", n_exec, node["n_exec"]),
                     ("Ti_total", core[5], node["Ti_total"]),
                     ("To_total", core[6], node["To_total"]),
                     ("T_llm", core[7], node["T_llm_s"]),
                     ("T_tool", core[8], node["T_tool_s"]),
                     ("T_fresh", core[10], node["T_fresh"]),
                     ("cost", core[14], node["cost_usd"])]
            for name, a, b in pairs:
                if abs(a - b) > 1e-9 * max(1.0, abs(b)):
                    fails.append("%s.%s: core=%r vs estimate_node=%r" % (wtype, name, a, b))
        self.assertEqual(fails, [], "; ".join(fails[:5]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
