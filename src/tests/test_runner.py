"""core.runner 单测：会话编排（假进程 + 注入 probe/pkg_prefix/base_env，不依赖 ROS）。

覆盖：按序启动与事件序列、settle 后 ready、必需早退失败并逆序停止、optional 早退继续、
取消（启动前 / settle 中 / ready 等待中 / Popen 后竞态 / 环境快照中）、运行段必需步骤
exit 0 → finished、非 0 → failed、ready 超时回滚、可选 ready 超时、env 失败与值非法
一个进程都不起、write 步内容与父目录不存在、write 失败按 optional 继续、disabled_steps
与 enabled=false 跳过、句柄最终全部退出（stop_many）、emit 异常吞掉、Ros2ReadyProbe。

假进程统一用 `sys.executable -c "..."`；事件用列表收集（runner 线程 append）。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from fast_ros2_launch.core.env import EnvSnapshotError, snapshot_env
from fast_ros2_launch.core.proc import ProcessManager
from fast_ros2_launch.core.protocol import load_protocol
from fast_ros2_launch.core.runner import LaunchSession, Ros2ReadyProbe

# ---------------------------------------------------------------- 工具


def _always_ready(kind, name, env, cancel=None):
    """总说就绪的假探测（大多少步不需要真 ROS）。"""
    return True


def _never_ready(kind, name, env, cancel=None):
    """总说不就绪的假探测（ready 超时用）。"""
    return False


def _load(tmp_path: Path, steps, *, variables=None, environment=None, stop=None,
          name="test-proto"):
    """把协议写成 JSON 文件再 `load_protocol`（走真实解析/校验路径）。"""
    data = {
        "protocol": "fast-ros2-launch/protocol",
        "version": "1.0",
        "name": name,
        "environment": {"setups": []} if environment is None else environment,
        "steps": steps,
    }
    if variables is not None:
        data["variables"] = variables
    if stop is not None:
        data["stop"] = stop
    path = tmp_path / "fast_ros2_launch.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_protocol(str(path))


def _sleep_step(step_id: str, seconds: float = 60, **extra):
    """一个收到 SIGINT 就退出的假长驻进程。"""
    return {
        "id": step_id,
        "kind": "exec",
        "argv": [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        **extra,
    }


def _exit_step(step_id: str, code: int, delay: float = 0.0, **extra):
    """延迟 delay 秒后以 code 退出的假进程。"""
    script = f"import sys, time; time.sleep({delay}); sys.exit({code})"
    return {"id": step_id, "kind": "exec", "argv": [sys.executable, "-c", script], **extra}


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _step_events(events, state=None, step_id=None):
    return [
        e for e in events
        if e.kind == "step"
        and (state is None or e.state == state)
        and (step_id is None or e.step_id == step_id)
    ]


def _session_states(events):
    return [e.state for e in events if e.kind == "session"]


def _assert_all_handles_dead(session: LaunchSession, pm: ProcessManager) -> None:
    """所有句柄最终退出：poll 非 None 且 manager 里没有 running。"""
    for h in session.handles():
        assert h.proc.poll() is not None, f"句柄 {h.label} 仍在运行"
    assert pm.running() == [], "manager 里仍有运行中句柄"


class _Run:
    """在后台线程跑 session.run()（模拟 ProtocolWorker 线程）。"""

    def __init__(self, session: LaunchSession):
        self.session = session
        self.result = None
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._target, daemon=True)

    def _target(self) -> None:
        try:
            self.result = self.session.run()
        except BaseException as exc:  # 测试助手：记录后统一断言
            self.error = exc

    def start(self) -> "_Run":
        self.thread.start()
        return self

    def join(self, timeout: float = 25.0):
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "会话线程未在超时内结束"
        assert self.error is None, f"run() 抛出了异常：{self.error!r}"
        return self.result


@contextmanager
def _running(session: LaunchSession):
    """确保测试失败时也会 request_stop + join，不留 60s 假进程。"""
    run = _Run(session).start()
    try:
        yield run
    finally:
        if run.thread.is_alive():
            session.request_stop("test-cleanup")
            run.thread.join(timeout=25)


# ---------------------------------------------------------------- 启动段 / 事件


def test_runner_starts_in_order_and_emits_events(tmp_path: Path):
    """按声明顺序启动：starting → running → ready；取消后逆序停止并发出会话终态。"""
    proto = _load(tmp_path, [_sleep_step("s1"), _sleep_step("s2")])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    assert session.alive is False
    assert session.handles() == []
    assert session.session_id

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready")) == 2), "两步未在超时内就绪"
        assert session.alive is True
        assert len(session.handles()) == 2
        session.request_stop()
        result = run.join()

    assert result.status == "cancelled" and result.ok is True
    assert session.alive is False
    seq = [
        (e.state, e.step_id) for e in events
        if e.kind == "step" and e.state in ("starting", "running", "ready")
    ]
    assert seq == [
        ("starting", "s1"), ("running", "s1"), ("ready", "s1"),
        ("starting", "s2"), ("running", "s2"), ("ready", "s2"),
    ]
    assert _session_states(events) == ["preparing", "env_ready", "running", "stopping", "stopped"]
    # running 事件带 handle / argv / label / uid；事件都带 session_id
    running_ev = _step_events(events, "running", "s1")[0]
    assert running_ev.handle is not None
    assert running_ev.uid == running_ev.handle.uid
    assert running_ev.argv == [sys.executable, "-c", "import time; time.sleep(60)"]
    assert running_ev.label == "test-proto::s1"
    assert all(e.session_id == session.session_id for e in events)
    assert result.session_id == session.session_id
    # 取消：两步句柄都被逆序停止（stopped 事件顺序 = 反启动序）
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s2", "s1"]
    assert {s.step_id: s.state for s in result.states} == {"s1": "stopped", "s2": "stopped"}
    _assert_all_handles_dead(session, pm)
    assert len(pm.all()) == 2  # 句柄留在 manager


def test_runner_settle_then_ready(tmp_path: Path):
    """settle_seconds 等满后才探测；探测用渲染后的 ready.name 与步骤 env。"""
    calls: list = []

    def probe(kind, name, env, cancel=None):
        calls.append((kind, name, time.time(), dict(env)))
        return True

    step = _sleep_step("s1", settle_seconds=0.25)
    step["ready"] = {"kind": "topic", "name": "/clock", "timeout_seconds": 2,
                     "interval_seconds": 0.5}
    proto = _load(tmp_path, [step])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=probe, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready")) == 1), "未就绪"
        session.request_stop()
        run.join()

    assert calls, "probe 未被调用"
    kind, name, called_at, env = calls[0]
    assert (kind, name) == ("topic", "/clock")
    running_ev = _step_events(events, "running", "s1")[0]
    ready_ev = _step_events(events, "ready", "s1")[0]
    assert ready_ev.at - running_ev.at >= 0.2, "settle_seconds 未等满就 ready"
    assert called_at >= running_ev.at + 0.2
    assert "PATH" in env or env  # 探测环境来自会话 env（至少非 None）


# ---------------------------------------------------------------- 失败语义（启动段）


def test_runner_required_early_exit_fails_and_stops_started_in_reverse(tmp_path: Path):
    """必需步骤 settle 期内退出（即使 exit 0 也算失败）→ 逆序停已启动，后续步不再启动。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        _sleep_step("s2"),
        _exit_step("s3", 3, settle_seconds=0.15),
        _sleep_step("s4"),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "failed" and result.ok is False
    assert "s3" in result.message
    failed = _step_events(events, "failed", "s3")
    assert failed and failed[0].exit_code == 3 and failed[0].handle is not None
    # 已启动的 s1/s2 逆序停止；s4 从未启动
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s2", "s1"]
    assert not _step_events(events, "starting", "s4")
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "stopped", "s2": "stopped", "s3": "failed", "s4": "pending"}
    assert len(pm.all()) == 3
    _assert_all_handles_dead(session, pm)


