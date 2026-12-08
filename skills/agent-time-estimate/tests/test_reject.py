"""test_reject.py — 拒绝用例（移植 `check_golden.py` 的 validate_plan + rejection_cases）。

两层：
  * 逻辑层：`loader.validate_plan` 直接返回/抛出退出码；
  * 管线层：`cli.main()` 真的把退出码走完参数解析 + 渲染前校验，再原样返回。

每条 fixture 都带 `control`（撤掉坏参数后必须 exit 0）——没有 control 的「拒绝用例」
可以用「恒拒」蒙混过关，那正是 PLAN §9.3 要防的假通过。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import support  # noqa: E402
from agent_estimate import cli, loader, render  # noqa: E402


def _validate(plan, overrides=None):
    """返回退出码：0 通过；否则是 EstimateError.code。"""
    try:
        loader.validate_plan(plan, support.params(), overrides)
        return 0
    except loader.EstimateError as exc:
        return exc.code


def check_fixture_rejections() -> str:
    """fixtures/golden_cases.json 的 rejection_cases + control 对照。"""
    fails = []
    cases = support.reject_cases()
    if len(cases) != 3:
        fails.append("rejection_cases 数量 %d != 3（R01/R02/R03）" % len(cases))
    for c in cases:
        code = _validate(c["input"]["plan"], c["input"].get("param_overrides"))
        if code != c["expect_exit"]:
            fails.append("%s: expect exit %d, got %d" % (c["id"], c["expect_exit"], code))
        ctrl = c.get("control")
        if not ctrl:
            fails.append("%s: 缺少 control，无法证明拒绝是参数触发的" % c["id"])
            continue
        ccode = _validate(ctrl["plan"], ctrl.get("param_overrides"))
        if ccode != ctrl["expect_exit"]:
            fails.append("%s control: expect exit %d, got %d"
                         % (c["id"], ctrl["expect_exit"], ccode))
    if fails:
        raise AssertionError("REJECT FAIL: %s" % "; ".join(fails[:8]))
    return "%d rejection fixtures + control 对照全部符合" % len(cases)


def check_plan_rejections() -> str:
    """PLAN §9.3 的其余拒绝行（fixture 只钉了三条，其余在这里）。"""
    ok_task = {"id": "a", "type": "implement", "size": 1}
    rows = [
        ("size=0", {"tasks": [dict(ok_task, size=0)]}, 3),
        ("size 三点非法", {"tasks": [dict(ok_task, size={"o": 0, "m": 2, "p": 1})]}, 3),
        ("size>1e4", {"tasks": [dict(ok_task, size=1e4 + 1)]}, 3),
        ("未知字段 median_s", {"tasks": [dict(ok_task, median_s=3600)]}, 3),
        ("未知字段 duration_s", {"tasks": [dict(ok_task, duration_s=10)]}, 3),
        ("custom", {"tasks": [dict(ok_task, custom={"median_s": 1})]}, 3),
        ("未知 type", {"tasks": [dict(ok_task, type="custom")]}, 3),
        ("空 tasks", {"tasks": []}, 3),
        # S5（S2 评审，breaking change）：`depends_on` 含重复项从「静默接受」变 exit 3。
        # 历史 plan 里写成 ["a","a"] 的会从 rc=0 变 rc=3，因此它必须在正式拒绝用例表里，
        # 而不是只躺在 `test_schedule.py::S_S2_FIXES` 的回归断言里。
        ("depends_on 重复项", {"tasks": [dict(ok_task, id="a"),
                                         dict(ok_task, id="b", depends_on=["a", "a"])]}, 3),
        ("环", {"tasks": [dict(ok_task, id="a", depends_on=["b"]),
                          dict(ok_task, id="b", depends_on=["a"])]}, 3),
        ("c0=\"8k\"", {"c0": "8k", "tasks": [ok_task]}, 3),
        ("beta_exec>=0.8", {"tasks": [dict(ok_task, type="debug", size=3)]}, 4),
        ("o 超 max_output_tokens", {"tasks": [dict(ok_task, type="debug", size=3)]}, 8),
    ]
    fails = []
    for name, plan, expected in rows:
        overrides = None
        if name == "beta_exec>=0.8":
            overrides = {"debug": {"pf": 0.4, "k": 2}}
        elif name == "o 超 max_output_tokens":
            overrides = {"debug": {"o": 70000}}
        code = _validate(plan, overrides)
        if code != expected:
            fails.append("%s: expect %d, got %d" % (name, expected, code))
    if fails:
        raise AssertionError("REJECT FAIL: %s" % "; ".join(fails[:8]))
    return "%d 条 §9.3 拒绝行全部命中" % len(rows)


def _write_temp(payload) -> str:
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    return path


def check_cli_exit_codes() -> str:
    """退出码必须一路走到底：cli.main() 返回码 == 规格码，且拒绝时 stdout 无 magic token。"""
    fails = []
    cases = [
        ("c0=\"8k\"", {"schema_version": "2.0", "c0": "8k",
                       "tasks": [{"id": "a", "type": "implement", "size": 1}]}, 3),
        ("size=0", {"tasks": [{"id": "a", "type": "implement", "size": 0}]}, 3),
        ("空 tasks", {"tasks": []}, 3),
        # S5 的管线层证据：重复依赖必须一路走到 rc=3，且 stdout 不得有 magic token
        ("depends_on 重复项", {"schema_version": "2.0", "model": "sonnet-2026",
                               "tasks": [{"id": "a", "type": "implement", "size": 1},
                                         {"id": "b", "type": "implement", "size": 1,
                                          "depends_on": ["a", "a"]}]}, 3),
    ]
    for name, plan, expected in cases:
        path = _write_temp(plan)
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["estimate", "--plan", path, "--samples", "200"])
        finally:
            os.remove(path)
        if rc != expected:
            fails.append("%s: cli rc=%d != %d" % (name, rc, expected))
        if render.MAGIC_TOKEN in buf.getvalue():
            fails.append("%s: 拒绝路径不得输出 magic token" % name)
    if fails:
        raise AssertionError("REJECT FAIL: %s" % "; ".join(fails))

    # control：合法 plan 必须 rc=0 且 stdout 带 magic token
    path = _write_temp({"schema_version": "2.0", "model": "sonnet-2026",
                        "tasks": [{"id": "a", "type": "implement", "size": 1}]})
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["estimate", "--plan", path, "--samples", "200", "--format", "json"])
    finally:
        os.remove(path)
    if rc != 0:
        fails.append("合法 plan 的 control 用例 rc=%d != 0" % rc)
    if render.MAGIC_TOKEN not in buf.getvalue():
        fails.append("成功路径 stdout 缺少 magic token")
    return "cli 退出码 3 的 %d 条路径 + 1 条 control 全部符合" % len(cases)


CHECKS = {
    "R_FIXTURES": check_fixture_rejections,
    "R_PLAN": check_plan_rejections,
    "R_CLI": check_cli_exit_codes,
}


class RejectTest(unittest.TestCase):
    def test_rejection_cases(self):
        for case_id, fn in CHECKS.items():
            with self.subTest(case=case_id):
                self.assertTrue(fn())


if __name__ == "__main__":
    unittest.main(verbosity=2)
