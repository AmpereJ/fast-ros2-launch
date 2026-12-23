"""进程管理：启动（独立进程组）、分级停止、退出检测（core 层）。

进程管理约定：
- 启动：subprocess.Popen + start_new_session=True（独立进程组）。
- 停止（分级）：killpg(SIGINT) → 3s → killpg(SIGTERM) → 2s → killpg(SIGKILL)。
- 追踪：进程注册表按稳定键（pkg::kind::relpath）；禁止 pkill -f 粗匹配。
- 只管理本工具启动的进程（注册表，不碰外部进程）。
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

__all__ = ["ProcessHandle", "ProcessManager"]

_SIGINT_WAIT = 3.0
_SIGTERM_WAIT = 2.0


def _proc_snapshot() -> Dict[int, tuple]:
    """pid → (ppid, pgid) 全量快照（直接读 `/proc`，**不 fork 子进程**）。

    为什么不用 `subprocess.run(["ps", ...])`：`stop()` 在 **Worker 线程**里调用，
    而本进程是 Qt 多线程程序；在 worker 线程 fork/exec 会让子进程继承被主线程
    持有的锁，实测约 3% 概率触发 `Fatal Python error: Aborted`（v1.0.0 崩溃栈：
    `run_panel._stop_async → Worker.run → proc.stop → _proc_snapshot → subprocess.run`）。
    `/proc/<pid>/stat` 是内核提供的只读文件，零 fork、零锁竞争，也省掉 `ps` 依赖。

    `/proc/<pid>/stat` 格式：`pid (comm) state ppid pgrp ...`；
    `comm` 可能含空格与括号，故从**最后一个**) **之后开始切分。
    """
    snap: Dict[int, tuple] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return snap
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "r", encoding="utf-8", errors="replace") as f:
                data = f.read()
        except OSError:
            continue           # 进程在读的瞬间退出：跳过
        try:
            rest = data.rsplit(")", 1)[1].split()
            ppid, pgid = int(rest[1]), int(rest[2])
        except (IndexError, ValueError):
            continue
        snap[int(name)] = (ppid, pgid)
    return snap


# ------------------------------------------------------------ 进程组集合（stop/stop_many 共用）
def _refresh_groups(known_pids: set, known_groups: set,
                    snap: Optional[Dict[int, tuple]] = None) -> None:
    """把 `known_pids` 的**新后代**并入 `known_groups`（原地修改）。

    抓一次 `/proc` 快照，按 ppid 建子表，从已知 pid 集合出发 BFS；后代各自记入
    自己的 pgid。为什么靠 pgid 而不靠 PPID 链：`ros2 launch` 会给子进程独立
    setsid（exp-0005 实测），主进程死后后代立刻孤儿化、PPID 链失效。
    这里**只加不删**——已收集的组要继续收尸，不能因为某一刻看不到就从集合里消失。
    """
    if snap is None:
        snap = _proc_snapshot()
    children: Dict[int, List[int]] = defaultdict(list)
    for pid, (ppid, _pgid) in snap.items():
        if ppid:
            children[ppid].append(pid)
    frontier = list(known_pids)
    while frontier:
        cur = frontier.pop()
        for c in children.get(cur, []):
            if c not in known_pids:
                known_pids.add(c)
                known_groups.add(snap.get(c, (0, 0))[1])
                frontier.append(c)


def _signal_groups(groups: set, sig: signal.Signals) -> None:
    """对一组 pgid 逐个 `killpg`；组已消失（ProcessLookupError）或无权限则跳过。"""
    for pgid in groups:
        if pgid and pgid > 0:
            try:
                os.killpg(pgid, sig)
            except (ProcessLookupError, PermissionError):
                pass


def _live_group_ids() -> set:
    """当前 `/proc` 里仍有活进程的 pgid 集合（一次快照；供批量停止复用）。"""
    return {pgid for _pid, (_ppid, pgid) in _proc_snapshot().items()}


def _any_group_alive(groups: Optional[set]) -> bool:
    """给定进程组集合里是否还有活进程（读 `/proc` 快照，零 fork）。"""
    if not groups:
        return False
    return not _live_group_ids().isdisjoint(groups)


@dataclass
class ProcessHandle:
    """一个被本工具启动的进程。"""

    uid: str
    label: str                 # 稳定键：pkg::kind::relpath
    cmd: List[str]
    proc: subprocess.Popen
    started_at: float = field(default_factory=time.time)
    state: str = "running"     # running / exited / stopping
    exit_code: Optional[int] = None
    _buf: bytes = b""          # 有界累计输出
    _stop_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    tracked_pids: set = field(default_factory=set)     # 已发现的后代 pid（含 root）
    tracked_groups: set = field(default_factory=set)   # 已发现的后代进程组 pgid（含 root 组）

    @property
    def pgid(self) -> int:
        """进程组 id。start_new_session=True 后进程组==进程，故返回 pid。"""
        return self.proc.pid

    @property
    def running(self) -> bool:
        """进程是否还活着。

        进程管理约定：**只看 `poll()`**，不看 `state`——`state=="stopping"` 的进程仍在运行，
        若判成"不活"，`stop_all`/`running()` 会跳过它，留下孤儿（v0.9.0 审查发现）。
        """
        return self.proc.poll() is None


class ProcessManager:
    """进程注册表 + 生命周期控制。线程安全（锁保护）。"""

    def __init__(self) -> None:
        self._procs: Dict[str, ProcessHandle] = {}
        self._lock = threading.Lock()
    # ------------------------------------------------------------ 启动
    def start(self, cmd: List[str], *, env: Optional[Dict[str, str]] = None,
              cwd: Optional[str] = None, label: Optional[str] = None,
              stdout: object = subprocess.PIPE, stderr: object = subprocess.PIPE) -> ProcessHandle:
        """启动一个进程（新进程组）。返回 handle；失败抛 subprocess 异常。

        cmd 必须是 argv 列表（shell=False），env 为完整环境（来自快照）。
        """
        with self._lock:
            proc = subprocess.Popen(
                cmd,
                env=env if env is not None else os.environ.copy(),
                cwd=cwd,
                stdout=stdout,
                stderr=stderr,
                stdin=subprocess.DEVNULL,
                start_new_session=True,   # 独立进程组（等价 os.setsid）
                close_fds=True,
                text=False,
            )
            handle = ProcessHandle(
                uid=uuid.uuid4().hex[:12],
                label=label or " ".join(cmd),
                cmd=list(cmd),
                proc=proc,
            )
            handle.tracked_pids = {proc.pid}
            handle.tracked_groups = {handle.pgid}
            self._procs[handle.uid] = handle
            return handle

    # ------------------------------------------------------------ 查询
    def get(self, uid: str) -> Optional[ProcessHandle]:
        """按 uid 查句柄；不存在返回 None。"""
        with self._lock:
            return self._procs.get(uid)

    def all(self) -> List[ProcessHandle]:
        """当前登记的全部句柄（浅拷贝列表，顺序=启动顺序）。"""
        with self._lock:
            return list(self._procs.values())

    def running(self) -> List[ProcessHandle]:
        return [h for h in self.all() if h.running]

    def refresh_tracking(self, handles: Sequence[ProcessHandle]) -> None:
        """把各 handle 当前能发现的后代 pid/pgid 并入其 `tracked_*`（只加不删）。

        **为什么需要**：root 退出后，独立 setsid 的后代不再能从 PPID 链找到；只有在
        root 还活着时先记下它们的 pgid，会话收尾才能清理（停根退出留下的孤儿）。
        一次 `/proc` 快照供全部 handle 复用。线程安全（只读写 handle 自己的集合）。
        """
        hs = list(handles)
        if not hs:
            return
        snap = _proc_snapshot()
        for h in hs:
            if not h.tracked_pids:
                h.tracked_pids = {h.proc.pid}
            if not h.tracked_groups:
                h.tracked_groups = {h.pgid}
            _refresh_groups(h.tracked_pids, h.tracked_groups, snap)

    def prune(self) -> List[ProcessHandle]:
        """回收已退出进程：登记退出码、改状态。返回本次回收列表。"""
        reaped: List[ProcessHandle] = []
        with self._lock:
            for h in list(self._procs.values()):
                if h.state == "running":
                    code = h.proc.poll()
                    if code is not None:
                        h.exit_code = code
                        h.state = "exited"
                        reaped.append(h)
                elif h.state == "exited":
                    continue  # 已登记过
        return reaped

    def read_output(self, handle: ProcessHandle, *, max_bytes: int = 1 << 20,
                    max_rounds: int = 64) -> str:
        """非阻塞读取 stdout+stderr 累积内容。

        【第 6 轮卡死根因修复】必须用 os.read(fd) 原始读：select 只保证「有字节」，
        而缓冲流 .read(n) 会阻塞到凑满 n 字节；ros2 launch 输出慢时会在 GUI 线程
        卡住几十秒。os.read 在 select 可读时立即返回现有字节，绝不阻塞。
        """
        import select
        chunks: List[bytes] = []
        for stream in (handle.proc.stdout, handle.proc.stderr):
            if stream is None or stream.closed:
                continue
            try:
                fd = stream.fileno()
                rounds = 0
                while select.select([fd], [], [], 0)[0]:
                    chunk = os.read(fd, 65536)   # 原始非阻塞读，返回现有字节
                    if not chunk:
                        stream.close()
                        break
                    chunks.append(chunk)
                    rounds += 1
                    if rounds >= max_rounds:     # 单次轮询读上限：剩余留到下次（不卡 GUI）
                        break
            except (OSError, ValueError):
                pass
        if chunks:
            handle._buf += b"".join(chunks)
            if len(handle._buf) > max_bytes:      # 防内存膨胀：只留尾部
                handle._buf = handle._buf[-max_bytes:]
        return handle._buf.decode("utf-8", errors="replace")


# ------------------------------------------------------------ 停止
    def stop(self, handle: ProcessHandle, *, sigint_wait: float = _SIGINT_WAIT,
             sigterm_wait: float = _SIGTERM_WAIT) -> int:
        """分级停止整个进程树：SIGINT → SIGTERM → SIGKILL。

        ros2 launch 会给每个子进程独立 setsid（exp-0005 实测），仅 killpg 主组
        会留下孤儿；因此除主进程组外，还 BFS 清理启动进程的全部后代
        （各自按 pgid 发送，先叶子后根）。

        参数
        ----
        sigint_wait, sigterm_wait : float
            各级信号后等待退出的时间，**单位：秒**（默认 3.0 / 2.0）。
        max 总耗时约 `sigint_wait + sigterm_wait + 1.0` 秒。

        返回
        ----
        int
            主进程最终退出码；进程已在退出/不存在时返回已知退出码，未知返回 -1
            （注意 -1 也可能是被信号杀死后的值，调用方应结合 `exit_code is None`）。
        """
        lock = handle._stop_lock
        with lock:
            return self._stop_locked(handle, sigint_wait=sigint_wait, sigterm_wait=sigterm_wait)

    def _stop_locked(self, handle: ProcessHandle, *, sigint_wait: float,
                     sigterm_wait: float) -> int:
        """持锁执行分级停止（幂等）：再 poll 一次，别向可能已退出的进程发信号。"""
        if handle.proc.poll() is not None:
            handle.exit_code = handle.proc.poll()
            handle.state = "exited"
            return handle.exit_code if handle.exit_code is not None else -1
        handle.state = "stopping"

        root_pid = handle.proc.pid
        known_groups = {handle.pgid}
        known_pids = {root_pid}

        # 初次收敛后代组；然后每级信号：组集合全发 + 重扫并入新后代
        _refresh_groups(known_pids, known_groups)

        def _escalate(sig: signal.Signals, wait: float) -> None:
            """发一级信号：先全发已知组 → 重扫并入新后代 → 再全发 → 等待。

            进程管理约定：每级都要**重新扫描后代**（`ros2 launch` 会给子进程独立
            setsid，孤儿 PPID 会变，只能靠 pgid 追踪），所以不能只发一次。
            """
            _signal_groups(known_groups, sig)
            _refresh_groups(known_pids, known_groups)
            _signal_groups(known_groups, sig)
            self._wait_exit(handle, wait, set(known_groups))

        _escalate(signal.SIGINT, sigint_wait)     # 秒；优雅停止第一级
        _escalate(signal.SIGTERM, sigterm_wait)   # 秒；第二级
        _escalate(signal.SIGKILL, 1.0)            # 秒；兜底，必然杀死

        code = handle.proc.poll()
        handle.exit_code = code
        # 只有真的退出才置 exited；仍在跑（例如 D 状态不可杀）保持 stopping，
        # 否则后续 stop 会直接早退、永远不再尝试（M21）。
        handle.state = "exited" if code is not None else "stopping"
        return code if code is not None else -1

    def stop_many(self, handles: Sequence[ProcessHandle], *, reverse: bool = True,
                  sigint_wait: float = _SIGINT_WAIT, sigterm_wait: float = _SIGTERM_WAIT,
                  deadline: Optional[float] = None,
                  include_exited: bool = False) -> Dict[str, int]:
        """**整批**分阶段停止：SIGINT → 等 → SIGTERM → 等 → SIGKILL → 等。

        与逐个 `stop()` 的关键差别：所有 handle 共用**同一套阶段时钟**——先给整批
        发 SIGINT，再统一等 `sigint_wait`，还没死的组统一发 SIGTERM，再等
        `sigterm_wait`，最后统一 SIGKILL。7 步栈的最坏耗时因此是
        `sigint_wait + sigterm_wait + 1.0`，而不是 7 倍（DESIGN_review R9）。

        参数
        ----
        handles : Sequence[ProcessHandle]
            要停止的句柄（可含已退出的；重复 uid 自动去重）。
        reverse : bool
            True（默认）按**输入反序**发信号（后启动先停，协议 §8）；False 按输入顺序。
        sigint_wait, sigterm_wait : float
            各级信号后的等待上限，**单位：秒**（默认 3.0 / 2.0）。
        deadline : Optional[float]
            `time.monotonic()` 时间轴上的**全局截止时刻**（不是相对秒数）。SIGINT /
            SIGTERM 的等待被钳到该时刻；SIGKILL 之后最多再多等 1.0 s 收尸。传 None
            时等价于 `now + sigint_wait + sigterm_wait + 1.0`。总耗时 ≤ deadline + 1.0 s。
        include_exited : bool
            True 时，**root 已退出但 tracked 组里仍有活后代**的 handle 也参与清理
            （会话收尾用；root 自己已退出、不再能靠 PPID 找后代，只能靠 tracking）。
            默认 False：已退出的 handle 直接跳过（保持旧语义）。

        返回
        ----
        dict[str, int]
            `uid → 退出码`；进程在返回时仍未退出则记 `-1`（此时 handle 保持
            `stopping`，后续 `stop`/`stop_many` 会再尝试）。

        线程安全
        --------
        按 uid 排序获取 per-handle 停止锁（与 `stop()` 共用同一把），因此并发
        `stop`/`stop_many`/`stop_all` 会串行、幂等，且不会形成环等待。返回前不会
        释放句柄（句柄留在注册表，由调用方决定 `prune`/`forget`）。
        """
        start = time.monotonic()
        hard_deadline = start + sigint_wait + sigterm_wait + 1.0 if deadline is None else deadline

        ordered: List[ProcessHandle] = []
        seen: set = set()
        for h in handles:
            if h.uid in seen:
                continue
            seen.add(h.uid)
            ordered.append(h)
        if reverse:
            ordered.reverse()

        codes: Dict[str, int] = {}
        if not ordered:
            return codes

        # 按 uid 排序取锁：两个并发 stop_many 的取锁顺序一致，不会互相等成环。
        locks = [h._stop_lock for h in sorted(ordered, key=lambda h: h.uid)]
        for lk in locks:
            lk.acquire()
        try:
            group_sets: Dict[str, set] = {}
            pid_sets: Dict[str, set] = {}
            active: List[ProcessHandle] = []
            live_now = _live_group_ids()
            for h in ordered:
                code = h.proc.poll()
                known_pids = set(h.tracked_pids) | {h.proc.pid}
                known_groups = set(h.tracked_groups) | {h.pgid}
                if code is not None:
                    h.exit_code = code
                    h.state = "exited"
                    codes[h.uid] = code
                    if not include_exited:
                        continue
                    # root 已退出：仍尝试清掉它留下的后代组（同组 / 独立 setsid 都在 tracking 里）
                    _refresh_groups(known_pids, known_groups)
                    if not (known_groups & live_now):
                        continue
                    h.tracked_pids = known_pids
                    h.tracked_groups = known_groups
                    pid_sets[h.uid] = known_pids
                    group_sets[h.uid] = known_groups
                    active.append(h)
                    continue
                h.state = "stopping"
                _refresh_groups(known_pids, known_groups)
                h.tracked_pids = known_pids
                h.tracked_groups = known_groups
                pid_sets[h.uid] = known_pids
                group_sets[h.uid] = known_groups
                active.append(h)

            def _settled(h: ProcessHandle, live: set) -> bool:
                """主进程已退出且已知组里没有活进程（只看 poll + /proc，不看 state）。"""
                return h.proc.poll() is not None and not (group_sets[h.uid] & live)

            def _send_phase(sig: signal.Signals, wait: float, extra_after_deadline: float = 0.0) -> None:
                """整批发一级信号（按 ordered 顺序）→ 统一等待 → 不再等已收敛的 handle。"""
                live = _live_group_ids()
                for h in active:
                    if _settled(h, live):
                        continue
                    _signal_groups(group_sets[h.uid], sig)
                    _refresh_groups(pid_sets[h.uid], group_sets[h.uid])
                    _signal_groups(group_sets[h.uid], sig)
                    live = _live_group_ids()
                end = min(time.monotonic() + max(wait, 0.0), hard_deadline + extra_after_deadline)
                while True:
                    live = _live_group_ids()
                    if all(_settled(h, live) for h in active):
                        return
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        return
                    time.sleep(min(0.05, remaining))

            # 秒；wait 被 deadline 钳制；SIGKILL 后额外允许 1.0 s 收尸（总耗时 ≤ deadline+1s）。
            _send_phase(signal.SIGINT, sigint_wait)
            _send_phase(signal.SIGTERM, sigterm_wait)
            _send_phase(signal.SIGKILL, 1.0, extra_after_deadline=1.0)

            for h in active:
                code = h.proc.poll()
                h.exit_code = code
                # 同 stop()：仍活着保持 stopping，避免之后调用早退、永不重试。
                h.state = "exited" if code is not None else "stopping"
                codes[h.uid] = code if code is not None else -1
            return codes
        finally:
            for lk in reversed(locks):
                lk.release()

    def stop_all(self) -> None:
        """反向序停止全部运行中进程（后启动先停）。

        委托 `stop_many(self.running(), reverse=True)`：整批共用一套阶段时钟
        与 per-handle 锁（并发/幂等口径与 `stop` 相同）；等待秒数取默认值。
        """
        self.stop_many(self.running(), reverse=True)

    def _wait_exit(self, handle: ProcessHandle, timeout: float,
                   groups: Optional[set] = None) -> bool:
        """等「主进程 + 已知组」全部退出，最多 timeout 秒（单位：秒）。

        只看 root 是不够的：`ros2 launch` 先退出后子节点可能还活着，那样会跳过
        剩余的 SIGINT/SIGTERM 宽限期直接 SIGKILL（与「约 5s 全程」的约定不符）。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if handle.proc.poll() is not None and not self._groups_alive(handle, groups):
                return True
            time.sleep(0.05)
        return handle.proc.poll() is not None and not self._groups_alive(handle, groups)

    @staticmethod
    def _groups_alive(handle: ProcessHandle, groups: Optional[set] = None) -> bool:
        """给定组集合里是否还有活进程（委托 `_any_group_alive`；读 /proc，零 fork）。"""
        return _any_group_alive(groups)

    # ------------------------------------------------------------ 清理
    def forget(self, uid: str) -> None:
        """从注册表移除句柄。**不杀进程**（调用方须先确认已退出）。"""
        with self._lock:
            self._procs.pop(uid, None)

    def clear(self) -> None:
        """清空注册表。**不杀进程**（关窗清理请用 `stop_all`）。"""
        with self._lock:
            self._procs.clear()