def test_runner_optional_early_exit_continues(tmp_path: Path):
    """optional 步骤早退 → optional_failed，继续启动后续步骤。"""
    proto = _load(tmp_path, [
        _exit_step("s1", 5, settle_seconds=0.15, optional=True),
        _sleep_step("s2"),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready", "s2")) == 1), "s2 未就绪"
        assert len(_step_events(events, "optional_failed", "s1")) == 1
        assert not _step_events(events, "failed"), "optional 失败不应产生 failed 事件"
        session.request_stop()
        result = run.join()

    assert result.status == "cancelled"
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "optional_failed", "s2": "stopped"}
    _assert_all_handles_dead(session, pm)


def test_runner_ready_timeout_rolls_back(tmp_path: Path):
    """必需步骤 ready 超时 → failed，逆序停已启动（含该步进程）。"""
    step = _sleep_step("s1", settle_seconds=0)
    step["ready"] = {"kind": "topic", "name": "/never", "timeout_seconds": 0.5,
                     "interval_seconds": 0.5}
    proto = _load(tmp_path, [step])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_never_ready, emit=events.append)
    t0 = time.monotonic()
    result = session.run()
    elapsed = time.monotonic() - t0

    assert result.status == "failed"
    assert "就绪超时" in result.message
    assert 0.4 <= elapsed < 5.0, f"ready 超时时长异常：{elapsed:.2f}s"
    assert _step_events(events, "failed", "s1"), "应发出 failed 事件"
    assert _step_events(events, "stopped", "s1"), "超时后应停掉该步进程"
    # 终态保留 failed（不因随后清理进程而被覆盖成 stopped）
    assert {s.step_id: s.state for s in result.states} == {"s1": "failed"}
    assert "就绪超时" in result.states[0].message
    _assert_all_handles_dead(session, pm)


