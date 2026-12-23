"""编辑器、构建、只读图和启动边界的回归测试。"""

import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidgetItem, QMessageBox

from fast_ros2_launch.core import development
from fast_ros2_launch.core.development import Build, Document, build_command
from fast_ros2_launch.core.env import snapshot_env
from fast_ros2_launch.core.graph_probe import _Sample, graph_snapshot
from fast_ros2_launch.core.launch_args import LaunchArg
from fast_ros2_launch.core.launch_parser import LaunchArgsResult, parse_launch_file_args
from fast_ros2_launch.core.monitor import Monitor
from fast_ros2_launch.core.proc import ProcessManager
from fast_ros2_launch.core.workspace import LaunchFile
from fast_ros2_launch.gui import main_window
from fast_ros2_launch.gui.arg_form import ArgForm
from fast_ros2_launch.gui.main_window import MainWindow
from fast_ros2_launch.gui.monitor import MonitorWindow
from fast_ros2_launch.gui.workers import Worker


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window, "WS_LIST_FILE", tmp_path / "workspaces.json")
    win = MainWindow()
    yield win
    win.shutdown()
    win.deleteLater()
    app.processEvents()


def pump(app, done):
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert done()


def test_utf8_bom_crlf_permissions_and_conflict(tmp_path):
    path = tmp_path / "节点.py"
    path.write_bytes(b"\xef\xbb\xbfhello\r\n")
    path.chmod(0o751)
    doc = Document.load(tmp_path, path)
    assert doc.text == "hello\n"
    doc.save("你好\n")
    assert path.stat().st_mode & 0o777 == 0o751
    assert path.read_bytes() == "你好\r\n".encode("utf-8-sig")
    path.write_text("external")
    with pytest.raises(OSError, match="外部修改"):
        doc.save("another")
    assert path.read_text() == "external"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "rel,raw",
    [
        ("build/file", b"a"),
        ("log/file", b"a"),
        ("install/file", b"a"),
        (".git/config", b"a"),
        ("src/x", b"x\0"),
        ("src/x", b"\xff"),
        ("src/x", b"a\r\nb\n"),
        ("src/x", b"x" * 1048577),
    ],
    ids=["build", "log", "install", "hidden", "binary", "encoding", "mixed", "large"],
)
def test_reject_generated_or_unsafe_text(tmp_path, rel, raw):
    path = tmp_path / rel
    path.parent.mkdir()
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        Document.load(tmp_path, path)


def test_swapped_symlink(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    external = tmp_path / "outer.py"
    external.write_text("original")
    source = ws / "inner.py"
    source.write_text("original")
    doc = Document.load(ws, source)
    source.unlink()
    source.symlink_to(external)
    with pytest.raises(ValueError):
        doc.save("bad")
    with pytest.raises(ValueError):
        Document.load(ws, external)
    assert external.read_text() == "original"


def test_build_plan(tmp_path):
    with pytest.raises(ValueError):
        build_command(tmp_path)
    (tmp_path / "src").mkdir()
    assert "--packages-up-to" not in build_command(tmp_path)
    (tmp_path / "install").mkdir()
    (tmp_path / "install/.colcon_install_layout").write_text("merged\n")
    assert build_command(tmp_path, "my_pkg")[-3:] == ["--merge-install", "--packages-up-to", "my_pkg"]
    with pytest.raises(ValueError):
        build_command(tmp_path, "--help")


def test_cancel_build_and_reap(tmp_path, monkeypatch):
    monkeypatch.setattr(development, "detect_distro_setups", lambda: [])
    monkeypatch.setattr(
        development,
        "build_command",
        lambda *args: [sys.executable, "-u", "-c", "import os,time;print(os.getpid());time.sleep(10)"],
    )
    job = Build(tmp_path, "")
    codes = []
    thread = threading.Thread(target=lambda: codes.append(job.run()))
    thread.start()
    try:
        end = time.monotonic() + 5
        while not job.output and time.monotonic() < end:
            time.sleep(0.01)
        pid = int(job.output)
    finally:
        job.cancel.set()
        thread.join(8)
    assert codes == [-1]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_save_conflict_blocks_build_and_close(window, tmp_path, monkeypatch):
    window._current_ws = str(tmp_path)
    window._tools.show_editor()
    editor = window._tools.editor
    path = tmp_path / "example.yaml"
    path.write_text("old")
    editor.open_file(path)
    editor.edit.insertPlainText("new")
    path.write_text("external")
    editor.build_btn.click()
    assert editor.job is None and "未保存" in editor.state.text()
    buttons = QMessageBox.StandardButton
    monkeypatch.setattr(QMessageBox, "question", lambda *args: buttons.Cancel)
    assert not window._tools.leave_editor()
    assert editor.isVisible() and editor.edit.document().isModified()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: buttons.Discard)
    assert window._tools.leave_editor()
    assert path.read_text() == "external"


