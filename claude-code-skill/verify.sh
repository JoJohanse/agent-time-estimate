#!/usr/bin/env bash
# claude-code-skill/verify.sh — 本目录的可重复验收脚本。
#
# 跑完打印 PASS/FAIL 清单，任一 FAIL 则退出 1。不修改仓库内任何已有文件；
# 临时夹具写在 <项目根>/tmp/ae-verify.<pid>/（.gitignore 已忽略 tmp/），退出时删除。
#
# 用法：bash verify.sh
# 依赖：bash（Git Bash / POSIX 均可）。不需要外部 Python —— 解释器由 run.sh --doctor 解析。

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN="$HERE/run.sh"
PASS=0
FAIL=0

ok() { printf 'PASS  %s\n' "$*"; PASS=$((PASS + 1)); }
no() { printf 'FAIL  %s\n' "$*"; FAIL=$((FAIL + 1)); }

# --- 解析包目录与解释器（run.sh 自己是唯一真源） ---------------------------
DOC="$(bash "$RUN" --doctor 2>/dev/null)"
if [ -z "$DOC" ]; then
  echo "FATAL run.sh --doctor 失败，无法继续" >&2
  exit 1
fi
PKG="$(printf '%s\n' "$DOC" | sed -n 's/^pack=//p')"
PY="$(printf '%s\n' "$DOC" | sed -n 's/^interp=//p')"
ROOT="$(cd "$PKG/../.." && pwd)"
WORK="$ROOT/tmp/ae-verify.$$"
mkdir -p "$WORK" || { echo "FATAL 无法创建 $WORK" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT

echo "pack=$PKG"
echo "interp=$PY"
echo "root=$ROOT"
echo

# 1. estimate text
out="$(bash "$RUN" estimate --task implement:6 --task test-run:3 2>/dev/null)"; rc=$?
if [ "$rc" -eq 0 ] && printf '%s' "$out" | grep -q 'AGENT_ESTIMATE_OK' && printf '%s' "$out" | grep -q 'agent 墙钟'; then
  ok "estimate --task text: rc=0，含 magic 与「agent 墙钟」"
else
  no "estimate --task text: rc=$rc"
fi

# 2. estimate json（相对路径 plan）
out="$(cd "$ROOT" && bash "$RUN" estimate --plan examples/plan.json --format json 2>/dev/null)"; rc=$?
printf '%s' "$out" >"$WORK/j.json"
jstat="$("$PY" -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));print(d['status'],d['samples'],len(d['plan']['tasks']))" "$WORK/j.json" 2>&1)"
case "$jstat" in
  "AGENT_ESTIMATE_OK 10000 6") ok "estimate --format json: rc=$rc，合法 JSON，status/samples/tasks=$jstat" ;;
  *) no "estimate --format json: rc=$rc，解析结果异常：$jstat" ;;
esac

# 3. --plan 相对路径（从项目根调用，不 cd 进 skill 目录）
out="$(cd "$ROOT" && bash "$RUN" estimate --plan examples/plan.json 2>/dev/null)"; rc=$?
case "$rc:$out" in
  0:*AGENT_ESTIMATE_OK*) ok "--plan 相对路径 examples/plan.json: rc=0" ;;
  *) no "--plan 相对路径: rc=$rc" ;;
esac

# 4. --plan 绝对路径
out="$(bash "$RUN" estimate --plan "$ROOT/examples/plan.json" 2>/dev/null)"; rc=$?
case "$rc:$out" in
  0:*AGENT_ESTIMATE_OK*) ok "--plan 绝对路径: rc=0" ;;
  *) no "--plan 绝对路径: rc=$rc" ;;
esac

# 5. plan 内含 c0:"8k" → rc=3
printf '{"schema_version":"2.0","c0":"8k","tasks":[{"id":"a","type":"implement","size":4}]}\n' >"$WORK/bad_plan.json"
err="$(bash "$RUN" estimate --plan "$WORK/bad_plan.json" 2>&1 >/dev/null)"; rc=$?
if [ "$rc" -eq 3 ] && printf '%s' "$err" | grep -q "c0"; then
  ok "plan 含 c0:\"8k\" → rc=3（stderr 指向 c0 字段）"
