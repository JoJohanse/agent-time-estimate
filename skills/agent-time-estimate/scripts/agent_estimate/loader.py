"""loader.py — SI 单位、schema 白名单、三层合并（PLAN §2.2 / §3.1 / §4.1）。

职责边界：
  * 参数层：L1 `params/*.json`（由 `tests/fixtures/defaults.json` 发布，唯一数值来源）
             L2 `params/local.json`（标定产物，深合并到 L1）
             L3 `plan.json` 的 `model` / `gates`（只能覆盖白名单字段，永不覆盖数值参数）
  * 输入层：`plan.json` 字段白名单、`size` 基数合法性、`depends_on` 成环/未知引用。
  * 单位层：JSON 加载边界全部是 SI。token 是单个 token 的整数；`"8k"` / `"200_000k"` 一律 exit 3。

退出码一码一义（PLAN §2.2）：0/2/3/4/5/6/7/8；**1 是 .verify 的回归码，产品永不产出**。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import schedule

# --- 退出码表（PLAN §2.2）--------------------------------------------------
EXIT_OK = 0
EXIT_ENV_GUARD = 2          # run.sh / run.cmd 的环境守卫（产品不产出）
EXIT_INPUT = 3              # 输入非法：schema、白名单、size、环、单位
EXIT_DIVERGENCE = 4         # beta_exec >= 0.8，模型进入发散区
EXIT_DRIFT = 5              # 模型 / 参数版本漂移
EXIT_INSUFFICIENT = 6       # 样本不足，拒绝计算覆盖率
EXIT_INVARIANT = 7          # 内部不变量失败（含 pf 重抽 > 1000 次）
EXIT_OUTPUT_CAP = 8         # 单次输出超过 max_output_tokens

EXIT_CODES = {
    EXIT_OK: "成功（stdout 含 AGENT_ESTIMATE_OK）",
    EXIT_ENV_GUARD: "环境守卫失败（无可用解释器 / 目标脚本失败 / 缺 magic token）",
    EXIT_INPUT: "输入非法（schema、白名单、size、环、单位）",
    EXIT_DIVERGENCE: "beta_exec >= 0.8，模型进入发散区",
    EXIT_DRIFT: "模型 / 参数版本漂移",
    EXIT_INSUFFICIENT: "样本不足，拒绝计算覆盖率",
    EXIT_INVARIANT: "内部不变量失败（含 pf 重抽超过 1000 次）",
    EXIT_OUTPUT_CAP: "单次输出超过 max_output_tokens",
}

# `.verify/check_golden.py` 的回归码；产品不得复用（S5「退出码不复用」）
RESERVED_REGRESSION_CODE = 1

BETA_LIMIT = 0.8
MAX_SIZE = 1e4

PLAN_KEYS = {"schema_version", "title", "tasks", "gates", "parallelism", "model", "seed"}
TASK_KEYS = {"id", "type", "size", "depends_on", "gate_after", "note"}
GATE_KEYS = {"id", "mode", "count"}
PARALLELISM_KEYS = {"max_workers", "coordination_steps"}

# 参数文件中必须以 SI token 出现的字段（拒绝 "8k" / "200_000k" / 非整数）
TOKEN_FIELDS = ("c0", "d", "o", "W", "Sc", "cs", "max_output_tokens")
# 必须以秒出现
SECOND_FIELDS = ("Rp", "Ro", "tn", "tl", "median_s", "t_coord_s")
# 必须是无量纲比例
RATIO_FIELDS = ("h", "wr", "cache_read_time_ratio", "compaction_trigger_ratio")

WORK_TYPES_REQUIRED = ("unit", "s_nom", "c0", "d", "o", "tl", "th", "pf", "k", "r", "tc_w")
# L2 可覆盖的 work_types 标量（除 TOKEN/SECOND/RATIO_FIELDS 与 s_eff/k/size_prior 之外）
WORK_TYPE_NUMERIC = ("s_nom", "th", "tc_w")
# work_types 里的无量纲比例（pf 还要过 (0,1) 开区间检查）
WORK_TYPE_RATIO = ("pf", "r")
MODEL_REQUIRED = ("Rp", "Ro", "tn", "W", "Sc", "cs", "h", "wr",
                  "cache_read_time_ratio", "max_output_tokens")
PRICE_REQUIRED = ("pi", "po", "pcr", "pcw")


class EstimateError(Exception):
    """带退出码的规格级失败。cli 捕获后打印到 stderr 并原样返回 code。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = int(code)
        self.message = message

    def __str__(self) -> str:  # pragma: no cover - trivial
        return "[exit %d] %s" % (self.code, self.message)


def fail(code: int, message: str) -> None:
    raise EstimateError(code, message)


# ---------------------------------------------------------------------------
# SI 单位加载（PLAN §3.1）
# ---------------------------------------------------------------------------

