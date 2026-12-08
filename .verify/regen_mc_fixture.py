"""regen_mc_fixture.py — 用 check_mc 参考实现重新生成 G10/G11 的 expected 并写回 fixture。

用法: /c/ProgramData/miniconda3/python.exe regen_mc_fixture.py [--write]

不带 --write 只打印；带 --write 原地更新 fixtures/golden_cases.json（保留 UTF-8、2 空格缩进）。
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_mc import run_G10, run_G11  # noqa: E402

FIX = HERE.parent / "fixtures" / "golden_cases.json"


def main():
    write = "--write" in sys.argv
    g10 = run_G10(verbose=False)
    g11 = run_G11(verbose=False)
    keys10 = ("T_agent", "T_gate", "T_elapsed", "T_human", "T_work", "Ti_total", "To_total")
    g10_exp = {k: g10[k] for k in keys10}
    keys11 = ("T_agent", "T_gate", "T_elapsed", "T_work", "T_queue", "T_human", "Ti_total", "To_total")
    g11_exp = {k: g11[k] for k in keys11}

    data = json.loads(FIX.read_text(encoding="utf-8"))
    for c in data["cases"]:
        if c["id"] == "G10_DEBUG20_MC":
            c["expected_seconds_or_tokens"] = g10_exp
            c["expected_tool_p95_s"] = g10["tool_p95_s"]
            c["expected_pf_rejection_rate"] = g10["pf_rejection_rate"]
        elif c["id"] == "G11_PARALLEL_DAG_MC":
            c["expected_seconds_or_tokens"] = g11_exp

    if write:
        with open(FIX, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        print("written:", FIX)
    else:
        print(json.dumps({"G10": g10_exp, "G10_tool_p95": g10["tool_p95_s"], "G11": g11_exp}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
