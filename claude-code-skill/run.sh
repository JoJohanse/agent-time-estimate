#!/usr/bin/env bash
# claude-code-skill/run.sh — agent-time-estimate 的 Claude Code 版启动器。
#
# 与 skills/agent-time-estimate/run.sh 的区别（只改环境守卫部分，业务代码零复制）：
#   1. 不 cd。目标脚本按绝对路径调用，sys.path / params 定位由包自己按 __file__ 解析
#      （loader.PARAMS_DIR），因此调用者的相对路径（--plan examples/plan.json）天然有效。
#   2. 不写死解释器路径。POSIX 顺序 `python3` → `python`，之后才追加 Windows 常见安装位置
#      （本机裸 python/python3 都是 WindowsApps 存根）。
#   3. 修掉 WindowsApps 守卫的空格绕过：旧实现用 "${PROBE_EXE%% *}" 取第一个空格前的部分，
#      `C:\Program Files\WindowsApps\python.exe` 会被截成 `C:\Program` 而放过。这里把
#      version 当最后一个字段、exe 取其余全部，再做小写化子串匹配。
#   4. 修掉归因错误：解释器先 probe 一次通过，之后目标脚本的任何退出码都归因到目标自身。
#      目标 rc=2 = argparse 用法/参数错误，文案明确说「不是解释器故障」；旧实现在这里遍历
#      完所有候选并报 "all N candidate interpreter(s) failed"，让 agent 去修环境。
#
# 不做的事：不校验业务语义、不改写 stdout、不吞 stderr。
#
# 用法：
#   bash run.sh --doctor                      打印解析出的 pack / target / 解释器
#   bash run.sh --selftest                    跑包内 selftest.py
#   bash run.sh estimate --task implement:6 --task test-run:3
#   bash run.sh estimate --plan examples/plan.json --format json
#   bash run.sh params
#
# 退出码：
#   0        成功（stdout 含 AGENT_ESTIMATE_OK；`-h/--help` 例外）
#   2        本启动器的环境守卫失败（无可用解释器 / 找不到包 / 目标输出违约）
#            **或**目标脚本自己以 2 退出（argparse 用法错误，stderr 会写明）
#   3..8     目标脚本的业务退出码，原样透传（3 输入非法 / 4 发散 / 5 漂移 /
#            6 样本不足 / 7 内部不变量 / 8 输出超限）
#
# 环境变量：
#   AGENT_ESTIMATE_HOME        直接指定包目录（含 scripts/agent_estimate/ 的那一层）
#   AGENT_ESTIMATE_PYTHON      额外/最高优先的解释器候选
#   AGENT_ESTIMATE_TARGET      覆盖目标脚本（验收脚本注入假目标用，验证退出码透传）
#   AGENT_ESTIMATE_TEST_CANDIDATES  测试钩子：冒号分隔，替换整个候选列表
#   CLAUDE_SKILL_DIR           兜底的本目录来源（BASH_SOURCE 不可用时）

set -u

MAGIC="AGENT_ESTIMATE_OK"
PROBE_PREFIX="AE_PROBE_OK"
PKG_REL="skills/agent-time-estimate/scripts/agent_estimate/__main__.py"

note() { printf 'run.sh: %s\n' "$*" >&2; }
die()  { printf 'run.sh: %s\n' "$*" >&2; exit 2; }

# ---------------------------------------------------------------------------
# 0. 自身目录（不用 cd 进入，只用来上溯定位包）
# ---------------------------------------------------------------------------
SELF_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
fi
if [ -z "$SELF_DIR" ]; then
  SELF_DIR="${CLAUDE_SKILL_DIR:-}"
fi
[ -n "$SELF_DIR" ] || die "无法确定本脚本所在目录。请用 'bash <skill-dir>/run.sh ...' 调用，或设置 CLAUDE_SKILL_DIR。"

