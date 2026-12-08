#!/usr/bin/env python3
"""agent-estimate v1 DRAFT — 历史证据，不是产品代码。

**本文件不参与运行**：`run.sh`/`run.cmd` 的默认目标与候选列表都不引用它（v2.2 起改名为
`_legacy_draft_v1.py`，避开与 §7 的 `scripts/agent_estimate/` 包同名）。它的 `--human-days`、
`--gate-minutes` 与旧 retention 公式都是 v2.x 规格**禁止**的东西，只用来复现 EVAL-1 指出的
旧错误（F1/F2/F9，见 fixtures 的 G07/G08/G09）。

原始 docstring 如下。

agent-estimate — estimate agent-centric task duration and token consumption.

Replaces the human-day planning unit. A human-day assumes a constant production
rate; an agent's wall clock is dominated by tool latency, failure retries and
context growth, and its token cost grows ~quadratically with step count.

Stdlib only. No runtime dependencies.

Subcommands:
    estimate    estimate a plan
    calibrate   fit parameters from observed task records
    params      show the active parameter table

Examples:
    python agent_estimate.py estimate --task implement:6 --task test-run:3
    python agent_estimate.py estimate --task debug:2 --human-days 5
    python agent_estimate.py estimate --plan plan.json --format json
    python agent_estimate.py calibrate --obs observations.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------
# Model parameters
# --------------------------------------------------------------------------

# LLM / runtime profile. Calibrate per model; these are mid-range defaults for a
# strong reasoning model reached over a normal API connection.
DEFAULT_MODEL = {
    "name": "default",
    "ttft_s": 0.9,              # time to first token
    "prefill_tok_s": 8000,      # prompt processing rate
    "output_tok_s": 65,         # generation rate (incl. thinking tokens)
    "thinking_tok_per_step": 0,  # >0 for reasoning models; added to every step
    "context_window_k": 200,    # effective context window before compaction
    "cache_hit_ratio": 0.75,    # fraction of input tokens served from cache
    "cache_price_ratio": 0.1,   # cached input costs this fraction of fresh
    "price_in_per_m": 3.0,      # USD per 1M fresh input tokens
    "price_out_per_m": 15.0,    # USD per 1M output tokens
}

# Per-work-type behaviour.
#
#   unit            what `size` counts
#   steps_per_unit  nominal agent turns per unit of size
#   p_fail          probability a step needs rework
#   k_rework        steps redone per failure
#   retention       fraction of the redone work that is NOT actually wasted
#                   (debugging keeps what it learned; a failed test run doesn't)
#   out_tok         output tokens emitted per step
#   base_k          prompt size at step 1, in k tokens
#   delta_k         prompt growth per step, in k tokens
#   tool_s          median tool latency per step, seconds
#   tool_tail       expected/median ratio for tool latency
WORK_TYPES = {
    "explore": {
        "unit": "files", "steps_per_unit": 0.25,
        "p_fail": 0.05, "k_rework": 1.0, "retention": 0.70,
        "out_tok": 600, "base_k": 8.0, "delta_k": 2.0,
        "tool_s": 3.0, "tool_tail": 1.6,
    },
    "plan": {
        "unit": "sections", "steps_per_unit": 1.0,
        "p_fail": 0.10, "k_rework": 1.0, "retention": 0.60,
        "out_tok": 1400, "base_k": 10.0, "delta_k": 3.0,
        "tool_s": 1.0, "tool_tail": 1.2,
    },
    "implement": {
        "unit": "files", "steps_per_unit": 1.6,
        "p_fail": 0.15, "k_rework": 2.0, "retention": 0.50,
        "out_tok": 1100, "base_k": 14.0, "delta_k": 3.5,
        "tool_s": 6.0, "tool_tail": 1.8,
    },
    "refactor": {
        "unit": "modules", "steps_per_unit": 3.0,
        "p_fail": 0.20, "k_rework": 2.0, "retention": 0.50,
        "out_tok": 1200, "base_k": 16.0, "delta_k": 4.0,
        "tool_s": 8.0, "tool_tail": 2.0,
    },
    "test-write": {
        "unit": "clusters", "steps_per_unit": 1.2,
        "p_fail": 0.12, "k_rework": 1.0, "retention": 0.60,
        "out_tok": 900, "base_k": 12.0, "delta_k": 3.0,
        "tool_s": 6.0, "tool_tail": 1.8,
    },
    "test-run": {
        "unit": "runs", "steps_per_unit": 1.0,
        "p_fail": 0.35, "k_rework": 1.0, "retention": 0.20,
        "out_tok": 250, "base_k": 12.0, "delta_k": 2.0,
        "tool_s": 90.0, "tool_tail": 2.2,
    },
    "debug": {
        "unit": "defects", "steps_per_unit": 4.0,
        "p_fail": 0.45, "k_rework": 3.0, "retention": 0.60,
        "out_tok": 1300, "base_k": 18.0, "delta_k": 5.0,
        "tool_s": 20.0, "tool_tail": 2.5,
    },
    "review": {
        "unit": "PRs", "steps_per_unit": 1.5,
        "p_fail": 0.08, "k_rework": 1.0, "retention": 0.70,
        "out_tok": 800, "base_k": 15.0, "delta_k": 3.0,
        "tool_s": 4.0, "tool_tail": 1.5,
    },
    "docs": {
        "unit": "docs", "steps_per_unit": 1.0,
        "p_fail": 0.05, "k_rework": 1.0, "retention": 0.70,
        "out_tok": 1500, "base_k": 10.0, "delta_k": 2.5,
        "tool_s": 2.0, "tool_tail": 1.2,
    },
    "deploy": {
        "unit": "deploys", "steps_per_unit": 1.5,
        "p_fail": 0.25, "k_rework": 1.0, "retention": 0.30,
        "out_tok": 400, "base_k": 12.0, "delta_k": 2.5,
        "tool_s": 60.0, "tool_tail": 2.5,
    },
    "migration": {
        "unit": "migrations", "steps_per_unit": 3.0,
        "p_fail": 0.30, "k_rework": 2.0, "retention": 0.40,
        "out_tok": 1000, "base_k": 16.0, "delta_k": 4.0,
        "tool_s": 30.0, "tool_tail": 2.2,
    },
}

# Human-gate latency presets, in minutes.
GATE_PRESETS = {
    "sync": 6.0,        # human is watching, replies in ~6 min
    "async": 240.0,     # human is elsewhere, replies in ~4 h
    "overnight": 720.0,  # human is gone, next business morning
}


# --------------------------------------------------------------------------
# Core model
# --------------------------------------------------------------------------

def rework_inflation(wtype: str, types: dict) -> float:
    """Expected steps per nominal step, from the branching retry process.

    Each unit of work spawns p*k*(1-retention) more units in expectation, so the
    total is a geometric series  n + n*pk + n*pk^2 + ... = n/(1-pk).
    """
    p = types[wtype]
    pk = p["p_fail"] * p["k_rework"] * (1.0 - p["retention"])
    return pk


def profile_task(name: str, wtype: str, size: float, types: dict, model: dict) -> dict:
    p = types[wtype]
    pk = rework_inflation(wtype, types)
    unstable = pk >= 0.95
    pk_capped = min(pk, 0.95)

    n_nominal = p["steps_per_unit"] * size
    n_eff = n_nominal / (1.0 - pk_capped)

    prompt_avg_k = p["base_k"] + p["delta_k"] * n_eff / 2.0
    out_tok = p["out_tok"] + model["thinking_tok_per_step"]

    t_llm = (
        model["ttft_s"]
        + prompt_avg_k * 1000.0 / model["prefill_tok_s"]
        + out_tok / model["output_tok_s"]
    )
    t_tool = p["tool_s"] * p["tool_tail"]
    t_step = t_llm + t_tool
    t_work = n_eff * t_step

    # Context compaction: every time the accumulated prompt crosses the window.
    grow = max(p["delta_k"], 1e-9)
    steps_per_window = max(1.0, (model["context_window_k"] - p["base_k"]) / grow)
    n_compact = max(0, int(n_eff / steps_per_window))
    t_compact = n_compact * (
        model["context_window_k"] * 1000.0 / model["prefill_tok_s"]
        + 1500.0 / model["output_tok_s"]
    )

    # Tokens. Input grows linearly per step -> total grows quadratically.
    tok_in = (n_eff * p["base_k"] + p["delta_k"] * n_eff * (n_eff + 1) / 2.0) * 1000.0
    tok_in += n_compact * model["context_window_k"] * 1000.0
    tok_out = n_eff * out_tok + n_compact * 1500.0

    c = model["cache_hit_ratio"]
    bill_in = tok_in * (1.0 - c) + tok_in * c * model["cache_price_ratio"]
    cost = bill_in / 1e6 * model["price_in_per_m"] + tok_out / 1e6 * model["price_out_per_m"]

    return {
        "name": name,
        "type": wtype,
        "size": size,
        "steps_nominal": n_nominal,
        "steps_effective": n_eff,
        "rework_pk": pk,
        "unstable": unstable,
        "seconds_llm": n_eff * t_llm,
        "seconds_tool": n_eff * t_tool,
        "seconds_rework": n_eff * t_step - n_nominal * t_step,
        "seconds_compaction": t_compact,
        "seconds_total": t_work + t_compact,
        "tokens_in": tok_in,
        "tokens_out": tok_out,
        "tokens_billable_in": bill_in,
        "cost_usd": cost,
        "n_compactions": n_compact,
    }


def critical_path(tasks: list, types: dict, model: dict) -> tuple:
    """Longest dependency path through the task DAG. Returns (seconds, path)."""
    by_name = {t["name"]: t for t in tasks}
    memo = {}

    def finish(name, stack):
        if name in memo:
            return memo[name]
        if name in stack:
            raise SystemExit(f"dependency cycle at task '{name}'")
        t = by_name[name]
        prof = t["_profile"]
        start = 0.0
        for dep in t.get("depends_on", []):
            if dep not in by_name:
                raise SystemExit(f"task '{name}' depends on unknown task '{dep}'")
            d, _ = finish(dep, stack | {name})
            start = max(start, d)
        end = start + prof["seconds_total"]
        memo[name] = (end, None)
        return memo[name]

    best_name, best_end = None, 0.0
    for t in tasks:
        end, _ = finish(t["name"], set())
        if end > best_end:
            best_end, best_name = end, t["name"]

    # Walk back the chain for a readable path.
    path = []
    cur = best_name
    while cur is not None:
        path.append(cur)
        t = by_name[cur]
        deps = t.get("depends_on", [])
        cur = None
        for dep in deps:
            if abs(memo[dep][0] - (memo[cur][0] - by_name[cur]["_profile"]["seconds_total"] if cur else -1)) < 1e-6:
                cur = dep
                break
        else:
            if deps:
                cur = max(deps, key=lambda d: memo[d][0])
    path.reverse()
    return best_end, path


def percentiles(expected_s: float, sigma: float) -> dict:
    """Lognormal overlay. `expected_s` is the mean; derive median and upper tails."""
    median = expected_s * math.exp(-(sigma ** 2) / 2.0)
    return {
        "p50": median,
        "p80": median * math.exp(1.2816 * sigma),
        "p95": median * math.exp(1.6449 * sigma),
    }


def estimate(plan: dict, types: dict, model: dict) -> dict:
    tasks = plan["tasks"]
    for t in tasks:
        if t["type"] not in types:
            raise SystemExit(
                f"unknown work type '{t['type']}'. Known: {', '.join(sorted(types))}"
            )
        t["_profile"] = profile_task(t["name"], t["type"], float(t["size"]), types, model)

    serial_s = sum(t["_profile"]["seconds_total"] for t in tasks)
    has_dag = any(t.get("depends_on") for t in tasks)
    if has_dag:
        cp_s, cp_path = critical_path(tasks, types, model)
        elapsed_work_s = cp_s
    else:
        elapsed_work_s = serial_s
        cp_path = [t["name"] for t in tasks]

    gates = plan.get("gates", [])
    gate_s = sum(g["minutes"] * 60.0 for g in gates)

    total_expected = elapsed_work_s + gate_s

    avg_pk = (
        sum(t["_profile"]["rework_pk"] * t["_profile"]["steps_effective"] for t in tasks)
        / max(1e-9, sum(t["_profile"]["steps_effective"] for t in tasks))
    )
    sigma = 0.30 + 0.45 * min(avg_pk, 0.9)
    tails = percentiles(total_expected, sigma)

    tok_in = sum(t["_profile"]["tokens_in"] for t in tasks)
    tok_out = sum(t["_profile"]["tokens_out"] for t in tasks)
    bill_in = sum(t["_profile"]["tokens_billable_in"] for t in tasks)
    cost = sum(t["_profile"]["cost_usd"] for t in tasks)

    sec_llm = sum(t["_profile"]["seconds_llm"] for t in tasks)
    sec_tool = sum(t["_profile"]["seconds_tool"] for t in tasks)
    sec_rework = sum(t["_profile"]["seconds_rework"] for t in tasks)
    sec_compact = sum(t["_profile"]["seconds_compaction"] for t in tasks)

    warnings = []
    for t in tasks:
        pr = t["_profile"]
        if pr["unstable"]:
            warnings.append(
                f"'{t['name']}' ({t['type']}) has retry factor {pr['rework_pk']:.2f} >= 1 — "
                f"expected duration diverges. Decompose it or add a human gate."
            )
        if pr["n_compactions"] > 0:
            warnings.append(
                f"'{t['name']}' crosses the context window {pr['n_compactions']}x "
                f"(~{pr['seconds_compaction']/60:.0f} min and "
                f"{pr['n_compactions']*model['context_window_k']}k tokens of compaction)."
            )
    if gate_s > elapsed_work_s:
        warnings.append(
            f"Human gates ({gate_s/3600:.1f} h) exceed all agent work "
            f"({elapsed_work_s/3600:.1f} h). Elapsed time is gate-bound, not compute-bound."
        )

    human_days = plan.get("human_days")
    comparison = None
    if human_days:
        human_h = human_days * 8.0
        agent_h = total_expected / 3600.0
        comparison = {
            "human_days": human_days,
            "human_hours": human_h,
            "agent_hours": agent_h,
            "speedup": human_h / agent_h if agent_h > 0 else None,
            "gate_share": gate_s / total_expected if total_expected else 0.0,
            "compute_share": elapsed_work_s / total_expected if total_expected else 0.0,
        }

    return {
        "tasks": [{k: v for k, v in t["_profile"].items()} for t in tasks],
        "critical_path": cp_path,
        "parallel": has_dag,
        "serial_seconds": serial_s,
        "elapsed_work_seconds": elapsed_work_s,
        "gate_seconds": gate_s,
        "gates": gates,
        "total_expected_seconds": total_expected,
        "percentiles_seconds": tails,
        "sigma": sigma,
        "breakdown_seconds": {
            "llm": sec_llm,
            "tool": sec_tool,
            "rework": sec_rework,
            "compaction": sec_compact,
            "gates": gate_s,
        },
        "tokens": {
            "input": tok_in,
            "input_billable": bill_in,
            "output": tok_out,
            "total": tok_in + tok_out,
            "cache_saving": 1.0 - (bill_in / tok_in if tok_in else 1.0),
        },
        "cost_usd": cost,
        "warnings": warnings,
        "human_comparison": comparison,
    }


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def fmt_dur(s: float) -> str:
    if s < 60:
        return f"{s:.0f}s"
    if s < 3600:
        return f"{s/60:.1f}m"
    if s < 86400:
        return f"{s/3600:.1f}h"
    return f"{s/86400:.1f}d"


def fmt_tok(n: float) -> str:
    if n >= 1e9:
        return f"{n/1e9:.2f}B"
    if n >= 1e6:
        return f"{n/1e6:.2f}M"
    if n >= 1e3:
        return f"{n/1e3:.1f}k"
    return f"{n:.0f}"


def render(res: dict, model: dict) -> str:
    L = []
    L.append("")
    L.append("  AGENT ESTIMATE  (model: %s)" % model["name"])
    L.append("  " + "-" * 74)
    L.append("  %-18s %-12s %6s %7s %8s %10s %10s" % (
        "task", "type", "size", "steps", "wall", "tok in", "tok out"))
    L.append("  " + "-" * 74)
    for t in res["tasks"]:
        L.append("  %-18s %-12s %6.1f %7.1f %8s %10s %10s" % (
            t["name"], t["type"], t["size"], t["steps_effective"],
            fmt_dur(t["seconds_total"]), fmt_tok(t["tokens_in"]),
            fmt_tok(t["tokens_out"])))
    L.append("  " + "-" * 74)

    b = res["breakdown_seconds"]
    tot = res["total_expected_seconds"]
    L.append("")
    L.append("  WHERE THE TIME GOES")
    for label, key in [("LLM inference", "llm"), ("tool / shell / test", "tool"),
                       ("rework (retries)", "rework"),
                       ("context compaction", "compaction"),
                       ("human gates", "gates")]:
        v = b[key]
        if v <= 0:
            continue
        share = v / tot if tot else 0
        bar = "#" * int(round(share * 34))
        L.append("  %-20s %8s  %5.1f%%  %s" % (label, fmt_dur(v), share * 100, bar))

    L.append("")
    p = res["percentiles_seconds"]
    L.append("  ELAPSED (agent work %s + gates %s)" % (
        fmt_dur(res["elapsed_work_seconds"]), fmt_dur(res["gate_seconds"])))
    L.append("    P50  %-8s   P80  %-8s   P95  %-8s" % (
        fmt_dur(p["p50"]), fmt_dur(p["p80"]), fmt_dur(p["p95"])))
    if res["parallel"]:
        L.append("    critical path: %s  (serial would be %s)" % (
            " -> ".join(res["critical_path"]), fmt_dur(res["serial_seconds"])))

    tk = res["tokens"]
    L.append("")
    L.append("  TOKENS / COST")
    L.append("    input %s   (billable after cache: %s, saving %.0f%%)" % (
        fmt_tok(tk["input"]), fmt_tok(tk["input_billable"]), tk["cache_saving"] * 100))
    L.append("    output %s   total %s" % (fmt_tok(tk["output"]), fmt_tok(tk["total"])))
    L.append("    est. cost  $%.2f" % res["cost_usd"])

    hc = res["human_comparison"]
    if hc:
        L.append("")
        L.append("  VS HUMAN-DAY PLAN")
        L.append("    human %s person-day(s) = %s   ->   agent %s" % (
            hc["human_days"], fmt_dur(hc["human_hours"] * 3600),
            fmt_dur(hc["agent_hours"] * 3600)))
        if hc["speedup"]:
            L.append("    raw speedup %.1fx  (compute %.0f%% / gates %.0f%%)" % (
                hc["speedup"], hc["compute_share"] * 100, hc["gate_share"] * 100))

    if res["warnings"]:
        L.append("")
        L.append("  RISK")
        for w in res["warnings"]:
            L.append("    ! " + w)

    L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------
# Calibration
# --------------------------------------------------------------------------

def cmd_calibrate(args) -> int:
    """Fit parameters from observed task records.

    Each record: {"type": "...", "size": n, "steps": n, "seconds": s,
                  "tokens_in": n, "tokens_out": n}
    """
    path = Path(args.obs)
    if not path.exists():
        raise SystemExit(f"no such file: {path}")

    rows = []
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        for line in text.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    if not rows:
        raise SystemExit("no observations found")

    types = json.loads(json.dumps(WORK_TYPES))
    by_type = {}
    for r in rows:
        by_type.setdefault(r["type"], []).append(r)

    report = []
    for wtype, rs in by_type.items():
        if wtype not in types:
            report.append(f"  {wtype}: skipped (unknown type)")
            continue
        p = types[wtype]
        sizes = [r["size"] for r in rs if r.get("size")]
        steps = [r["steps"] for r in rs if r.get("steps")]
        secs = [r["seconds"] for r in rs if r.get("seconds")]
        if not sizes or not steps:
            report.append(f"  {wtype}: skipped (missing size/steps)")
            continue

        def med(xs):
            xs = sorted(xs)
            n = len(xs)
            return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0

        spu = med([r["steps"] / r["size"] for r in rs if r.get("size")])
        nominal = p["steps_per_unit"] * med(sizes)
        inflation = med(steps) / nominal if nominal else 1.0
        pk = max(0.0, 1.0 - 1.0 / inflation) if inflation > 1 else 0.0
        per_step = med(secs) / med(steps) if steps else 0

        p["steps_per_unit"] = round(spu, 3)
        # Keep k_rework/retention, rescale p_fail so p*k*(1-ret) == pk.
        denom = p["k_rework"] * (1.0 - p["retention"])
        if denom > 0:
            p["p_fail"] = round(min(0.9, pk / denom), 4)

        report.append(
            f"  {wtype}: n={len(rs)}  steps/unit={spu:.2f}  "
            f"inflation={inflation:.2f}x  p_fail={p['p_fail']:.3f}  "
            f"obs {per_step:.0f}s/step vs model {p['tool_s']:.0f}s tool"
        )

    out = Path(args.out) if args.out else path.parent / "calibrated_params.json"
    out.write_text(json.dumps({"model": DEFAULT_MODEL, "types": types}, indent=2),
                   encoding="utf-8")
    print("\n".join(["", "  CALIBRATION", "  " + "-" * 60] + report + [
        "", f"  wrote {out}", ""]))
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_task_spec(spec: str) -> dict:
    if ":" in spec:
        wtype, size = spec.split(":", 1)
    else:
        wtype, size = spec, "1"
    if wtype not in WORK_TYPES:
        raise SystemExit(f"unknown work type '{wtype}'. Known: {', '.join(sorted(WORK_TYPES))}")
    return {"name": f"{wtype}-{size}", "type": wtype, "size": float(size)}


def cmd_params(args) -> int:
    print("")
    print("  WORK TYPES")
    print("  " + "-" * 78)
    print("  %-12s %-10s %6s %6s %6s %6s %9s %8s" % (
        "type", "unit", "step/u", "p_fail", "k_rew", "ret", "out_tok", "tool_s"))
    print("  " + "-" * 78)
    for k, p in sorted(WORK_TYPES.items()):
        print("  %-12s %-10s %6.2f %6.2f %6.1f %6.2f %9d %8.1f" % (
            k, p["unit"], p["steps_per_unit"], p["p_fail"], p["k_rework"],
            p["retention"], p["out_tok"], p["tool_s"]))
    print("")
    print("  MODEL: " + ", ".join(f"{k}={v}" for k, v in DEFAULT_MODEL.items()))
    print("")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Estimate agent-centric task duration and token consumption.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ep = sub.add_parser("estimate", help="estimate a plan")
    ep.add_argument("--task", action="append", default=[],
                    metavar="TYPE:SIZE", help="e.g. implement:6 (repeatable)")
    ep.add_argument("--plan", help="JSON plan file (tasks/gates/model)")
    ep.add_argument("--gates", type=int, default=0, help="number of human gates")
    ep.add_argument("--gate-mode", default="sync",
                    choices=sorted(GATE_PRESETS), help="gate latency preset")
    ep.add_argument("--gate-minutes", type=float, help="override gate latency")
    ep.add_argument("--human-days", type=float, help="compare against a person-day estimate")
    ep.add_argument("--model", help="JSON model profile file")
    ep.add_argument("--params", help="JSON params file from `calibrate`")
    ep.add_argument("--thinking", type=float, default=0,
                    help="thinking tokens per step (reasoning models)")
    ep.add_argument("--format", default="text", choices=["text", "json"])
    ep.set_defaults(func=cmd_estimate)

    cp = sub.add_parser("calibrate", help="fit params from observed records")
    cp.add_argument("--obs", required=True, help="JSON or JSONL observation file")
    cp.add_argument("--out", help="output params file")
    cp.set_defaults(func=cmd_calibrate)

    pp = sub.add_parser("params", help="show the active parameter table")
    pp.set_defaults(func=cmd_params)

    args = ap.parse_args(argv)

    if args.cmd == "estimate":
        types = json.loads(json.dumps(WORK_TYPES))
        model = dict(DEFAULT_MODEL)
        if args.params:
            data = json.loads(Path(args.params).read_text(encoding="utf-8"))
            if "types" in data:
                types.update(data["types"])
            if "model" in data:
                model.update(data["model"])
        if args.model:
            model.update(json.loads(Path(args.model).read_text(encoding="utf-8")))
        if args.thinking:
            model["thinking_tok_per_step"] = args.thinking

        if args.plan:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
            plan.setdefault("tasks", [])
            if args.human_days:
                plan["human_days"] = args.human_days
        else:
            tasks = [parse_task_spec(s) for s in args.task]
            if not tasks:
                ap.error("give at least one --task or a --plan")
            plan = {"tasks": tasks}

        if args.gates:
            mins = args.gate_minutes or GATE_PRESETS[args.gate_mode]
            plan["gates"] = [{"name": f"gate{i+1}", "minutes": mins}
                             for i in range(args.gates)]

        res = estimate(plan, types, model)
        if args.format == "json":
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(render(res, model))
        return 0

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
