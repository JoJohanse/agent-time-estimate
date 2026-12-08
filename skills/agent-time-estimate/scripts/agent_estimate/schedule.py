"""schedule.py — DAG 拓扑、资源约束 list schedule、协调两遍判定、关键链（PLAN §3.6）。

本模块**不 import 任何其它模块**（loader 反过来 import 它，避免循环），也**不消费随机流**：
调度是给定 duration 之后的确定性函数，随机流顺序（§3.7.4）由 sampling.py 独占。

四个组成部分：

1. `Dag`：DAG 结构只与 `tasks` 有关，与 duration 无关，因此**每个 plan 只构建一次**
   （Kahn 拓扑排序；剩余入度非零即 `CycleError` → loader 映射为 exit 3）。
2. `list_schedule`：§3.6.1 的六步算法。就绪节点按「剩余最长依赖路径」降序、同序按
   输入顺序；`p=∞` 用 `p>=n` 的同一算法；`p=1` 等价于串行。
3. `schedule_plan`：§3.6.2 的协调两遍判定。第一遍 `coord=0` 得执行区间，判出与其它节点
   重叠的节点，其 `coord=coordination_steps·kc·t_coord_s`；第二遍带 coord 重跑。
   **判定与出列顺序无关**：判定只用第一遍的区间，不用调度过程中的出列次序。
4. `critical_chain`：§3.6.4 的去向分解分母——从 makespan 最大的节点回溯，每次取
   `depends_on` 里 finish 最大的那个（同值取 `depends_on` 列表里的靠前者）。
5. `Dag.max_width`：§3.6.5 的 `branches` 上界 = 最大反链（Dilworth 宽度），只与结构
   有关；`fork_branches = min(max_workers, max_width)`。`Schedule.total_work` 用
   `math.fsum`，因此与 tasks 的输入顺序无关（S2 评审 S1/S2）。

**层栅栏模型已删除**（`sum(max(level))`）：G12 证明它与 CPM 不等价（CPM=10、barrier=12），
必须用资源约束 list schedule。
"""
from __future__ import annotations

import bisect
import heapq
import math

MODE = "list_schedule"

#: 「两个量在数学上应该相等」时允许的浮点噪声（相对尺度）。
#:
#: `total_work` 走 `math.fsum`（正确舍入），`agent_wall` 是调度里逐节点累积出来的
#: `max(finish)`；`p=1` 时两者**数学上必然相等**，浮点上却可能差 1 ULP，于是
#: `max(0, T_work − T_agent)` 会吐出 `1.1368683772161603e-13` 这样的「伪重叠」，
#: 一路泄漏到人读输出（`并行重叠 约 0.0000000000001 秒`，S2 收尾 F1）。
#: 相对差在 1e-9 以下一律记 0——真正的并行重叠/空闲是分钟量级，比这大 12 个数量级。
QUANTITY_REL_TOL = 1e-9


def _positive_gap(hi: float, lo: float) -> float:
    """`max(0, hi − lo)`，但把浮点噪声（≤ `QUANTITY_REL_TOL` 相对尺度）当作 0。"""
    diff = hi - lo
    if diff <= 0.0:
        return 0.0
    scale = max(abs(hi), abs(lo))
    if diff <= QUANTITY_REL_TOL * scale:
        return 0.0
    return diff


