"""test_invariants.py — PLAN §9.2 不变量、参数单一来源、LOW 粗化渲染、可复现性。

覆盖的不变量：
  T_fresh+T_cr+T_cw == Ti_total                （四分类互斥）
  llm_cp+tool_cp+coord_cp+queue_cp+gate_cp == T_elapsed
  T_elapsed == T_agent + T_gate                （逐样本成立，MC 里 gate 不乘 factor）
  T_cp <= llm_cp
  n_exec >= 1；beta_exec < 0.8
  K == ceil(max(0,n_exec-L)/L')；1 <= 末段长度 <= L'
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import cli, loader, model, render, sampling, schedule  # noqa: E402


def _run_cli(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


class FourClassInvariantTest(unittest.TestCase):
    def test_four_class_and_breakdown_for_all_types(self):
        params = support.params()
        for wtype, w in params["work_types"].items():
            for size in (0.5, 1, 3, 20, 200):
                with self.subTest(type=wtype, size=size):
                    node = model.estimate_node(params, "sonnet-2026", wtype, size)
                    total = node["T_fresh"] + node["T_cr"] + node["T_cw"]
                    self.assertLessEqual(abs(total - node["Ti_total"]),
                                         1e-6 * node["Ti_total"])
                    self.assertEqual(node["Ti_total"],
                                     node["Ti_normal"] + node["Ti_compact"])
                    self.assertGreaterEqual(node["n_exec"], 1)
                    self.assertLess(node["beta_exec"], loader.BETA_LIMIT)
                    self.assertLessEqual(node["T_cp_s"], node["T_llm_s"] + 1e-9)
                    # 重试只能进 llm+tool 的子切片，不得成为新的加数
                    self.assertLessEqual(node["n_retained_progress_steps"],
                                         node["n_rework_progress_steps"] + 1e-9)

    def test_segment_geometry_sweep(self):
        params = support.params()
        mp = params["model_profiles"]["sonnet-2026"]
        for wtype, w in params["work_types"].items():
            for n_exec in list(range(1, 160)) + [400, 1000]:
                with self.subTest(type=wtype, n_exec=n_exec):
                    geo = model.context_geometry(mp, w, n_exec)
                    self.assertEqual(geo["K"],
                                     model.math.ceil(max(0, n_exec - geo["L"]) / geo["Lp"]))
                    lengths = model.segment_lengths(geo["L"], geo["Lp"], n_exec)
                    self.assertEqual(len(lengths), geo["K"] + 1)
                    self.assertEqual(sum(lengths), n_exec)
                    last = model.last_segment_length(geo["L"], geo["Lp"], geo["K"], n_exec)
                    self.assertEqual(last, lengths[-1])
                    self.assertGreaterEqual(last, 1)
                    self.assertLessEqual(last, geo["Lp"])
                    self.assertEqual(lengths[0], min(n_exec, geo["L"]))

    def test_beta_exec_gate_every_type(self):
        params = support.params()
        for wtype, w in params["work_types"].items():
            with self.subTest(type=wtype):
                self.assertLess(w["pf"] * w["k"], loader.BETA_LIMIT,
                                "%s: beta_exec=%.3f 越过硬闸" % (wtype, w["pf"] * w["k"]))


class MonteCarloInvariantTest(unittest.TestCase):
    def setUp(self):
        self.params = support.params()
        self.plan = loader.validate_plan(
            {"schema_version": "2.0", "model": "sonnet-2026",
             "tasks": [{"id": "a", "type": "debug", "size": 3},
                       {"id": "b", "type": "implement", "size": 2, "depends_on": ["a"]}],
             "gates": [{"id": "g", "mode": "async", "count": 1}],
             "parallelism": {"max_workers": 1}},
            self.params)
        self.plan["tasks"][-1]["gate_after"] = "g"

    def test_identity_per_sample(self):
        out = sampling.run_mc(self.params, self.plan, seed=11, samples=400)
        self.assertLessEqual(out["identity"]["max_elapsed_rel_error"], 1e-12,
                             "逐样本 T_elapsed == T_agent + T_gate 必须成立")
        self.assertLessEqual(out["identity"]["max_four_class_rel_error"], 1e-9)
        # 均值恒等式：gate 不乘 factor，所以 E[elapsed] = E[agent] + E[gate]
        means = out["means"]
        self.assertAlmostEqual(means["T_elapsed"], means["T_agent"] + means["T_gate"],
                               delta=1e-9 * max(1.0, means["T_elapsed"]))
        # 分位数不可加：P95(elapsed) 只是恰好 <= P95(agent)+P95(gate)，不是规范要求
        ints = out["intervals"]
        self.assertLessEqual(ints["T_elapsed"]["P95"],
                             ints["T_agent"]["P95"] + ints["T_gate"]["P95"] + 1e-9)
        self.assertTrue(all(ints[k]["P10"] <= ints[k]["P50"] <= ints[k]["P80"] <= ints[k]["P95"]
                            for k in ("T_agent", "T_elapsed", "cost_usd", "Ti_total")))

    def test_gate_clock_is_not_scaled(self):
        """闸门是外部日历时间：σ_sys 拉到 0 后 T_gate 分位不变，T_elapsed 仍然 = agent+gate。"""
        quiet = sampling.run_mc(self.params, self.plan, seed=5, samples=300,
                                sigma_sys=0.0, sigma_idio=0.0, sigma_node=0.0)
        self.assertLessEqual(quiet["identity"]["max_elapsed_rel_error"], 1e-12)
        gated = sampling.run_mc(self.params, self.plan, seed=5, samples=300)
        self.assertGreater(gated["intervals"]["T_gate"]["P95"], 0.0)
        self.assertGreater(gated["intervals"]["T_elapsed"]["P50"],
                           gated["intervals"]["T_agent"]["P50"])


class ScheduleModeTest(unittest.TestCase):
    """S2：调度只有一种形态——资源约束 list schedule，没有层栅栏、没有串行近似。"""

    def test_mode_is_list_schedule(self):
        self.assertEqual(schedule.MODE, "list_schedule")

    def test_p1_equals_serial(self):
        """p=1 的 makespan 精确等于 Σdur，且 coord 强制为 0（§3.6.2）。"""
        params = support.params()
        nodes = [model.estimate_node(params, "sonnet-2026", "plan", 2),
                 model.estimate_node(params, "sonnet-2026", "review", 1)]
        dur = [n["T_work_s"] for n in nodes]
        dag = schedule.Dag.from_ids_deps(["a", "b"], [[], ["a"]])
        sched = schedule.schedule_plan(dag, dur, 1, 8.0)
        self.assertAlmostEqual(sched.agent_wall, sum(dur), places=9)
        self.assertAlmostEqual(sched.total_work, sum(dur), places=9)
        self.assertEqual(sched.coord, [0.0, 0.0])
        self.assertEqual(sched.worker_idle(1), 0.0)

    def test_p1_chain_t_agent_equals_work(self):
        """p=1 的链：调度后的墙钟必须精确等于总工作量（S1 的串行闭式解仍成立）。

        MC 里 `T_agent` 乘了系统风险因子而 `T_work` 不乘（§3.7.4 刻意不相等），
        所以这里把两个 sigma 都按 0 固定，比的是「调度本身没有引入空闲」。
        """
        params = support.params()
        plan = loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                     "tasks": [{"id": "a", "type": "implement", "size": 2},
                                               {"id": "b", "type": "review", "size": 1,
                                                "depends_on": ["a"]},
                                               {"id": "c", "type": "docs", "size": 1,
                                                "depends_on": ["a"]}],
                                     "parallelism": {"max_workers": 1}}, params)
        out = sampling.run_mc(params, plan, seed=42, samples=200,
                              sigma_sys=0.0, sigma_idio=0.0, sigma_node=0.0)
        self.assertEqual(out["intervals"]["T_agent"], out["intervals"]["T_work"])
        self.assertEqual(out["coord_seconds"], 0.0)

    def test_p1_multi_node_plan_has_exactly_zero_parallel_overlap(self):
        """S2 收尾 F1：p=1 多节点 plan 的 `parallel_overlap_s` 必须精确为 0。

        `total_work` 用 `math.fsum`（正确舍入），`agent_wall` 是调度里逐节点累积的
        `max(finish)`：p=1 时两者**数学上相等**，浮点上差 1 ULP。不做容差处理就会
        在 JSON 里泄漏 `1.1368683772161603e-13`、在文本里印
        「并行重叠 约 0.0000000000001 秒」（p=1 根本没有并行重叠）。
        """
        g04 = support.case("G04_PARALLEL_DAG_POINT")["input"]
        params = support.params()
        plan = loader.validate_plan({
            "schema_version": "2.0", "model": g04["model"],
            "tasks": g04["tasks"], "gates": g04["gates"],
            "parallelism": {"max_workers": 1,
                            "coordination_steps": g04["coordination_steps"]},
        }, params)
        res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["t"])
        point = res["point"]
        self.assertEqual(point["parallel_overlap_s"], 0.0,
                         "p=1 的并行重叠必须精确为 0，实际 %r"
                         % (point["parallel_overlap_s"],))
        self.assertEqual(point["worker_idle_s"], 0.0,
                         "p=1 的 worker 空闲必须精确为 0，实际 %r"
                         % (point["worker_idle_s"],))
        # 判别力：这条 plan 上「两个和」确实逐位不等，只是差在噪声量级
        self.assertNotEqual(point["total_work_s"], point["agent_wall_s"],
                            "用例失效：total_work 与 agent_wall 逐位相等，就测不到 ULP 噪声")
        text = render.render_text(res)
        self.assertNotIn("0.0000000000001", text,
                         "LOW 渲染里泄漏了伪重叠：\n%s" % text)


class ParamsSingleSourceTest(unittest.TestCase):
    def test_params_published_from_defaults(self):
        """params/*.json 必须能由 tests/fixtures/defaults.json 逐字节重放（唯一数值来源）。"""
        script = os.path.join(ROOT, "scripts", "publish_params.py")
        proc = subprocess.run([sys.executable, script, "--check"],
                             capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0,
                         "params/*.json 与 defaults.json 漂移：%s%s" % (proc.stdout, proc.stderr))

    def test_params_values_match_defaults(self):
        defaults = support.defaults_fixture()
        params = support.params()
        self.assertEqual(params["work_types"], defaults["work_types"])
        self.assertEqual(params["model_profiles"], defaults["model_profiles"])
        self.assertEqual(params["price_profiles"], defaults["price_profiles"])
        for section in ("sampling", "gate_modes", "parallel", "capability_gate"):
            self.assertEqual(params[section], defaults[section], section)

    def test_tool_latency_has_single_source(self):
        """工具延迟只在 work_types[*].tl/th；不存在 tool_latency.json / tool_set。"""
        defaults = support.defaults_fixture()
        self.assertNotIn("tool_latency", defaults)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "params", "tool_latency.json")))
        for w in defaults["work_types"].values():
            self.assertIn("tl", w)
            self.assertIn("th", w)

    def test_fixture_copy_matches_spec_root(self):
        """skill 包里的 fixture 副本必须与规格根目录那两份一致（根目录是评审基线，只读）。"""
        root_fixtures = os.path.abspath(os.path.join(ROOT, "..", "..", "fixtures"))
        if not os.path.isdir(root_fixtures):
            self.skipTest("规格根目录 fixtures/ 不在预期位置")
        for name in ("defaults.json", "golden_cases.json"):
            with open(os.path.join(root_fixtures, name), encoding="utf-8") as fh:
                spec = json.load(fh)
            with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as fh:
                copy = json.load(fh)
            self.assertEqual(spec, copy, "%s 的副本与规格基线不一致" % name)


class LowConfidenceRenderTest(unittest.TestCase):
    def setUp(self):
        rc, text = _run_cli(["estimate", "--task", "debug:20", "--samples", "1000"])
        self.assertEqual(rc, 0)
        self.text = text
        rc, payload = _run_cli(["estimate", "--task", "debug:20", "--samples", "1000",
                                "--format", "json"])
        self.assertEqual(rc, 0)
        self.json_text = payload
        self.result = json.loads(payload)

    def test_magic_token_and_banner(self):
        self.assertIn(render.MAGIC_TOKEN, self.text)
        self.assertIn(render.COLD_START_BANNER, self.text)
        self.assertEqual(self.result["status"], render.MAGIC_TOKEN)
        self.assertEqual(self.result["confidence"], "LOW")

    def test_json_carries_three_clocks_tokens_and_cost(self):
        for name in ("T_agent", "T_gate", "T_elapsed", "T_human",
                     "Ti_total", "To_total", "cost_usd", "T_fresh", "T_cr", "T_cw",
                     "billable_in_weighted", "T_work"):
            with self.subTest(name=name):
                self.assertIn(name, self.result["intervals"])
                for q in ("P50", "P80", "P95"):
                    self.assertIn(q, self.result["intervals"][name])

    def test_low_confidence_hides_point_estimates(self):
        """§4.2：LOW 不输出三位有效数字的点估计，只给量级与区间。"""
        point = self.result["point"]
        for banned in (("%.6f" % point["cost_usd"]),
                       ("%.2f" % point["T_elapsed_s"]),
                       ("%d" % point["n_exec_total"]),
                       ("%.4f" % point["Ti_total"])):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, self.text)
        # 扫描前先抹掉标识符（模型档名、版本号）——它们是名字，不是估算值
        scanned = self.text.replace(self.result["model"], "<model>")
        scanned = re.sub(r"\bS1\b", "<stage>", scanned)
        offenders = []
        for token in re.findall(r"\d+(?:\.\d+)?", scanned):
            if _sig_digits(token) > 2:
                offenders.append(token)
        self.assertEqual(offenders, [], "LOW 渲染里出现了三位以上有效数字：%s" % offenders)

    def test_json_is_byte_identical_across_runs(self):
        rc, again = _run_cli(["estimate", "--task", "debug:20", "--samples", "1000",
                              "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.json_text, again, "同 seed 同输入两次 JSON 必须逐字节相同")

    def test_gated_low_render_is_also_coarse(self):
        """带闸门的输出（gate-bound）同样受 LOW 粗化规则约束。"""
        rc, text = _run_cli(["estimate", "--task", "implement:6", "--task", "test-run:3",
                             "--gate-mode", "async", "--samples", "500"])
        self.assertEqual(rc, 0)
        self.assertIn("cold-start / not a commitment", text)
        self.assertIn("gate 等待", text)
        scanned = re.sub(r"\bS1\b", "<stage>", text).replace("sonnet-2026", "<model>")
        offenders = [t for t in re.findall(r"\d+(?:\.\d+)?", scanned)
                     if _sig_digits(t) > 2]
        self.assertEqual(offenders, [])

    def test_queue_bound_low_render_is_also_coarse(self):
        """worker 等待（queue_cp>0）的 plan 同样受 LOW 粗化约束。

        S2 新增的 warning 曾经带原始秒数（`queue_cp=6273.1 s`），在 LOW 下就是三位
        以上有效数字的泄漏——这条用例专门盯住渲染层与 warning 文案的泄漏。
        """
        types = ["implement", "debug", "review", "docs", "explore", "migration"]
        tasks = [{"id": "root", "type": "plan", "size": 1}]
        for i, wtype in enumerate(types):
            tasks.append({"id": "b%d" % i, "type": wtype, "size": 5 + i,
                          "depends_on": ["root"]})
        tasks.append({"id": "join", "type": "review", "size": 1,
                      "depends_on": ["b%d" % i for i in range(len(types))]})
        path = _write_plan_file({"schema_version": "2.0", "model": "sonnet-2026",
                                 "tasks": tasks,
                                 "parallelism": {"max_workers": 2}})
        try:
            rc, text = _run_cli(["estimate", "--plan", path, "--samples", "300"])
        finally:
            os.remove(path)
        self.assertEqual(rc, 0)
        scanned = re.sub(r"\bS\d\b", "<stage>", text).replace("sonnet-2026", "<model>")
        offenders = [t for t in re.findall(r"\d+(?:\.\d+)?", scanned)
                     if _sig_digits(t) > 2]
        self.assertEqual(offenders, [], "LOW 渲染里出现了三位以上有效数字：%s" % offenders)
        self.assertIn("worker 等待", text, "queue_cp>0 必须出现在人读输出里")

    def test_queue_plan_reports_queue_and_both_clocks(self):
        """§3.6.3：queue_cp>0 时墙钟 > 关键路径，且总工作量/墙钟/queue 三个数分开。"""
        tasks = [{"id": "root", "type": "plan", "size": 1}]
        for i in range(6):
            tasks.append({"id": "b%d" % i, "type": "implement", "size": 5 + i,
                          "depends_on": ["root"]})
        tasks.append({"id": "join", "type": "review", "size": 1,
                      "depends_on": ["b%d" % i for i in range(6)]})
        params = support.params()
        plan = loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                     "tasks": tasks,
                                     "parallelism": {"max_workers": 2}}, params)
        res = cli.build_result(params, plan, seed=42, samples=300, params_layers=["t"])
        queue = res["breakdown"]["queue_cp_s"]
        self.assertGreater(queue, 0.0, "这个 DAG 在 p=2 下必须产生 worker 等待")
        self.assertGreater(res["point"]["agent_wall_s"], queue)
        self.assertGreater(res["point"]["total_work_s"], res["point"]["agent_wall_s"])
        self.assertTrue(any("worker 等待" in w for w in res["warnings"]))

    def test_different_seed_changes_intervals(self):
        rc, payload = _run_cli(["estimate", "--task", "debug:20", "--samples", "1000",
                                "--format", "json", "--seed", "7"])
        self.assertEqual(rc, 0)
        other = json.loads(payload)
        self.assertNotEqual(other["intervals"]["T_elapsed"]["P50"],
                            self.result["intervals"]["T_elapsed"]["P50"])


class PerformanceBudgetTest(unittest.TestCase):
    """PLAN §8 S2 的硬门槛：100 节点 × 10000 样本 ≤ 15 s，且总工作量与墙钟分别输出。

    量的是**产品全链路**（`cli.build_result`：采样 + 调度 + 分位 + 装配），不是内核
    micro-benchmark。G15 的 `measured_kernel_lower_bound_s=6.7` 是评测环境的纯内核下界，
    这里加上 list schedule 的每样本开销后仍有 >40% 余量。
    """

    BUDGET_S = 15.0
    NODES = 100
    SAMPLES = 10000

    def _plan(self, params):
        types = list(params["work_types"])
        width = 10
        tasks = []
        for i in range(self.NODES):
            layer, col = divmod(i, width)
            deps = ([] if layer == 0 else
                    ["n%d" % ((layer - 1) * width + c) for c in (col % width, (col + 1) % width)])
            tasks.append({"id": "n%d" % i, "type": types[i % 11], "size": (i % 7) + 1,
                          "depends_on": sorted(set(deps))})
        return loader.validate_plan({"schema_version": "2.0", "model": "sonnet-2026",
                                     "tasks": tasks,
                                     "parallelism": {"max_workers": 4,
                                                     "coordination_steps": 1}}, params)

    def test_100_nodes_10000_samples_within_budget(self):
        import time
        params = support.params()
        plan = self._plan(params)
        started = time.perf_counter()
        res = cli.build_result(params, plan, seed=42, samples=self.SAMPLES,
                               params_layers=["perf"])
        elapsed = time.perf_counter() - started
        # 总工作量与墙钟必须分别输出（§2.4 第 2 条）
        self.assertIn("total_work_s", res["point"])
        self.assertIn("agent_wall_s", res["point"])
        self.assertGreater(res["point"]["total_work_s"], 0.0)
        self.assertGreater(res["point"]["agent_wall_s"], 0.0)
        self.assertGreater(res["point"]["total_work_s"], res["point"]["agent_wall_s"],
                           "p=4 的多层 DAG 上墙钟必须严格小于总工作量")
        self.assertLess(elapsed, self.BUDGET_S,
                        "100 节点 × %d 样本耗时 %.2f s，超过 %.0f s 预算"
                        % (self.SAMPLES, elapsed, self.BUDGET_S))


def _sig_digits(token: str) -> int:
    """一个数字 token 在人读输出里显式印出了多少位（LOW 粗化的泄漏检测）。

    规则：
      * 纯整数：尾部 0 不算精度（`1000` 是量级，印 1 位）；
      * **小数位一位都算**——`0.0000000000001` 印出了 13 位小数，比 `0.5` 精确
        得多。旧实现是 `token[2:].lstrip("0")`，把小数点后的前导零连同第 1 位
        有效数字一起剥掉，于是 `1.14e-13` 这种伪重叠在 LOW 渲染里泄漏 13 位小数
        却**没有被这条检测抓住**（S2 收尾 F1：检测器对这个形态是盲的）。
    """
    token = token.lstrip("+-")
    if "." in token:
        int_part, frac = token.split(".", 1)
        int_digits = int_part.lstrip("0")
        frac_digits = frac.rstrip("0")
        n = len(int_digits) + len(frac_digits)
        return n if n else 1
    n = len(token.lstrip("0").rstrip("0"))
    return n if n else 1


class ParallelWallGainRenderTest(unittest.TestCase):
    """S2 收尾 F2：负 `wall_gain` 不得被印成「墙钟收益 0%」。

    `coarse_share` 把 `x <= 0` 一律印成 `0%`：对真 0 是对的，对负收益就是假话。
    默认参数下不可达（最小节点 ≈108 s ≫ 协调 8 s），但把 `t_coord_s` 调到 600 s
    并行就比串行慢 188%（这条 plan 是 547%），文本必须说「慢 X%」。
    """

    def _result(self, t_coord_s):
        params = json.loads(json.dumps(support.params()))
        params["parallel"]["t_coord_s"] = t_coord_s
        plan = loader.validate_plan({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "a", "type": "docs", "size": 1},
                      {"id": "b", "type": "docs", "size": 1}],
            "parallelism": {"max_workers": 2, "coordination_steps": 1},
        }, params)
        return cli.build_result(params, plan, seed=42, samples=200, params_layers=["t"])

    def test_slow_parallel_is_reported_as_a_loss(self):
        res = self._result(600.0)
        self.assertLess(res["parallel"]["wall_gain"], -1.0,
                        "用例失效：这条 plan 的并行必须明显慢于串行，实际 %r"
                        % (res["parallel"]["wall_gain"],))
        text = render.render_text(res)
        line = [l for l in text.splitlines() if "并行墙钟" in l][0]
        self.assertNotIn("墙钟收益", line, "负收益不得说成「收益」：%s" % line)
        self.assertIn("比串行慢", line, "负收益必须明说是损失：%s" % line)

    def test_control_fast_parallel_still_reports_gain(self):
        """control：没有这条，`恒印「比串行慢」` 也能过上面那条。"""
        res = self._result(8.0)
        self.assertGreater(res["parallel"]["wall_gain"], 0.0)
        line = [l for l in render.render_text(res).splitlines() if "并行墙钟" in l][0]
        self.assertIn("墙钟收益", line)
        self.assertNotIn("比串行慢", line)

    def test_default_renders_of_g04_are_unaffected(self):
        """G04（收益 20%）的文案仍走「收益」分支。"""
        g04 = support.case("G04_PARALLEL_DAG_POINT")["input"]
        params = support.params()
        plan = loader.validate_plan({
            "schema_version": "2.0", "model": g04["model"], "tasks": g04["tasks"],
            "gates": g04["gates"],
            "parallelism": {"max_workers": g04["max_workers"],
                            "coordination_steps": g04["coordination_steps"]},
        }, params)
        res = cli.build_result(params, plan, seed=42, samples=200, params_layers=["t"])
        line = [l for l in render.render_text(res).splitlines() if "并行墙钟" in l][0]
        self.assertIn("墙钟收益", line)
        self.assertNotIn("比串行慢", line)


class CoarsenHelperTest(unittest.TestCase):
    def test_sig1_keeps_one_significant_digit(self):
        self.assertEqual(render.sig1(20275.0), 20000.0)
        self.assertEqual(render.sig1(67853.0), 70000.0)
        self.assertEqual(render.sig1(0.0), 0.0)
        self.assertAlmostEqual(render.sig1(0.0334), 0.03, places=12)

    def test_ranges_are_coarse(self):
        self.assertEqual(render.coarse_duration_range(20275.0, 67853.0), "约 6–20 小时")
        self.assertEqual(render.coarse_tokens_range(20881092.0, 70153508.0),
                         "约 20 M–70 M token")
        self.assertEqual(render.coarse_usd_range(26.3, 70.4), "约 $30–$70")
        self.assertEqual(render.coarse_share(0.7481), "75%")

    def test_sig_digits_counts_decimal_places(self):
        """S2 收尾 F1：检测器必须对「小数点后长串零」敏感。

        旧实现 `token[2:].lstrip("0")` 把 `0.0000000000001` 数成 1 位，于是
        `1.14e-13` 这种伪重叠能在 LOW 渲染里大摇大摆地泄漏 13 位小数。
        """
        self.assertEqual(_sig_digits("0.0000000000001"), 13)
        self.assertEqual(_sig_digits("0.5"), 1)
        self.assertEqual(_sig_digits("0.97"), 2)
        self.assertEqual(_sig_digits("1000"), 1)      # 整数尾部 0 是量级，不是精度
        self.assertEqual(_sig_digits("2"), 1)
        self.assertEqual(_sig_digits("0"), 1)

    def test_exit_code_table_is_one_code_one_meaning(self):
        codes = dict(loader.EXIT_CODES)
        self.assertEqual(len(codes), 8)
        self.assertEqual(len(set(codes.values())), 8, "每个退出码必须只有一个含义")
        self.assertNotIn(1, codes)


def _run_cli_capture(argv):
    """同时捕获 stdout 与 stderr；返回 (rc, stdout, stderr)。"""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _write_plan_file(payload) -> str:
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    return path


class TriangularSizeCliTest(unittest.TestCase):
    """S1 评审 N1：三角 size 必须在**点估计**路径（--task 与 --plan）走完全程。

    G13 只在隔离状态测了 `triangular_ppf`，没有任何测试让 {o,m,p} 穿过 CLI，
    于是 `float * dict` 的 TypeError 一直到 S1 评审才被发现。
    """

    def _expected_n_exec(self, wtype: str, m: float) -> int:
        w = support.params()["work_types"][wtype]
        return max(1, math.ceil(w["s_nom"] * m / (1.0 - w["pf"] * w["k"])))

    def test_task_flag_three_point_size(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "explore:1,3,8", "--samples", "200", "--format", "json"])
        self.assertEqual(rc, 0, "三点 size 不得让点估计崩：%s" % err)
        result = json.loads(out)
        node = result["nodes"][0]
        self.assertEqual(node["size"], {"o": 1, "m": 3, "p": 8},
                         "JSON 里必须保留三点，不能被点估计降维成一个数")
        w = support.params()["work_types"]["explore"]
        self.assertAlmostEqual(node["n_nom"], w["s_nom"] * 3.0,
                               msg="点估计的 size 必须取众数 m=3（与 PERT 的 M 同义）")
        self.assertEqual(node["n_exec"], self._expected_n_exec("explore", 3.0))
        self.assertEqual(result["plan"]["tasks"][0]["size"], {"o": 1, "m": 3, "p": 8})
        self.assertGreater(result["point"]["T_elapsed_s"], 0.0)

    def test_plan_file_three_point_size(self):
        path = _write_plan_file({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "a", "type": "explore", "size": {"o": 1, "m": 3, "p": 8}}],
        })
        try:
            rc, out, err = _run_cli_capture(
                ["estimate", "--plan", path, "--samples", "200", "--format", "json"])
        finally:
            os.remove(path)
        self.assertEqual(rc, 0, "--plan 的三点 size 同样不得崩：%s" % err)
        node = json.loads(out)["nodes"][0]
        self.assertEqual(node["size"], {"o": 1, "m": 3, "p": 8})
        self.assertEqual(node["n_exec"], self._expected_n_exec("explore", 3.0))

    def test_mc_path_still_samples_triangular(self):
        """点估计取众数，但 MC 必须仍然按三角分布抽样（不能被点估计路径同化）。"""
        p = support.params()
        plan = loader.validate_plan({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "a", "type": "explore", "size": {"o": 1, "m": 3, "p": 8}}],
        }, p)
        out = sampling.run_mc(p, plan, seed=42, samples=400)
        node = model.estimate_node(p, "sonnet-2026", "explore", plan["tasks"][0]["size"])
        point_elapsed = node["T_work_s"]
        self.assertGreater(out["intervals"]["T_work"]["P95"], point_elapsed,
                           "MC 的 P95 必须高于点估计，否则三角抽样根本没跑")
        self.assertLess(out["intervals"]["T_work"]["P10"], point_elapsed)


class ParamOverrideAppliedTest(unittest.TestCase):
    """S1 评审 N2：`--param-override` 必须真的进入计算，而不是只进校验。"""

    def test_pf_override_changes_point_estimate(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "debug:20", "--samples", "200",
             "--format", "json", "--param-override", '{"debug":{"pf":0.10}}'])
        self.assertEqual(rc, 0, err)
        result = json.loads(out)
        node = result["nodes"][0]
        self.assertAlmostEqual(node["beta_exec"], 0.2, places=12,
                               msg="pf=0.10,k=2 → beta_exec 必须是 0.2（不是 0.5）")
        self.assertEqual(node["n_exec"], 125, "n_nom=5*20=100，100/(1-0.2)=125")
        self.assertTrue(any("param-override" in layer for layer in result["params_layers"]),
                        "覆盖生效了却不出现在参数层清单里：%s" % result["params_layers"])

    def test_tool_latency_override_changes_tool_time(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "debug:20", "--samples", "200",
             "--format", "json", "--param-override", '{"debug":{"tl":100}}'])
        self.assertEqual(rc, 0, err)
        result = json.loads(out)
        w = support.params()["work_types"]["debug"]
        expected = result["nodes"][0]["n_exec"] * 100.0 * w["th"] * w["tc_w"]
        self.assertAlmostEqual(result["breakdown"]["tool_cp_s"], expected, places=6,
                               msg="tl 覆盖必须改 T_tool（期望 %r）" % expected)

    def test_control_without_override_is_unchanged(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "debug:20", "--samples", "200", "--format", "json"])
        self.assertEqual(rc, 0, err)
        node = json.loads(out)["nodes"][0]
        self.assertAlmostEqual(node["beta_exec"], 0.5, places=12)
        self.assertEqual(node["n_exec"], 200)


class ConfidencePrecisionTest(unittest.TestCase):
    """S1 评审 N3：粗化是置信等级的函数，`low` 不能是死变量。"""

    def setUp(self):
        rc, out, _ = _run_cli_capture(
            ["estimate", "--task", "debug:20", "--samples", "500", "--format", "json"])
        self.assertEqual(rc, 0)
        self.result = json.loads(out)

    def test_low_is_coarse(self):
        self.assertTrue(render._is_low(self.result["confidence"]))
        text = render.render_text(self.result)
        agent = self.result["intervals"]["T_agent"]
        self.assertIn(render.coarse_duration_range(agent["P10"], agent["P95"]), text)
        self.assertIn(render.COLD_START_BANNER, text)

    def test_high_is_exact(self):
        high = json.loads(json.dumps(self.result))
        high["confidence"] = "HIGH"
        text = render.render_text(high)
        agent = high["intervals"]["T_agent"]
        exact = render.exact_duration_range(agent["P10"], agent["P95"])
        coarse = render.coarse_duration_range(agent["P10"], agent["P95"])
        self.assertNotEqual(exact, coarse, "这条用例没有判别力：精确串与量级串相同")
        self.assertIn(exact, text, "HIGH 置信必须给精确区间，不能仍被粗化")
        self.assertNotIn(coarse, text)
        self.assertNotIn(render.COLD_START_BANNER, text,
                         "HIGH 置信不该再挂冷启动横幅")
        # 精确值至少有一位小数，量级值不会（sig1 只有一位有效数字）
        self.assertRegex(text, r"agent 时钟\s*:\s*\d+\.\d")

    def test_low_and_high_render_differ(self):
        high = json.loads(json.dumps(self.result))
        high["confidence"] = "HIGH"
        self.assertNotEqual(render.render_text(self.result), render.render_text(high))


class PfRejectionCoverageTest(unittest.TestCase):
    """S1 评审 N6：pf 的拒绝采样分支必须有覆盖——它是 S3 标定 pf 时唯一的保护。"""

    def _params_with(self, local):
        return loader.merge_local(support.params(), local)

    def _plan(self, wtype="plan", size=2):
        return loader.validate_plan({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "n", "type": wtype, "size": size}],
        }, support.params())

    def test_rejection_branch_is_exercised(self):
        # pf=0.7, k=1 → beta=0.7 仍 <0.8，但上尾 cap=0.8/k=0.8 会被 sigma_node 顶穿
        params = self._params_with({"work_types": {"plan": {"pf": 0.7, "k": 1}},
                                    "sampling": {"sigma_node": 0.6}})
        w = params["work_types"]["plan"]
        self.assertLess(w["pf"] * w["k"], loader.BETA_LIMIT)
        out = sampling.run_mc(params, self._plan(), seed=42, samples=2000)
        rate = out["diagnostics"]["pf_rejection_rate"]
        self.assertGreater(rate, 0.0, "拒绝采样分支零覆盖：pf 的上尾截断没有任何测试")
        self.assertGreater(rate, 0.01, "本用例的拒绝率应 >1%%（实测 %.4f）" % rate)

    def test_rejection_rate_feeds_warning(self):
        params = self._params_with({"work_types": {"plan": {"pf": 0.7, "k": 1}},
                                    "sampling": {"sigma_node": 0.6}})
        result = cli.build_result(params, self._plan(), seed=42, samples=2000,
                                  params_layers=["test"])
        self.assertGreater(result["diagnostics"]["pf_rejection_rate"], 0.01)
        self.assertTrue(any("pf" in w and "拒绝采样率" in w for w in result["warnings"]),
                        "拒绝率 >1%% 时必须出 warning，实际：%s" % result["warnings"])

    def test_default_params_have_no_rejection(self):
        """control：默认参数下拒绝率为 0，warning 不出现（防止 warning 恒亮）。"""
        params = self._params_with({})
        out = sampling.run_mc(params, self._plan(), seed=42, samples=1000)
        self.assertEqual(out["diagnostics"]["pf_rejection_rate"], 0.0)
        result = cli.build_result(params, self._plan(), seed=42, samples=1000,
                                  params_layers=["test"])
        self.assertFalse(any("拒绝采样率" in w for w in result["warnings"]))


class GatePointEstimateTest(unittest.TestCase):
    """S1 评审 N7：闸门点估计与人工注意力必须有断言（C02/C06 变异存活）。"""

    def test_async_gate_point_and_human_minutes(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "implement:6", "--gate-mode", "async",
             "--samples", "200", "--format", "json"])
        self.assertEqual(rc, 0, err)
        point = json.loads(out)["point"]
        # gate_modes.async.median_s = 14400、active_minutes = 20（×60）
        self.assertEqual(point["T_gate_s"], 14400,
                         "异步闸门的点估计 = median_s·count，必须精确等于 4 小时")
        self.assertEqual(point["T_human_s"], 1200,
                         "人工注意力 = active_minutes·60·count = 20 分钟")
        self.assertAlmostEqual(point["T_elapsed_s"],
                               point["agent_wall_s"] + point["T_gate_s"], places=9)

    def test_gate_count_scales_both_clocks(self):
        rc, out, err = _run_cli_capture(
            ["estimate", "--task", "implement:6", "--gate-mode", "overnight",
             "--gate-count", "3", "--samples", "200", "--format", "json"])
        self.assertEqual(rc, 0, err)
        point = json.loads(out)["point"]
        self.assertEqual(point["T_gate_s"], 50400 * 3)
        self.assertEqual(point["T_human_s"], 30 * 60 * 3)


class OrphanGateWarningTest(unittest.TestCase):
    """S1 评审 N9：声明了却没人引用的闸门必须 warning，而不是静默算 0。"""

    def test_orphan_gate_is_reported(self):
        path = _write_plan_file({
            "schema_version": "2.0", "model": "sonnet-2026",
            "tasks": [{"id": "a", "type": "plan", "size": 1, "gate_after": "g1"}],
            "gates": [{"id": "g1", "mode": "async", "count": 1},
                      {"id": "g2", "mode": "overnight", "count": 1}],
        })
        try:
            rc, out, err = _run_cli_capture(
                ["estimate", "--plan", path, "--samples", "200", "--format", "json"])
        finally:
            os.remove(path)
        self.assertEqual(rc, 0, err)
        result = json.loads(out)
        self.assertEqual(result["point"]["T_gate_s"], 14400)
        warnings = [w for w in result["warnings"] if "'g2'" in w or "g2" in w]
        self.assertTrue(warnings, "孤儿闸门 g2 必须出现在 warnings 里：%s"
                        % result["warnings"])
        self.assertFalse(any("'g1'" in w for w in result["warnings"]),
                         "被引用的闸门不该被当成孤儿")


class ExitCodeDisciplineTest(unittest.TestCase):
    """S1 评审 N4 / N5：2 归启动器，产品永不产出 1/2。"""

    def test_unimplemented_subcommands_are_exit_3(self):
        for command in ("calibrate", "coverage"):
            with self.subTest(command=command):
                rc, out, err = _run_cli_capture([command, "--obs", "x"])
                self.assertEqual(rc, loader.EXIT_INPUT,
                                 "%s 是「本阶段没有这条子命令」，必须是 exit 3" % command)
                self.assertNotEqual(rc, loader.EXIT_ENV_GUARD,
                                    "产品不得产出 2（§2.2 说 2 由 run.sh/run.cmd 产出）")
                self.assertIn("尚未实现", err)
                self.assertNotIn(render.MAGIC_TOKEN, out)

    def test_missing_obs_is_not_a_usage_error(self):
        """N11：子解析器必须声明 --obs，否则 argparse 在 cmd_unimplemented 之前 rc=2 拒掉。"""
        rc, _, err = _run_cli_capture(["calibrate", "--obs", "traces.jsonl",
                                       "--out", "params/local.json"])
        self.assertEqual(rc, loader.EXIT_INPUT)
        self.assertNotIn("unrecognized arguments", err)

    def test_internal_error_is_exit_7_not_1(self):
        with mock.patch.object(model, "point_size",
                               side_effect=TypeError("injected boom")):
            rc, out, err = _run_cli_capture(
                ["estimate", "--task", "explore:1,3,8", "--samples", "100"])
        self.assertEqual(rc, loader.EXIT_INVARIANT,
                         "未预期异常必须映射到 exit 7；rc=1 是 .verify 的回归码，产品永不产出")
        self.assertNotEqual(rc, 1)
        self.assertNotIn(render.MAGIC_TOKEN, out)
        self.assertIn("内部错误", err)

    def test_broken_params_json_is_exit_3_without_traceback(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("{bad")
        try:
            rc, out, err = _run_cli_capture(
                ["estimate", "--task", "debug:3", "--samples", "100", "--params", path])
        finally:
            os.remove(path)
        self.assertEqual(rc, loader.EXIT_INPUT, "--params 的 JSON 损坏必须是 exit 3")
        self.assertNotIn("Traceback", err, "不得把 Traceback 泄漏给用户")
        self.assertIn("不是合法 JSON", err)

    def test_broken_params_json_for_params_subcommand(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("not json at all")
        try:
            rc, out, err = _run_cli_capture(["params", "--params", path])
        finally:
            os.remove(path)
        self.assertEqual(rc, loader.EXIT_INPUT)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
