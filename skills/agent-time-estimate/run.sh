#!/usr/bin/env bash
# run.sh — agent-estimate 外部启动器（S0 交付物，PLAN §6.2）。
#
# skill 包内的副本：与 outputs/agent-time-estimate/run.sh（S0 原件，仍被 .verify/ 用）
# 逐字节相同。默认目标 `scripts/agent_estimate/__main__.py` 本来就是包内相对路径，
# `scripts/_probe.py` 也已随包复制，因此无需改路径即可运行。
#
# 职责：在解释器之外做环境守卫。裸 `python` 在本机是 WindowsApps 存根（rc=49、零字节），
# 且「脚本内自检」不可达，因此解释器解析与三断言必须在这里完成。
#
# 算法：
#   1. 按显式候选列表找解释器；每个候选先跑 probe：
#        rc==0 && stdout 非空 && 以 AE_PROBE_OK 开头 && executable 不在 WindowsApps 下
#   2. 用通过的候选运行目标脚本：
#        rc==0 && stdout 非空 && 含 AGENT_ESTIMATE_OK
#   3. 任一候选失败则尝试下一个；全部失败 → stderr 诊断，exit 2
#
# 不得把 stdout 管道给 head/wc/sed（会吞掉 rc 与空输出）。
#
# 用法：
#   ./run.sh --selftest
#   ./run.sh estimate --plan plan.json
#   ./run.sh calibrate --obs traces.jsonl --out params/local.json
#   ./run.sh coverage --obs holdout.jsonl --params params/local.json
#   ./run.sh params [--params params/local.json]
#
# 环境变量：
#   AGENT_ESTIMATE_PYTHON            额外候选解释器（优先级最高）
#   AGENT_ESTIMATE_TARGET            覆盖目标脚本路径（默认 scripts/agent_estimate/__main__.py）
#   AGENT_ESTIMATE_TEST_CANDIDATES   仅 S0 测试用：冒号分隔，整体替换候选列表；非 --selftest 调用时打警告
#
# 退出码：0 成功；2 环境守卫失败（无可用解释器 / 目标脚本失败 / stdout 不含 magic token）。
# 目标脚本自身的退出码（3–8）会被原样透传。

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || { echo "run.sh: cannot cd to $SCRIPT_DIR" >&2; exit 2; }

MAGIC="AGENT_ESTIMATE_OK"
PROBE_PREFIX="AE_PROBE_OK"
TARGET_DEFAULT="scripts/agent_estimate/__main__.py"
SELFTEST_TARGET="scripts/selftest.py"

# ---- 参数分流：--selftest 走最小自检脚本，其余走产品入口 ----
if [ "${1:-}" = "--selftest" ]; then
  TARGET="$SELFTEST_TARGET"
  SELFTEST=1
  shift
else
  TARGET="${AGENT_ESTIMATE_TARGET:-$TARGET_DEFAULT}"
  SELFTEST=0
fi

# ---- 显式候选列表（顺序即优先级）----
# AGENT_ESTIMATE_TEST_CANDIDATES 仅用于 S0 验收「移走全部候选」的等价测试（冒号分隔）；
# 生产环境不设置。名字带 TEST_，且非 --selftest 调用时打一行警告。
if [ -n "${AGENT_ESTIMATE_TEST_CANDIDATES:-}" ]; then
  if [ "$SELFTEST" -eq 0 ]; then
    echo "run.sh: WARNING AGENT_ESTIMATE_TEST_CANDIDATES is set (test hook; unset it in production)" >&2
  fi
  IFS=':' read -r -a CANDIDATES <<< "$AGENT_ESTIMATE_TEST_CANDIDATES"
else
  CANDIDATES=()
  if [ -n "${AGENT_ESTIMATE_PYTHON:-}" ]; then
    CANDIDATES+=("$AGENT_ESTIMATE_PYTHON")
  fi
  CANDIDATES+=(
    "/c/ProgramData/miniconda3/python.exe"
    "/c/Program Files/LibreOfficePortable/program/python.exe"
    "/c/Users/admin/AppData/Local/LibreOfficePortable/program/python.exe"
  )
fi