def _suffix_hint(value) -> str:
    if isinstance(value, str):
        return "；token 字段只接受单个 token 的整数，'k' 后缀只允许出现在人读渲染层"
    return ""


def parse_token_count(value, field: str = "token") -> int:
    """token 计数：必须是整数（int 或整数值 float）；拒绝字符串与小数。"""
    if isinstance(value, bool):
        fail(EXIT_INPUT, "%s: token 计数不接受布尔值，收到 %r" % (field, value))
    if isinstance(value, int):
        v = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not float(value).is_integer():
            fail(EXIT_INPUT, "%s: token 计数必须是整数，收到 %r（拒绝 %s）"
                 % (field, value, "非整数"))
        v = int(value)
    else:
        fail(EXIT_INPUT, "%s: token 计数必须是整数，收到 %r%s"
             % (field, value, _suffix_hint(value)))
    if v < 0:
        fail(EXIT_INPUT, "%s: token 计数不能为负，收到 %r" % (field, value))
    return v


def parse_seconds(value, field: str = "seconds") -> float:
    """时间：秒（浮点）。拒绝带单位后缀的字符串。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(EXIT_INPUT, "%s: 时间必须是秒（数值），收到 %r%s"
             % (field, value, _suffix_hint(value)))
    v = float(value)
    if not math.isfinite(v) or v < 0:
        fail(EXIT_INPUT, "%s: 时间必须是非负有限值，收到 %r" % (field, value))
    return v


def parse_ratio(value, field: str = "ratio") -> float:
    """无量纲比例 ∈ [0,1]。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(EXIT_INPUT, "%s: 比例必须是数值，收到 %r" % (field, value))
    v = float(value)
    if not math.isfinite(v) or v < 0.0 or v > 1.0:
        fail(EXIT_INPUT, "%s: 比例必须在 [0,1]，收到 %r" % (field, value))
    return v


def parse_number(value, field: str = "number") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(EXIT_INPUT, "%s: 数值字段收到 %r%s" % (field, value, _suffix_hint(value)))
    v = float(value)
    if not math.isfinite(v):
        fail(EXIT_INPUT, "%s: 数值字段必须有限，收到 %r" % (field, value))
    return v


# ---------------------------------------------------------------------------
# 参数层 L1 / L2（PLAN §4.1）
# ---------------------------------------------------------------------------

DEFAULTS_DIR = Path(__file__).resolve().parent.parent.parent
PARAMS_DIR = DEFAULTS_DIR / "params"

L1_FILES = ("work_types.json", "models.json", "prices.json")


