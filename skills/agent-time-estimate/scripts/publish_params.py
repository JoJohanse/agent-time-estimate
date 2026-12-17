#!/usr/bin/env python3
"""publish_params.py — 把 `tests/fixtures/defaults.json` 发布成 `params/*.json`。

**参数数值的唯一来源是 `tests/fixtures/defaults.json`**（PLAN §7）。本脚本是唯一的写入者；
`tests/test_invariants.py` 断言 `params/*.json` 与 defaults.json 逐字段一致，
所以手改 params（"手抄第二份"）会让测试立刻变红。

发布产物：
  params/work_types.json  11 类参数（含 tl/th —— 工具延迟的唯一来源）+ 单位与 provenance 级别
  params/models.json      模型档 + 采样/闸门/并行/能力闸参数（不含任何价格）
  params/prices.json      价格唯一权威（price_profiles，附 LiteLLM 兼容别名）
  params/local.example.json  L2 标定产物的空模板（coverage/S3 写入）

用法：
  /c/ProgramData/miniconda3/python.exe scripts/publish_params.py [--check]

`--check` 只比对不写盘，供测试与 CI 使用（不一致时 rc=1）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULTS_PATH = ROOT / "tests" / "fixtures" / "defaults.json"
PARAMS_DIR = ROOT / "params"

# models.json 承载的引擎级（与具体模型档无关）先验段
ENGINE_SECTIONS = ("sampling", "gate_modes", "parallel", "capability_gate")


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def build(defaults: dict) -> dict:
    """返回 {文件名: 内容} 的映射；内容是 dict，序列化只在这里发生一次。"""
    work_types = {
        "schema_version": defaults["schema_version"],
        "published_from": "tests/fixtures/defaults.json",
        "units": defaults["units"],
        "provenance_levels": defaults["provenance_levels"],
        "work_types": defaults["work_types"],
    }
    models = {
        "schema_version": defaults["schema_version"],
        "published_from": "tests/fixtures/defaults.json",
        "note": "本文件不保存任何价格（PLAN §4.6）；价格只读 prices.json。",
        "model_profiles": defaults["model_profiles"],
    }
    for section in ENGINE_SECTIONS:
        models[section] = defaults[section]

    prices = {
        "schema_version": "2.0",
        "published_from": "tests/fixtures/defaults.json",
        "note": "价格唯一权威（PLAN §4.6）。SI 单位为 USD / 1e6 tokens；"
                "litellm 段是按同一数值换算的 per-token 别名，不是第二个数据源。",
        "snapshot_date": defaults.get("snapshot_date", "unknown"),
        "litellm_compatible": True,
        "price_profiles": defaults["price_profiles"],
        "litellm": {},
    }
    for name, prof in defaults["price_profiles"].items():
        # wr=0 表示该厂商无独立 cache write 计费，LiteLLM 口径下 cache_creation 置 0，
        # 否则下游会误以为有这笔费用（产品侧 T_cw = wr × (cacheable − T_cr)，wr=0 时 pcw 不参与计费）。
        price_wr = defaults["model_profiles"][name]["wr"]
        prices["litellm"][name] = {
            "input_cost_per_token": prof["pi"] / 1e6,
            "output_cost_per_token": prof["po"] / 1e6,
            "cache_read_input_token_cost": prof["pi"] * prof["pcr"] / 1e6,
            "cache_creation_input_token_cost": prof["pi"] * prof["pcw"] * (1.0 if price_wr > 0 else 0.0) / 1e6,
        }

    # L2 模板：直接可用（可被 --params 载入），每类的 s_eff 先填 s_nom 作占位，
    # 必须由 trace 标定替换（PLAN §4.4）。calibrated 模式要求 11 类都有 s_eff，
    # 否则 calibration_mode() 会以 exit 3 拒绝——这正是 §3.3.3「禁止混用」的执行点。
    local_example = {
        "schema_version": "2.0",
        "calibration_mode": "calibrated",
        "model": "sonnet-2026",
        "n_obs": 0,
        "note": "L2 标定产物模板：只覆盖被标定的标量；价格与 schema 不可覆盖；"
                "calibrated 模式要求每类都有 s_eff（已含重试，不再乘 1/(1-beta) 放大器）。"
                "下面的 s_eff 先填 s_nom 作占位，必须由 trace 替换。",
        "work_types": {name: {"s_eff": w["s_nom"]}
                       for name, w in defaults["work_types"].items()},
        "sampling": {"sigma_sys_cold": defaults["sampling"]["sigma_sys_cold"],
                     "sigma_idio": defaults["sampling"]["sigma_idio"]},
        "anchors": {"A_time": 1.0, "A_tok": 1.0, "A_rate": 1.0},
        "provenance": {"note": "标定产物必须写明来源 trace 集合、模型版本与采集日期。"},
    }
    return {
        "work_types.json": work_types,
        "models.json": models,
        "prices.json": prices,
        "local.example.json": local_example,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="publish params/*.json from tests/fixtures/defaults.json")
    ap.add_argument("--check", action="store_true", help="只比对，不写盘；不一致 rc=1")
    args = ap.parse_args(argv)

    defaults = json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))
    docs = build(defaults)
    problems = []
    for name, content in docs.items():
        path = PARAMS_DIR / name
        want = _dump(content)
        if args.check:
            got = path.read_text(encoding="utf-8") if path.is_file() else None
            if got != want:
                problems.append("%s: %s" % (name, "缺失" if got is None else "与 defaults.json 不一致"))
            continue
        PARAMS_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(want, encoding="utf-8", newline="\n")
        print("wrote %s (%d bytes)" % (path, len(want.encode("utf-8"))))
    if problems:
        for p in problems:
            print("DRIFT: " + p, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
