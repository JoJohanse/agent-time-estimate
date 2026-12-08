# claude-code-skill — agent-time-estimate 的 Claude Code 适配层

把仓库里的 `skills/agent-time-estimate/` 包装成一个 **Claude Code skill**：一个 `SKILL.md`
（给 agent 看的使用说明）+ 一个可移植 `run.sh`（解释器守卫）。业务代码一行没改、一份没复制。

```
claude-code-skill/
├── SKILL.md      Claude Code skill 入口。frontmatter 只有 name / description / allowed-tools，
│                 description 前 100 字是触发词（耗时 / token / 成本 / 排期）。正文 75 行，
│                 因为 skill 一旦被触发，正文会常驻后续所有轮次。
├── run.sh        可移植启动器。不 cd、不写死解释器、区分「参数错误」与「环境故障」。
├── verify.sh     本目录的验收脚本：19 项断言，PASS/FAIL 逐条打印，失败退出 1。
└── README.md     本文件。
```

被引用（**不复制**）：

```
skills/agent-time-estimate/
├── scripts/agent_estimate/   ← 产品代码，run.sh 的默认目标
├── scripts/_probe.py         ← 解释器探针
├── scripts/selftest.py       ← run.sh --selftest
└── params/                   ← 11 类工作参数 / 模型档 / 价格表
```

## 装到 Claude Code

⚠️ **本机没有安装 Claude Code（`~/.claude/` 不存在），所以下面每一步都未经 Claude Code 实测。**
结构按官方文档（code.claude.com 的 skills 页）写，但"能不能被自动发现、能不能自动触发"需要装好之后确认。

**项目级**（跟着仓库走，团队共用）：

```bash
mkdir -p .claude/skills
mv claude-code-skill .claude/skills/agent-time-estimate      # 整个目录搬过去，不是复制内容
```

**个人级**（所有项目可用）：

```bash
mkdir -p ~/.claude/skills
mv claude-code-skill ~/.claude/skills/agent-time-estimate
# 个人安装时 skill 目录不在项目里，run.sh 上溯找不到包 → 需要指路：
export AGENT_ESTIMATE_HOME=/path/to/agent-time-estimate
# 或者在项目内调用时，run.sh 会退而从 cwd 上溯（Claude Code 的 cwd 通常就是项目根）
```

`run.sh` 定位包目录的顺序（最多上溯 6 层，因此两种安装位置都不需要改脚本）：

1. `$AGENT_ESTIMATE_HOME`（含 `scripts/agent_estimate/` 的那一层，或它下面的 `skills/agent-time-estimate`）
2. 从**本脚本所在目录**上溯：命中 `<root>/skills/agent-time-estimate/scripts/agent_estimate/__main__.py`
3. 从**调用者 cwd** 上溯：同上

### `${CLAUDE_SKILL_DIR}` 没展开怎么办

`SKILL.md` 的示例用的是 `bash "${CLAUDE_SKILL_DIR}/run.sh" ...`。如果装的 Claude Code 版本不展开这个
变量（老版本 / 非 skill 上下文），它会变成空串，命令退化成 `bash "/run.sh"` 直接失败——**这是调用侧的
问题，`run.sh` 内部的兜底救不了**。

判据：报 `No such file or directory: /run.sh` 就是没展开。此时改用项目内相对路径，无条件成立：

```bash
bash .claude/skills/agent-time-estimate/run.sh estimate --task implement:6 --task test-run:3
```

（个人安装则用 `~/.claude/skills/agent-time-estimate/run.sh`，配合 `AGENT_ESTIMATE_HOME`。）

## 为什么引用而不是复制

复制两份代码 = 两份会各自漂移的真相。上游修了单位校验、改了参数表，适配目录里的副本不会跟着变，
而 agent 又看不到这种不一致（它只会拿到一个"看起来能跑"的答案）。所以这里只引用。

防漂移机制（`verify.sh` 里的两项，任一失败即 FAIL）：

1. **结构断言**：本目录不得出现 `scripts/agent_estimate/` 或 `params/`——出现即说明有人复制了。
2. **文档-参数一致性**：`SKILL.md` 里那 11 类工作类型的 type 与 size 单位，必须和
   `params/work_types.json` 完全一致。这是最容易静默过期的地方（上游改了单位，说明文字没改）。