# ---------------------------------------------------------------------------
# 1. 参数分流（在解释器探测之前处理，--doctor 不该因缺解释器而失败）
# ---------------------------------------------------------------------------
MODE="run"
if [ "${1:-}" = "--doctor" ]; then MODE="doctor"; shift
elif [ "${1:-}" = "--selftest" ]; then MODE="selftest"; shift
fi

# `-h/--help` 时目标只打印帮助、rc=0 且没有 magic token，不能当输出违约。
ALLOW_NO_MAGIC=0
for a in "$@"; do
  case "$a" in -h|--help) ALLOW_NO_MAGIC=1 ;; esac
done

# ---------------------------------------------------------------------------
# 2. 定位 skill 包（上溯，最多 6 层；对目录放在项目根还是 .claude/skills/ 都成立）
# ---------------------------------------------------------------------------
SKILL_PKG=""
try_pkg() {
  [ -n "${1:-}" ] || return 1
  [ -f "$1/scripts/agent_estimate/__main__.py" ] || return 1
  SKILL_PKG="$1"
  return 0
}

if [ -n "${AGENT_ESTIMATE_HOME:-}" ]; then
  try_pkg "$AGENT_ESTIMATE_HOME" || try_pkg "$AGENT_ESTIMATE_HOME/skills/agent-time-estimate" || true
fi

# 从 start 目录向上找：命中「项目根/skills/agent-time-estimate」或「包目录本身」即停。
walk_up_for_pkg() {
  d="$1"
  depth=0
  while [ -n "$d" ] && [ "$depth" -lt 6 ]; do
    TRIED="$TRIED $d"
    if [ -f "$d/$PKG_REL" ]; then SKILL_PKG="$d/skills/agent-time-estimate"; return 0; fi
    if [ -f "$d/scripts/agent_estimate/__main__.py" ]; then SKILL_PKG="$d"; return 0; fi
    nd="$(dirname "$d")"
    [ "$nd" = "$d" ] && return 1
    d="$nd"
    depth=$((depth + 1))
  done
  return 1
}

TRIED=""
if [ -z "$SKILL_PKG" ]; then walk_up_for_pkg "$SELF_DIR" || true; fi
# 个人安装到 ~/.claude/skills/ 时上溯找不到项目根；Claude Code 的 cwd 一般就是项目根，再试一次。
if [ -z "$SKILL_PKG" ] && [ "${PWD:-}" != "$SELF_DIR" ]; then walk_up_for_pkg "$PWD" || true; fi

[ -n "$SKILL_PKG" ] || die "找不到 agent-time-estimate 包（需要含 scripts/agent_estimate/__main__.py 的目录，或项目根下有 skills/agent-time-estimate/）。已上溯:$TRIED。可用 AGENT_ESTIMATE_HOME 指定，或从项目目录内调用。"

case "$MODE" in
  selftest) TARGET="$SKILL_PKG/scripts/selftest.py" ;;
  # AGENT_ESTIMATE_TARGET 只给验收脚本注入「假目标」用（验证业务码透传），产品路径不用它。
  run)      TARGET="${AGENT_ESTIMATE_TARGET:-$SKILL_PKG/scripts/agent_estimate/__main__.py}" ;;
  *)        TARGET="$SKILL_PKG/scripts/agent_estimate/__main__.py" ;;
esac
PROBE_SCRIPT="$SKILL_PKG/scripts/_probe.py"

[ -f "$TARGET" ] || die "目标脚本不存在：$TARGET"
[ -f "$PROBE_SCRIPT" ] || die "probe 脚本不存在：$PROBE_SCRIPT"

# ---------------------------------------------------------------------------
# 3. 解释器候选（顺序即优先级；去重）
# ---------------------------------------------------------------------------
CANDIDATES=()
SEEN=" "
add_cand() {
  [ -n "${1:-}" ] || return 0
  case "$SEEN" in *" $1 "*) return 0 ;; esac
  SEEN="$SEEN$1 "
  CANDIDATES+=("$1")
}

add_cand "${AGENT_ESTIMATE_PYTHON:-}"

