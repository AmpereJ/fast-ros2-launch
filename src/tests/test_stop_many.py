"""core.proc.stop_many 单测：整批分阶段停止、逆序、deadline、幂等、跳过已退出。

用真实短进程（`sys.executable -c ...` 与忽略信号的 bash）验证行为；发信号顺序用
monkeypatch `os.killpg` 记录。注意总时长与阶段等待都压得很小，避免拖慢测试。
"""
from __future__ import annotations

import os
import signal
import sys
import threading
import time

import fast_ros2_launch.core.proc as proc_mod
from fast_ros2_launch.core.proc import ProcessManager


def _sleeper(pm: ProcessManager, label: str = "sleep"):
    """起一个收到 SIGINT 就退出的 Python 假进程。"""
    return pm.start([sys.executable, "-c", "import time; time.sleep(60)"], label=label)


def _stubborn(pm: ProcessManager, label: str = "stubborn"):
    """起一个 INT/TERM 都忽略的 bash（SIG_IGN 会被 sleep 子进程继承）。"""
    return pm.start(["bash", "-c", "trap '' INT TERM; sleep 60"], label=label)


def _record_killpg(monkeypatch):
    """monkeypatch `os.killpg` 记录 (pgid, sig) 并照常转发；返回 calls 列表。"""
    calls: list[tuple[int, int]] = []
    real = os.killpg

    def record(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        real(pgid, sig)

    monkeypatch.setattr(proc_mod.os, "killpg", record)
    return calls


def _first_seen_order(calls, sig):
    """某级信号里，pgid 首次出现的顺序（去重，保持调用序）。"""
    out: list[int] = []
    for pgid, s in calls:
        if s == sig and pgid not in out:
            out.append(pgid)
    return out


def test_stop_many_reverse_signal_order(monkeypatch):
    """reverse=True：SIGINT 按输入反序发（后启动先停）。"""
    pm = ProcessManager()
    hs = [_sleeper(pm, f"p{i}") for i in range(3)]
    time.sleep(0.3)
    calls = _record_killpg(monkeypatch)
    codes = pm.stop_many(hs, reverse=True, sigint_wait=1.0, sigterm_wait=0.5)
    assert all(isinstance(codes[h.uid], int) for h in hs)
    assert all(h.proc.poll() is not None for h in hs)
    assert _first_seen_order(calls, signal.SIGINT) == [hs[2].pgid, hs[1].pgid, hs[0].pgid]


def test_stop_many_forward_signal_order(monkeypatch):
    """reverse=False：按输入顺序发信号。"""
    pm = ProcessManager()
    hs = [_sleeper(pm, f"p{i}") for i in range(2)]
    time.sleep(0.3)
    calls = _record_killpg(monkeypatch)
    pm.stop_many(hs, reverse=False, sigint_wait=1.0, sigterm_wait=0.5)
    assert _first_seen_order(calls, signal.SIGINT) == [hs[0].pgid, hs[1].pgid]


def test_stop_many_stubborn_escalates_int_term_kill(monkeypatch):
    """忽略 INT/TERM 的进程：阶段依次升级 INT→TERM→KILL，最终 -9。"""
    pm = ProcessManager()
    h = _stubborn(pm)
    time.sleep(0.4)
    calls = _record_killpg(monkeypatch)
    codes = pm.stop_many([h], sigint_wait=0.3, sigterm_wait=0.3)
    assert codes[h.uid] == -signal.SIGKILL
    levels = [s for pgid, s in calls if pgid == h.pgid]
    # 每级可能连发两次（发→重扫→再发），压缩相邻重复后必须按 INT→TERM→KILL 出现
    compressed = [s for i, s in enumerate(levels) if i == 0 or s != levels[i - 1]]
    assert compressed[:3] == [signal.SIGINT, signal.SIGTERM, signal.SIGKILL]


def test_stop_many_ignores_int_only_then_term_exits(monkeypatch):
    """只忽略 SIGINT 的进程：SIGTERM 阶段即退出（-15），不需要 KILL。"""
    pm = ProcessManager()
    h = pm.start(["bash", "-c", "trap '' INT; sleep 60"], label="ignore-int")
    time.sleep(0.4)
    calls = _record_killpg(monkeypatch)
    codes = pm.stop_many([h], sigint_wait=0.3, sigterm_wait=1.0)
    assert codes[h.uid] == -signal.SIGTERM
    sigs = [s for pgid, s in calls if pgid == h.pgid]
    assert signal.SIGINT in sigs and signal.SIGTERM in sigs
    assert signal.SIGKILL not in sigs


def test_stop_many_deadline_clamps_total_duration():
    """deadline 是 monotonic 绝对时刻：INT/TERM 等待被钳制，总时长 ≤ deadline + 1s 收尸。"""
    pm = ProcessManager()
    h = _stubborn(pm)
    time.sleep(0.4)
    t0 = time.monotonic()
    codes = pm.stop_many([h], sigint_wait=5.0, sigterm_wait=5.0, deadline=t0 + 0.5)
    elapsed = time.monotonic() - t0
    assert codes[h.uid] == -signal.SIGKILL
    assert elapsed >= 0.4, f"应当等满给 SIGINT 的宽限（实际 {elapsed:.2f}s）"
    assert elapsed <= 0.5 + 1.0 + 0.6, f"deadline 未钳制总时长：{elapsed:.2f}s"


def test_stop_many_batches_share_one_phase_clock():
    """多个顽固进程共享同一套阶段时钟：两个一起 ≤ 单批预算，而不是各自 3+2+1。"""
    pm = ProcessManager()
    hs = [_stubborn(pm, f"stub{i}") for i in range(2)]
    time.sleep(0.4)
    t0 = time.monotonic()
    codes = pm.stop_many(hs, sigint_wait=3.0, sigterm_wait=2.0)
    elapsed = time.monotonic() - t0
    assert all(codes[h.uid] == -signal.SIGKILL for h in hs)
    # 默认预算 3+2+1=6s；逐个 stop 会是 ~12s。给 1s 调度余量。
    assert elapsed <= 3.0 + 2.0 + 1.0 + 1.0, f"批量停止未共享阶段时钟：{elapsed:.2f}s"


def test_stop_many_empty_returns_empty_dict():
    assert ProcessManager().stop_many([]) == {}


def test_stop_many_skips_already_exited_handles(monkeypatch):
    """已退出的 handle 不发信号，只登记退出码；仍活着的照常停。"""
    pm = ProcessManager()
    done = pm.start([sys.executable, "-c", "print('bye')"], label="done")
    done.proc.wait(timeout=10)
    alive = _sleeper(pm, "alive")
    time.sleep(0.3)
    calls = _record_killpg(monkeypatch)
    codes = pm.stop_many([done, alive], sigint_wait=0.5, sigterm_wait=0.5)
    assert codes[done.uid] == 0
    assert done.state == "exited" and done.exit_code == 0
    assert done.pgid not in {pgid for pgid, _ in calls}
    assert alive.proc.poll() is not None
    assert codes[alive.uid] is not None


def test_stop_many_deduplicates_same_handle():
    """同一 handle 传多次只停一次、只返回一个条目。"""
    pm = ProcessManager()
    h = _sleeper(pm)
    time.sleep(0.2)
    codes = pm.stop_many([h, h, h], sigint_wait=0.5, sigterm_wait=0.5)
    assert list(codes) == [h.uid]
    assert h.proc.poll() is not None


def test_stop_many_concurrent_with_stop_is_idempotent():
    """并发 stop_many + stop：互不破坏、都等到真退出、返回同一退出码。"""
    pm = ProcessManager()
    h = _sleeper(pm)
    time.sleep(0.2)
    out: dict[str, object] = {}
    errors: list[BaseException] = []

    def many() -> None:
        try:
            out["many"] = pm.stop_many([h], sigint_wait=0.5, sigterm_wait=0.5)
        except Exception as exc:  # 线程里记录后统一断言
            errors.append(exc)

    def one() -> None:
        try:
            out["stop"] = pm.stop(h, sigint_wait=0.5, sigterm_wait=0.5)
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=many)
    t2 = threading.Thread(target=one)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not errors
    assert h.proc.poll() is not None
    assert out["many"][h.uid] == out["stop"]