def test_probe_excludes_own_subscription():
    def ep(name):
        qos = SimpleNamespace(
            reliability=SimpleNamespace(name="RELIABLE"), durability=SimpleNamespace(name="VOLATILE")
        )
        return SimpleNamespace(node_name=name, node_namespace="/robot", qos_profile=qos)

    node = SimpleNamespace(
        get_name=lambda: "_frl",
        get_topic_names_and_types=lambda: [("/x", ["a/msg/B"])],
        get_publishers_info_by_topic=lambda name: [ep("p")],
        get_subscriptions_info_by_topic=lambda name: [ep("s"), ep("_frl")],
    )
    assert graph_snapshot(node)["/x"]["sub"] == ["/robot/s  ·  RELIABLE / VOLATILE"]


def test_sample_is_bounded_and_rate_resets():
    sample = _Sample()
    sample.receive(b"X" * 32768)
    start = sample.start
    report = sample.report(start + 2)
    assert report["hz"] == 0.5 and report["kb"] == 16 and report["count"] == 1
    assert "大消息" in report["preview"]
    assert sample.report(start + 3)["hz"] == 0


def test_monitor_retains_selected_topic(window):
    mon = MonitorWindow(window, None, None)
    mon.probe = Monitor(None)
    entry = dict(pub=["/publisher"], sub=["/sink"], types=["test/msg/Frame"])
    mon.probe.latest = dict(domain="99", graph={"/b": entry}, target="")
    mon._tick()
    mon.table.setCurrentCell(0, 0)
    mon.listen.click()
    assert mon.probe.topic == "/b"
    mon.probe.latest = dict(domain="99", graph={"/a": entry, "/b": entry}, target="")
    mon._tick()
    assert mon._topic() == "/b" and mon.listen.isChecked()
    mon.search.setText("missing")
    assert mon.table.isRowHidden(0)
    mon.probe.latest = dict(domain="99", graph={}, target="")
    mon._tick()
    assert not mon.listen.isChecked() and mon.probe.topic == ""