if [ -n "${AGENT_ESTIMATE_TEST_CANDIDATES:-}" ]; then
  [ "$MODE" = "doctor" ] || note "WARNING AGENT_ESTIMATE_TEST_CANDIDATES 已设置（测试钩子，生产环境请取消）"
  OLD_IFS="$IFS"; IFS=':'
  for c in $AGENT_ESTIMATE_TEST_CANDIDATES; do add_cand "$c"; done
  IFS="$OLD_IFS"
else
  # POSIX 优先：这两条在任何正常 Unix 上都对；Windows 上会命中 Store 存根并被 probe 拦下。
  for name in python3 python; do
    p="$(command -v "$name" 2>/dev/null || true)"
    add_cand "$p"
  done
  # Windows：裸 python 多为 WindowsApps 存根，补上常见真实安装位置（顺序在 python3/python 之后）。
  if [ "${OS:-}" = "Windows_NT" ] || [ -d "/c/ProgramData" ]; then
    add_cand "/c/ProgramData/miniconda3/python.exe"
    add_cand "/c/ProgramData/anaconda3/python.exe"
    add_cand "${HOME:-}/miniconda3/python.exe"
    add_cand "${HOME:-}/anaconda3/python.exe"
    for p in /c/Python3*/python.exe "${LOCALAPPDATA:-/nonexistent}"/Programs/Python/Python3*/python.exe; do
      [ -e "$p" ] && add_cand "$p"
    done
  fi
fi

# ---------------------------------------------------------------------------
# 4. probe：解释器可用 && 不是 WindowsApps 存根
#    输出格式固定为 "AE_PROBE_OK <sys.executable> <version>"，exe 里可以有空格。
# ---------------------------------------------------------------------------
DIAG=""
PROBE_EXE=""
PROBE_VER=""

probe_ok() {
  cand="$1"
  out="$("$cand" "$PROBE_SCRIPT" 2>/dev/null)"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    DIAG="$DIAG
  - $cand: probe rc=$rc（WindowsApps 存根常见 rc=49；也可能是坏解释器）"
    return 1
  fi
  if [ -z "$out" ]; then
    DIAG="$DIAG
  - $cand: probe stdout 为空（存根/非 Python 常见表现）"
    return 1
  fi
  case "$out" in
    "$PROBE_PREFIX "*) ;;
    *) DIAG="$DIAG
  - $cand: probe 输出前缀不符：$out"
       return 1 ;;
  esac
  rest="${out#"$PROBE_PREFIX "}"
  # version 是最后一个字段；exe 是其余全部 → 路径含空格也不会被截断（旧实现的空格绕过）
  PROBE_VER="${rest##* }"
  if [ "$PROBE_VER" = "$rest" ]; then
    PROBE_EXE="$rest"
    PROBE_VER="unknown"
  else
    PROBE_EXE="${rest% *}"
  fi
  if [ -z "$PROBE_EXE" ]; then
    DIAG="$DIAG
  - $cand: probe 未报告解释器路径"
    return 1
  fi
  case "$(printf '%s' "$PROBE_EXE" | tr 'A-Z' 'a-z')" in
    *windowsapps*)
      DIAG="$DIAG
  - $cand: probe 解析到 WindowsApps 存根：$PROBE_EXE"
      return 1 ;;
  esac
  # 版本闸门：项目按 3.11+ 验证；低于 3.8 直接跳过，3.8–3.10 只警告。
  major="${PROBE_VER%%.*}"
  minor="${PROBE_VER#*.}"; minor="${minor%%.*}"
  case "$major$minor" in
    *[!0-9]*|"") return 0 ;;   # 解析不了就只信 probe，不猜版本
  esac
  if [ "$major" -lt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -lt 8 ]; }; then
    DIAG="$DIAG
  - $cand: Python $PROBE_VER 过低（需要 >= 3.8）"
    return 1
  fi
  if [ "$major" -eq 3 ] && [ "$minor" -lt 11 ]; then
    note "WARNING 解释器 $PROBE_VER < 3.11（本项目在 3.11+ 上验证过）"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# 5. 运行目标并分类退出码（解释器已验证，之后任何失败都属于目标脚本）
