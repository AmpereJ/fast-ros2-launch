"""MainWindow ↔ 启动协议集成测试（offscreen）。

覆盖 GUI 层接线（core/runner 自身在 test_runner.py 覆盖）：
- 工作区扫描后自动发现并加载 `fast_ros2_launch.json`，切到「启动协议」tab；
- 「启动全部」经 ProtocolWorker 起两个假进程，「全部停止」（RunPanel）走 stop_hook → 逆序停；
- 勾选「自动」但没保存就直接启动：MainWindow 深拷贝协议并清空 default，本次真的用自动值；
- 协议会话活跃时切换工作区被拒绝并回滚下拉。

不依赖 ROS：协议 `environment.setups=[]`，步骤是 `sys.executable -c "time.sleep(...)"`。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication


def _wait(app: QApplication, pred, timeout: float = 10.0) -> bool:
    """跑事件循环直到 pred() 为真或超时（QThread 信号需要 processEvents 投递）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(pred())


def _write_protocol(ws: Path, steps: list[dict], variables: list[dict] | None = None,
                    env_vars: dict | None = None) -> Path:
    data = {
        "protocol": "fast-ros2-launch/protocol",
        "version": "1.0",
        "name": "测试协议",
        "workspace": ".",
        "environment": {"setups": [], "vars": dict(env_vars or {})},
        "variables": list(variables or []),
        "steps": steps,
        "stop": {"order": "reverse", "interrupt_wait_seconds": 0.2, "term_wait_seconds": 0.2},
    }
    path = ws / "fast_ros2_launch.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _sleep_step(step_id: str, settle: float = 0.1) -> dict:
    return {
        "id": step_id,
        "kind": "exec",
        "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
        "settle_seconds": settle,
    }


def _make_window(app: QApplication, ws: Path, monkeypatch):
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    win._workspaces = [str(ws)]
    win._refresh_ws_combo()
    win._on_ws_changed(0)
    return win


