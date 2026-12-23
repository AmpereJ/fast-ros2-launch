"""启动协议会话编排：准备环境 → 顺序启动 → 等待就绪 → 运行监控 → 逆序停止（core 层）。

协议语义见 `docs/PROTOCOL.md` §7/§8。设计要点：

- **单线程**：`run()` 在 GUI 的 Worker 线程里跑完整段会话；`request_stop()` 线程安全、
  幂等，只置 `threading.Event`（GUI 线程调用），0.1 s 切片内响应，不再启动下一步。
- **先计划后启动**：所有启用步骤先由 `Planner.plan()` 规划完；任何一步 plan 失败 →
  `env_failed`，**一个进程都不起**（含 ``write`` 目标父目录不存在、launch 找不到）。
- **失败语义（F2）**：启动段 settle/ready 期内退出（哪怕 exit 0）算失败；运行段必需
  步骤 exit 0 → `finished`（停其余）；非 0 → `failed`（停其余）；optional 失败记
  `optional_failed` 并继续。
- **停止（§8）**：统一走 `ProcessManager.stop_many(..., reverse=True, deadline=...)`，
  整批共享阶段时钟（SIGINT → TERM → KILL），不做 `pkill -f`，只停本会话句柄。
- **不越界**：不碰 `handle.state`、不 `prune`、不写运行面板；句柄留在 manager。
- **事件**：`RunnerEvent` 经 `emit` 回调送出；回调内异常被吞掉（不打断会话）。
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

from fast_ros2_launch.core.env import EnvSnapshotError, snapshot_env
from fast_ros2_launch.core.planner import (
    PlanError,
    Planner,
    Ros2PkgResolver,
    StepPlan,
    setup_paths,
)
from fast_ros2_launch.core.proc import ProcessHandle, ProcessManager
from fast_ros2_launch.core.protocol import Protocol, ProtocolError, resolve_values
from fast_ros2_launch.core.template import TemplateError, generate_run_id

from .atomic import atomic_text

__all__ = [
    "RunnerEvent",
    "StepRuntime",
    "SessionResult",
    "Ros2ReadyProbe",
    "LaunchSession",
]

_READY_SLICE = 0.1       # 秒；settle / ready 阶段检查取消与早退的切片
_MONITOR_POLL = 0.25     # 秒；运行段监控轮询间隔
_STOP_KILL_MARGIN = 1.0  # 秒；stop_many 的 SIGKILL 收尸余量（总预算 = int+term+margin）

#: SessionResult.status → 会话终态事件 state（RunnerEvent.kind == "session"）
_FINAL_SESSION_STATE = {
    "finished": "finished",
    "failed": "failed",
    "cancelled": "stopped",
    "env_failed": "failed",
    "invalid": "failed",
}


# ---------------------------------------------------------------- 事件 / 结果模型
@dataclass
class RunnerEvent:
    """会话事件（跨线程经信号/回调送到 GUI 线程，只读消费）。

    字段
    ----
    kind : str
        `"session"`（整段会话的状态）或 `"step"`（某一步的状态）。
    state : str
        session：`preparing | env_ready | running | stopping | stopped | finished | failed`；
        step：`starting | running | ready | done | skipped | optional_failed | failed | stopped`。
    step_id : str
        步骤 id（`kind == "step"` 时有意义）。
    message : str
        可读说明（错误原因 / 状态说明）。
    handle : Optional[ProcessHandle]
        `running` / `ready` / `failed` / `stopped` 等进程事件携带的句柄（write 步与
        `skipped` 无句柄）。
    uid : str
        句柄 uid（`handle.uid` 的副本，便于不持有 handle 的接收方关联）。
    exit_code : Optional[int]
        该步进程退出码（未退出时 None）。
    argv : list[str]
        该步最终 argv（write/skipped 为空）。
    label : str
        运行面板显示名（launch/run 的 `pkg::rel` 等）。
    session_id : str
        本会话 id（GUI 用它过滤迟到事件）。
    at : float
        `time.time()` 时间戳（秒）。
    """

    kind: str
    state: str = ""
    step_id: str = ""
    message: str = ""
    handle: Optional[ProcessHandle] = None
    uid: str = ""
    exit_code: Optional[int] = None
    argv: list[str] = field(default_factory=list)
    label: str = ""
    session_id: str = ""
    at: float = field(default_factory=time.time)


@dataclass
class StepRuntime:
    """单个步骤的运行时状态（`SessionResult.states` 的元素）。

    state 取值：`pending | starting | running | ready | done | skipped | optional_failed |
    failed | stopped`。`uid` 是进程句柄 uid（write/skip 为空），`argv` 是最终命令。
    """

    step_id: str
    name: str
    kind: str
    state: str = "pending"
    uid: str = ""
    message: str = ""
    argv: list[str] = field(default_factory=list)


@dataclass
class SessionResult:
    """一次会话的终态结果。

    status : str
        `finished`（全部步骤结束 / 必需步骤 exit 0）| `failed`（步骤失败 / 计划或环境失败之外
        的运行失败）| `cancelled`（用户或关窗取消）| `env_failed`（setup/snapshot/计划失败，
        一个进程都没起）| `invalid`（变量/协议校验失败，一个进程都没起）。
    ok : bool
        `status in ("finished", "cancelled")`。
    """

    status: str
    session_id: str
    ok: bool
    message: str
    values: dict[str, str] = field(default_factory=dict)
    states: list[StepRuntime] = field(default_factory=list)
    error: str = ""
    duration_s: float = 0.0


# ---------------------------------------------------------------- 工具函数
def _normalize_ros_name(name: str) -> str:
    """把 ROS 名字规范成带单个前导 `/` 的形式（空/纯空白 → ""）。"""
    s = (name or "").strip()
    if not s:
        return ""
    return "/" + s.lstrip("/")


def _kill_probe(proc: subprocess.Popen) -> None:
    """杀掉就绪探测子进程组并尽量收尸（超时/取消路径用）。"""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.communicate(timeout=1)
    except Exception:
        pass


# ---------------------------------------------------------------- 就绪探测
class Ros2ReadyProbe:
    """就绪探测：运行 `ros2 <kind> list --no-daemon --spin-time <spin_time>`，按名字精确匹配。

    为什么显式带 `--spin-time`：`--no-daemon` 时 ros2cli 的 `DirectNode` 会先自旋
    `DEFAULT_TIMEOUT`（Jazzy 实测 0.5 s）再查图；0.5 s 不够 DDS 发现收敛——真实
    ddpg 栈 e2e 里出现过 ready 刚过、紧接着探针瞬态漏掉 `/step_comm`、`/cmd_vel`
    的情况（重跑通过）。这里默认自旋 1.5 s，保证探测看到的是稳定图。

    每次探测都是**独立子进程**（`start_new_session=True`，失败/超时/取消都能 killpg
    整个子进程组），单次超时默认 5 s（`timeout`，覆盖 1.5 s 自旋 + 解释器启动）。
    输出行与 `name` 都规范化为带单个前导 `/` 后逐行精确比较（`/clock` 不会匹配
    `/clock_extra`）。

    任何异常（ros2 不存在、环境缺失、解析失败）一律返回 `False`，不向上抛。
    """

    _KINDS = ("topic", "service", "node")
    _DEFAULT_SPIN_TIME = 1.5

    def __init__(self, *, timeout: float = 5.0, spin_time: float = _DEFAULT_SPIN_TIME) -> None:
        """`timeout`：单次探测超时（秒，默认 5.0，独立于 ready.timeout_seconds）；
        `spin_time`：`ros2 ... list` 的 `--spin-time`（秒，默认 1.5），DDS 发现收敛等待。"""
        self._timeout = float(timeout)
        self._spin_time = float(spin_time)

    def __call__(self, kind: str, name: str, env: Mapping[str, str],
                 cancel: Optional[threading.Event] = None) -> bool:
        """探测 `kind`（topic/service/node）列表里是否有 `name`。

        参数
        ----
        kind : str
            `"topic"` / `"service"` / `"node"`；其它值直接 False。
        name : str
            ROS 名字（有无前导 `/` 均可，按规范化后精确匹配）。
        env : Mapping[str, str]
            会话环境（已 source 的快照 + 协议 vars + 该步 env）。
        cancel : Optional[threading.Event]
            取消事件；置位后立即 killpg 探测子进程并返回 False。

        返回
        ----
        bool
            输出里存在该名字 → True；否则（含超时、取消、异常）→ False。
        """
        if kind not in self._KINDS:
            return False
        target = _normalize_ros_name(name)
        if not target:
            return False
        try:
            proc = subprocess.Popen(
                ["ros2", kind, "list", "--no-daemon", "--spin-time", f"{self._spin_time:g}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=dict(env),
                text=True,
                start_new_session=True,
            )
        except (OSError, ValueError):
            return False

        deadline = time.monotonic() + self._timeout
        out = ""
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    _kill_probe(proc)
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_probe(proc)
                    return False
                try:
                    out, _err = proc.communicate(timeout=min(_READY_SLICE, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except Exception:
            _kill_probe(proc)
            return False

        names = {_normalize_ros_name(line) for line in (out or "").splitlines() if line.strip()}
        return target in names


# ---------------------------------------------------------------- 会话
class LaunchSession:
    """一次协议启动会话：顺序启动步骤、等待就绪、监控、失败/取消时逆序停止。

    参数
    ----
    protocol : Protocol
        已加载/校验过的协议对象。
    manager : ProcessManager
        进程注册表；句柄由它管理（runner 不 `prune`/不改 `handle.state`）。
    values : Optional[Mapping[str, Any]]
        变量覆盖值（界面传来的字符串或原生标量）；缺省用协议 `default`。
    disabled_steps : Iterable[str]
        本次禁用的步骤 id 集合（等价于临时 `enabled=false`）。
    emit : Optional[Callable[[RunnerEvent], None]]
        事件回调（可稍后用 `session.emit = ...` 覆盖；`run(emit=...)` 优先级最高）。
    probe : Optional[Callable[..., bool]]
        就绪探测函数 `(kind, name, env, cancel=None) -> bool`；缺省 `Ros2ReadyProbe()`。
    pkg_prefix : Optional[Callable[[str], str]]
        `${pkg_prefix:PKG}` 解析器（单测注入）；缺省用 `Ros2PkgResolver`（`ros2 pkg prefix`）。
    session_id : Optional[str]
        会话 id；缺省取 `run_id` 或自动生成 `frl-YYYYMMDD-HHMMSS-xxxx`。
    run_id : Optional[str]
        `${run_id}` 模板值；缺省取 `session_id` 或自动生成。
    base_env : Optional[Mapping[str, str]]
        环境快照/子进程的基础环境（单测注入）；缺省当前进程环境。

    线程模型
    --------
    `run()` 必须在一个后台线程（Worker）里调用一次；GUI 线程只调 `request_stop()`、
    `alive`、`handles()`。`request_stop()` 幂等且不阻塞。
    """

    def __init__(self, protocol: Protocol, *, manager: ProcessManager,
                 values: Optional[Mapping[str, Any]] = None,
                 disabled_steps: Iterable[str] = (),
                 emit: Optional[Callable[[RunnerEvent], None]] = None,
                 probe: Optional[Callable[..., bool]] = None,
                 pkg_prefix: Optional[Callable[[str], str]] = None,
                 session_id: Optional[str] = None, run_id: Optional[str] = None,
                 base_env: Optional[Mapping[str, str]] = None) -> None:
        self._protocol = protocol
        self._manager = manager
        self._values: dict[str, Any] = dict(values or {})
        self._disabled = set(disabled_steps or ())
        #: 公开属性：事件回调（ProtocolWorker 构造后会改写为 `event.emit`）。
        self.emit: Optional[Callable[[RunnerEvent], None]] = emit
        self._probe: Callable[..., bool] = probe if probe is not None else Ros2ReadyProbe()
        self._pkg_prefix = pkg_prefix
        self._base_env = dict(base_env) if base_env is not None else None
        self._run_id = run_id or session_id or generate_run_id()
        self._session_id = session_id or self._run_id

        self._cancel = threading.Event()
        self._reason = ""
        self._alive = False
        self._lock = threading.Lock()
        self._handles: list[ProcessHandle] = []
        self._runtime_by_uid: dict[str, StepRuntime] = {}
        self._runtimes: dict[str, StepRuntime] = {}
        self._labels: dict[str, str] = {}
        self._steps_by_id: dict[str, Any] = {}
        self._monitor_env: dict[str, str] | None = None
        self._resolved_values: dict[str, str] = {}
        self._active_terminal: Optional[tuple[str, StepRuntime, int]] = None

    # ------------------------------------------------------------ 公开查询/控制
    @property
    def alive(self) -> bool:
        """会话是否在跑：`run()` 已进入且尚未返回（含停止过程中）。"""
        return self._alive

    @property
    def session_id(self) -> str:
        """本会话的稳定 id（构造时确定；事件与结果都带它）。"""
        return self._session_id

    def request_stop(self, reason: str = "user") -> None:
        """请求停止会话：线程安全、幂等，**只置取消 Event**（不杀进程、不阻塞）。

        第一个调用者的 `reason` 被记录（如 `"user"` / `"close"`）；runner 在 0.1 s 切片
        内响应：不再启动下一步，并逆序停止已启动的句柄。
        """
        with self._lock:
            if not self._reason:
                self._reason = reason
        self._cancel.set()

    def monitor_env(self) -> dict[str, str] | None:
        """返回协议基础环境副本（含本次自动域），准备未完成时返回 None。"""
        return None if self._monitor_env is None else self._monitor_env.copy()

    def handles(self) -> list[ProcessHandle]:
        """本会话已启动的句柄（启动顺序；含已退出的）。线程安全返回副本。"""
        with self._lock:
            return list(self._handles)

    # ------------------------------------------------------------ 主流程
    def run(self, emit: Optional[Callable[[RunnerEvent], None]] = None) -> SessionResult:
        """执行整段会话直到终态，返回 `SessionResult`。

        参数
        ----
        emit : Optional[Callable[[RunnerEvent], None]]
            事件回调；None 时用 `self.emit`。回调内异常被吞掉。

        返回
        ----
        SessionResult
            不抛已预期错误（变量/计划/环境/启动/写入/停止失败都转成 status+message）；
            兜底捕获意外异常为 `failed`（尽量先停掉已启动进程）。
        """
        em = emit if emit is not None else self.emit
        t0 = time.monotonic()
        self._alive = True
        try:
            return self._run(em, t0)
        except Exception as exc:  # 兜底：意外 bug 也不能留下孤儿进程
            return self._abort_unexpected(em, t0, exc)
        finally:
            self._alive = False

    def _run(self, em: Optional[Callable[[RunnerEvent], None]], t0: float) -> SessionResult:
        """会话主体：求值 → 环境 → 计划 → 启动段 → 运行段 → 终态。"""
        protocol = self._protocol
        self._emit_session(em, "preparing", "准备启动…")
        if self._cancel.is_set():
            return self._finish_cancel(em, t0)

        # 1) 变量求值（类型/范围/choices/int32）：失败 → invalid，一个进程都不起
        try:
            resolved = resolve_values(protocol, self._values, run_id=self._run_id)
        except (ProtocolError, TemplateError, ValueError, TypeError) as exc:
            return self._invalid(em, t0, str(exc))
        if resolved.errors:
            return self._invalid(em, t0, "；".join(str(e) for e in resolved.errors))
        values = dict(resolved.values)
        self._resolved_values = values

        # 2) setup 脚本路径（渲染 + 存在性；[] = 显式不 source，None = 自动探测）
        try:
            setups = setup_paths(protocol, values, run_id=self._run_id)
        except (PlanError, TemplateError, ValueError) as exc:
            return self._env_failed(em, t0, str(exc))
        if self._cancel.is_set():
            return self._finish_cancel(em, t0)

        # 3) 环境快照（可取消）；setups=[] 时直接继承 base_env/os.environ
        base_env = dict(self._base_env) if self._base_env is not None else None
        try:
            if setups:
                env = snapshot_env(setups, base_env=base_env, cancel_event=self._cancel)
            else:
                env = dict(base_env if base_env is not None else os.environ)
        except EnvSnapshotError as exc:
            if self._cancel.is_set():
                return self._finish_cancel(em, t0)
            return self._env_failed(em, t0, str(exc))
        except OSError as exc:
            return self._env_failed(em, t0, str(exc))
        if self._cancel.is_set():
            return self._finish_cancel(em, t0)

        # 4) pkg 前缀解析 + 协议 vars 覆盖 + 计划器
        pkg_prefix = self._pkg_prefix
        try:
            if pkg_prefix is None:
                pkg_prefix = Ros2PkgResolver(env, timeout=5.0)
            planner = Planner(
                protocol=protocol,
                values=values,
                run_id=self._run_id,
                snapshot_env=env,
                project_root=protocol.project_root,
                workspace_root=protocol.workspace_root,
                pkg_prefix=pkg_prefix,
            )
            overrides = planner.env_overrides()
        except (PlanError, TemplateError, ValueError) as exc:
            return self._env_failed(em, t0, str(exc))
        base = dict(env)
        base.update(overrides)
        self._monitor_env = base.copy()
        ready_msg = "环境就绪"
        if resolved.warnings:
            ready_msg += "（" + "；".join(str(w) for w in resolved.warnings) + "）"
        self._emit_session(em, "env_ready", ready_msg)

        # 5) 先 plan 完所有启用步骤（任何一步失败 → 一个进程都不起）
        self._steps_by_id = {s.id: s for s in protocol.steps}
        enabled = [s for s in protocol.steps if s.enabled and s.id not in self._disabled]
        enabled_ids = {s.id for s in enabled}
        self._runtimes = {}
        self._labels = {}
        self._runtime_by_uid = {}
        for step in protocol.steps:
            self._runtimes[step.id] = StepRuntime(
                step_id=step.id,
                name=step.name or step.id,
                kind=step.kind,
                state="pending" if step.id in enabled_ids else "skipped",
            )
        plans: dict[str, StepPlan] = {}
        for step in enabled:
            if self._cancel.is_set():
                return self._finish_cancel(em, t0)
            try:
                plans[step.id] = planner.plan(step)
            except (PlanError, TemplateError, ValueError) as exc:
                # 计划失败也把失败落在具体步骤上：面板能指认哪一步（一个进程都不起）
                rt = self._runtimes.get(step.id)
                if rt is not None:
                    rt.state = "failed"
                    rt.message = str(exc)
                    self._emit_step(em, "failed", rt, message=str(exc))
                return self._finish(em, t0, "env_failed",
                                    f"步骤计划失败（未启动任何进程）：{exc}", error=str(exc))
        if self._cancel.is_set():
            return self._finish_cancel(em, t0)

        # 6) 启动段：按声明顺序逐步启动；optional 失败继续，必需失败逆序停并 failed
        active: list[tuple[ProcessHandle, StepRuntime]] = []
        for step in protocol.steps:
            rt = self._runtimes[step.id]
            plan = plans.get(step.id)
            if plan is None:
                self._emit_step(em, "skipped", rt, message="已禁用")
                continue
            rt.name = plan.name
            rt.argv = list(plan.argv or [])
            self._labels[step.id] = plan.label
            if self._cancel.is_set():
                return self._finish_cancel(em, t0)
            # 启动下一步前先看已启动步骤是否已退出（必需步早崩不能等到运行段才发现）
            terminal = self._scan_active(active, em)
            if terminal is not None:
                return self._finish_from_active(em, t0, terminal)
            rt.state = "starting"
            self._emit_step(em, "starting", rt)

            if step.kind == "write":
                reason = ""
                if plan.write is None:
                    reason = "write 步骤缺少写入目标"
                else:
                    try:
                        atomic_text(plan.write[0], plan.write[1])
                    except OSError as exc:
                        reason = f"写入 {plan.write[0]} 失败：{exc}"
                if reason:
                    if self._step_fail(em, rt, step, reason):
                        return self._fail_session(em, t0, step.id, reason)
                    continue
                rt.state = "done"
                rt.message = f"已写入 {plan.write[0]}"
                self._emit_step(em, "done", rt, message=rt.message)
                continue

            if not plan.argv:
                reason = f"步骤 {step.id} 没有可执行命令"
                if self._step_fail(em, rt, step, reason):
                    return self._fail_session(em, t0, step.id, reason)
                continue

            step_env = dict(base)
            step_env.update(plan.env or {})
            try:
                handle = self._manager.start(
                    plan.argv, env=step_env, cwd=plan.cwd, label=plan.label)
            except Exception as exc:
                reason = f"无法启动 {plan.argv[0]}：{exc}"
                if self._step_fail(em, rt, step, reason):
                    return self._fail_session(em, t0, step.id, reason)
                continue

            with self._lock:
                self._handles.append(handle)
            self._runtime_by_uid[handle.uid] = rt
            rt.uid = handle.uid
            rt.state = "running"
            self._emit_step(em, "running", rt, handle=handle)
            # Popen 后复检取消：竞态下刚起的进程也必须立刻逆序停掉
            if self._cancel.is_set():
                return self._finish_cancel(em, t0)

            outcome, reason, code = self._wait_ready(
                step, plan, handle, step_env, em=em, active=active)
            if outcome == "cancel":
                return self._finish_cancel(em, t0)
            if outcome == "other":
                return self._finish_from_active(em, t0, self._active_terminal)
            if outcome == "failed":
                if self._step_fail(em, rt, step, reason, handle=handle, exit_code=code):
                    return self._fail_session(em, t0, step.id, reason)
                if code is None:       # optional 就绪超时但仍活着 → 交给运行段继续监控
                    active.append((handle, rt))
                continue
            rt.state = "ready"
            rt.message = ""
            self._emit_step(em, "ready", rt, handle=handle)
            active.append((handle, rt))

        # 7) 运行段：全部步骤已就绪，进入 0.25 s 监控循环
        self._emit_session(em, "running", "全部步骤已启动")
        return self._monitor(em, t0, active)

    # ------------------------------------------------------------ 启动段等待
    def _wait_ready(self, step: Any, plan: StepPlan, handle: ProcessHandle,
                    env: Mapping[str, str], *, em: Optional[Callable[[RunnerEvent], None]] = None,
                    active: Optional[list[tuple[ProcessHandle, StepRuntime]]] = None
                    ) -> tuple[str, str, Optional[int]]:
        """等待一步 settle + ready（0.1 s 切片检查取消、早退与**已启动步骤**的退出）。

        返回 `(outcome, reason, exit_code)`：
        - `("ready", "", None)`：就绪（或无需 ready 且 settle 结束仍活着）；
        - `("failed", 原因, 退出码或 None)`：本步在 settle/ready 期内退出或就绪超时；
        - `("cancel", "", None)`：期间收到停止请求；
        - `("other", "", None)`：**之前已启动的必需步骤**退出（终态在 `self._active_terminal`），
          调用方按 F2（exit 0→finished / 非 0→failed）停其余并结束。

        `active` 是之前步骤的 `(handle, rt)` 列表；其中 optional 步骤退出会在本函数里
        即时标 `done`/`optional_failed` 并从列表移除（不能拖到运行段）。
        """
        others = active if active is not None else []

        def _other_terminal() -> bool:
            """扫已启动步骤；有必需步退出 → 记到 `_active_terminal` 并返回 True。"""
            terminal = self._scan_active(others, em)
            if terminal is not None:
                self._active_terminal = terminal
                return True
            return False

        settle = max(0.0, float(step.settle_seconds or 0.0))
        deadline = time.monotonic() + settle
        while True:
            if self._cancel.is_set():
                return "cancel", "", None
            if _other_terminal():
                return "other", "", None
            code = handle.proc.poll()
            if code is not None:
                return "failed", f"settle 期内退出（exit={code}）", code
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._cancel.wait(min(_READY_SLICE, remaining))

        ready = plan.ready
        if ready is None:
            return "ready", "", None

        timeout = max(0.0, float(ready.timeout_seconds))
        interval = max(0.05, float(ready.interval_seconds))
        deadline = time.monotonic() + timeout
        while True:
            if self._cancel.is_set():
                return "cancel", "", None
            if _other_terminal():
                return "other", "", None
            code = handle.proc.poll()
            if code is not None:
                return "failed", f"就绪检查期间退出（exit={code}）", code
            try:
                ok = bool(self._probe(ready.kind, ready.name, env, self._cancel))
            except Exception:
                ok = False
            if ok:
                return "ready", "", None
            if self._cancel.is_set():
                return "cancel", "", None
            if _other_terminal():
                return "other", "", None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "failed", f"就绪超时（{ready.kind} {ready.name}，{timeout:g}s）", None
            slice_end = time.monotonic() + min(interval, remaining)
            while True:
                if self._cancel.is_set():
                    return "cancel", "", None
                if _other_terminal():
                    return "other", "", None
                code = handle.proc.poll()
                if code is not None:
                    return "failed", f"就绪检查期间退出（exit={code}）", code
                left = slice_end - time.monotonic()
                if left <= 0:
                    break
                self._cancel.wait(min(_READY_SLICE, left))

    # ------------------------------------------------------------ 运行段监控
    def _monitor(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                 active: list[tuple[ProcessHandle, StepRuntime]]) -> SessionResult:
        """运行段 0.25 s 轮询：必需步骤退出停其余并定终态；optional 退出继续。

        与启动段共用 `_scan_active`：optional 退出（含 exit 0）→ done / optional_failed；
        必需步 exit 0 → finished；非 0 → failed。
        """
        while True:
            if self._cancel.is_set():
                return self._finish_cancel(em, t0)
            terminal = self._scan_active(active, em)
            if terminal is not None:
                return self._finish_from_active(em, t0, terminal)
            if not active:
                return self._finish(em, t0, "finished", "全部步骤已结束")
            self._cancel.wait(_MONITOR_POLL)

    def _scan_active(self, active: list[tuple[ProcessHandle, StepRuntime]],
                     em: Optional[Callable[[RunnerEvent], None]]
                     ) -> Optional[tuple[str, StepRuntime, int]]:
        """扫描已启动句柄的退出。

        - optional 步骤退出：exit 0 → `done`，非 0 → `optional_failed`，从 `active` 移除；继续。
        - 必需步骤退出：exit 0 → 返回 `("finished", rt, 0)`；非 0 → `("failed", rt, code)`。
        - 没有必需步骤退出 → 返回 None（`active` 原地更新为仍存活的项）。

        启动段每 0.1 s 与运行段每 0.25 s 都调用它：前面步骤早崩不会等到运行段才发现，
        也不会把原因错记到后面正在等 ready 的步骤。已报告过的状态不重复 emit。
        """
        terminal: Optional[tuple[str, StepRuntime, int]] = None
        kept: list[tuple[ProcessHandle, StepRuntime]] = []
        # 每次扫描顺带刷新各 handle 的后代组 tracking：root 先退出时仍能清掉独立 setsid 的后代
        self._manager.refresh_tracking(self.handles())
        for handle, rt in active:
            code = handle.proc.poll()
            if code is None:
                kept.append((handle, rt))
                continue
            if rt.state in ("done", "failed", "optional_failed", "stopped"):
                continue
            step = self._steps_by_id.get(rt.step_id)
            optional = bool(step is not None and getattr(step, "optional", False))
            if optional:
                if code == 0:
                    rt.state = "done"
                    rt.message = "可选步骤正常退出（exit=0）"
                    self._emit_step(em, "done", rt, message=rt.message, handle=handle, exit_code=code)
                else:
                    rt.state = "optional_failed"
                    rt.message = f"可选步骤退出（exit={code}）"
                    self._emit_step(em, "optional_failed", rt, message=rt.message,
                                    handle=handle, exit_code=code)
                continue
            if code == 0:
                rt.state = "done"
                rt.message = "正常退出（exit=0）"
                self._emit_step(em, "done", rt, message=rt.message, handle=handle, exit_code=code)
                terminal = ("finished", rt, 0)
            else:
                rt.state = "failed"
                rt.message = f"退出码 {code}"
                self._emit_step(em, "failed", rt, message=rt.message, handle=handle, exit_code=code)
                terminal = ("failed", rt, code)
            break
        active[:] = kept
        return terminal

    def _finish_from_active(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                            terminal: Optional[tuple[str, StepRuntime, int]]) -> SessionResult:
        """由「已启动的必需步骤退出」触发收尾（F2）：停其余，终态按 exit 0 / 非 0。"""
        if terminal is None:
            return self._finish(em, t0, "failed", "未知的步骤退出状态", error="unknown")
        status, rt, code = terminal
        if status == "finished":
            return self._finish(em, t0, "finished",
                                f"必需步骤 {rt.step_id} 正常退出（exit=0），已停止其余步骤",
                                stop_running=True)
        return self._finish(em, t0, "failed",
                            f"必需步骤 {rt.step_id} 退出（exit={code}），已停止其余步骤",
                            error=rt.message, stop_running=True)

    def _reconcile_exited(self, em: Optional[Callable[[RunnerEvent], None]]) -> None:
        """收尾前把「已退出但状态仍停 running/ready」的步骤落成 done/failed（诊断准确）。"""
        for handle in self.handles():
            code = handle.proc.poll()
            if code is None:
                continue
            rt = self._runtime_by_uid.get(handle.uid)
            if rt is None or rt.state in ("done", "failed", "optional_failed", "stopped"):
                continue
            step = self._steps_by_id.get(rt.step_id)
            optional = bool(step is not None and getattr(step, "optional", False))
            if optional:
                if code == 0:
                    rt.state = "done"
                    rt.message = "可选步骤正常退出（exit=0）"
                else:
                    rt.state = "optional_failed"
                    rt.message = f"可选步骤退出（exit={code}）"
            elif code == 0:
                rt.state = "done"
                rt.message = "正常退出（exit=0）"
            else:
                rt.state = "failed"
                rt.message = f"退出码 {code}"
            self._emit_step(em, rt.state, rt, message=rt.message, handle=handle, exit_code=code)

    # ------------------------------------------------------------ 停止
    def _stop_running(self, em: Optional[Callable[[RunnerEvent], None]]) -> dict[str, int]:
        """逆序停止本会话进程（含 root 已退出但留下后代组的情况）。

        统一走 `manager.stop_many(..., reverse=True, include_exited=True,
        deadline=now+int+term+1s)`：整批共享阶段时钟，7 步栈最坏 ~6 s 而非 7 倍；
        root 先退出的同类/独立 setsid 后代靠 `refresh_tracking` 记下的组清理。
        只把「停止前仍活着」的步骤标 `stopped`；已以 failed/done 收场的不覆盖终态。
        返回 `uid → 退出码`。
        """
        all_handles = self.handles()
        if not all_handles:
            return {}
        self._manager.refresh_tracking(all_handles)
        running = [h for h in all_handles if h.proc.poll() is None]
        stop = self._protocol.stop
        sigint_wait = float(stop.interrupt_wait_seconds)
        sigterm_wait = float(stop.term_wait_seconds)
        deadline = time.monotonic() + sigint_wait + sigterm_wait + _STOP_KILL_MARGIN
        if running:
            self._emit_session(em, "stopping", "正在逆序停止已启动的步骤…")
        try:
            codes = self._manager.stop_many(
                all_handles, reverse=True, sigint_wait=sigint_wait,
                sigterm_wait=sigterm_wait, deadline=deadline, include_exited=True)
        except Exception:
            codes = {}
        for handle in reversed(running):
            rt = self._runtime_by_uid.get(handle.uid)
            code = codes.get(handle.uid)
            if code is None:
                code = handle.proc.poll()
            alive = handle.proc.poll() is None
            stopped_msg = "停止超时，进程可能仍在运行" if alive else f"已停止（exit={code}）"
            if rt is not None:
                # 已经以失败/完成收场的步骤（如 ready 超时后进程还活着）：只清理进程，
                # 不覆盖它更重要的终态（面板要显示“failed / optional_failed”的原因）。
                if rt.state not in ("failed", "optional_failed", "done"):
                    rt.state = "stopped"
                    rt.message = stopped_msg
                self._emit_step(em, "stopped", rt, message=stopped_msg, handle=handle, exit_code=code)
        return codes

    # ------------------------------------------------------------ 终态
    def _finish(self, em: Optional[Callable[[RunnerEvent], None]], t0: float, status: str,
                message: str, *, error: str = "",
                stop_running: bool = False) -> SessionResult:
        """收尾：可选逆序停掉其余进程 → 补记已退出步骤 → emit 会话终态 → 构造结果。"""
        if stop_running:
            self._stop_running(em)
        self._reconcile_exited(em)
        self._emit_session(em, _FINAL_SESSION_STATE.get(status, "failed"), message)
        return self._build_result(status, message, error, t0)

    def _finish_cancel(self, em: Optional[Callable[[RunnerEvent], None]], t0: float) -> SessionResult:
        """取消路径：逆序停掉已启动进程，返回 `cancelled`（`ok=True`）。"""
        return self._finish(em, t0, "cancelled", "已取消", stop_running=True)

    def _fail_session(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                      step_id: str, reason: str) -> SessionResult:
        """必需步骤失败：逆序停掉已启动进程，返回 `failed`。"""
        return self._finish(em, t0, "failed", f"步骤 {step_id} 失败：{reason}",
                            error=reason, stop_running=True)

    def _invalid(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                 reason: str) -> SessionResult:
        """变量/协议校验失败：`invalid`，一个进程都不起。"""
        return self._finish(em, t0, "invalid", f"变量校验失败：{reason}", error=reason)

    def _env_failed(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                    reason: str) -> SessionResult:
        """环境/计划失败：`env_failed`，一个进程都不起。"""
        return self._finish(em, t0, "env_failed", f"环境准备失败：{reason}", error=reason)

    def _abort_unexpected(self, em: Optional[Callable[[RunnerEvent], None]], t0: float,
                          exc: Exception) -> SessionResult:
        """兜底：意外异常 → 尽量停掉已启动进程 → 返回 `failed`（不让异常逃出 run）。"""
        message = f"会话内部错误：{type(exc).__name__}: {exc}"
        try:
            self._stop_running(em)
        except Exception:
            pass
        self._emit_session(em, "failed", message)
        return self._build_result("failed", message, message, t0)

    def _build_result(self, status: str, message: str, error: str, t0: float) -> SessionResult:
        """按当前运行时状态组装 `SessionResult`（states 按协议步骤顺序）。"""
        states = [self._runtimes[s.id] for s in self._protocol.steps if s.id in self._runtimes]
        return SessionResult(
            status=status,
            session_id=self._session_id,
            ok=status in ("finished", "cancelled"),
            message=message,
            values=dict(self._resolved_values),
            states=states,
            error=error or "",
            duration_s=max(0.0, time.monotonic() - t0),
        )

    # ------------------------------------------------------------ 步骤失败归类
    def _step_fail(self, em: Optional[Callable[[RunnerEvent], None]], rt: StepRuntime,
                   step: Any, reason: str, *, handle: Optional[ProcessHandle] = None,
                   exit_code: Optional[int] = None) -> bool:
        """记录一步失败：optional → `optional_failed` 返回 False（继续）；必需 → `failed` 返回 True。"""
        if getattr(step, "optional", False):
            rt.state = "optional_failed"
            rt.message = reason
            self._emit_step(em, "optional_failed", rt, message=reason,
                            handle=handle, exit_code=exit_code)
            return False
        rt.state = "failed"
        rt.message = reason
        self._emit_step(em, "failed", rt, message=reason, handle=handle, exit_code=exit_code)
        return True

    # ------------------------------------------------------------ 事件发送
    def _emit(self, em: Optional[Callable[[RunnerEvent], None]], event: RunnerEvent) -> None:
        """调用事件回调；回调内异常一律吞掉（GUI 槽出问题不能打断启动/停止）。"""
        cb = em if em is not None else self.emit
        if cb is None:
            return
        try:
            cb(event)
        except Exception:
            pass

    def _emit_session(self, em: Optional[Callable[[RunnerEvent], None]], state: str,
                      message: str = "") -> None:
        """发一条 `kind="session"` 事件。"""
        self._emit(em, RunnerEvent(kind="session", state=state, message=message,
                                   session_id=self._session_id))

    def _emit_step(self, em: Optional[Callable[[RunnerEvent], None]], state: str,
                   rt: StepRuntime, *, message: str = "",
                   handle: Optional[ProcessHandle] = None,
                   exit_code: Optional[int] = None) -> None:
        """发一条 `kind="step"` 事件（带步 id/uid/argv/label）。"""
        self._emit(em, RunnerEvent(
            kind="step",
            state=state,
            step_id=rt.step_id,
            message=message,
            handle=handle,
            uid=rt.uid,
            exit_code=exit_code,
            argv=list(rt.argv),
            label=self._labels.get(rt.step_id, ""),
            session_id=self._session_id,
        ))
