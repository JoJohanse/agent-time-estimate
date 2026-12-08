#!/usr/bin/env python3
"""包入口：`run.sh` / `run.cmd` 的默认目标（PLAN §6.2 / §7）。

两种调用方式都要工作：
  python scripts/agent_estimate/__main__.py estimate --plan plan.json   # 启动器用这个
  python -m agent_estimate estimate --plan plan.json                    # scripts/ 在 PYTHONPATH 上

stdout 必须是 UTF-8：Windows 默认代码页会把中文与 ✓ 打成乱码，而启动器只做 rc/stdout/magic
三断言，不会替我们修编码。
"""
from __future__ import annotations

import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from agent_estimate.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
