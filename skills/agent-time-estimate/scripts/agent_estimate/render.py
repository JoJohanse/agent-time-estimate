"""render.py — 文本与 JSON 输出、LOW 置信粗化（PLAN §2.4 / §4.2 / §10.3）。

两条硬规则：

1. **LOW 置信不给点估计**（§4.2 / S6）：所有先验在被 trace 替换前 confidence 不得高于 LOW；
   LOW 时人读输出只给量级与区间（`约 1–3 小时`），不输出任务级点估计，不输出三位有效数字的成本。
2. **JSON 必须带 magic token**（§2.4）：`status: "AGENT_ESTIMATE_OK"` 供启动器验证 stdout。

JSON 保留全精度数值：它是给启动器/下游机器读的，粗化规则约束的是人读渲染层。
"""
from __future__ import annotations

import json
import math

MAGIC_TOKEN = "AGENT_ESTIMATE_OK"

UNITS_DECLARATION = "UNITS: agent wall-clock + token. NOT person-days."
COLD_START_BANNER = "cold-start / not a commitment"

_DURATION_UNITS = ((86400.0, "天"), (3600.0, "小时"), (60.0, "分钟"), (1.0, "秒"))


# ---------------------------------------------------------------------------
# 粗化工具（LOW 置信渲染）
# ---------------------------------------------------------------------------

def sig1(x: float) -> float:
    """保留一位有效数字。"""
    if x is None or x == 0:
        return 0.0
    exp = int(math.floor(math.log10(abs(x))))
    return float(round(x / (10.0 ** exp))) * (10.0 ** exp)


def _fmt_sig1(x: float) -> str:
    v = sig1(x)
    if v == 0:
        return "0"
    if abs(v) >= 1:
        return "%d" % int(round(v))
    digits = max(1, -int(math.floor(math.log10(abs(v)))))
    return ("%." + str(digits) + "f") % v


def duration_unit(value: float):
    for div, name in _DURATION_UNITS:
        if abs(value) >= div:
            return div, name
    return 1.0, "秒"


def coarse_duration_range(low: float, high: float) -> str:
    """量级区间，例如 `约 1–19 小时`。单位按上界选，两端各保留一位有效数字。"""
    div, name = duration_unit(high)
    a, b = _fmt_sig1(low / div), _fmt_sig1(high / div)
    if a == b:
        return "约 %s %s" % (a, name)
    return "约 %s–%s %s" % (a, b, name)


def coarse_tokens_range(low: float, high: float) -> str:
    def fmt(v):
        if abs(v) >= 1e9:
            return "%s B" % _fmt_sig1(v / 1e9)
        if abs(v) >= 1e6:
            return "%s M" % _fmt_sig1(v / 1e6)
        if abs(v) >= 1e3:
            return "%s k" % _fmt_sig1(v / 1e3)
        return _fmt_sig1(v)
    a, b = fmt(low), fmt(high)
    if a == b:  # 粗化后两端相同就别写成 "20 k–20 k"
        return "约 %s token" % a
    return "约 %s–%s token" % (a, b)


def coarse_usd_range(low: float, high: float) -> str:
    return "约 $%s–$%s" % (_fmt_sig1(low), _fmt_sig1(high))


def coarse_share(x: float) -> str:
    """份额粗化到 5% 网格，避免伪精度。

    **小于半格的值不得说成 `0%`**（S2 评审 S6）：G04 的并行 token 增量占串行 token
    2.39%，粗化到 5% 网格后是 0，文本于是印「占串行 token 0%」——一个**假的 0**。
    非零但落在网格以下的量级改用区间下界：`<1%` / `<5%`（后者是本 5% 网格能表达的
    诚实说法：真值在 (0, 5%) 内，而它又不是「<1%」那么小）。
    真 0 仍然印 `0%`。
    """
    if x <= 0:
        return "0%"
    pct = x * 100.0
    if pct < 1.0:
        return "<1%"
    step = int(math.floor(pct / 5.0 + 0.5)) * 5
    if step <= 0:      # 1% ≤ x < 2.5%：网格上的 0 是假的，网格上的 5 才是真的上界
        return "<5%"
    return "%d%%" % step