def test_stop_all_delegates_to_stop_many(monkeypatch):
    """stop_all = stop_many(self.running(), reverse=True)。"""
    pm = ProcessManager()
    h1 = _sleeper(pm, "a")
    h2 = _sleeper(pm, "b")
    recorded: dict[str, object] = {}

    def fake_stop_many(handles, **kwargs):
        recorded["uids"] = [h.uid for h in handles]
        recorded["kwargs"] = kwargs
        return {}

    monkeypatch.setattr(pm, "stop_many", fake_stop_many)
    pm.stop_all()
    assert set(recorded["uids"]) == {h1.uid, h2.uid}
    assert recorded["kwargs"] == {"reverse": True}
    # 清理：假 stop_many 没真的停，恢复后真停
    monkeypatch.undo()
    pm.stop_many([h1, h2], sigint_wait=0.5, sigterm_wait=0.5)


def test_stop_all_stops_only_running(monkeypatch):
    """stop_all 只把仍在运行的句柄交给 stop_many（已退出的不再开火）。"""
    pm = ProcessManager()
    done = pm.start([sys.executable, "-c", "pass"], label="done")
    done.proc.wait(timeout=10)
    alive = _sleeper(pm, "alive")
    time.sleep(0.2)
    seen: list[str] = []

    def fake_stop_many(handles, **kwargs):
        seen.extend(h.uid for h in handles)
        return {}

    monkeypatch.setattr(pm, "stop_many", fake_stop_many)
    pm.stop_all()
    assert seen == [alive.uid]
    monkeypatch.undo()
    pm.stop_many([alive], sigint_wait=0.5, sigterm_wait=0.5)


