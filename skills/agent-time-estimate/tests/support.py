"""support.py — 测试共用夹具装载、路径引导与比对工具。

比对规则移植自 `.verify/check_golden.py`（PLAN §9.1）：
  * 整数（token、步数、K、段长）：精确相等（允许整数值 float）；
  * 浮点：`fixtures/golden_cases.json` 声明 1e-7 绝对 / 1e-10 相对；这里取 1e-9 相对，
    比 fixture 声明的更严，以便暴露手抄错误；
  * MC：固定 seed=42、N=10000，分位相对误差 ≤ ±0.5%（跨 Python 版本 RNG 差异）。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")

for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

REL_TOL = 1e-9
MC_REL_TOL = 0.005


def _load(name: str) -> dict:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return json.load(fh)


def defaults_fixture() -> dict:
    return _load("defaults.json")


def golden() -> dict:
    return _load("golden_cases.json")


def cases() -> dict:
    return {c["id"]: c for c in golden()["cases"]}


def reject_cases() -> list:
    return golden().get("rejection_cases", [])


def case(case_id: str) -> dict:
    return cases()[case_id]


def params() -> dict:
    """产品装载的 L1 参数（params/*.json）。数值必须与 defaults.json 一致。"""
    from agent_estimate import loader
    return loader.load_defaults()


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def compare(expected, actual, path, fails, rel_tol: float = REL_TOL) -> int:
    """递归比对，返回比较过的叶子数（供记账守卫使用）。"""
    count = 0
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            fails.append("%s: expected dict, got %r" % (path, type(actual).__name__))
            return 0
        for key, val in expected.items():
            if key not in actual:
                fails.append("%s.%s: missing in actual" % (path, key))
                continue
            count += compare(val, actual[key], "%s.%s" % (path, key), fails, rel_tol)
        return count
    if isinstance(expected, list):
        if not isinstance(actual, list):
            fails.append("%s: expected list, got %r" % (path, type(actual).__name__))
            return 0
        if len(expected) != len(actual):
            fails.append("%s: length %d != %d" % (path, len(expected), len(actual)))
            return 0
        for i, (e, a) in enumerate(zip(expected, actual)):
            count += compare(e, a, "%s[%d]" % (path, i), fails, rel_tol)
        return count
    if _is_int(expected):
        ok = (_is_int(actual) and actual == expected) or \
             (isinstance(actual, float) and actual.is_integer() and actual == expected)
        if not ok:
            fails.append("%s: int %r != %r" % (path, expected, actual))
        return 1
    if isinstance(expected, float):
        a = float(actual)
        denom = max(abs(expected), 1e-300)
        rel = abs(a - expected) / denom
        if rel > rel_tol and abs(a - expected) > 1e-12:
            fails.append("%s: expected %r, got %r (rel %.3e)" % (path, expected, a, rel))
        return 1
    if expected != actual:
        fails.append("%s: %r != %r" % (path, expected, actual))
    return 1


def leaf_count(obj) -> int:
    if isinstance(obj, dict):
        return sum(leaf_count(v) for v in obj.values())
    if isinstance(obj, list):
        return sum(leaf_count(v) for v in obj)
    return 1


def check_point_case(case_id: str) -> str:
    """G01/G02：单节点点估计逐字段比对 fixture。返回简述。"""
    from agent_estimate import model
    c = case(case_id)
    inp = c["input"]
    got = model.estimate_node(params(), inp["model"], inp["type"], inp["size"])
    fails = []
    compared = compare(c["expected"], got, "expected", fails)
    if compared != leaf_count(c["expected"]):
        fails.append("记账：只比较了 %d/%d 个叶子字段" % (compared, leaf_count(c["expected"])))
    detail = "n_exec=%d K=%d Ti_total=%d" % (got["n_exec"], got["K"], got["Ti_total"])
    if fails:
        raise AssertionError("%s FAIL: %s" % (case_id, "; ".join(fails[:8])))
    return detail