def test_runner_optional_ready_timeout_continues(tmp_path: Path):
    """optional 步骤 ready 超时 → optional_failed；进程留着继续跑，会话仍可被取消并停掉它。"""
    step = _sleep_step("s1", settle_seconds=0, optional=True)
    step["ready"] = {"kind": "topic", "name": "/never", "timeout_seconds": 0.5,
                     "interval_seconds": 0.5}
    proto = _load(tmp_path, [step, _sleep_step("s2")])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_never_ready, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready", "s2")) == 1), "s2 未就绪"
        assert len(_step_events(events, "optional_failed", "s1")) == 1
        session.request_stop()
        result = run.join()

    assert result.status == "cancelled"
    # s1 早已记 optional_failed（超时），停它的进程不覆盖该终态；s2 记 stopped
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "optional_failed", "s2": "stopped"}
    _assert_all_handles_dead(session, pm)


# ---------------------------------------------------------------- 取消 / 竞态


def test_runner_cancel_during_settle_stops_in_reverse_and_no_next_step(tmp_path: Path):
    """取消（s2 settle 中）：不再启动 s3；s2、s1 逆序停。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        _sleep_step("s2", settle_seconds=3.0),
        _sleep_step("s3"),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "running", "s2")) == 1), "s2 未启动"
        session.request_stop("user")
        result = run.join()

    assert result.status == "cancelled" and result.ok is True
    assert not _step_events(events, "starting", "s3"), "取消后不得再启动下一步"
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s2", "s1"]
    assert not _step_events(events, "ready", "s2"), "取消应打断 settle，不应 ready"
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "stopped", "s2": "stopped", "s3": "pending"}
    assert len(pm.all()) == 2
    _assert_all_handles_dead(session, pm)


def test_runner_cancel_during_ready_wait_stops_handle(tmp_path: Path):
    """取消（ready 轮询等待中，探测一直 False）：按 0.1s 切片响应，停掉该步。"""
    step = _sleep_step("s1")
    step["ready"] = {"kind": "topic", "name": "/never", "timeout_seconds": 30,
                     "interval_seconds": 0.5}
    calls: list = []

    def probe(kind, name, env, cancel=None):
        calls.append("probe")
        return False

    proto = _load(tmp_path, [step])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=probe, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: bool(calls)), "probe 未被调用"
        t0 = time.monotonic()
        session.request_stop()
        result = run.join()
        elapsed = time.monotonic() - t0

    assert result.status == "cancelled"
    assert elapsed < 2.0, f"ready 等待中取消响应过慢：{elapsed:.2f}s"
    assert not _step_events(events, "failed"), "取消不是失败"
    _assert_all_handles_dead(session, pm)


def test_runner_cancel_before_start_starts_nothing(tmp_path: Path):
    """启动前已取消：一个进程都不起，status=cancelled（ok=True）。"""
    proto = _load(tmp_path, [_sleep_step("s1")])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    session.request_stop("user")
    session.request_stop("user")  # 幂等：第二次不报错
    result = session.run()

    assert result.status == "cancelled" and result.ok is True
    assert pm.all() == []
    assert not _step_events(events, "starting")
    assert _session_states(events) == ["preparing", "stopped"]


def test_runner_cancel_race_after_popen_stops_just_started(tmp_path: Path):
    """Popen 后竞态：start 返回后立刻 request_stop → 该步也被逆序停，下一步不启动。"""

    class RaceManager(ProcessManager):
        def __init__(self):
            super().__init__()
            self.session = None

        def start(self, cmd, **kwargs):
            handle = super().start(cmd, **kwargs)
            if self.session is not None:
                self.session.request_stop("race")
            return handle

    proto = _load(tmp_path, [_sleep_step("s1"), _sleep_step("s2")])
    pm = RaceManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    pm.session = session
    result = session.run()

    assert result.status == "cancelled"
    assert not _step_events(events, "starting", "s2"), "竞态取消后不得继续启动下一步"
    assert not _step_events(events, "ready", "s1"), "Popen 后复检取消应立即停，不等 settle"
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s1"]
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "stopped", "s2": "pending"}
    assert len(pm.all()) == 1
    _assert_all_handles_dead(session, pm)


def test_runner_cancel_during_env_snapshot(tmp_path: Path):
    """环境快照阶段取消：snapshot_env 收到 cancel_event → killpg → status=cancelled，无进程。"""
    slow_setup = tmp_path / "slow_setup.bash"
    slow_setup.write_text("sleep 60\n", encoding="utf-8")
    proto = _load(tmp_path, [_sleep_step("s1")],
                  environment={"setups": [str(slow_setup)]})
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    timer = threading.Timer(0.3, session.request_stop)
    timer.start()
    t0 = time.monotonic()
    result = session.run()
    elapsed = time.monotonic() - t0
    timer.cancel()

    assert result.status == "cancelled" and result.ok is True
    assert elapsed < 5.0, f"环境快照取消响应过慢：{elapsed:.2f}s"
    assert pm.all() == []
    assert not _step_events(events, "starting")


# ---------------------------------------------------------------- 运行段


def test_runner_runtime_required_exit_zero_finishes(tmp_path: Path):
    """运行段必需步骤 exit 0 → finished，并逆序停掉其余步骤。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        _exit_step("s2", 0, delay=0.5, settle_seconds=0.15),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "finished" and result.ok is True
    assert "s2" in result.message
    done = _step_events(events, "done", "s2")
    assert done and done[0].exit_code == 0
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s1"]
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "stopped", "s2": "done"}
    assert "finished" in _session_states(events)
    _assert_all_handles_dead(session, pm)