# ---------------------------------------------------------------------------
run_target() {
  cand="$1"; shift
  TMPD="$(mktemp -d "${TMPDIR:-/tmp}/agent_estimate.XXXXXX")" || die "mktemp 失败"
  OUT="$TMPD/out"; ERR="$TMPD/err"
  trap 'rm -rf "$TMPD"' EXIT

  "$cand" "$TARGET" "$@" >"$OUT" 2>"$ERR"
  rc=$?
  size="$(wc -c <"$OUT" 2>/dev/null | tr -d ' ')"
  [ -n "$size" ] || size=0

  case "$rc" in
    0)
      if [ "$ALLOW_NO_MAGIC" -eq 1 ]; then
        cat "$ERR" >&2; cat "$OUT"; exit 0
      fi
      if [ "$size" -eq 0 ]; then
        note "目标脚本 rc=0 但 stdout 为空。解释器已验证可用（$PROBE_EXE $PROBE_VER），这是目标侧输出契约问题，不是环境故障。"
        cat "$ERR" >&2
        exit 2
      fi
      if ! grep -q -- "$MAGIC" "$OUT"; then
        note "目标脚本 stdout 缺少 magic token $MAGIC。解释器已验证可用（$PROBE_EXE $PROBE_VER），这是目标侧输出契约问题，不是环境故障。"
        cat "$ERR" >&2
        exit 2
      fi
      cat "$ERR" >&2
      cat "$OUT"
      exit 0
      ;;
    2)
      note "目标脚本自己以 rc=2 退出：这是**参数/用法错误**（argparse 拒绝了命令行），不是解释器故障。"
      note "解释器已验证可用：$PROBE_EXE ($PROBE_VER)。请修正命令参数，不要去查环境。"
      cat "$ERR" >&2
      cat "$OUT"
      exit 2
      ;;
    3|4|5|6|7|8)
      # 业务拒绝：原样透传，不再尝试下一个候选（旧实现行为一致，这里保持）。
      cat "$ERR" >&2
      cat "$OUT"
      exit "$rc"
      ;;
    *)
      note "目标脚本以非约定退出码 rc=$rc 退出（产品只承诺 0/2/3–8；1 是 .verify 的回归码，产品永不产出）。"
      note "解释器已验证可用：$PROBE_EXE ($PROBE_VER)。"
      cat "$ERR" >&2
      exit 2
      ;;
  esac
}

# ---------------------------------------------------------------------------
# 6. 主循环
# ---------------------------------------------------------------------------
ATTEMPTED=0
for cand in "${CANDIDATES[@]}"; do
  if [ ! -x "$cand" ] && ! command -v "$cand" >/dev/null 2>&1; then
    DIAG="$DIAG
  - $cand: 不存在或不可执行"
    continue
  fi
  ATTEMPTED=$((ATTEMPTED + 1))
  probe_ok "$cand" || continue
  note "解释器 OK: $PROBE_EXE ($PROBE_VER)"
  note "包目录: $SKILL_PKG"

  if [ "$MODE" = "doctor" ]; then
    printf 'pack=%s\n' "$SKILL_PKG"
    printf 'target=%s\n' "$TARGET"
    printf 'interp=%s\n' "$cand"
    printf 'version=%s\n' "$PROBE_VER"
    exit 0
  fi

  run_target "$cand" "$@"
  # run_target 总是 exit，不会回到这里
done

if [ "$ATTEMPTED" -eq 0 ]; then
  die "没有可尝试的解释器候选（列表：${CANDIDATES[*]:-空}）。用 AGENT_ESTIMATE_PYTHON 指定一个 Python >= 3.8。"
fi
die "全部 $ATTEMPTED 个候选解释器都没通过 probe（rc/stdout/前缀/WindowsApps 守卫）。诊断：$DIAG
  修复提示：设 AGENT_ESTIMATE_PYTHON=/path/to/python 指向一个真实解释器（>= 3.8）。"
