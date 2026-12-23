"""core.proc 单测：启动、分级停止、prune、输出缓冲（真实子进程，注意速度）。"""
import os
import signal
import time
from pathlib import Path

import pytest

from fast_ros2_launch.core.proc import ProcessManager


def test_start_and_exit_detection():
    pm = ProcessManager()
    h = pm.start(["python3", "-c", "import time; time.sleep(5)"], label="sleep")
    assert h.running
    assert h.state == "running"

    # 等它退出 & prune
    pm.stop(h, sigint_wait=0.2, sigterm_wait=0.2)
    pm.prune()
    assert h.state == "exited"
    assert h.exit_code is not None


def test_stop_sends_sigint_to_group():
    pm = ProcessManager()
    # 子进程写 PID，父进程 sleep——验证整组被杀（子进程也收到信号）
    h = pm.start([
        "bash", "-c",
        "trap 'echo GOT_INT; exit 42' INT; sleep 100",
    ], label="trap")
    assert h.running
    # 等 bash 起来并注册 trap
    time.sleep(0.4)
    pm.stop(h, sigint_wait=1.5, sigterm_wait=0.5)
    # SIGINT 被 trap 捕获 → 退出码 42（bash 的 trap exit 语义）
    assert h.state == "exited"
    assert h.exit_code == 42


def test_stop_escalates_to_kill():
    pm = ProcessManager()
    h = pm.start(["bash", "-c", "trap '' INT TERM; sleep 100"], label="stubborn")
    time.sleep(0.3)
    pm.stop(h, sigint_wait=0.2, sigterm_wait=0.2)
    # INT/TERM 都被忽略 → 升级 SIGKILL → 退出码 -9
    assert h.exit_code == -signal.SIGKILL


def test_prune_only_reaps_exited():
    pm = ProcessManager()
    h1 = pm.start(["python3", "-c", "import time; time.sleep(0.2)"], label="short")
    h2 = pm.start(["python3", "-c", "import time; time.sleep(5)"], label="long")
    time.sleep(0.5)
    reaped = pm.prune()
    assert h1.state == "exited"
    assert h2.running
    assert any(r.uid == h1.uid for r in reaped)
    pm.stop(h2)


def test_read_output_buffers_stream():
    pm = ProcessManager()
    h = pm.start(["python3", "-c",
                  "import sys; print('hello out'); print('hello err', file=sys.stderr)"],
                 label="io")
    h.proc.wait(timeout=5)
    pm.prune()
    out = pm.read_output(h)
    assert "hello out" in out
    assert "hello err" in out


def test_stop_all_reverse_order():
    pm = ProcessManager()
    h1 = pm.start(["python3", "-c", "import time; time.sleep(30)"], label="a")
    h2 = pm.start(["python3", "-c", "import time; time.sleep(30)"], label="b")
    h1_uid, h2_uid = h1.uid, h2.uid
    pm.stop_all()
    assert pm.get(h1_uid).state == "exited"
    assert pm.get(h2_uid).state == "exited"


def test_read_output_nonblocking_slow_writer():
    """第 6 轮卡死回归：慢输出进程下 read_output 必须立即返回（不阻塞 GUI）。"""
    import time as _t
    pm = ProcessManager()
    # 每 0.3s 输出一行（远小于 8192 字节），持续 2s
    h = pm.start([
        "python3", "-u", "-c",
        "import time,sys\n"
        "for i in range(6):\n"
        "    print('line', i); sys.stdout.flush(); time.sleep(0.3)\n"
        "time.sleep(5)\n",
    ], label="slow")
    _t.sleep(0.5)
    for _ in range(5):
        t0 = _t.monotonic()
        pm.read_output(h)
        dt = _t.monotonic() - t0
        assert dt < 0.2, f"read_output 阻塞了 {dt:.2f}s（卡死根因复发）"
        _t.sleep(0.1)
    pm.stop(h)


def test_forget_removes_from_registry():
    pm = ProcessManager()
    h = pm.start(["python3", "-c", "import time; time.sleep(30)"], label="x")
    # forget 语义 = 放弃管理，但测试不留孤儿：先停止再 forget
    pm.stop(h)
    pm.forget(h.uid)
    assert pm.get(h.uid) is None


def test_stop_kills_setsid_grandchild():
    """ros2 launch 场景（exp-0005 实测）：子进程独立 setsid，stop 必须树级清杀。"""
    import os as _os
    from fast_ros2_launch.core.proc import _proc_snapshot
    pm = ProcessManager()
    # bash 起一个 setsid 独立会话子进程 + 一个普通子进程，均长 sleep
    h = pm.start([
        "bash", "-c",
        "python3 -c 'import os,time; os.setsid(); time.sleep(100)' & "
        "python3 -c 'import time; time.sleep(100)' & "
        "wait",
    ], label="tree")
    time.sleep(0.8)

    # 收集全部后代 pid（BFS）
    snap = _proc_snapshot()
    children = {}
    for pid, (ppid, _) in snap.items():
        children.setdefault(ppid, []).append(pid)
    descendants = []
    queue = [h.proc.pid]
    seen = {h.proc.pid}
    while queue:
        cur = queue.pop()
        for c in children.get(cur, []):
            if c not in seen:
                seen.add(c)
                descendants.append(c)
                queue.append(c)
    assert descendants, "应有后代进程"
    # 记录每个后代的 starttime（内核时钟）：stop 后 starttime 变化 = pid 被复用 = 原进程已死
    starts = {p: _proc_starttime(p) for p in descendants}

    pm.stop(h, sigint_wait=0.5, sigterm_wait=1.0)
    time.sleep(0.5)

    alive = [p for p in descendants if _pid_alive_with_start(p, starts.get(p))]
    assert not alive, f"树级清杀后仍存活：{alive}"


def _proc_starttime(pid: int):
    """/proc/<pid>/stat 的 starttime 字段（field 22 → comm 后 split idx 19）。"""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
        return stat[stat.rfind(")") + 2:].split()[19]
    except (FileNotFoundError, IndexError, OSError):
        return None


def _pid_alive_with_start(pid: int, expected_start) -> bool:
    """同一进程（starttime 一致）仍非 zombie → 存活。"""
    cur = _proc_starttime(pid)
    if cur is None or cur != expected_start:
        return False      # 已消失或被复用
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
        return stat[stat.rfind(")") + 2:].split()[0] != "Z"
    except (FileNotFoundError, OSError, IndexError):
        return False

def test_stop_is_reentrant():
    """回归（P1-3）：并发 stop 不得立即返回假 -1（第二个调用必须等到真退出）。"""
    import threading
    import time
    pm = ProcessManager()
    h = pm.start(["bash", "-c", "trap '' INT TERM; sleep 30"], label="stubborn")
    t = threading.Thread(target=lambda: pm.stop(h))
    t.start()
    time.sleep(0.3)
    t0 = time.time()
    rc2 = pm.stop(h)
    took = time.time() - t0
    assert h.proc.poll() is not None, "第二个 stop 返回时进程必须已退出"
    assert took > 0.5, f"第二个 stop 立即返回（{took:.2f}s）"
    assert rc2 == -9
    t.join(timeout=10)