def test_runner_runtime_required_exit_nonzero_fails(tmp_path: Path):
    """运行段必需步骤非 0 退出 → failed，停其余。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        _exit_step("s2", 7, delay=0.4, settle_seconds=0.15),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "failed" and result.ok is False
    assert "7" in result.message
    failed = _step_events(events, "failed", "s2")
    assert failed and failed[0].exit_code == 7
    assert [e.step_id for e in _step_events(events, "stopped")] == ["s1"]
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "stopped", "s2": "failed"}
    _assert_all_handles_dead(session, pm)


def test_runner_all_optional_exit_finishes(tmp_path: Path):
    """可选步骤 exit 0 → done；非 0 → optional_failed；全部退出 → finished。"""
    proto = _load(tmp_path, [
        _exit_step("s1", 1, delay=0.2, settle_seconds=0.12, optional=True),
        _exit_step("s2", 0, delay=0.4, settle_seconds=0.12, optional=True),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "finished" and result.ok is True
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s1": "optional_failed", "s2": "done"}
    assert len(_step_events(events, "optional_failed")) == 1
    assert len(_step_events(events, "done", "s2")) == 1
    _assert_all_handles_dead(session, pm)


@pytest.mark.parametrize("code,expected_status", [(0, "finished"), (7, "failed")])
def test_runner_previous_required_exit_detected_during_later_ready(tmp_path: Path, code, expected_status):
    """C2：前面必需步在下一步 ready 等待期间退出 → 立刻收尾并指名它（不空等 ready 超时）。"""
    proto = _load(tmp_path, [
        _exit_step("s1", code, delay=0.5, settle_seconds=0.1),
        _sleep_step("s2", seconds=30, settle_seconds=0.1, ready={
            "kind": "topic", "name": "/never", "timeout_seconds": 3, "interval_seconds": 0.5}),
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_never_ready, emit=events.append)
    t0 = time.monotonic()
    result = session.run()
    elapsed = time.monotonic() - t0

    assert result.status == expected_status and result.ok is (expected_status == "finished")
    assert "s1" in result.message, f"失败原因应指向 s1，实际：{result.message!r}"
    assert elapsed < 2.0, f"应立刻收尾而不是等满 3 s ready 超时；实际 {elapsed:.2f}s"
    states = {s.step_id: s.state for s in result.states}
    assert states["s1"] == ("done" if code == 0 else "failed")
    assert states["s2"] == "stopped"
    _assert_all_handles_dead(session, pm)


def test_runner_uses_protocol_stop_waits_and_reverse(tmp_path: Path):
    """停止参数取自协议 stop 块：reverse=True + interrupt/term 秒数 + monotonic deadline。"""

    class SpyManager(ProcessManager):
        def __init__(self):
            super().__init__()
            self.stop_calls: list = []

        def stop_many(self, handles, **kwargs):
            self.stop_calls.append(([h.uid for h in handles], dict(kwargs)))
            return super().stop_many(handles, **kwargs)

    proto = _load(tmp_path, [_sleep_step("s1")],
                  stop={"order": "reverse", "interrupt_wait_seconds": 0.05,
                        "term_wait_seconds": 0.05})
    pm = SpyManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready", "s1")) == 1), "s1 未就绪"
        session.request_stop()
        result = run.join()

    assert result.status == "cancelled"
    assert len(pm.stop_calls) == 1
    uids, kwargs = pm.stop_calls[0]
    assert uids == [session.handles()[0].uid]
    assert kwargs["reverse"] is True
    assert kwargs["sigint_wait"] == pytest.approx(0.05)
    assert kwargs["sigterm_wait"] == pytest.approx(0.05)
    assert isinstance(kwargs["deadline"], float)
    _assert_all_handles_dead(session, pm)


# ---------------------------------------------------------------- 启动前失败（一个进程都不起）


def test_runner_env_failure_starts_nothing(tmp_path: Path):
    """setup 不存在 → env_failed，一个进程都不起。"""
    proto = _load(tmp_path, [_sleep_step("s1")],
                  environment={"setups": [str(tmp_path / "nope" / "setup.bash")]})
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "env_failed" and result.ok is False
    assert pm.all() == []
    assert not _step_events(events, "starting")
    assert result.error
    assert "failed" in _session_states(events)


def test_runner_snapshot_failure_starts_nothing(tmp_path: Path):
    """setup 脚本 source 失败 → env_failed（不降级继承 env），一个进程都不起。"""
    bad = tmp_path / "bad_setup.bash"
    bad.write_text("exit 1\n", encoding="utf-8")
    proto = _load(tmp_path, [_sleep_step("s1")], environment={"setups": [str(bad)]})
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "env_failed"
    assert pm.all() == []
    assert not _step_events(events, "starting")


def test_runner_invalid_values_start_nothing(tmp_path: Path):
    """变量值非法（int 收到 'abc'）→ invalid，一个进程都不起。"""
    proto = _load(tmp_path, [_sleep_step("s1")],
                  variables=[{"name": "stage", "type": "int", "default": 4}])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, values={"stage": "abc"},
                            probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "invalid" and result.ok is False
    assert pm.all() == []
    assert not _step_events(events, "starting")
    assert result.error


def test_runner_plan_error_starts_nothing(tmp_path: Path):
    """所有启用步骤 plan 完再启动：后面的 launch 找不到 → env_failed，前面步骤也不起。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        {"id": "s2", "kind": "launch", "package": "no_such_pkg_xyz",
         "launch_file": "launch/x.launch.py"},
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "env_failed"
    assert pm.all() == []
    assert not _step_events(events, "starting"), "plan 失败前不得启动任何进程"
    assert "s2" in result.error or "s2" in result.message