如果将来真的必须复制（比如要发到无法访问仓库的机器），必须同时加一份校验和清单并在 `verify.sh` 里比对——
现在是零复制，所以不需要。

## 启动器行为

解释器探测顺序：`$AGENT_ESTIMATE_PYTHON` → `command -v python3` → `command -v python` →
Windows 常见安装位置（`/c/ProgramData/miniconda3/python.exe`、anaconda、`~/miniconda3`、`/c/Python3*`）。
每个候选先跑 `scripts/_probe.py`，要求 **rc=0 + stdout 非空 + 前缀 `AE_PROBE_OK` + `sys.executable` 不在 WindowsApps 下**。

三个和旧启动器不同的地方：

| 问题 | `skills/agent-time-estimate/run.sh` | 本目录 `run.sh` |
|---|---|---|
| WindowsApps 守卫被空格绕过 | `PROBE_EXE="${PROBE_EXE%% *}"` → `C:\Program Files\WindowsApps\python.exe` 被截成 `C:\Program` | version 取最后一个字段、exe 取其余全部，再小写化匹配；路径含空格不再绕过 |
| `--bogus` 被误报成环境故障 | 目标 rc=2 → 继续试下一个候选 → `all N candidate interpreter(s) failed` | 解释器先 probe 通过，之后**任何**目标退出码都归因目标；rc=2 明确打印「参数/用法错误，不是解释器故障」 |
| 相对路径 | `cd "$SCRIPT_DIR"`，所以仓库根 `run.sh` 得手动把 `--plan` 转绝对路径 | 不 cd，目标按绝对路径调用（包自己按 `__file__` 定位 `params/`），`--plan examples/plan.json` 直接用 |

退出码：`0` 成功（stdout 含 `AGENT_ESTIMATE_OK`；`-h/--help` 例外）／`2` 本启动器守卫失败**或**目标自己以 2 退出／
`3..8` 原样透传（3 输入非法、4 发散、5 漂移、6 样本不足、7 内部不变量、8 输出超限）。
其他退出码（如 1、49、127）视为非约定 → 2，并在 stderr 说明「产品只承诺 0/2/3–8」。

其他开关：`--doctor`（打印 pack / target / 解释器 / 版本后退出）、`--selftest`（跑包内 `selftest.py`）。

`AGENT_ESTIMATE_TEST_CANDIDATES` 是测试钩子（冒号分隔，整体替换候选列表），生产环境不要设。

## 验收

```bash
bash claude-code-skill/verify.sh
```

覆盖（19 项）：text / json 各一次、`--plan` 相对与绝对路径、**子目录 cwd** 下的相对路径、
plan 与 L2 参数各一条 `c0:"8k"` → rc=3、`--bogus` → rc=2 且归因正确、rc=49 存根与
WindowsApps-含空格两条守卫、**合法含空格路径不被误杀**（解释器路径与 plan 路径各一）、
**业务码 5 / 7 透传**、`SKILL.md` 前 3 字节与 description 预算、两项防漂移、
原有 `pytest tests/ -q` 88 passed。临时夹具写在 `<项目根>/tmp/`，退出时删除。

业务码 5/7 用 `AGENT_ESTIMATE_TARGET=<假目标>` 注入（该环境变量只为验收存在，产品路径不用它）。

## 已知未验证 / 边界

- 没有 Claude Code 可用，因此 **未验证**：skill 是否被自动发现、`description` 是否真的自动触发、
  `${CLAUDE_SKILL_DIR}` 在该版本里是否展开成期望值、frontmatter 是否被正确解析（YAML 写错会静默退化）。
- Windows 上 Claude Code 的 Bash 工具依赖 Git Bash；没有 Git Bash 的机器上 `shell: bash` 会整体失败。
  本目录的 `run.sh` 是 bash 脚本，未提供 `.cmd` 版本（避免第二份启动器逻辑漂移）。
- 耗时口径：核心计算 **约 0.25–0.3 s**（直接调 `__main__.py`），经 `run.sh` **约 1 s**（实测 1034–1041 ms，
  Windows/Git Bash 的 MSYS 进程创建开销；纯守卫 `--doctor` 本身约 0.6 s）。两者都远低于 Bash 工具 2 分钟默认超时，
  但**不要按 0.3 s 做超时预算**。也不要通过这个 skill 跑 `tests/`（11 s）。
- 参数全部是工程先验，输出固定 `confidence: LOW`——数字只能当量级，`P95` 不是承诺。
