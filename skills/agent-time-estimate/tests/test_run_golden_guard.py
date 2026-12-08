"""test_run_golden_guard.py — run_golden.py 的记账守卫必须真的会响（S1 评审 N8）。

原来的守卫是 `len(results) == len(selected)`：同一次运行里 `results` 就是按 `selected`
逐个 append 出来的，恒等式永远成立（评审实测注入重复 CHECKS 仍然 "17 PASS"、rc=0）。
现在守卫的两侧是**独立量**：`EXPECTED_CHECK_IDS`（评审基线常量）与本次实际执行的行。
本文件把「守卫会响」这件事本身钉成测试，否则它又会退回成一句承诺。
"""
from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import run_golden  # noqa: E402


def _main_quiet(argv) -> int:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        return run_golden.main(argv)


class GoldenManifestGuardTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(run_golden.CHECKS)

    def tearDown(self):
        run_golden.CHECKS.clear()
        run_golden.CHECKS.update(self._saved)

    def test_manifest_matches_independent_baseline(self):
        """注册的用例集合必须与 EXPECTED_CHECK_IDS 完全一致（不漏、不多）。"""
        missing, unexpected = run_golden.manifest_report()
        self.assertEqual((missing, unexpected), ([], []))
        # 基线常量本身也不能有重复
        self.assertEqual(len(set(run_golden.EXPECTED_CHECK_IDS)),
                         len(run_golden.EXPECTED_CHECK_IDS))

    def test_injected_duplicate_makes_the_guard_fire(self):
        """注入一条重复的 CHECKS（评审复现的那一步）→ 守卫必须报错并 rc=1。"""
        run_golden.CHECKS["G01_DUP"] = run_golden.CHECKS["G01"]
        _, unexpected = run_golden.manifest_report()
        self.assertIn("G01_DUP", unexpected)
        self.assertEqual(_main_quiet(["--only", "G01"]), 1,
                         "注入重复用例后 run_golden 仍然报绿，记账守卫是假的")

    def test_dropped_case_makes_the_guard_fire(self):
        del run_golden.CHECKS["G13"]
        missing, _ = run_golden.manifest_report()
        self.assertIn("G13", missing)
        self.assertEqual(_main_quiet([]), 1)

    def test_clean_run_is_zero(self):
        """control：没动过 CHECKS 时守卫必须放行（防止守卫靠「恒报错」蒙混）。"""
        self.assertEqual(_main_quiet([]), 0)

    def test_expected_selection_reads_only_the_baseline(self):
        """`--only` 的匹配必须基于独立常量；拼错时返回空表（外层给 rc=2）。"""
        self.assertEqual(run_golden.expected_selection("R"),
                         ["R_FIXTURES", "R_PLAN", "R_CLI"])
        self.assertEqual(run_golden.expected_selection("G10"), ["G10", "G10_SEED"])
        self.assertEqual(run_golden.expected_selection("G1O"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