def _pid_alive(pid: int) -> bool:
    """进程存在且不是僵尸。"""
    try:
        data = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return False
    return data.rsplit(")", 1)[1].split()[0] != "Z"


def test_stop_many_include_exited_cleans_orphaned_children(tmp_path):
    """root 先退出后，include_exited=True 仍清掉同组与独立 setsid 的孤儿后代。"""
    pm = ProcessManager()
    pidfile = tmp_path / "children.pid"
    child = "import time; time.sleep(60)"
    parent = (
        "import subprocess, sys, time\n"
        f"a = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        f"b = subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True)\n"
        f"open({str(pidfile)!r}, 'w').write(f'{{a.pid}} {{b.pid}}')\n"
        "time.sleep(0.5); sys.exit(0)"
    )
    h = pm.start([sys.executable, "-c", parent], label="root")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not pidfile.is_file():
        time.sleep(0.02)
    assert pidfile.is_file(), "子进程未启动"
    # root 还活着时记下后代组（会话里的 _scan_active 会持续做这件事）
    pm.refresh_tracking([h])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and h.proc.poll() is None:
        time.sleep(0.02)
    assert h.proc.poll() == 0, "root 应已正常退出"
    pids = [int(x) for x in pidfile.read_text().split()]
    assert all(_pid_alive(p) for p in pids), "前置条件：root 退出后两个后代仍活"

    codes = pm.stop_many([h], include_exited=True, sigint_wait=0.2, sigterm_wait=0.2)
    time.sleep(0.2)
    assert codes[h.uid] == 0
    assert not any(_pid_alive(p) for p in pids), f"孤儿后代未清理：{pids}"