class CycleError(Exception):
    """`depends_on` 成环。loader 捕获后映射为 exit 3（§2.2「环」）。

    `path` 保留**完整**闭合路径（测试与调试需要它）；报错文案用 `summary()`，
    它会把上千节点的大环截断成「首几个 … 末几个（共 N 个节点）」——否则 1500 节点的
    环会往 stderr 倒 1500 个 id（S3 一并处理）。
    """

    def __init__(self, path):
        self.path = [str(p) for p in path]
        super().__init__(self.summary())

    def summary(self, limit: int = 12) -> str:
        path = self.path
        if len(path) <= limit:
            return "depends_on 成环：%s" % " -> ".join(path)
        head = " -> ".join(path[:limit // 2])
        tail = " -> ".join(path[-(limit // 2):])
        return ("depends_on 成环（共 %d 个节点）：%s -> … -> %s"
                % (len(path) - 1, head, tail))


# ---------------------------------------------------------------------------
# DAG（结构，与 duration 无关）
# ---------------------------------------------------------------------------

class Dag:
    """固定拓扑结构的预计算：deps/succs 用**下标**表示，拓扑序只算一次。

    `deps[i]` 保持 `depends_on` 的**声明顺序**——关键链回溯的同值 tie-break 依赖它
    （§3.6.4 的 `max(deps, key=finish)` 取列表中第一个最大值）。
    """

    __slots__ = ("ids", "index", "deps", "succs", "topo", "n", "_width")

    def __init__(self, ids, index, deps, succs, topo):
        self.ids = ids
        self.index = index
        self.deps = deps
        self.succs = succs
        self.topo = topo
        self.n = len(ids)
        self._width = None

    def max_width(self) -> int:
        """**结构最大宽度 = 最大反链**（Dilworth 宽度，§3.6.5 的 `branches` 上界）。

        同时执行的节点两两之间不可能有依赖路径（有路径就必有一方先结束），所以
        「任何调度下真实并发」≤ 「最大反链」≤ n。取等即紧：把反链里的节点各自沿
        一条链排期，就能让它们同时跑。因此 `min(max_workers, 最大反链)` 与
        duration、样本、随机流全都无关，且是真实并发的**上界**。

        计算：`最大反链 = n − 最大匹配`（König/Dilworth），二分图的边是传递闭包的
        可比关系 (u≺v)。闭包用位集（Python int）做后缀并，每节点一次；增广路径用
        **显式栈**（不递归，深链不会 `RecursionError`）。每个 plan 只算一次（缓存），
        MC 的 1 万样本重复调用走缓存。

        **为什么不用「拓扑分层后每层节点数取最大」**（S1 评审的括号定义）：那个量
        **不是**上界。实测反例：7 个节点、4 个 worker、层宽 2 的随机 DAG 出现 4 路
        真实并发；400 个随机 DAG × 400 组 duration 上，层宽被真实并发越过 **6.56%**
        （比它要修的旧口径 3.43% 还差）。原因：层号是「最长进入链长度」，
        反链可以横跨多个层，层宽只是反链大小的**下界**。图论意义上的「宽度」
        就是最大反链，也正是这里需要的上界。
        """
        if self._width is None:
            self._width = _max_antichain(self)
        return self._width

    def level_width(self) -> int:
        """拓扑分层后每层节点数的最大值（**仅作诊断**：它是最大反链的下界，不是上界）。

        见 `max_width()` 的说明——S1 评审把它当上界，实测被真实并发越过 6.56%。
        """
        level = [0] * self.n
        counts = {}
        for i in self.topo:  # Kahn 序保证 deps 已算好
            lv = 0
            for j in self.deps[i]:
                v = level[j] + 1
                if v > lv:
                    lv = v
            level[i] = lv
            counts[lv] = counts.get(lv, 0) + 1
        return max(counts.values()) if counts else 0

    @classmethod
    def from_tasks(cls, tasks) -> "Dag":
        ids, dep_ids = [], []
        for t in tasks:
            ids.append(t["id"])
            dep_ids.append(list(t.get("depends_on") or []))
        return cls.from_ids_deps(ids, dep_ids)

    @classmethod
    def from_edges(cls, ids, edges) -> "Dag":
        """抽象 DAG（G05/G12 这类只给 edges 的算例）。edges 是 `(from, to)` 有向边。"""
        dep_ids = {i: [] for i in ids}
        for src, dst in edges:
            if dst not in dep_ids:
                raise KeyError("edges 引用未知节点 %r" % (dst,))
            dep_ids[dst].append(src)
        return cls.from_ids_deps(list(ids), [dep_ids[i] for i in ids])

    @classmethod
    def from_ids_deps(cls, ids, dep_ids) -> "Dag":
        n = len(ids)
        index = {}
        for i, tid in enumerate(ids):
            if tid in index:
                raise ValueError("task id 重复：%r" % (tid,))
            index[tid] = i
        deps, succs = [], [[] for _ in range(n)]
        for i, row in enumerate(dep_ids):
            idx_row = []
            seen = set()
            for d in row:
                j = index.get(d)
                if j is None:
                    raise KeyError("task %r: depends_on 引用未知节点 %r" % (ids[i], d))
                # 重复依赖只算一次：`["a","a"]` 会让入度为 2、被减两次而仍能出队，
                # 结果「无害但不规范」，且把 Kahn 的入度计数变成不可信信号。
                # 这里按**首次出现**保留（关键链的同值 tie-break 依赖声明顺序）。
                if j in seen:
                    continue
                seen.add(j)
                idx_row.append(j)
            deps.append(idx_row)
            for j in idx_row:
                succs[j].append(i)
        return cls(list(ids), index, deps, succs, _kahn(n, deps, succs, ids))

    def chain_ids(self, chain_indices) -> list:
        return [self.ids[i] for i in chain_indices]


def _reachability(dag: "Dag") -> list:
    """传递闭包（位集）：`reach[u]` 的第 v 位为 1 ⟺ v 是 u 的后代（严格后继）。

    按**逆**拓扑序做「后继并集」传播，每个节点只算一次；位集是 Python int，
    并集是一次按字（30 bit/位）实现的 OR，比集合或矩阵都快。
    """
    n = dag.n
    reach = [0] * n
    succs = dag.succs
    for u in reversed(dag.topo):
        m = 0
        for s in succs[u]:
            m |= (1 << s) | reach[s]
        reach[u] = m
    return reach


def _max_antichain(dag: "Dag") -> int:
    """最大反链 = n − 最大二分匹配（Dilworth / König），不递归。"""
    n = dag.n
    if n <= 1:
        return n
    reach = _reachability(dag)
    match_r = [-1] * n            # 右部节点 v 当前匹配的左部节点 u
    matched = 0
    from_v = [-1] * n             # 扫到 v 的左部节点（增广回溯用）
    entry_v = [-1] * n            # 左部节点 u 是被哪个右部节点「接进来」的
    entered = bytearray(n)
    for u0 in range(n):
        if reach[u0] == 0:        # 无后代 → 不可能匹配
            continue
        seen = bytearray(n)
        touched = [u0]            # 本轮进过 DFS 的左部节点，结束时统一复位
        entered[u0] = 1
        entry_v[u0] = -1
        stack_u = [u0]
        stack_m = [reach[u0]]
        found = -1
        while stack_u and found < 0:
            m = stack_m[-1]
            if m == 0:
                stack_u.pop()
                stack_m.pop()
                continue
            low = m & -m
            stack_m[-1] = m ^ low
            v = low.bit_length() - 1
            if seen[v]:
                continue
            seen[v] = 1
            from_v[v] = stack_u[-1]
            if match_r[v] < 0:
                found = v
                break
            u2 = match_r[v]
            if entered[u2]:       # 已经在这个左部节点上找过增广路
                continue
            entered[u2] = 1
            entry_v[u2] = v
            touched.append(u2)
            stack_u.append(u2)
            stack_m.append(reach[u2])
        for u in touched:         # 复位本次访问标记（含已出栈的节点）
            entered[u] = 0
        if found < 0:
            continue
        v = found                 # 沿增广路把匹配翻转
        while True:
            u = from_v[v]
            prev = entry_v[u]
            match_r[v] = u
            if prev < 0:
                break
            v = prev
        matched += 1
    return n - matched


def _kahn(n, deps, succs, ids):
    """Kahn 拓扑排序；剩余入度非零 → CycleError（§3.6.1 第 1 步）。"""
    indeg = [len(row) for row in deps]
    order = []
    # 入度为 0 的节点按输入顺序入队（确定性，不依赖 dict/set 迭代顺序）
    ready = [i for i in range(n) if indeg[i] == 0]
    head = 0
    while head < len(ready):
        i = ready[head]
        head += 1
        order.append(i)
        for s in succs[i]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
    if len(order) != n:
        raise CycleError(_find_cycle(n, deps, succs, ids))
    return order


def _find_cycle(n, deps, succs, ids):
    """在未被 Kahn 消化的子图里找回一条具体的环，供报错使用。

    **迭代 DFS（显式栈），不用递归**：1500 个节点的闭环在递归版上会
    `RecursionError`，而 `cli.main` 把未预期异常兜成 exit 7（内部不变量失败），
    把一个纯粹的**输入非法**（环）说成计算器自身出错。深度只受堆内存约束。
    """
    WHITE, GREY, BLACK = 0, 1, 2
    color = [WHITE] * n
    for root in range(n):
        if color[root] != WHITE:
            continue
        color[root] = GREY
        stack = [(root, 0)]        # (节点, 下一个待访问的 deps 下标)
        nodes = [root]             # 与 stack 平行的节点序列，用于回切出环
        while stack:
            i, k = stack[-1]
            if k < len(deps[i]):
                stack[-1] = (i, k + 1)
                m = deps[i][k]
                if color[m] == GREY:
                    # m 在栈上 → 栈里 m..i 的这段加回 m 就是一条环
                    return [ids[x] for x in nodes[nodes.index(m):] + [m]]
                if color[m] == WHITE:
                    color[m] = GREY
                    stack.append((m, 0))
                    nodes.append(m)
            else:
                color[i] = BLACK
                stack.pop()
                nodes.pop()
    return []


# ---------------------------------------------------------------------------
# §3.6.1 资源约束 list schedule
# ---------------------------------------------------------------------------

def remaining_longest(dag: Dag, dur) -> list:
    """每个节点的「剩余最长依赖路径」= dur(i) + max(后继的剩余最长路径)。O(V+E)。"""
    rl = [0.0] * dag.n
    succs = dag.succs
    for i in reversed(dag.topo):
        best = 0.0
        for s in succs[i]:
            v = rl[s]
            if v > best:
                best = v
        rl[i] = dur[i] + best
    return rl


def list_schedule(dag: Dag, dur, max_workers, coord=None):
    """§3.6.1 六步算法。返回 `(started, finished)`，按节点下标排列。

    * 就绪集合用 `heapq` 维护，键是 `(-剩余最长依赖路径, 输入序号)`；
      每轮取最小 = 「剩余最长路径降序、同序按输入顺序」，
      与 `.verify/check_g04.py` 每轮 `ready.sort(...)+pop(0)` 逐位等价。
    * `start = max(所有依赖完成, 最早空闲 worker)`；`finish = start + dur + coord`。
    * `coord` 为 `None` 或与 `dur` 等长的列表（协调开销加在节点末尾，不计入执行区间）。
    """
    n = dag.n
    if n == 0:
        return [], []
    deps, succs = dag.deps, dag.succs
    rl = remaining_longest(dag, dur)
    indeg = [len(row) for row in deps]

    ready = [(-rl[i], i) for i in range(n) if indeg[i] == 0]
    heapq.heapify(ready)

    started = [0.0] * n
    finished = [0.0] * n

    unbounded = max_workers >= n
    if unbounded:
        free = None
    else:
        # 最早空闲的 worker；同空闲时刻取下标小的（与 `min(range(p), key=(t, i))` 等价）
        free = [(0.0, w) for w in range(int(max_workers))]
        heapq.heapify(free)

    while ready:
        neg_rl, i = heapq.heappop(ready)
        dep_ready = 0.0
        for j in deps[i]:
            v = finished[j]
            if v > dep_ready:
                dep_ready = v
        if unbounded:
            start = dep_ready
        else:
            w_free, w_id = heapq.heappop(free)
            start = dep_ready if dep_ready > w_free else w_free
        end = start + dur[i]
        if coord is not None:
            end += coord[i]
        started[i] = start
        finished[i] = end
        if not unbounded:
            heapq.heappush(free, (end, w_id))
        for s in succs[i]:
            indeg[s] -= 1
            if indeg[s] == 0:
                heapq.heappush(ready, (-rl[s], s))
    return started, finished


def overlapping_exec(dag: Dag, started, dur) -> list:
    """§3.6.2 的重叠判定：v 的执行区间 `[start, start+dur)` 与任一其它节点重叠。

    O(n log n)：按 start 排序后，用「前缀内最大的两个 end」回答
    「是否存在 j≠v 使 start(j) < end(v) 且 end(j) > start(v)」。
    **只看第一遍调度的区间**，因此与出列顺序无关。

    **零长度区间（`dur<=0`）不参与重叠**，与 `max_concurrency` 的半开区间口径一致：
    `[5,5)` 什么都不占，`[5,5)` 与 `[0,10)` 既不算重叠也不算并发。此前只有
    `max_concurrency` 过滤了零长度（判不并发），本函数判重叠，两条口径不一致
    （S4）；产品里 `T_work>0` 恒成立所以不可达，但口径必须统一。
    """
    n = dag.n
    out = [False] * n
    if n < 2:
        return out
    ends = [started[i] + dur[i] for i in range(n)]
    order = sorted((i for i in range(n) if dur[i] > 0), key=started.__getitem__)
    m_pos = len(order)
    starts_sorted = [started[i] for i in order]

    # pref1[k]/who1[k]/pref2[k]：order[0..k) 内最大与次大的 end 及其下标
    pref1 = [float("-inf")] * (m_pos + 1)
    pref2 = [float("-inf")] * (m_pos + 1)
    who1 = [-1] * (m_pos + 1)
    for k, idx in enumerate(order):
        e = ends[idx]
        if e >= pref1[k]:
            pref2[k + 1] = pref1[k]
            pref1[k + 1] = e
            who1[k + 1] = idx
        else:
            pref1[k + 1] = pref1[k]
            who1[k + 1] = who1[k]
            pref2[k + 1] = e if e > pref2[k] else pref2[k]

    for v in range(n):
        if dur[v] <= 0:  # 零长度区间：不占时间，既不重叠也不并发
            continue
        m = bisect.bisect_left(starts_sorted, ends[v])  # {j: start(j) < end(v)}
        if m <= 0:
            continue
        best = pref1[m] if who1[m] != v else pref2[m]
        out[v] = best > started[v]
    return out


def max_concurrency(started, dur) -> int:
    """同一时刻最多有几个节点的执行区间在跑（**给定这组 duration 时**的实际并发）。

    注意：它**不再是** §3.6.5 的 `branches`——那个值要随样本变化（同一 DAG 换个 duration
    就换个并发数），而 token 增量是 plan 级常量。`branches` 现在取
    `min(max_workers, dag.max_width())`（见 `Schedule.fork_branches`，S1 评审）。
    本函数保留为诊断/测试用的量：它是「这组 duration 恰好压出多少并发」。

    区间半开 `[start, end)`：首尾相接（end==start）不算并发，与 §3.6.2 的严格不等号一致。
    """
    events = []
    for i, s in enumerate(started):
        e = s + dur[i]
        if e > s:
            events.append((s, 1))
            events.append((e, -1))
    if not events:
        return 0
    events.sort()  # 同一时刻 -1 先于 +1，因此首尾相接不计入并发
    cur = best = 0
    for _, delta in events:
        cur += delta
        if cur > best:
            best = cur
    return best


# ---------------------------------------------------------------------------
# §3.6.2 协调两遍判定 + 调度结果
# ---------------------------------------------------------------------------

class Schedule:
    """一次调度的全部结果（按节点下标的列表，避免热路径里造 dict）。"""

    __slots__ = ("started", "finished", "coord", "dur", "total_work", "agent_wall",
                 "chain", "queue_cp", "_branches", "unbounded", "passes",
                 "struct_width", "max_workers")

    def __init__(self, started, finished, coord, dur, total_work, agent_wall,
                 chain, queue_cp, unbounded, passes, struct_width=0, max_workers=1):
        self.started = started
        self.finished = finished
        self.coord = coord
        self.dur = dur
        self.total_work = total_work
        self.agent_wall = agent_wall
        self.chain = chain
        self.queue_cp = queue_cp
        self._branches = None
        self.unbounded = unbounded
        self.passes = passes
        self.struct_width = struct_width
        self.max_workers = max_workers

    def fork_branches(self) -> int:
        """§3.6.5 的 `branches` = `min(max_workers, DAG 结构最大宽度)`。

        惰性计算：MC 热路径（1 万样本）不需要它——token 增量是 plan 级结构量，
        由点估计调度算一次后作为常量传进 `run_mc`。

        **S1 评审的修正**：此前用的是「点估计 duration 下的同一时刻最大并发数」
        （`max_concurrency`），它是**随样本变化**的量：两条近似等长的分支，点估计的
        duration 只压出 2 路并发，MC 里 34% 的样本却真的跑出 3 路，于是 plan 级常量
        在这些样本上**低估** token 增量（400 个随机 DAG × 400 样本实测 3.75% 越界）。
        改用结构最大宽度后：与样本无关、且是真实并发的**上界**，
        `branches ≤ 结构最大宽度` 与 `branches ≤ max_workers` 都恒成立。
        多算的部分是「结构允许但该 duration 没压出来」的并行分支——规格 §3.6.5 的
        口径本来就是「DAG 的并发分支组，不等于 max_workers」，宁可保守。
        """
        if self._branches is None:
            width = self.struct_width if self.struct_width > 0 else 1
            self._branches = min(int(self.max_workers), width)
        return self._branches

    def worker_idle(self, max_workers) -> float:
        """`max(0, p·T_agent − T_work_total)`；`p=∞` 时没有 worker 约束，记 0。

        差值过容差（`_positive_gap`）：`p=1` 时 `T_agent` 与 `T_work_total` 数学上相等，
        浮点噪声不得被报告成「worker 空闲」（S2 收尾 F1）。
        """
        if self.unbounded:
            return 0.0
        return _positive_gap(float(max_workers) * self.agent_wall, self.total_work)

    def parallel_overlap(self) -> float:
        """`max(0, T_work_total − T_agent)`（并行重叠掉的 worker 时间）。

        差值过容差：`p=1` 没有并行，`total_work`（`fsum`）与 `agent_wall`（调度累积）
        只差 1 ULP，绝不能把它印成 `0.0000000000001 秒`（S2 收尾 F1）。
        """
        return _positive_gap(self.total_work, self.agent_wall)


def schedule_plan(dag: Dag, dur, max_workers, coord_seconds: float) -> Schedule:
    """§3.6.1 + §3.6.2：跑一遍无协调调度，判重叠加 coord，再跑第二遍。

    `coord_seconds = coordination_steps · kc · t_coord_s`；`p=1` 或 `p=∞` 时调用方传 0
    （§3.6.2：`p=1` 强制 coord=0；无限 worker 下「同时启动」是常态，但协调开销按
    `coordination_steps` 计，由调用方决定——G04 用 p=2 验证两遍判定）。
    """
    n = dag.n
    started, finished = list_schedule(dag, dur, max_workers, None)
    coord = [0.0] * n
    passes = 1
    if coord_seconds > 0.0 and n > 1:
        overlap = overlapping_exec(dag, started, dur)
        if any(overlap):
            coord = [coord_seconds if o else 0.0 for o in overlap]
            started, finished = list_schedule(dag, dur, max_workers, coord)
            passes = 2

    # `math.fsum`（正确舍入的精确和）而不是逐项 `+=`：后者对**求和顺序**敏感，
    # 而 tasks 的输入顺序一变，同样的工作量就会在最后几位上抖动（S2 评审实测
    # G04 的 120 个排列里 `total_work_s` 出现 …37 / …39 两个值，差 2 ULP）。
    # fsum 的结果与顺序无关，`total_work_s` 因此逐位可复现。
    total_work = math.fsum(dur[i] + coord[i] for i in range(n))
    agent_wall = 0.0
    for i in range(n):
        if finished[i] > agent_wall:
            agent_wall = finished[i]
    chain = critical_chain(dag, finished)
    queue_cp = 0.0
    for i in reversed(chain):  # 与参考实现一致：从 end node 往回累加
        dep_ready = 0.0
        for j in dag.deps[i]:
            if finished[j] > dep_ready:
                dep_ready = finished[j]
        gap = started[i] - dep_ready
        if gap > 0.0:
            queue_cp += gap
    return Schedule(started, finished, coord, list(dur), total_work, agent_wall,
                    chain, queue_cp, max_workers >= n, passes,
                    struct_width=dag.max_width(), max_workers=int(max_workers))


def critical_chain(dag: Dag, finished) -> list:
    """§3.6.4：makespan 最大的节点出发，每次取 depends_on 里 finish 最大的那个。

    返回**从起点到终点**的节点下标列表。同值 tie-break：终点取下标最小者，
    中间节点取 `depends_on` 声明顺序里的第一个（与 `.verify/check_g04.py` 一致）。
    """
    if dag.n == 0:
        return []
    end = 0
    for i in range(1, dag.n):
        if finished[i] > finished[end]:
            end = i
    chain = [end]
    seen = {end}
    while dag.deps[chain[-1]]:
        best = None
        best_finish = float("-inf")
        for j in dag.deps[chain[-1]]:
            if finished[j] > best_finish:
                best_finish = finished[j]
                best = j
        if best is None or best in seen:  # 环已被 Kahn 拦住，这里只是防御
            break
        chain.append(best)
        seen.add(best)
    chain.reverse()
    return chain
