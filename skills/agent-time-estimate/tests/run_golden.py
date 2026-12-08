#!/usr/bin/env python3
"""run_golden.py — 黄金算例命令行跑批（移植 `.verify/check_golden.py` 的 main()）。

它是 `tests/` 里那五个测试模块的**同一个** `CHECKS` 表的跑批壳，不另写一套断言。
保留 check_golden.py main() 的两个行为（都是 EVAL-2/EVAL-3 里踩过的坑）：

  * `--only` 的前缀匹配比较的是 **case id**，不是函数名；拼错（如 `G1O`）匹配不到任何用例时
    **rc=2**，而不是打一行 "0 PASS, 0 FAIL" 然后 rc=0 的假绿（N6）。
  * **记账守卫**：跑过的检查数必须等于记录数，否则 rc=1（防双导入之类的假汇总，N2）。

退出码：0 全绿；1 有 FAIL 或记账不一致；2 `--only` 没有匹配到任何用例。
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, os.path.join(ROOT, "scripts"), HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_golden_mc  # noqa: E402
import test_golden_point  # noqa: E402
import test_reject  # noqa: E402
import test_schedule  # noqa: E402

CHECKS = {}
for _mod in (test_golden_point, test_golden_mc, test_schedule, test_reject):
    CHECKS.update(_mod.CHECKS)

# 记账守卫的**独立常量**：这张表是评审基线，不从 CHECKS 反推。
# 之前写的是 `len(results) == len(selected)`，而同一次运行里 results 就是按 selected
# 逐个 append 出来的——恒等式，永远不会响（S1 评审 N8）。现在两侧各自独立：
#   * CHECKS 的键集合必须与 EXPECTED_CHECK_IDS 完全一致（双导入、漏注册、偷偷删用例都会响）；
#   * 每次运行记录的行数必须等于 EXPECTED_CHECK_IDS 的行数。
EXPECTED_CHECK_IDS = (
    # test_golden_point.py
    "G01", "G02", "G03", "G06", "G13", "G14",
    # test_golden_mc.py
    "G10", "G10_SEED", "G11",
    # test_schedule.py（S2）
    "G04", "G05", "G12",
    "S_DAG", "S_COORD", "S_CYCLE", "S_GATE_MODES", "S_CLASSIFY", "S_PARALLEL",
    "S_S2_FIXES",
    # test_reject.py
    "R_FIXTURES", "R_PLAN", "R_CLI",
)


def manifest_report():
    """返回 (missing, unexpected)；两者都空才算记账一致。"""
    registered = set(CHECKS)
    expected = set(EXPECTED_CHECK_IDS)
    return sorted(expected - registered), sorted(registered - expected)


def expected_selection(only: str) -> list:
    """**只**按独立常量算「本次应该跑哪些用例」，不读 CHECKS。"""
    if not only:
        return list(EXPECTED_CHECK_IDS)
    wanted = [w.strip().upper() for w in only.split(",") if w.strip()]
    return [cid for cid in EXPECTED_CHECK_IDS
            if any(cid.upper().startswith(w) for w in wanted)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="run golden case checks (ported from .verify/)")
    ap.add_argument("--only", default="", help="逗号分隔的 case id 前缀，例如 G1,G14,R")
    args = ap.parse_args(argv)

    expected = expected_selection(args.only)
    if not expected:
        print("ERROR: --only %r matched no case (check spelling)" % args.only,
              file=sys.stderr)
        return 2
    # 跑的是「基线表里有、CHECKS 里也真的有」的那些；基线与实现的分歧进记账守卫
    selected = [cid for cid in expected if cid in CHECKS]

    results = []
    for case_id in selected:
        try:
            detail = CHECKS[case_id]()
            results.append((case_id, "PASS", detail or ""))
            print("[PASS] %s  — %s" % (case_id, detail or ""))
        except AssertionError as exc:
            results.append((case_id, "FAIL", str(exc)))
            print("[FAIL] %s  — %s" % (case_id, exc))
        except Exception as exc:  # noqa: BLE001 - 未预期异常也算失败，但不能吞掉
            results.append((case_id, "FAIL", "%s: %s" % (type(exc).__name__, exc)))
            print("[FAIL] %s  — %s: %s" % (case_id, type(exc).__name__, exc))

    n_pass = sum(1 for _, st, _ in results if st == "PASS")
    n_fail = sum(1 for _, st, _ in results if st == "FAIL")

    # 记账守卫：两侧都是独立量（EXPECTED_CHECK_IDS 与本次实际执行的行数/清单）
    missing, unexpected = manifest_report()
    bookkeeping = []
    if missing:
        bookkeeping.append("EXPECTED_CHECK_IDS 里有、CHECKS 里没有：%s" % (missing,))
    if unexpected:
        bookkeeping.append("CHECKS 里有、EXPECTED_CHECK_IDS 里没有：%s" % (unexpected,))
    if n_pass + n_fail != len(results):
        bookkeeping.append("记录 %d 行，但 PASS+FAIL=%d" % (len(results), n_pass + n_fail))
    recorded = [cid for cid, _, _ in results]
    if recorded != expected:
        bookkeeping.append("实际执行的行 %s != 基线期望的行 %s" % (recorded, expected))

    print()
    for line in bookkeeping:
        print("=== BOOKKEEPING ERROR: %s ===" % line)
    print("=== TOTAL: %d PASS, %d FAIL (baseline %d checks) ==="
          % (n_pass, n_fail, len(expected)))
    if bookkeeping:
        return 1
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
