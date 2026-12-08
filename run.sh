#!/usr/bin/env bash
# run.sh — 仓库根入口，委托给 skills/agent-time-estimate/run.sh。
#
# 真正的环境守卫（解释器候选解析 + rc/stdout/magic 三断言）在 skill 包内那份里，
# 这里只做两件事：
#   1. 把相对路径参数（--plan FILE / --params FILE）解析成绝对路径。
#      因为 skill 版 run.sh 会 cd 到包目录，否则 ./run.sh 的相对路径会失效。
#   2. 转发并原样透传退出码。
#
# 用法与 skill 包内一致：
#   ./run.sh --selftest
#   ./run.sh estimate --task implement:6 --task test-run:3
#   ./run.sh estimate --plan examples/plan.json

set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="$REPO_ROOT/skills/agent-time-estimate/run.sh"

if [ ! -f "$TARGET" ]; then
  echo "run.sh: skill launcher not found: $TARGET" >&2
  exit 2
fi

# 把 --plan / --params 后面跟的相对路径转成绝对路径
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --plan|--params)
      ARGS+=("$1")
      if [ $# -ge 2 ]; then
        case "$2" in
          /*) ARGS+=("$2") ;;
          *)  ARGS+=("$PWD/$2") ;;
        esac
        shift
      fi
      ;;
    --plan=*|--params=*)
      opt="${1%%=*}"
      val="${1#*=}"
      case "$val" in
        /*) ARGS+=("$1") ;;
        *)  ARGS+=("$opt=$PWD/$val") ;;
      esac
      ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done

exec bash "$TARGET" "${ARGS[@]}"