def test_protocol_autoload_and_start_stop_via_runpanel(app, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_protocol(ws, [_sleep_step("one"), _sleep_step("two")])
    win = _make_window(app, ws, monkeypatch)
    try:
        # 扫描完成 → 协议自动加载 → 切到协议 tab
        assert _wait(app, lambda: win._scans.get(str(ws)) is not None
                     and win._protocol_panel.has_protocol(), 10), "协议未自动加载"
        assert win._protocol_path == str(ws / "fast_ros2_launch.json")
        assert win._right_tabs.currentWidget() is win._protocol_panel
        assert win._protocol_panel.step_ids() == ["one", "two"]

        # 启动：两个假进程 → 面板状态 ready
        win._on_protocol_start()
        assert _wait(app, lambda: win._session is not None
                     and win._run_panel._table.rowCount() == 2, 10), "协议未启动两个步骤"
        assert _wait(app, lambda: all(
            win._protocol_panel._step_states.get(sid) == "ready" for sid in ("one", "two")), 10)
        handles = win._session.handles()
        assert len(handles) == 2 and all(h.proc.poll() is None for h in handles)

        # 「全部停止」（RunPanel）必须经 stop_hook 转交会话（不是只停现存进程后下一步照起）
        win._run_panel._on_stop_all()
        assert _wait(app, lambda: win._session is None, 10), "会话未停止"
        assert win._pm.running() == []
        assert all(h.proc.poll() is not None for h in handles)
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()


def test_auto_checked_without_save_uses_auto_value_for_this_launch(app, tmp_path, monkeypatch):
    """F5 残留：勾自动但没保存就启动 → 本次必须用自动生成值（MainWindow 深拷贝清 default）。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    steps = [{
        "id": "write-rid",
        "kind": "write",
        "path": "rid.txt",
        "content": "${rid}",
    }]
    variables = [{
        "name": "rid",
        "type": "string",
        "default": "explicit-default",
        "auto": {"generator": "run_id"},
    }]
    _write_protocol(ws, steps, variables)
    win = _make_window(app, ws, monkeypatch)
    try:
        assert _wait(app, lambda: win._protocol_panel.has_protocol(), 10)
        row = win._protocol_panel._var_rows["rid"]
        row.auto_cb.setChecked(True)          # 勾自动（未点保存）
        assert win._protocol_panel.values() == {}

        win._on_protocol_start()
        assert _wait(app, lambda: win._session is None
                     and (ws / "rid.txt").is_file(), 10), "write 步骤未完成"
        got = (ws / "rid.txt").read_text(encoding="utf-8").strip()
        assert got.startswith("frl-"), f"应使用自动 run_id，实际 {got!r}"
        assert got != "explicit-default"
        # 面板/协议对象本身不被偷偷改掉（保存前 default 仍显式）
        assert win._protocol_panel._var_rows["rid"].var.default == "explicit-default"
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()


def test_workspace_switch_blocked_while_protocol_session_active(app, tmp_path, monkeypatch):
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    _write_protocol(ws1, [_sleep_step("hold")])
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    try:
        win._workspaces = [str(ws1), str(ws2)]
        win._refresh_ws_combo()
        win._on_ws_changed(0)
        assert _wait(app, lambda: win._scans.get(str(ws1)) is not None
                     and win._protocol_panel.has_protocol(), 10)
        win._on_protocol_start()
        assert _wait(app, lambda: win._session is not None
                     and win._run_panel._table.rowCount() == 1, 10)
        assert _wait(app, lambda: win._protocol_panel._step_states.get("hold") == "ready", 10)

        win._ws_combo.setCurrentIndex(1)      # 触发 _on_ws_changed
        app.processEvents()
        assert win._ws_combo.currentData() == str(ws1), "活跃会话时应回滚工作区下拉"
        assert win._current_ws == str(ws1)
        assert win._session is not None

        win._on_protocol_stop()
        assert _wait(app, lambda: win._session is None, 10)
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()

def test_plan_failure_marks_step_failed_and_starts_nothing(app, tmp_path, monkeypatch):
    """计划失败（write 父目录不存在）→ 不启动任何进程，且失败落在具体步骤上。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_protocol(ws, [{
        "id": "bad-write",
        "kind": "write",
        "path": "missing-dir/out.txt",
        "content": "x",
    }])
    win = _make_window(app, ws, monkeypatch)
    try:
        assert _wait(app, lambda: win._protocol_panel.has_protocol(), 10)
        win._on_protocol_start()
        assert win._session is not None
        assert _wait(app, lambda: win._session is None, 10), "计划失败会话未结束"
        assert win._pm.running() == []
        assert win._pm.all() == []
        assert win._protocol_panel._step_states.get("bad-write") == "failed"
        assert not (ws / "missing-dir" / "out.txt").exists()
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()


def test_protocol_single_row_stop_is_per_process_and_runner_fails_rest(app, tmp_path, monkeypatch):
    """F3：协议会话里单行「停止」只停该进程；必需步被停 → runner 判 failed 并停其余。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_protocol(ws, [_sleep_step("one"), _sleep_step("two")])
    win = _make_window(app, ws, monkeypatch)
    try:
        assert _wait(app, lambda: win._scans.get(str(ws)) is not None
                     and win._protocol_panel.has_protocol(), 10)
        win._on_protocol_start()
        assert _wait(app, lambda: win._session is not None
                     and win._run_panel._table.rowCount() == 2, 10)
        assert _wait(app, lambda: all(
            win._protocol_panel._step_states.get(sid) == "ready" for sid in ("one", "two")), 10)
        h = win._session.handles()[0]
        win._run_panel.stop_one(h.uid)
        assert _wait(app, lambda: win._session is None, 15), "单行停止后会话应结束"
        assert win._pm.running() == []
        states = win._protocol_panel._step_states
        assert states.get("one") in ("stopped", "failed")
        assert states.get("two") == "stopped"
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()


def test_close_event_closing_reentry_runs_shutdown(app, tmp_path, monkeypatch):
    """C5：后台停止完成后的 closeEvent 二次进入必须走 shutdown（不直接 accept）。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_protocol(ws, [_sleep_step("one")])
    win = _make_window(app, ws, monkeypatch)
    calls = []
    try:
        assert _wait(app, lambda: win._protocol_panel.has_protocol(), 10)
        monkeypatch.setattr(win, "shutdown", lambda: calls.append(1))
        win._closing = True
        ev = QCloseEvent()
        win.closeEvent(ev)
        assert ev.isAccepted() is True
        assert calls == [1]
    finally:
        win._closing = False
        win.shutdown()
        win.deleteLater()
        app.processEvents()


def test_switch_during_scan_keeps_both_results_and_protocol_load(app, tmp_path, monkeypatch):
    """T6：A 扫描在飞时切到 B，不能因别的 Worker 收尾把 B 的 done 结果丢掉（_scanning 不能卡住）。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    for trial in range(5):
        ws_a = tmp_path / f"wsA{trial}"
        (ws_a / "src").mkdir(parents=True)
        ws_b = tmp_path / f"wsB{trial}"
        (ws_b / "src").mkdir(parents=True)
        _write_protocol(ws_b, [_sleep_step("one")])
        WS_LIST_FILE.unlink(missing_ok=True)
        win = MainWindow()
        try:
            win._workspaces = [str(ws_a), str(ws_b)]
            win._refresh_ws_combo()
            win._on_ws_changed(0)               # A 扫描启动
            win._ws_combo.setCurrentIndex(1)     # 立刻切 B（B 扫描 + 协议加载）
            ok = _wait(app, lambda: (
                str(ws_a) in win._scans and str(ws_b) in win._scans
                and not win._scanning and win._protocol_panel.has_protocol()), 15)
            assert ok, (f"trial {trial}: 扫描/加载卡住 scans={set(win._scans)} "
                        f"scanning={set(win._scanning)}")
            assert win._protocol_path == str(ws_b / "fast_ros2_launch.json")
        finally:
            win.shutdown()
            win.deleteLater()
            app.processEvents()


def test_infer_workspace_prefers_installed_root_for_multi_root_projects(app, tmp_path):
    """SACBot/ackman-SAC 扫到 jazzy + reference 两个根时，协议 workspace 应推断为 jazzy。"""
    from fast_ros2_launch.core.workspace import PackageInfo, WorkspaceScan
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    ws = tmp_path / "proj"
    (ws / "jazzy" / "install").mkdir(parents=True)
    (ws / "jazzy" / "install" / "setup.bash").write_text("# setup\n", encoding="utf-8")
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    try:
        win._scans[str(ws)] = WorkspaceScan(root=str(ws), packages=[
            PackageInfo("a", str(ws / "jazzy/src/a"), False, ws_rel="jazzy"),
            PackageInfo("b", str(ws / "reference/x/b"), False, ws_rel="reference/x"),
            PackageInfo("c", str(ws / "other/c"), False, ws_rel="."),
        ])
        assert win._infer_workspace_rel(str(ws)) == "jazzy"
        only = tmp_path / "only"
        only.mkdir()
        win._scans[str(only)] = WorkspaceScan(root=str(only), packages=[
            PackageInfo("a", str(only / "src/a"), False, ws_rel="."),
            PackageInfo("b", str(only / "src/b"), False, ws_rel="."),
        ])
        assert win._infer_workspace_rel(str(only)) == "."
    finally:
        win.shutdown()
        win.deleteLater()
        app.processEvents()