else
  no "plan 含 c0:\"8k\": rc=$rc"
fi

# 5b. L2 参数文件 c0:"8k" → rc=3（真正走单位校验，而不是未知字段白名单）
printf '{"work_types":{"implement":{"c0":"8k"}}}\n' >"$WORK/bad_params.json"
err="$(bash "$RUN" estimate --task implement:4 --params "$WORK/bad_params.json" 2>&1 >/dev/null)"; rc=$?
if [ "$rc" -eq 3 ] && printf '%s' "$err" | grep -q "整数"; then
  ok "L2 参数 c0:\"8k\" → rc=3（单位校验拒绝 k 后缀）"
else
  no "L2 参数 c0:\"8k\": rc=$rc"
fi

# 6. --bogus → rc=2，且归因到参数错误
err="$(bash "$RUN" estimate --bogus 2>&1 >/dev/null)"; rc=$?
if [ "$rc" -eq 2 ] && printf '%s' "$err" | grep -q "参数/用法错误" && ! printf '%s' "$err" | grep -q "candidate interpreter"; then
  ok "--bogus → rc=2，文案指向参数错误、未误报解释器故障"
else
  no "--bogus: rc=$rc（归因不符：$err）"
fi

# 7. 环境守卫：rc=49 存根 / WindowsApps 路径含空格
printf '#!/bin/sh\nexit 49\n' >"$WORK/fake_stub"; chmod +x "$WORK/fake_stub"
err="$(AGENT_ESTIMATE_TEST_CANDIDATES="$WORK/fake_stub" bash "$RUN" estimate --task plan:1 2>&1 >/dev/null)"; rc=$?
if [ "$rc" -eq 2 ] && printf '%s' "$err" | grep -q "rc=49"; then
  ok "守卫：rc=49 空输出存根 → rc=2，诊断点名 rc=49"
else
  no "守卫：存根未被拦下 rc=$rc"
fi

printf '#!/bin/sh\necho "AE_PROBE_OK C:\\\\Program Files\\\\WindowsApps\\\\python.exe 3.13.0"\n' >"$WORK/fake_winapps"
chmod +x "$WORK/fake_winapps"
err="$(AGENT_ESTIMATE_TEST_CANDIDATES="$WORK/fake_winapps" bash "$RUN" estimate --task plan:1 2>&1 >/dev/null)"; rc=$?
if [ "$rc" -eq 2 ] && printf '%s' "$err" | grep -q "WindowsApps"; then
  ok "守卫：WindowsApps 路径含空格 → rc=2，未被空格绕过"
else
  no "守卫：空格绕过 rc=$rc"
fi

# 8. SKILL.md：前 3 字节 ---，无 BOM，description 预算
first3="$(head -c 3 "$HERE/SKILL.md")"
if [ "$first3" = "---" ]; then ok "SKILL.md 前 3 字节 = --- （无 BOM）"; else no "SKILL.md 前 3 字节 = [$first3]"; fi
dcheck="$("$PY" -c "
import sys
raw=open(sys.argv[1],'rb').read()
t=raw.decode('utf-8'); lines=t.splitlines()
assert lines[0]=='---'
desc=[l for l in lines[1:] if l.startswith('description:')][0].split(':',1)[1].strip()
need=['耗时','token','成本','排期']
print(len(desc), all(k in desc[:100] for k in need))
" "$HERE/SKILL.md" 2>&1)"
case "$dcheck" in
  *" True") ok "description $dcheck（长度 触发词前100 命中）" ;;
  *) no "description 检查：$dcheck" ;;
esac

# 9. 防漂移：目录内不得有包副本；SKILL.md 的 11 类工作类型必须与 params/work_types.json 一致
if [ -d "$HERE/scripts/agent_estimate" ] || [ -d "$HERE/params" ]; then
  no "防漂移：本目录出现包副本（scripts/agent_estimate 或 params）"
else
  ok "防漂移：无包副本，直接引用 $PKG"