def test_runner_popen_error_readable(tmp_path: Path):
    """Popen 失败（可执行不存在）→ 可读状态 failed，不抛异常。"""
    proto = _load(tmp_path, [
        {"id": "s1", "kind": "exec", "argv": [str(tmp_path / "no_such_binary")]},
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "failed" and result.ok is False
    assert "无法启动" in result.message
    assert _step_events(events, "failed", "s1")
    assert pm.all() == []
    _assert_all_handles_dead(session, pm)


# ---------------------------------------------------------------- write 步骤


def test_runner_write_step_content_and_run_id(tmp_path: Path):
    """write 步原子写：内容渲染变量与 run_id；完成后会话 finished；不留临时文件。"""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    proto = _load(
        tmp_path,
        [
            {"id": "w", "kind": "write", "path": "out/stage.txt",
             "content": "${stage}\nrun=${run_id}\n"},
            {"id": "w2", "kind": "write", "path": str(tmp_path / "abs.txt"),
             "content": "abs=${stage}"},
        ],
        variables=[{"name": "stage", "type": "int", "default": 4}],
    )
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, values={"stage": "7"},
                            probe=_always_ready, emit=events.append,
                            session_id="sid-1", run_id="frl-test-0001")
    result = session.run()

    assert result.status == "finished" and result.ok is True
    assert (out_dir / "stage.txt").read_text(encoding="utf-8") == "7\nrun=frl-test-0001\n"
    assert (tmp_path / "abs.txt").read_text(encoding="utf-8") == "abs=7"
    assert sorted(os.listdir(out_dir)) == ["stage.txt"], "同目录临时文件未清理"
    assert result.values.get("stage") == "7"
    assert result.session_id == "sid-1"
    assert all(e.session_id == "sid-1" for e in events)
    states = {s.step_id: s.state for s in result.states}
    assert states == {"w": "done", "w2": "done"}
    assert [e.state for e in _step_events(events, step_id="w")] == ["starting", "done"]
    assert pm.all() == []
    assert _session_states(events) == ["preparing", "env_ready", "running", "finished"]


def test_runner_write_missing_parent_plan_error_no_processes(tmp_path: Path):
    """write 父目录不存在 → plan 期失败（env_failed），排在后面的进程步也不起。"""
    proto = _load(tmp_path, [
        _sleep_step("s1"),
        {"id": "w", "kind": "write", "path": "missing/stage.txt", "content": "4\n"},
    ])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)
    result = session.run()

    assert result.status == "env_failed"
    assert pm.all() == []
    assert not _step_events(events, "starting")
    assert not (tmp_path / "missing").exists()


