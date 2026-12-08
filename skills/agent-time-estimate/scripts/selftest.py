#!/usr/bin/env python3
"""selftest.py — `run.sh --selftest` / `run.cmd --selftest` 的最小目标（S0 交付物）。

只做一件事：向 stdout 打印 magic token 与解释器/参数可见性，供启动器做三断言。
不含任何估算逻辑；产品入口是 `scripts/agent_estimate/__main__.py`（S1 起实现）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent.parent


def main() -> int:
    info = {
        "status": "AGENT_ESTIMATE_OK",
        "selftest": True,
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "defaults_json": (HERE / "tests" / "fixtures" / "defaults.json").is_file(),
        "golden_cases_json": (HERE / "tests" / "fixtures" / "golden_cases.json").is_file(),
        "params_work_types_json": (HERE / "params" / "work_types.json").is_file(),
        "params_models_json": (HERE / "params" / "models.json").is_file(),
        "params_prices_json": (HERE / "params" / "prices.json").is_file(),
        "entry_point": (HERE / "scripts" / "agent_estimate" / "__main__.py").is_file(),
        "utf8_roundtrip": "中文✓",
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