fi
dcheck="$("$PY" -c "
import json,sys,re
pkg, skill = sys.argv[1], sys.argv[2]
wt=json.load(open(pkg+'/params/work_types.json',encoding='utf-8'))['work_types']
doc=open(skill,encoding='utf-8').read()
rows=dict(re.findall(r'^\| \`([a-z-]+)\` \| ([A-Za-z-]+) \|', doc, re.M))
want={k:v['unit'] for k,v in wt.items()}
print('match' if rows==want else 'DIFF rows=%r want=%r'%(rows,want))
" "$PKG" "$HERE/SKILL.md" 2>&1)"
case "$dcheck" in
  match) ok "防漂移：SKILL.md 的 11 类 type/unit 与 params/work_types.json 完全一致" ;;
  *) no "防漂移：$dcheck" ;;
esac

# 9b. 业务码透传：假目标退出 5 / 7（AGENT_ESTIMATE_TARGET 只给验收用）
printf 'import sys\nprint("AGENT_ESTIMATE_OK")\nsys.exit(5)\n' >"$WORK/t5.py"
AGENT_ESTIMATE_TARGET="$WORK/t5.py" bash "$RUN" estimate --task plan:1 >/dev/null 2>&1; rc=$?
[ "$rc" -eq 5 ] && ok "业务码透传：假目标 rc=5 → 5" || no "业务码透传：rc=5 被改成 $rc"
printf 'import sys\nprint("AGENT_ESTIMATE_OK")\nsys.exit(7)\n' >"$WORK/t7.py"
AGENT_ESTIMATE_TARGET="$WORK/t7.py" bash "$RUN" estimate --task plan:1 >/dev/null 2>&1; rc=$?
[ "$rc" -eq 7 ] && ok "业务码透传：假目标 rc=7 → 7" || no "业务码透传：rc=7 被改成 $rc"

# 9c. 从子目录 cwd 调，相对路径仍有效（证明没有 cd 打断调用者）
out="$(cd "$ROOT/examples" && bash "$RUN" estimate --plan plan.json 2>/dev/null)"; rc=$?
case "$rc:$out" in
  0:*AGENT_ESTIMATE_OK*) ok "子目录 cwd：examples/ 下用相对 --plan → rc=0" ;;
  *) no "子目录 cwd：rc=$rc" ;;
esac

# 9d. 合法路径含空格不得被误杀（解释器路径 / plan 文件路径各一）
mkdir -p "$WORK/py dir"
{
  printf '#!/bin/sh\n'
  printf 'case "$1" in\n'
  printf '  *_probe.py) echo "AE_PROBE_OK C:\\\\Program Files\\\\RealPython\\\\python.exe 3.13.12"; exit 0 ;;\n'
  printf 'esac\n'
  printf 'exec "%s" "$@"\n' "$PY"
} >"$WORK/py dir/python shim"
chmod +x "$WORK/py dir/python shim"
out="$(AGENT_ESTIMATE_TEST_CANDIDATES="$WORK/py dir/python shim" bash "$RUN" estimate --task plan:1 2>/dev/null)"; rc=$?
case "$rc:$out" in
  0:*AGENT_ESTIMATE_OK*) ok "含空格路径：合法的 'Program Files' 解释器路径未被误杀 → rc=0" ;;
  *) no "含空格路径：合法解释器被误杀 rc=$rc" ;;
esac

mkdir -p "$WORK/plan dir"
cp "$ROOT/examples/plan.json" "$WORK/plan dir/my plan.json"
out="$(bash "$RUN" estimate --plan "$WORK/plan dir/my plan.json" 2>/dev/null)"; rc=$?
case "$rc:$out" in
  0:*AGENT_ESTIMATE_OK*) ok "含空格路径：plan 文件路径带空格 → rc=0" ;;
  *) no "含空格路径：plan 路径带空格 rc=$rc" ;;
esac

# 10. 原有测试仍全绿（11 秒）
pyt="$(cd "$PKG" && "$PY" -m pytest tests/ -q 2>&1 | tail -2)"
case "$pyt" in
  *"88 passed"*) ok "原有测试：$(printf '%s' "$pyt" | tr '\n' ' ')" ;;
  *) no "原有测试：$pyt" ;;
esac

echo
echo "==== $PASS passed, $FAIL failed ===="
[ "$FAIL" -eq 0 ] || exit 1