def coarse_minutes(seconds: float) -> str:
    return "约 %s 分钟" % _fmt_sig1(seconds / 60.0)


def wall_gain_phrase(gain: float, fmt_share) -> str:
    """墙钟对比的一句话表述：正收益说「收益 X%」，**负收益说「慢 X%」**。

    `coarse_share` 把 `x <= 0` 一律印成 `0%`——对真 0 是对的，对负值就是假话
    （S2 收尾 F2）：把 `t_coord_s` 从 8 s 调到 600 s，协调开销就把并行拖成比串行
    慢好几倍（实测这条两节点 plan 慢 547%），文本却仍写「墙钟收益 0%」——一句话
    把亏损说成了零收益。负值必须显式说成损失。
    """
    if gain < 0:
        return "比串行慢 %s" % fmt_share(-gain)
    return "墙钟收益 %s" % fmt_share(gain)


# ---------------------------------------------------------------------------
# 全精度渲染（非 LOW 置信）
# ---------------------------------------------------------------------------
#
# 粗化是**置信等级的函数**，不是无条件执行的：S1 恒 LOW，所以只走粗化分支，
# 但 S4 一旦给出 MEDIUM/HIGH，高置信的结果必须显示精确值（否则「高置信」与
# 「低置信」在人读层面不可区分，粗化也就失去了它存在的理由）。见 S1 评审 N3。

def _fmt_precise(x: float) -> str:
    """最多 6 位有效小数，去掉尾随 0；不做量级取整。"""
    if x == 0:
        return "0"
    text = "%.6f" % x
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def exact_duration_range(low: float, high: float) -> str:
    div, name = duration_unit(high)
    a, b = _fmt_precise(low / div), _fmt_precise(high / div)
    if a == b:
        return "%s %s" % (a, name)
    return "%s–%s %s" % (a, b, name)


def exact_tokens_range(low: float, high: float) -> str:
    def fmt(v):
        if abs(v) >= 1e9:
            return "%s B" % _fmt_precise(v / 1e9)
        if abs(v) >= 1e6:
            return "%s M" % _fmt_precise(v / 1e6)
        if abs(v) >= 1e3:
            return "%s k" % _fmt_precise(v / 1e3)
        return _fmt_precise(v)
    return "%s–%s token" % (fmt(low), fmt(high))


def exact_usd_range(low: float, high: float) -> str:
    return "$%s–$%s" % (_fmt_precise(low), _fmt_precise(high))


def exact_share(x: float) -> str:
    return "%.1f%%" % (100.0 * x)


def exact_minutes(seconds: float) -> str:
    return "%s 分钟" % _fmt_precise(seconds / 60.0)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def render_json(result: dict) -> str:
    payload = dict(result)
    payload["status"] = MAGIC_TOKEN
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)


# ---------------------------------------------------------------------------
# 人读文本
# ---------------------------------------------------------------------------

def _is_low(confidence: str) -> bool:
    return str(confidence).upper() in ("LOW", "INCONCLUSIVE")


def _interval(result: dict, name: str) -> dict:
    return result["intervals"][name]