def test_first_workspace_added(window, app, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    window._add_workspace()
    assert window._current_ws == str(tmp_path)
    pump(app, lambda: not window._workers)
    assert str(tmp_path) in window._scans


def test_parse_timeout_is_readable(tmp_path):
    res = parse_launch_file_args(tmp_path / "never.launch.py", timeout=0)
    assert res.partial and "超时" in res.errors[0]


def test_double_click_joins_parse_and_partial_never_launches(window, monkeypatch):
    lf = LaunchFile("p", "/missing", "missing.launch.py", "src")
    item = QListWidgetItem()
    item.setData(Qt.ItemDataRole.UserRole, {"kind": "launch", "launch": lf})
    calls = []
    monkeypatch.setattr(window, "_load_launch_args", calls.append)
    monkeypatch.setattr(window, "_launch", lambda: calls.append("launch"))
    window._on_item_clicked(item)
    window._on_item_double_clicked(item)
    assert calls == [lf]
    window._on_args_parsed(LaunchArgsResult(partial=True, errors=["超时"]), calls[0])
    assert calls == [lf] and not window._launch_after_parse


def test_late_environment_cannot_launch_after_close(window, app, monkeypatch):
    starts = []
    monkeypatch.setattr(window, "_do_start", lambda *args: starts.append(args))
    worker = Worker(dict)
    worker.tag = ("env", ["missing"], "example", window._ws_seq)
    worker.done.connect(window._on_env_ready)
    window._track_worker(worker)
    worker.wait()
    window.shutdown()
    app.processEvents()
    assert not starts


def test_quoted_setup_filename(tmp_path):
    path = tmp_path / "test's file.bash"
    path.write_text("export FRL_EXAMPLE=works")
    assert snapshot_env([str(path)])["FRL_EXAMPLE"] == "works"


def test_raw_preserves_invalid_input(app):
    form = ArgForm()
    form.set_args([LaunchArg("speed", required=True)])
    form._toggle_raw(True)
    assert form.missing_required() == ["speed"]
    for value in ('speed:="', "missing_value", "extra:=on"):
        form._raw_edit.setText(value)
        form._toggle_raw(False)
        assert form._raw_btn.isChecked() and form._raw_edit.text() == value
    form.set_args([LaunchArg("rate", default_raw="1e-9")])
    assert form.collect() == {} and not form._raw_btn.isChecked()


def test_closed_pipe_preserves_output():
    pm = ProcessManager()
    h = pm.start([sys.executable, "-c", "print('done')"])
    h.proc.wait(timeout=4)
    assert pm.read_output(h) == "done\n"
    assert h.proc.stdout.closed and h.proc.stderr.closed
    assert pm.read_output(h) == "done\n"


def test_small_screen(window, app):
    window.resize(1280, 680)
    window.show()
    app.processEvents()
    assert window.width() <= 1320 and window.height() <= 700
    assert window._run_panel._table.isVisible()
    window.close()


def test_native_tool_modes_are_argv():
    from fast_ros2_launch.core.ros_tools import RosTool

    assert RosTool("rviz2", None, None, None).command() == ["rviz2"]
    assert RosTool("rqt_plot", None, None, None).command() == ["rqt", "--standalone", "rqt_plot"]
    assert RosTool("rqt_graph", None, None, "/a b/host.py").command() == [
        "/usr/bin/python3",
        "-u",
        "/a b/host.py",
        "rqt_graph",
    ]


def test_native_tools_reuse_close_and_follow_session(window, monkeypatch):
    workers = []
    monkeypatch.setattr(window, "_track_worker", workers.append)
    tabs = window._tools.tabs
    menu = tabs.menu()
    menu.actions()[0].trigger()
    graph = tabs.currentWidget()
    old = graph.job
    tabs.show_graph()
    assert tabs.count() == 2 and len(workers) == 1
    menu.actions()[1].trigger()
    plot = tabs.currentWidget()
    tabs.context = lambda: (None, {"ROS_DOMAIN_ID": "57"})
    tabs.follow_session()
    assert old.cancel.is_set() and graph.job.env["ROS_DOMAIN_ID"] == "57"
    assert not plot.job.cancel.is_set()
    tabs.tabCloseRequested.emit(0)
    assert tabs.count() == 3
    job = plot.job
    tabs.tabCloseRequested.emit(2)
    assert job.cancel.is_set() and tabs.count() == 2
    tabs.shutdown()
    assert tabs.count() == 1 and not tabs.pages


def test_cancelled_native_tool_does_not_launch():
    from fast_ros2_launch.core.ros_tools import RosTool

    job = RosTool("does_not_exist", None, {}, None)
    job.cancel.set()
    assert job.run() == 0 and job.pid is None


def test_native_worker_stale_failure_does_not_close_replacement(window, app, monkeypatch):
    workers = []
    monkeypatch.setattr(window, "_track_worker", workers.append)
    tabs = window._tools.tabs
    tabs.show_graph()
    graph = tabs.currentWidget()
    tabs.follow_session()
    replacement = graph.job
    workers[0].failed.emit("LookupError", "previous")
    app.processEvents()
    assert graph.job is replacement
    workers[1].failed.emit("LookupError", "missing")
    app.processEvents()
    assert graph.job is None and "missing" in graph.message.text()


def test_transient_hide_does_not_kill_monitor(window, app):
    mon = MonitorWindow(window, None, None)
    probe = mon.probe = Monitor(None)
    mon.show()
    app.processEvents()
    mon.hide()
    mon.show()
    app.processEvents()
    assert not probe.cancel.is_set()
    mon.close()
    assert probe.cancel.is_set() and mon.probe is None


def test_service_view_never_subscribes(window):
    from fast_ros2_launch.core.graph_probe import service_snapshot

    node = SimpleNamespace(
        get_name=lambda: "_frl",
        get_node_names_and_namespaces=lambda: [("agent", "/a"), ("env", "/"), ("_frl", "/")],
        get_client_names_and_types_by_node=lambda name, ns: (
            [("/step", ["pkg/srv/Step"])] if name == "agent" else []
        ),
        get_service_names_and_types_by_node=lambda name, ns: (
            [("/step", ["pkg/srv/Step"])] if name == "env" else []
        ),
    )
    mon = MonitorWindow(window, None, None)
    mon.probe = Monitor(None)
    mon.probe.latest = dict(domain="20", graph={}, services=service_snapshot(node), target="")
    mon._tick()
    mon.view.setCurrentIndex(1)
    mon.table.setCurrentCell(0, 0)
    assert mon.graph["/step"] == dict(client=["/a/agent"], server=["/env"], types=["pkg/srv/Step"])
    assert "/a/agent" in mon.flow.toPlainText() and "/env" in mon.flow.toPlainText()
    assert not mon.listen.isEnabled() and mon.probe.topic == ""
    mon.view.setCurrentIndex(0)
    assert not mon.graph and mon.table.rowCount() == 0