def test_runner_write_failure_optional_continues(tmp_path: Path):
    """write 运行期失败（只读目录）：optional → optional_failed 继续；必需步骤照常启动。"""
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        proto = _load(tmp_path, [
            {"id": "w", "kind": "write", "path": "ro/x.txt", "content": "x", "optional": True},
            _sleep_step("s1"),
        ])
        pm = ProcessManager()
        events: list = []
        session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=events.append)

        with _running(session) as run:
            assert _wait_for(lambda: len(_step_events(events, "ready", "s1")) == 1), "s1 未就绪"
            assert len(_step_events(events, "optional_failed", "w")) == 1
            session.request_stop()
            result = run.join()

        assert result.status == "cancelled"
        states = {s.step_id: s.state for s in result.states}
        assert states == {"w": "optional_failed", "s1": "stopped"}
        assert not (ro / "x.txt").exists()
        _assert_all_handles_dead(session, pm)
    finally:
        ro.chmod(0o700)


# ---------------------------------------------------------------- 跳过 / 其他


def test_runner_disabled_steps_skipped(tmp_path: Path):
    """disabled_steps 与 enabled=false 的步骤 → skipped，不启动进程。"""
    s3 = _sleep_step("s3")
    s3["enabled"] = False
    proto = _load(tmp_path, [_sleep_step("s2"), s3, _sleep_step("s1")])
    pm = ProcessManager()
    events: list = []
    session = LaunchSession(proto, manager=pm, disabled_steps={"s2"},
                            probe=_always_ready, emit=events.append)

    with _running(session) as run:
        assert _wait_for(lambda: len(_step_events(events, "ready", "s1")) == 1), "s1 未就绪"
        assert [e.step_id for e in _step_events(events, "skipped")] == ["s2", "s3"]
        assert not _step_events(events, "starting", "s2")
        assert not _step_events(events, "starting", "s3")
        assert len(pm.all()) == 1
        session.request_stop()
        result = run.join()

    assert result.status == "cancelled"
    states = {s.step_id: s.state for s in result.states}
    assert states == {"s2": "skipped", "s3": "skipped", "s1": "stopped"}
    _assert_all_handles_dead(session, pm)