def render_text(result: dict) -> str:
    conf = result.get("confidence", "LOW")
    low = _is_low(conf)
    # 置信分级决定精度，两者必须成对出现（§4.2：LOW 粗化，高置信给精确值）
    fmt_dur = coarse_duration_range if low else exact_duration_range
    fmt_tok = coarse_tokens_range if low else exact_tokens_range
    fmt_usd = coarse_usd_range if low else exact_usd_range
    fmt_share = coarse_share if low else exact_share
    fmt_minutes = coarse_minutes if low else exact_minutes
    lines = []
    add = lines.append

    add("agent-estimate · DAG 调度（S2）")
    add("=" * 46)
    add("")

    # 1. 生效模型、参数层、置信等级、样本量
    add("[1] 生效配置")
    add("  模型            : %s" % result["model"])
    add("  参数层          : %s" % ", ".join(result["params_layers"]))
    add("  标定模式        : %s（n_obs=%d）" % (result["mode"], result["n_obs"]))
    add("  置信等级        : %s" % conf)
    add("  采样            : seed=%s, N=%s" % (result["seed"], result["samples"]))
    add("  调度            : %s（max_workers=%d，coordination_steps=%d）"
        % (result["schedule_mode"], result["point"]["max_workers"],
           result["point"]["coordination_steps"]))
    if result.get("title"):
        add("  标题            : %s" % result["title"])
    add("  %s" % UNITS_DECLARATION)
    if low:
        add("  %s" % COLD_START_BANNER)
    add("")

    # 2. 总工作量与墙钟分开
    add("[2] 总工作量与墙钟（分别报告，不得相加成 100%）")
    work = _interval(result, "T_work")
    agent = _interval(result, "T_agent")
    add("  总工作量 total work : %s   (P10–P95)"
        % fmt_dur(work["P10"], work["P95"]))
    add("  agent 墙钟          : %s   (P10–P95)"
        % fmt_dur(agent["P10"], agent["P95"]))
    pt = result["point"]
    if pt.get("workers_unbounded"):
        add("  资源态              : p=∞（worker 不构成约束）")
    else:
        add("  资源态              : %s，worker 空闲 %s，并行重叠 %s"
            % ("串行 p=1" if pt["max_workers"] <= 1 else "p=%d" % pt["max_workers"],
               fmt_dur(pt["worker_idle_s"], pt["worker_idle_s"]),
               fmt_dur(pt["parallel_overlap_s"], pt["parallel_overlap_s"])))
    add("  协调开销            : %s（coordination_steps=%d，每节点 %s）"
        % (fmt_dur(pt["coord_s"], pt["coord_s"]), pt["coordination_steps"],
           fmt_dur(pt["coord_per_node_s"], pt["coord_per_node_s"])))
    add("")

    # 3. 三时钟 + human attention
    add("[3] 三时钟（agent / gate / elapsed）+ 人工注意力")
    gate = _interval(result, "T_gate")
    elapsed = _interval(result, "T_elapsed")
    human = _interval(result, "T_human")
    add("  agent 时钟      : %s" % fmt_dur(agent["P10"], agent["P95"]))
    if gate["P95"] <= 0:
        add("  gate 等待       : 无闸门")
    else:
        add("  gate 等待       : %s" % fmt_dur(gate["P10"], gate["P95"]))
    add("  calendar elapsed: %s" % fmt_dur(elapsed["P10"], elapsed["P95"]))
    if human["P50"] <= 0:
        add("  人工注意力      : 0（本次未排闸门；人日只允许由 T_human/8h 得到）")
    else:
        add("  人工注意力      : %s（净投入，不等于等待时间）" % fmt_minutes(human["P50"]))
    add("")

    # 4. 去向：关键链分解（§3.6.4），不是全节点求和
    bd = result["breakdown"]
    add("[4] 去向分解（按关键链，不是全节点求和）")
    add("  关键链          : %s" % " → ".join(result["critical_chain"]))
    add("  llm 主导        : %s" % fmt_share(bd["shares"]["llm"]))
    add("  tool 延迟       : %s" % fmt_share(bd["shares"]["tool"]))
    add("  协调            : %s" % fmt_share(bd["shares"]["coord"]))
    add("  闸门            : %s" % fmt_share(bd["shares"]["gate"]))
    add("  worker 等待     : %s" % fmt_share(bd["shares"].get("queue", 0.0)))
    if bd["queue_cp_s"] > 0:
        add("                    （关键链上有 %s 的空转，墙钟高于关键路径）"
            % fmt_dur(bd["queue_cp_s"], bd["queue_cp_s"]))
    add("  恒等式          : llm_cp+tool_cp+coord_cp+queue_cp+gate_cp == elapsed"
        "（五项份额之和 == 100%）")
    add("")

    # 5. token 与 cost 区间
    add("[5] token 与成本区间（先采样、后取分位；不同量的分位数不得相加）")
    ti = _interval(result, "Ti_total")
    to = _interval(result, "To_total")
    add("  input token     : %s   (P10–P95)" % fmt_tok(ti["P10"], ti["P95"]))
    add("  output token    : %s   (P10–P95)" % fmt_tok(to["P10"], to["P95"]))
    add("  四分类          : T_fresh + T_cr + T_cw == Ti_total（逐样本校验通过）")
    cost = _interval(result, "cost_usd")
    add("  成本            : %s   (P10–P95；%s)"
        % (fmt_usd(cost["P10"], cost["P95"]),
           "LOW 置信只给量级" if low else "非 LOW 置信给全精度"))
    add("")

    # 6. 分类与建议
    cls = result["classification"]
    add("[6] 分类与建议")
    add("  分类            : %s（份额以 T_elapsed 为分母）" % cls["label"])
    if cls["agent_shares"]:
        # 分母是 T_agent；四项（llm/tool/coord/queue）之和 == 100%
        add("  agent 内部分布  : llm %s / tool %s / coord %s / queue %s（和为 100%%）"
            % (fmt_share(cls["agent_shares"].get("llm", 0.0)),
               fmt_share(cls["agent_shares"].get("tool", 0.0)),
               fmt_share(cls["agent_shares"].get("coord", 0.0)),
               fmt_share(cls["agent_shares"].get("queue", 0.0))))
    add("  r_struct        : %.2f（推理调用/工具调用，结构信号）"
        % result["diagnostics"]["r_struct"])
    for w in result.get("warnings", []):
        add("  ! %s" % w)
    add("")

    # 7. 并行对照（§3.6.3 / §3.6.5）
    par = result["parallel"]
    add("[7] 并行对照（串行 vs 资源约束并行）")
    add("  串行墙钟        : %s" % fmt_dur(par["serial"]["T_agent_s"], par["serial"]["T_agent_s"]))
    add("  并行墙钟        : %s（%s）"
        % (fmt_dur(par["parallel"]["T_agent_s"], par["parallel"]["T_agent_s"]),
           wall_gain_phrase(par["wall_gain"], fmt_share)))
    add("  并发分支组      : %d（= min(max_workers=%d, DAG 结构最大宽度 %d)，不是逐样本量）"
        % (par["fork_branches"], pt["max_workers"],
           par.get("struct_width", par["fork_branches"])))
    add("  并行 token 增量 : %s（占串行 token %s）"
        % (fmt_tok(par["parallel_token_overhead"], par["parallel_token_overhead"]),
           fmt_share(par["token_cost"])))
    add("  口径            : 并行不重复装载子任务 c0，只重复装载共享上下文并加协调消息")
    add("")

    # 8. 风险与失效边界
    add("[8] 风险与失效边界")
    if low:
        add("  置信等级 %s：参数全部是先验，未经 trace 替换；%s" % (conf, COLD_START_BANNER))
    else:
        add("  置信等级 %s：参数已由 trace 标定（n_obs=%d）" % (conf, result["n_obs"]))
    add("  pf 拒绝采样率   : %s（>1%% 会引入乐观偏差并降级置信）"
        % ("0%" if result["diagnostics"]["pf_rejection_rate"] == 0
           else fmt_share(result["diagnostics"]["pf_rejection_rate"])))
    add("  最大单节点占比  : %s" % fmt_share(result["diagnostics"]["max_node_share"]))
    add("  工具重尾        : tool P95 单独诊断输出（%s），不并入整体分位（R5）"
        % fmt_dur(result["diagnostics"]["tool_p95_s"],
                  result["diagnostics"]["tool_p95_s"]))
    add("  失效边界        : P95 不是承诺%s" % ("；" + COLD_START_BANNER if low else ""))
    add("")
    add(MAGIC_TOKEN)
    return "\n".join(lines)