def _read_json(path: Path) -> dict:
    if not path.is_file():
        fail(EXIT_INPUT, "参数文件不存在：%s（运行 scripts/publish_params.py 发布）" % path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(EXIT_INPUT, "参数文件不是合法 JSON：%s（%s）" % (path, exc))
    if not isinstance(data, dict):
        fail(EXIT_INPUT, "参数文件顶层必须是对象：%s" % path)
    return data


def _check_size_prior(name: str, value) -> None:
    """size_prior 必须是与 `_validate_size` 同一套规则的 {o,m,p} 三元组。

    它是「该类典型基数的先验」，会被下游（S4 的 coverage 与推荐尺寸）当 size 用，
    因此不能在 L2 里塞任意值绕过 `_validate_size`（S1 评审 N10）。
    """
    if not isinstance(value, dict):
        fail(EXIT_INPUT,
             "work_types[%r].size_prior: 必须是 {o,m,p} 对象，收到 %r" % (name, value))
    unknown = set(value) - {"o", "m", "p"}
    if unknown:
        fail(EXIT_INPUT, "work_types[%r].size_prior: 只接受 o/m/p，收到多余键 %s"
             % (name, sorted(unknown)))
    if set(value) != {"o", "m", "p"}:
        fail(EXIT_INPUT, "work_types[%r].size_prior: 必须同时给出 o/m/p，收到 %s"
             % (name, sorted(value)))
    o = parse_number(value["o"], "work_types[%r].size_prior.o" % name)
    m = parse_number(value["m"], "work_types[%r].size_prior.m" % name)
    p = parse_number(value["p"], "work_types[%r].size_prior.p" % name)
    if not (0 < o <= m <= p):
        fail(EXIT_INPUT,
             "work_types[%r].size_prior: 三点必须满足 0 < o <= m <= p，收到 (%r,%r,%r)"
             % (name, o, m, p))
    if p > MAX_SIZE:
        fail(EXIT_INPUT, "work_types[%r].size_prior: p=%r > %g（基数无意义）"
             % (name, p, MAX_SIZE))


def _check_work_type(name: str, w: dict) -> None:
    missing = [k for k in WORK_TYPES_REQUIRED if k not in w]
    if missing:
        fail(EXIT_INPUT, "work_types[%r]: 缺字段 %s" % (name, missing))
    if not isinstance(w["unit"], str) or not w["unit"]:
        fail(EXIT_INPUT, "work_types[%r].unit: 必须是非空字符串（如 defects），收到 %r"
             % (name, w["unit"]))
    for k in ("c0", "d", "o"):
        w[k] = parse_token_count(w[k], "work_types[%r].%s" % (name, k))
    w["tl"] = parse_seconds(w["tl"], "work_types[%r].tl" % name)
    for k in WORK_TYPE_NUMERIC:
        w[k] = parse_number(w[k], "work_types[%r].%s" % (name, k))
    for k in ("pf", "r"):
        w[k] = parse_ratio(w[k], "work_types[%r].%s" % (name, k))
    if isinstance(w["k"], bool) or not isinstance(w["k"], int):
        fail(EXIT_INPUT, "work_types[%r].k: 必须是整数，收到 %r" % (name, w["k"]))
    if w["k"] < 1:
        fail(EXIT_INPUT, "work_types[%r].k: 必须是 >=1 的整数，收到 %r" % (name, w["k"]))
    if w["s_nom"] <= 0 or w["d"] <= 0:
        fail(EXIT_INPUT, "work_types[%r]: s_nom/d 必须为正" % name)
    # tl 是工具延迟中位数：0 会让 T_tool 恒为 0，等价于「该类型不调工具」
    if w["tl"] <= 0:
        fail(EXIT_INPUT, "work_types[%r].tl: 必须为正（tl=0 会让 T_tool 恒为 0），收到 %r"
             % (name, w["tl"]))
    # th 是重尾倍数，进 lognormvariate 的 sqrt(2·ln th)：必须 > 1
    if w["th"] <= 1.0:
        fail(EXIT_INPUT, "work_types[%r].th: 必须 > 1（重尾倍数，sqrt(2·ln th) 的定义域），"
             "收到 %r" % (name, w["th"]))
    if not (0.0 < w["pf"] < 1.0):
        fail(EXIT_INPUT, "work_types[%r].pf: 必须在开区间 (0,1)（logit 尺度扰动的定义域），"
             "收到 %r" % (name, w["pf"]))
    if w["tc_w"] <= 0:
        fail(EXIT_INPUT, "work_types[%r].tc_w: 必须为正，收到 %r" % (name, w["tc_w"]))
    if "size_prior" in w:
        _check_size_prior(name, w["size_prior"])
    beta = w["pf"] * w["k"]
    if beta >= BETA_LIMIT:
        fail(EXIT_DIVERGENCE,
             "work_types[%r]: beta_exec = pf*k = %.6g*%d = %.6g >= %.1f（模型进入发散区）"
             % (name, w["pf"], w["k"], beta, BETA_LIMIT))


def _check_sampling(section: dict, label: str = "sampling") -> None:
    """采样参数：sigma 是非负标准差、pert_lambda>0、samples/seed 是整数（PLAN §3.7）。"""
    for key, value in section.items():
        if key in ("provenance", "pert_semantics") or isinstance(value, str):
            continue
        if isinstance(value, dict):
            continue
        if key.startswith("sigma"):
            v = parse_number(value, "%s.%s" % (label, key))
            if v < 0:
                fail(EXIT_INPUT, "%s.%s: 标准差不能为负，收到 %r" % (label, key, value))
        elif key == "pert_lambda":
            if parse_number(value, "%s.%s" % (label, key)) <= 0:
                fail(EXIT_INPUT, "%s.%s: 必须为正，收到 %r" % (label, key, value))
        elif key in ("samples", "seed"):
            if isinstance(value, bool) or not isinstance(value, int):
                fail(EXIT_INPUT, "%s.%s: 必须是整数，收到 %r" % (label, key, value))
            if key == "samples" and value < 100:
                fail(EXIT_INPUT, "%s.samples: 至少 100，收到 %r" % (label, value))
        elif key == "prior_weight":
            if parse_number(value, "%s.%s" % (label, key)) <= 0:
                fail(EXIT_INPUT, "%s.%s: 必须为正，收到 %r" % (label, key, value))


def _check_model(name: str, m: dict) -> None:
    missing = [k for k in MODEL_REQUIRED if k not in m]
    if missing:
        fail(EXIT_INPUT, "model_profiles[%r]: 缺字段 %s" % (name, missing))
    for k in ("W", "Sc", "cs", "max_output_tokens"):
        m[k] = parse_token_count(m[k], "model_profiles[%r].%s" % (name, k))
    for k in ("Rp", "Ro", "tn"):
        m[k] = parse_seconds(m[k], "model_profiles[%r].%s" % (name, k))
        if m[k] <= 0:
            fail(EXIT_INPUT, "model_profiles[%r].%s 必须为正" % (name, k))
    for k in ("h", "wr", "cache_read_time_ratio", "compaction_trigger_ratio"):
        m[k] = parse_ratio(m[k], "model_profiles[%r].%s" % (name, k))
    if m["Sc"] >= m["W"]:
        fail(EXIT_INPUT, "model_profiles[%r]: Sc (%d) 必须小于 W (%d)" % (name, m["Sc"], m["W"]))


def _check_prices(name: str, p: dict) -> None:
    missing = [k for k in PRICE_REQUIRED if k not in p]
    if missing:
        fail(EXIT_INPUT, "price_profiles[%r]: 缺字段 %s（价格只读 prices.json）" % (name, missing))
    for k in PRICE_REQUIRED:
        p[k] = parse_number(p[k], "price_profiles[%r].%s" % (name, k))
        if p[k] < 0:
            fail(EXIT_INPUT, "price_profiles[%r].%s 不能为负" % (name, k))


def load_defaults(params_dir: Path | str | None = None) -> dict:
    """装载 L1：params/{work_types,models,prices}.json 合成为一个参数字典。

    三个文件由 `tests/fixtures/defaults.json` 发布（`scripts/publish_params.py`），
    `tests/test_invariants.py` 断言它们与 defaults.json 逐字段一致——不得手抄第二份。
    """
    base = Path(params_dir) if params_dir is not None else PARAMS_DIR
    wt_doc = _read_json(base / "work_types.json")
    md_doc = _read_json(base / "models.json")
    pr_doc = _read_json(base / "prices.json")

    if wt_doc.get("schema_version") != "2.0":
        fail(EXIT_INPUT, "work_types.json: schema_version 必须是 '2.0'，收到 %r"
             % wt_doc.get("schema_version"))

    params = {
        "schema_version": wt_doc.get("schema_version"),
        "units": wt_doc.get("units", {}),
        "provenance_levels": wt_doc.get("provenance_levels", {}),
        "work_types": wt_doc.get("work_types", {}),
        "model_profiles": md_doc.get("model_profiles", {}),
        # prices.json 是价格唯一权威（PLAN §4.6）；models.json 不含价格
        "price_profiles": pr_doc.get("price_profiles", {}),
        "sampling": md_doc.get("sampling", {}),
        "gate_modes": md_doc.get("gate_modes", {}),
        "parallel": md_doc.get("parallel", {}),
        "capability_gate": md_doc.get("capability_gate", {}),
    }
    for section in ("work_types", "model_profiles", "price_profiles", "sampling", "gate_modes"):
        if not params[section]:
            fail(EXIT_INPUT, "参数层缺少 %s 段" % section)
    for name, w in params["work_types"].items():
        _check_work_type(name, w)
    for name, m in params["model_profiles"].items():
        _check_model(name, m)
    for name, p in params["price_profiles"].items():
        _check_prices(name, p)
    for name in params["model_profiles"]:
        if name not in params["price_profiles"]:
            fail(EXIT_INPUT, "模型档 %r 没有对应价格档（价格只读 prices.json）" % name)
    _check_sampling(params["sampling"])
    return params


def load_json_file(path: Path | str, what: str = "JSON 文件") -> dict:
    """读一个必须是 JSON 对象的外部文件；任何读取/解析失败都归 exit 3，不允许裸 Traceback。"""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        fail(EXIT_INPUT, "%s 无法读取：%s（%s）" % (what, p, exc))
    except UnicodeDecodeError as exc:
        fail(EXIT_INPUT, "%s 不是 UTF-8 文本：%s（%s）" % (what, p, exc))
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(EXIT_INPUT, "%s 不是合法 JSON：%s（%s）" % (what, p, exc))
    if not isinstance(data, dict):
        fail(EXIT_INPUT, "%s 顶层必须是对象：%s" % (what, p))
    return data


# L2 不允许出现的键：价格只读 prices.json（PLAN §4.6）
L2_FORBIDDEN_TOP = {"price_profiles", "pi", "po", "pcr", "pcw"}


def merge_local(params: dict, local: dict) -> dict:
    """L1 深合并 L2（PLAN §4.1）。L2 只能覆盖被标定的标量，不能改价格、不能改 schema。"""
    unknown_top = set(local) - {"schema_version", "calibration_mode", "model", "n_obs",
                               "work_types", "sampling", "anchors", "provenance",
                               "note"} - L2_FORBIDDEN_TOP
    if set(local) & L2_FORBIDDEN_TOP:
        fail(EXIT_INPUT,
             "local.json: 不允许出现价格字段 %s（价格只读 prices.json）"
             % sorted(set(local) & L2_FORBIDDEN_TOP))
    if unknown_top:
        fail(EXIT_INPUT, "local.json: 未知字段 %s" % sorted(unknown_top))
    merged = json.loads(json.dumps(params))  # 深拷贝，纯数据
    for wt_name, override in (local.get("work_types") or {}).items():
        if wt_name not in merged["work_types"]:
            fail(EXIT_INPUT, "local.json: 未知 work type %r" % wt_name)
        target = merged["work_types"][wt_name]
        for key, value in override.items():
            if key == "s_eff":
                # 标定产物新增的键：每交付单位实测推理调用数，已含重试（§3.3.3）
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                    fail(EXIT_INPUT, "local.json: work_types[%r].s_eff 必须是正数，收到 %r"
                         % (wt_name, value))
                target["s_eff"] = float(value)
                continue
            if key not in target:
                fail(EXIT_INPUT, "local.json: work_types[%r] 不认识字段 %r" % (wt_name, key))
            if key in TOKEN_FIELDS:
                target[key] = parse_token_count(value, "local.json: work_types[%r].%s" % (wt_name, key))
            elif key in SECOND_FIELDS:
                target[key] = parse_seconds(value, "local.json: work_types[%r].%s" % (wt_name, key))
            elif key in RATIO_FIELDS:
                target[key] = parse_ratio(value, "local.json: work_types[%r].%s" % (wt_name, key))
            elif key == "k":
                if isinstance(value, bool) or not isinstance(value, int):
                    fail(EXIT_INPUT, "local.json: work_types[%r].k 必须是整数" % wt_name)
                target[key] = value
            elif key == "size_prior":
                # 结构在这里就不合法的话，_check_size_prior 会在下面的
                # _check_work_type 里以 exit 3 拒绝；合法时原样保留（不就地改写）
                target[key] = value
            elif key in WORK_TYPE_RATIO:
                target[key] = parse_ratio(value, "local.json: work_types[%r].%s"
                                          % (wt_name, key))
            elif key in WORK_TYPE_NUMERIC:
                target[key] = parse_number(value, "local.json: work_types[%r].%s"
                                           % (wt_name, key))
            elif key == "unit":
                if not isinstance(value, str) or not value:
                    fail(EXIT_INPUT,
                         "local.json: work_types[%r].unit 必须是非空字符串，收到 %r"
                         % (wt_name, value))
                target[key] = value
            elif key == "provenance":
                target[key] = value
            else:
                fail(EXIT_INPUT, "local.json: work_types[%r].%s 值非法：%r" % (wt_name, key, value))
        _check_work_type(wt_name, target)
    for key, value in (local.get("sampling") or {}).items():
        if key not in merged["sampling"]:
            fail(EXIT_INPUT, "local.json: sampling 不认识字段 %r" % key)
        if isinstance(merged["sampling"][key], str):
            fail(EXIT_INPUT, "local.json: sampling.%s 是说明文本，不可覆盖" % key)
        if key.startswith("sigma") and parse_number(value, "local.json: sampling.%s" % key) < 0:
            fail(EXIT_INPUT, "local.json: sampling.%s 是标准差，不能为负（收到 %r）"
                 % (key, value))
        merged["sampling"][key] = parse_number(value, "local.json: sampling.%s" % key)
    _check_sampling(merged["sampling"], "sampling")
    mode = local.get("calibration_mode", params.get("calibration_mode", "cold_start"))
    if mode not in ("cold_start", "calibrated"):
        fail(EXIT_INPUT, "local.json: calibration_mode 只能是 cold_start / calibrated，收到 %r" % mode)
    merged["calibration_mode"] = mode
    merged["n_obs"] = int(local.get("n_obs", 0) or 0)
    if local.get("model"):
        merged["model"] = local["model"]
    return merged


def apply_param_overrides(params: dict, overrides: dict | None) -> dict:
    """把 `--param-override` 的内联 L2 覆盖**真正合并进参数层**（PLAN §4.1）。

    形状既支持扁平的 `{type: {...}}`（`{"debug": {"pf": 0.4}}`），也支持按段写的
    `{"work_types": {...}, "sampling": {...}}`；两者走 `merge_local` 同一条单位校验路径，
    不引入第二套数值路径。11 类 work type 里没有叫 `work_types` / `sampling` 的，无歧义。
    """
    if not overrides:
        return params
    if not isinstance(overrides, dict):
        fail(EXIT_INPUT, "--param-override 必须是 JSON 对象，收到 %r" % (overrides,))
    local: dict = {}
    for key, value in overrides.items():
        if key in ("work_types", "sampling"):
            local[key] = value
        else:
            local.setdefault("work_types", {})[key] = value
    if "work_types" not in local and "sampling" not in local:
        fail(EXIT_INPUT, "--param-override 没有任何可覆盖的段：%r" % (overrides,))
    return merge_local(params, local)


def calibration_mode(params: dict) -> str:
    """冷启动（默认）与已标定两种模式；禁止同时使用 s_nom 与 s_eff（PLAN §3.3.3）。"""
    mode = params.get("calibration_mode", "cold_start")
    if mode == "calibrated":
        missing = [n for n, w in params["work_types"].items() if "s_eff" not in w]
        if missing:
            fail(EXIT_INPUT,
                 "calibration_mode=calibrated 但以下类缺少 s_eff：%s（s_eff 已含重试，"
                 "不再乘 1/(1-beta) 放大器）" % missing)
    else:
        # 冷启动只用 s_nom；若某类同时带了 s_eff，说明两种模式被混用了
        mixed = [n for n, w in params["work_types"].items() if "s_eff" in w]
        if mixed:
            fail(EXIT_INPUT,
                 "calibration_mode=cold_start 却出现 s_eff（%s）：禁止同时使用 s_nom 与 s_eff"
                 % mixed)
    return mode


# ---------------------------------------------------------------------------
# plan.json 三层合并的 L3 与输入校验（PLAN §2.2 / §9.3）
# ---------------------------------------------------------------------------

def _validate_size(size, task_id):
    """size 可为正数，或 {o,m,p} 三点；0<o<=m<=p 且 p<=1e4。"""
    if isinstance(size, dict):
        unknown = set(size) - {"o", "m", "p"}
        if unknown:
            fail(EXIT_INPUT, "task %r: size 三点只接受 o/m/p，收到多余键 %s"
                 % (task_id, sorted(unknown)))
        missing = [k for k in ("o", "m", "p") if k not in size]
        if missing:
            fail(EXIT_INPUT, "task %r: size 三点缺 %s" % (task_id, missing))
        o = parse_number(size["o"], "task %r size.o" % task_id)
        m = parse_number(size["m"], "task %r size.m" % task_id)
        p = parse_number(size["p"], "task %r size.p" % task_id)
        if not (0 < o <= m <= p):
            fail(EXIT_INPUT, "task %r: size 三点必须满足 0 < o <= m <= p，收到 (%r,%r,%r)"
                 % (task_id, o, m, p))
        if p > MAX_SIZE:
            fail(EXIT_INPUT, "task %r: size.p=%r > %g（基数无意义）" % (task_id, p, MAX_SIZE))
        return {"o": o, "m": m, "p": p}
    if isinstance(size, bool) or not isinstance(size, (int, float)):
        fail(EXIT_INPUT, "task %r: size 必须是数值或 {o,m,p}，收到 %r" % (task_id, size))
    v = parse_number(size, "task %r size" % task_id)
    if v <= 0:
        fail(EXIT_INPUT, "task %r: size=%r <= 0（基数无意义）" % (task_id, size))
    if v > MAX_SIZE:
        fail(EXIT_INPUT, "task %r: size=%r > %g（基数无意义）" % (task_id, size, MAX_SIZE))
    return v


_MISSING = object()


def _validate_plan_keys(plan) -> None:
    """§2.2 的 plan 顶层白名单。"""
    if not isinstance(plan, dict):
        fail(EXIT_INPUT, "plan 顶层必须是 JSON 对象")
    unknown = set(plan) - PLAN_KEYS
    if unknown:
        fail(EXIT_INPUT,
             "schema：plan 出现未知字段 %s（白名单禁止任何时长/秒数/成本字段；"
             "token 字段只从参数层加载并强制 SI 单位，不接受 '8k' 这类后缀）" % sorted(unknown))
    if "schema_version" in plan and plan["schema_version"] != "2.0":
        fail(EXIT_INPUT, "schema_version 必须是 '2.0'，收到 %r" % plan["schema_version"])


def _resolve_model(plan, merged: dict) -> str:
    model = plan.get("model", "sonnet-2026")
    if model not in merged["model_profiles"]:
        fail(EXIT_INPUT, "未知 model %r（可用：%s）"
             % (model, sorted(merged["model_profiles"])))
    if merged.get("model") and merged["model"] != model:
        fail(EXIT_DRIFT, "模型漂移：plan 用 %r，参数层标定的是 %r（拒绝沿用旧参数）"
             % (model, merged["model"]))
    return model


def _default_size(name: str, w: dict):
    """`size` 缺省时用该类的 `size_prior` 三点（§2.3：不要求 agent 猜时间或猜基数）。

    `size_prior` 因此不再是死数据：`--task debug` 不给 size 也能跑，走的就是这里的
    1/3/12 之类的先验，并在结果里标 `size_source="size_prior"` 供下游区分。
    """
    prior = w.get("size_prior")
    if not prior:
        fail(EXIT_INPUT, "work_types[%r] 没有 size_prior，无法为缺省 size 提供先验" % name)
    return {"o": float(prior["o"]), "m": float(prior["m"]), "p": float(prior["p"])}


def _validate_tasks(plan, merged: dict) -> list:
    """task 白名单 + size（缺省回落到 size_prior）+ `depends_on` 形状。"""
    wt = merged["work_types"]
    tasks_in = plan.get("tasks")
    if not isinstance(tasks_in, list) or not tasks_in:
        fail(EXIT_INPUT, "tasks 必须是非空数组")
    tasks, ids = [], set()
    for t in tasks_in:
        if not isinstance(t, dict):
            fail(EXIT_INPUT, "tasks 的每一项必须是对象，收到 %r" % (t,))
        unknown = set(t) - TASK_KEYS
        if unknown:
            fail(EXIT_INPUT,
                 "schema：task %r 出现未知字段 %s（白名单禁止任何时长/秒数/成本字段）"
                 % (t.get("id"), sorted(unknown)))
        tid = t.get("id")
        if not isinstance(tid, str) or not tid:
            fail(EXIT_INPUT, "task 必须有非空字符串 id，收到 %r" % (tid,))
        if tid in ids:
            fail(EXIT_INPUT, "task id 重复：%r" % tid)
        ids.add(tid)
        wtype = t.get("type")
        if wtype not in wt:
            fail(EXIT_INPUT, "task %r: 未知 type %r（可用 11 类：%s）"
                 % (tid, wtype, sorted(wt)))
        raw_size = t.get("size", _MISSING)
        if raw_size is _MISSING:
            size = _default_size(wtype, wt[wtype])
            size_source = "size_prior"
        else:
            size = _validate_size(raw_size, tid)
            size_source = "explicit"
        depends_on = t.get("depends_on") or []
        if not isinstance(depends_on, list):
            fail(EXIT_INPUT, "task %r: depends_on 必须是数组，收到 %r" % (tid, depends_on))
        # 重复依赖（`["a","a"]`）是**输入非法**而不是无害冗余：它让入度变成 2、又被减两次，
        # 结果仍然出队，但 Kahn 的入度计数从此不能当作「还有几条依赖没满足」来读。
        # 规范化（悄悄去重）会让 plan 与它写下来的东西不一致，所以这里显式拒绝（S2 评审 S5）。
        # `schedule.Dag.from_ids_deps` 里另有一份去重，是给程序化调用方的防御，不改变这里的口径。
        seen_dep, dup_dep = set(), None
        for dp in depends_on:
            if dp in seen_dep:
                dup_dep = dp
                break
            seen_dep.add(dp)
        if dup_dep is not None:
            fail(EXIT_INPUT, "task %r: depends_on 出现重复项 %r（每个依赖只能写一次）"
                 % (tid, dup_dep))
        tasks.append({
            "id": tid,
            "type": wtype,
            "size": size,
            "size_source": size_source,
            "depends_on": list(depends_on),
            "gate_after": t.get("gate_after"),
            "note": t.get("note", ""),
        })
    return tasks


def _validate_dag(tasks, gate_ids) -> "schedule.Dag":
    """§3.6.1 第 1 步：Kahn 拓扑排序，剩余入度非零 → exit 3（环）。"""
    ids = {t["id"] for t in tasks}
    for t in tasks:
        for dp in t["depends_on"]:
            if dp not in ids:
                fail(EXIT_INPUT, "task %r: depends_on 引用未知节点 %r" % (t["id"], dp))
        if t["gate_after"] is not None and t["gate_after"] not in gate_ids:
            fail(EXIT_INPUT, "task %r: gate_after 引用未知闸门 %r" % (t["id"], t["gate_after"]))
    try:
        return schedule.Dag.from_tasks(tasks)
    except schedule.CycleError as exc:
        # `summary()` 截断巨环的文案（1500 节点环不该往 stderr 倒 1500 个 id）
        fail(EXIT_INPUT, exc.summary())


def _validate_gates(plan, merged: dict) -> list:
    gates_in = plan.get("gates") or []
    if not isinstance(gates_in, list):
        fail(EXIT_INPUT, "gates 必须是数组")
    gates, gate_ids = [], set()
    for g in gates_in:
        if not isinstance(g, dict):
            fail(EXIT_INPUT, "gates 的每一项必须是对象，收到 %r" % (g,))
        unknown = set(g) - GATE_KEYS
        if unknown:
            fail(EXIT_INPUT, "schema：gate %r 出现未知字段 %s" % (g.get("id"), sorted(unknown)))
        gid = g.get("id")
        if not isinstance(gid, str) or not gid:
            fail(EXIT_INPUT, "gate 必须有非空字符串 id")
        if gid in gate_ids:
            fail(EXIT_INPUT, "gate id 重复：%r" % gid)
        gate_ids.add(gid)
        mode = g.get("mode")
        if mode not in merged["gate_modes"]:
            fail(EXIT_INPUT, "gate %r: 未知 mode %r（可用：%s）"
                 % (gid, mode, sorted(merged["gate_modes"])))
        count = g.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            fail(EXIT_INPUT, "gate %r: count 必须是 >=1 的整数，收到 %r" % (gid, count))
        gates.append({"id": gid, "mode": mode, "count": count})
    return gates


def _validate_parallelism(plan):
    """§2.2 的 `parallelism`：`max_workers` 与 `coordination_steps`。"""
    par = plan.get("parallelism") or {}
    if not isinstance(par, dict):
        fail(EXIT_INPUT, "parallelism 必须是对象")
    unknown = set(par) - PARALLELISM_KEYS
    if unknown:
        fail(EXIT_INPUT, "schema：parallelism 出现未知字段 %s" % sorted(unknown))
    max_workers = par.get("max_workers", 1)
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        fail(EXIT_INPUT, "parallelism.max_workers 必须是 >=1 的整数，收到 %r" % (max_workers,))
    coord_steps = par.get("coordination_steps", 1)
    if isinstance(coord_steps, bool) or not isinstance(coord_steps, int) or coord_steps < 0:
        fail(EXIT_INPUT, "parallelism.coordination_steps 必须是 >=0 的整数，收到 %r"
             % (coord_steps,))
    return max_workers, coord_steps


def _validate_meta(plan):
    seed = plan.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        fail(EXIT_INPUT, "seed 必须是整数，收到 %r" % (seed,))
    title = plan.get("title", "")
    if not isinstance(title, str):
        fail(EXIT_INPUT, "title 必须是字符串")
    return seed, title


def _check_limits(tasks, merged: dict, model: str) -> None:
    """模型档级硬闸：`c0<W`（L2 覆盖后重查）与 `max_output_tokens`（§2.2 / §4.5 / V19）。

    **`beta_exec<0.8`（exit 4）不在这里查**：它是参数层闸门，由 `_check_work_type()`
    在 `load_defaults()` / `merge_local()` 里对**每个类**做过一次。此前 validate_plan
    里还有一份逐 task 的同样检查，永远走不到（`_check_work_type` 先触发），是死代码。
    """
    wt = merged["work_types"]
    model_prof = merged["model_profiles"][model]
    if model_prof["cs"] > model_prof["max_output_tokens"]:
        fail(EXIT_OUTPUT_CAP,
             "模型档 %r: 压缩摘要输出 cs=%d 超过 max_output_tokens=%d"
             % (model, model_prof["cs"], model_prof["max_output_tokens"]))
    for t in tasks:
        w = wt[t["type"]]
        # L2/anchor 改过数值后必须重新检查 c0<W（PLAN §4.5）：否则 L=max(1,(W-c0)//d)
        # 直接塌到 1，分段几何失真却仍返回 rc=0
        if w["c0"] >= model_prof["W"]:
            fail(EXIT_INPUT,
                 "task %r (type=%s): c0=%d 必须小于模型档 %r 的 W=%d（L2 覆盖后需重新检查）"
                 % (t["id"], t["type"], w["c0"], model, model_prof["W"]))
        if w["o"] > model_prof["max_output_tokens"]:
            fail(EXIT_OUTPUT_CAP,
                 "task %r (type=%s): 单次输出 o=%d token 超过 %r 档 max_output_tokens=%d"
                 % (t["id"], t["type"], w["o"], model, model_prof["max_output_tokens"]))


def validate_plan(plan, params: dict, param_overrides: dict | None = None) -> dict:
    """§2.2 字段白名单 + §3.3.1 边界 + §3.6.1 拓扑。返回规范化后的 plan。

    分成 `_validate_plan_keys / _validate_tasks / _validate_dag / _validate_gates /
    _validate_parallelism / _validate_meta / _check_limits` 七段：S2 加 DAG 后
    单函数会超过 200 行，分段也让拒绝用例能精确指向哪一层拒绝。

    `param_overrides` 只是给标定/拒绝用例注入 L2 覆盖用的（`{type: {pf:..., k:...}}`），
    走与 `merge_local` 相同的单位校验，不引入第二套数值路径。**注意**：它只影响本函数
    内部用于校验的参数层；真正参与计算的参数必须由调用方用 `apply_param_overrides()`
    取得，否则会出现「校验用合并后的参数、计算用原始参数」的漂移（S1 评审 N2）。

    返回值里带 `dag`（`schedule.Dag`）：拓扑、索引、依赖/后继都只与结构有关，
    下游的点估计与 MC 复用同一个对象，不必每个样本重建。
    """
    _validate_plan_keys(plan)
    merged = apply_param_overrides(params, param_overrides)
    model = _resolve_model(plan, merged)
    tasks = _validate_tasks(plan, merged)
    gates = _validate_gates(plan, merged)
    gate_ids = {g["id"] for g in gates}
    dag = _validate_dag(tasks, gate_ids)
    max_workers, coord_steps = _validate_parallelism(plan)
    seed, title = _validate_meta(plan)
    _check_limits(tasks, merged, model)
    return {
        "schema_version": plan.get("schema_version", "2.0"),
        "title": title,
        "model": model,
        "seed": seed,
        "tasks": tasks,
        "gates": gates,
        "max_workers": max_workers,
        "coordination_steps": coord_steps,
        "dag": dag,
    }


def load_plan_file(path: Path | str) -> dict:
    p = Path(path)
    if not p.is_file():
        fail(EXIT_INPUT, "plan 文件不存在：%s" % p)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(EXIT_INPUT, "plan 文件不是合法 JSON：%s（%s）" % (p, exc))