def test_runner_emit_exception_is_swallowed(tmp_path: Path):
    """emit 回调抛异常被吞掉：会话照常完成。"""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    proto = _load(tmp_path, [
        {"id": "w", "kind": "write", "path": "out/a.txt", "content": "ok"},
    ])

    def boom(event):
        raise RuntimeError("emit 崩了")

    pm = ProcessManager()
    session = LaunchSession(proto, manager=pm, probe=_always_ready, emit=boom)
    result = session.run()

    assert result.status == "finished"
    assert (out_dir / "a.txt").read_text(encoding="utf-8") == "ok"


# ---------------------------------------------------------------- Ros2ReadyProbe


def _fake_ros2(tmp_path: Path, body: str) -> dict:
    """写一个假 `ros2` 脚本到 tmp_path/bin 并返回带它的 env。"""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "ros2"
    script.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    script.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}


def test_ros2_ready_probe_exact_match_after_normalize(tmp_path: Path):
    """精确匹配：规范化前导 `/`；`/clock` 不匹配 `/clock_extra`；未知 kind → False。"""
    env = _fake_ros2(tmp_path, 'if [ "$1 $2" = "topic list" ]; then echo /clock; echo /clock_extra; '
                              'echo /odom; exit 0; fi; exit 1')
    probe = Ros2ReadyProbe(timeout=3.0)
    assert probe("topic", "clock", env) is True
    assert probe("topic", "/clock", env) is True
    assert probe("topic", "/clock_extra", env) is True
    assert probe("topic", "/clock_ex", env) is False
    assert probe("service", "/clock", env) is False
    assert probe("bogus", "/clock", env) is False
    assert probe("topic", "", env) is False


def test_ros2_ready_probe_uses_spin_time(tmp_path: Path):
    """argv 必须带 `--no-daemon --spin-time 1.5`：默认 0.5 s 自旋太短会瞬态漏话题。"""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    args_file = tmp_path / "ros2_args.txt"
    script = bin_dir / "ros2"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{args_file}"\n'
        'if [ "$1 $2" = "topic list" ]; then echo /clock; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

    assert Ros2ReadyProbe(timeout=3.0)("topic", "/clock", env) is True
    argv = args_file.read_text(encoding="utf-8").splitlines()
    assert argv == ["topic", "list", "--no-daemon", "--spin-time", "1.5"]

    assert Ros2ReadyProbe(timeout=3.0, spin_time=0.25)("topic", "/clock", env) is True
    argv2 = args_file.read_text(encoding="utf-8").splitlines()
    assert argv2 == ["topic", "list", "--no-daemon", "--spin-time", "0.25"]