PROBE_SCRIPT="scripts/_probe.py"

fail() {
  echo "run.sh: $*" >&2
  exit 2
}

[ -f "$TARGET" ] || fail "target script not found: $TARGET (set AGENT_ESTIMATE_TARGET to override)"

echo "run.sh: target=$TARGET" >&2
ATTEMPTED=0

for cand in "${CANDIDATES[@]}"; do
  # 跳过不存在的候选，但 PATH 上可解析的名字允许（command -v）
  if [ ! -x "$cand" ] && ! command -v "$cand" >/dev/null 2>&1; then
    echo "run.sh: skip (not found): $cand" >&2
    continue
  fi
  ATTEMPTED=$((ATTEMPTED + 1))

  # ---- probe：解释器可用且不是 WindowsApps 存根 ----
  PROBE_OUT="$("$cand" "$PROBE_SCRIPT" 2>/dev/null)"
  PROBE_RC=$?
  if [ "$PROBE_RC" -ne 0 ] || [ -z "$PROBE_OUT" ]; then
    echo "run.sh: probe failed rc=$PROBE_RC (empty stdout) for: $cand" >&2
    continue
  fi
  case "$PROBE_OUT" in
    "$PROBE_PREFIX"*) ;;
    *) echo "run.sh: probe output mismatch for $cand: $PROBE_OUT" >&2; continue ;;
  esac
  PROBE_EXE="${PROBE_OUT#"$PROBE_PREFIX "}"
  PROBE_EXE="${PROBE_EXE%% *}"
  case "$PROBE_EXE" in
    *WindowsApps*) echo "run.sh: probe resolved to WindowsApps stub: $PROBE_EXE" >&2; continue ;;
  esac
  echo "run.sh: interpreter OK: $PROBE_EXE ($(echo "$PROBE_OUT" | awk '{print $3}'))" >&2

  # ---- 运行目标：stdout 落盘再检查（不经管道），rc 与内容同时断言 ----
  OUT_FILE="$(mktemp "${TMPDIR:-/tmp}/agent_estimate.XXXXXX")"
  "$cand" "$TARGET" "$@" >"$OUT_FILE" 2>"${OUT_FILE}.err"
  RUN_RC=$?
  OUT_SIZE="$(wc -c <"$OUT_FILE" 2>/dev/null || echo 0)"
  if [ "$RUN_RC" -ne 0 ]; then
    echo "run.sh: target exited rc=$RUN_RC for $cand" >&2
    cat "${OUT_FILE}.err" >&2
    # 目标脚本自身的退出码（3–8）是业务拒绝，直接透传，不再尝试下一个候选
    if [ "$RUN_RC" -ge 3 ] && [ "$RUN_RC" -le 8 ]; then
      cat "$OUT_FILE"
      rm -f "$OUT_FILE" "${OUT_FILE}.err"
      exit "$RUN_RC"
    fi
    rm -f "$OUT_FILE" "${OUT_FILE}.err"
    continue
  fi
  if [ "$OUT_SIZE" -eq 0 ]; then
    echo "run.sh: target produced empty stdout for $cand" >&2
    cat "${OUT_FILE}.err" >&2
    rm -f "$OUT_FILE" "${OUT_FILE}.err"
    continue
  fi
  if ! grep -q "$MAGIC" "$OUT_FILE"; then
    echo "run.sh: stdout lacks magic token $MAGIC for $cand" >&2
    cat "${OUT_FILE}.err" >&2
    rm -f "$OUT_FILE" "${OUT_FILE}.err"
    continue
  fi

  # ---- 全部断言通过：原样输出 stdout，透传 rc=0 ----
  cat "${OUT_FILE}.err" >&2
  cat "$OUT_FILE"
  rm -f "$OUT_FILE" "${OUT_FILE}.err"
  exit 0
done

if [ "$ATTEMPTED" -eq 0 ]; then
  fail "no candidate interpreter found. Tried: ${CANDIDATES[*]} . Set AGENT_ESTIMATE_PYTHON to a working python (>=3.11)."
else
  fail "all $ATTEMPTED candidate interpreter(s) failed the three assertions (rc/stdout/magic). See diagnostics above."
fi