def test_ros2_ready_probe_timeout_returns_false(tmp_path: Path):
    """探测超时 → killpg 并返回 False（默认 5 s，可调小）。"""
    env = _fake_ros2(tmp_path, "sleep 30")
    probe = Ros2ReadyProbe(timeout=0.4)
    t0 = time.monotonic()
    assert probe("topic", "/clock", env) is False
    elapsed = time.monotonic() - t0
    assert elapsed < 3.0, f"探测超时未及时返回：{elapsed:.2f}s"


def test_ros2_ready_probe_cancel_returns_false_fast(tmp_path: Path):
    """探测中取消 → killpg 立即返回 False。"""
    env = _fake_ros2(tmp_path, "sleep 30")
    probe = Ros2ReadyProbe(timeout=10.0)
    cancel = threading.Event()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    t0 = time.monotonic()
    assert probe("topic", "/clock", env, cancel) is False
    elapsed = time.monotonic() - t0
    timer.cancel()
    assert elapsed < 2.5, f"取消未及时打断探测：{elapsed:.2f}s"


def test_ros2_ready_probe_missing_binary_returns_false(tmp_path: Path):
    """ros2 不存在 → False（不抛）。"""
    probe = Ros2ReadyProbe(timeout=1.0)
    assert probe("node", "/x", {"PATH": str(tmp_path / "no_bin")}) is False


# ---------------------------------------------------------------- env snapshot 取消


def test_snapshot_env_cancel_kills_group_and_raises(tmp_path: Path):
    """snapshot_env(cancel_event)：置位后快速 killpg 并抛指定文案；旧调用不受影响。"""
    setup = tmp_path / "slow.bash"
    setup.write_text("sleep 60\n", encoding="utf-8")
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    t0 = time.monotonic()
    with pytest.raises(EnvSnapshotError, match="环境快照已取消"):
        snapshot_env([str(setup)], timeout=20.0, cancel_event=cancel)
    assert time.monotonic() - t0 < 3.0

    # 已置位的 event：立刻抛（不启动 bash）
    t0 = time.monotonic()
    with pytest.raises(EnvSnapshotError, match="环境快照已取消"):
        snapshot_env([str(setup)], timeout=20.0, cancel_event=cancel)
    assert time.monotonic() - t0 < 0.5

    # 不传 cancel_event 的旧行为：超时文案不变
    quick = tmp_path / "quick.bash"
    quick.write_text("sleep 60\n", encoding="utf-8")
    with pytest.raises(EnvSnapshotError, match="环境快照超时"):
        snapshot_env([str(quick)], timeout=0.3)


def test_runner_cleans_orphaned_child_when_root_exits(tmp_path: Path):
    """C2b：root 先退出留下独立 setsid 子进程 → 会话收尾必须清掉它（tracking + include_exited）。"""
    pidfile = tmp_path / "child.pid"
    child = "import time; time.sleep(60)"
    parent = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True)\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(0.3); sys.exit(0)"
    )
    proto = _load(tmp_path, [
        {"id": "root", "kind": "exec", "argv": [sys.executable, "-c", parent]},
        _sleep_step("other", seconds=30),
    ])
    pm = ProcessManager()
    session = LaunchSession(proto, manager=pm, probe=_always_ready)
    result = session.run()
    assert result.status == "finished"
    assert pidfile.is_file(), "前置条件：子进程应已启动"
    cpid = int(pidfile.read_text())
    time.sleep(0.3)
    try:
        data = open(f"/proc/{cpid}/stat", "r", encoding="utf-8", errors="replace").read()
        alive = data.rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        alive = False
    assert not alive, f"root 退出后留下的子进程 {cpid} 未被清理"
    _assert_all_handles_dead(session, pm)
