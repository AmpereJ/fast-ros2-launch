"""GUI 行为回归（第 7 轮）：主题切换不崩 + 工作区单一视图不累积。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
os.environ.setdefault("FRL_CONFIG_DIR", tempfile.mkdtemp(prefix="frl-test-config-"))  # 不碰用户真实配置

import pytest
from PyQt6.QtWidgets import QApplication

from fast_ros2_launch.core.workspace import PackageInfo, WorkspaceScan


def _action_text(panel, row):
    w = panel._table.cellWidget(row, 4)
    return w.text() if w is not None else None


def _pump(app, secs, cond=None):
    import time as _t
    end = _t.monotonic() + secs
    while _t.monotonic() < end:
        app.processEvents()
        _t.sleep(0.02)
        if cond and cond():
            return True
    return False


def _scan(root: str, pkgs: list[str]) -> WorkspaceScan:
    return WorkspaceScan(
        root=root,
        packages=[PackageInfo(name=n, path=f"{root}/{n}", is_installed=False)
                  for n in pkgs],
        errors=[],
    )


def test_theme_toggle_does_not_crash(app):
    """点主题曾 100% 崩溃（setStyle 传字符串）→ 必须能连续切换。"""
    from fast_ros2_launch.gui import themes
    for t in ("light", "dark", "light", "dark"):
        themes.apply_theme(app, t)
    assert app.style() is not None


def test_switch_workspace_single_view(app, tmp_path):
    """切工作区只显示当前工作区，不累积；topLevel 恒为 2（源码包/已安装包）。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    a, b = str(tmp_path / "wsA"), str(tmp_path / "wsB")
    win._scans[a] = _scan(a, ["p1", "p2"])
    win._scans[b] = _scan(b, ["q1", "q2", "q3"])
    win._workspaces = [a, b]
    win._refresh_ws_combo()
    win._on_ws_changed(0)          # combo 刷新已屏蔽信号：显式进入当前工作区
    assert win._tree.topLevelItemCount() == 2
    assert win._tree.topLevelItem(0).childCount() == 2
    win._ws_combo.setCurrentIndex(1)
    assert win._tree.topLevelItemCount() == 2   # 不累积
    assert win._tree.topLevelItem(0).childCount() == 3
    win._ws_combo.setCurrentIndex(0)
    assert win._tree.topLevelItem(0).childCount() == 2
    assert [win._tree.topLevelItem(i).text(0) for i in range(2)] == ["源码包", "已安装包"]


def test_empty_state_hint(app, tmp_path):
    """无工作区时树显示引导文案，不是纯空白。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    win._workspaces = []
    win._refresh_ws_combo()
    win._rebuild_tree()
    assert win._tree.topLevelItemCount() == 1
    assert "添加" in win._tree.topLevelItem(0).text(0)

def _mk_pkg_ws(root):
    """在 root 下造一个可被 scan_workspace 识别的最小 colcon 结构。"""
    from pathlib import Path
    pkg = Path(root) / "src" / "demo_pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "package.xml").write_text(
        '<?xml version="1.0"?><package format="3"><name>demo_pkg</name>'
        '<version>0.0.1</version><description>d</description>'
        '<maintainer email="a@b.c">m</maintainer><license>MIT</license></package>',
        encoding="utf-8")
    (Path(root) / "install").mkdir(exist_ok=True)
    (Path(root) / "install" / "setup.bash").touch()
    return str(Path(root))


def test_rescan_force_actually_rescans(app, tmp_path):
    """回归：曾因去重逻辑导致「重新扫描」永不重扫。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    ws = str(tmp_path / "ws_late")          # 先空目录（0 包）
    (tmp_path / "ws_late").mkdir()
    win = MainWindow()
    win._workspaces = [ws]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._scan_current(force=True)
    assert _pump(app, 20.0, cond=lambda: ws in win._scans), "首次扫描应完成"
    assert len(win._scans[ws].packages) == 0
    # 补上 src/package.xml 后再点「重新扫描」→ 必须真的重扫
    _mk_pkg_ws(ws)
    win._scan_current(force=True)
    assert _pump(app, 20.0, cond=lambda: ws in win._scans and bool(win._scans[ws].packages)), \
        "force 重扫后应扫到 1 个包"
    assert win._tree.topLevelItem(0).childCount() == 1
    win.shutdown()


def test_outer_workspace_includes_subdir_packages(app, tmp_path):
    """第 10 轮语义：工作区=用户选的目录；扫描自动深入子目录，包标注来源目录。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    outer = tmp_path / "proj"
    outer.mkdir()
    _mk_pkg_ws(outer / "jazzy")            # 真 ws 在子目录
    scan = scan_workspace(str(outer))
    assert len(scan.packages) == 1, "外层工作区应能扫到子目录里的包"
    assert scan.packages[0].ws_rel == "jazzy"
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    o = str(outer)
    win._scans[o] = scan
    win._workspaces = [o]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._rebuild_tree()
    texts = [win._tree.topLevelItem(0).child(i).text(0)
             for i in range(win._tree.topLevelItem(0).childCount())]
    assert any("[jazzy]" in x for x in texts), f"包名应标注来源目录，实际={texts}"


def test_truly_empty_workspace_shows_hint(app, tmp_path):
    """真·空目录（无 src、无子 ws）才显示「未找到包」。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    empty = tmp_path / "empty_ws"
    empty.mkdir()
    win = MainWindow()
    e = str(empty)
    win._scans[e] = scan_workspace(e)
    assert win._scans[e].packages == []
    win._workspaces = [e]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._rebuild_tree()
    assert "未找到包" in win._tree.topLevelItem(0).text(0)


def test_same_basename_workspaces_are_distinguishable(app, tmp_path):
    """回归：多个工作区都叫 jazzy 时，下拉显示必须可分辨。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    a = str(tmp_path / "ddpg_drlnav" / "jazzy")
    b = str(tmp_path / "dqn_drlnav" / "jazzy")
    win._workspaces = [a, b]
    win._refresh_ws_combo()
    labels = [win._ws_combo.itemText(i) for i in range(win._ws_combo.count())]
    # 假路径不存在 → 显示名带「（缺失）」后缀（M22 保留不可达条目）；去重部分不变
    assert labels == ["ddpg_drlnav/jazzy（缺失）", "dqn_drlnav/jazzy（缺失）"], labels


def test_single_workspace_keeps_short_label(app, tmp_path):
    """不重名时仍显示短名（不要一刀切加前缀）。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    win._workspaces = [str(tmp_path / "solo_ws")]
    win._refresh_ws_combo()
    assert win._ws_combo.itemText(0) == "solo_ws（缺失）"   # 假路径：带缺失后缀


def test_manual_stop_switches_action_to_clear(app):
    """回归：手动点「停止」后，操作列必须变成「清除」（曾因 stop() 直接置 exited 而永远不变）。"""
    from fast_ros2_launch.gui.run_panel import RunPanel
    from fast_ros2_launch.core.proc import ProcessManager
    pm = ProcessManager()
    panel = RunPanel(pm)
    h = pm.start(["python3", "-c", "import time; time.sleep(30)"], label="sleepy")
    panel.register(h)
    assert _action_text(panel, 0) == "停止"
    panel.stop_one(h.uid)
    ok = _pump(app, 8.0, cond=lambda: _action_text(panel, 0) == "清除")
    assert ok, f"停止后操作列仍为 {_action_text(panel, 0)!r}"
    assert "已停" in panel._table.item(0, 0).text()
    # 清除后行消失、计数归零
    panel.clear_row(h.uid)
    _pump(app, 1.0)
    assert panel._table.rowCount() == 0
    assert "运行中 0" in panel._count.text()
    panel.shutdown()


def test_natural_exit_switches_action_to_clear(app):
    """自然退出（非 0）也应变「清除」并标注退出码。"""
    from fast_ros2_launch.gui.run_panel import RunPanel
    from fast_ros2_launch.core.proc import ProcessManager
    pm = ProcessManager()
    panel = RunPanel(pm)
    h = pm.start(["python3", "-c", "raise SystemExit(3)"], label="fails")
    panel.register(h)
    ok = _pump(app, 8.0, cond=lambda: _action_text(panel, 0) == "清除")
    assert ok, f"自然退出后操作列仍为 {_action_text(panel, 0)!r}"
    assert "退出码 3" in panel._table.item(0, 1).text()
    panel.shutdown()


def test_raw_input_toggle_recoverable(app):
    """回归 S1/M7：自由输入开关两次后 collect() 不得访问已析构控件（曾致槽内崩溃 abort）。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    from fast_ros2_launch.gui.arg_form import ArgForm
    f = ArgForm()
    f.set_args([LaunchArg(name="m", default_raw="w")], title="t")
    f._toggle_raw(True)
    assert f._raw_edit is not None
    assert not f._scroll.isHidden(), "自由输入控件所在滚动区必须可见"
    f._toggle_raw(False)                 # 关闭 → 控件被删，引用必须清空
    assert f._raw_edit is None
    assert not f.collect()               # 不得抛 RuntimeError（空容器即可）
    # 再开一次并填值，collect 应收到
    f._toggle_raw(True)
    f._raw_edit.setText("a:=1 b:=2")
    got = f.collect()                    # -> {name: value}
    assert set(got) == {"a", "b"}


def test_apply_filter_works_on_two_level_tree(app, tmp_path):
    """回归 M1：树改两层后过滤曾完全失效。"""
    from PyQt6.QtCore import Qt
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    a = str(tmp_path / "wa")
    win._scans[a] = _scan(a, ["alpha_pkg", "beta_pkg"])
    win._workspaces = [a]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._rebuild_tree()
    win._apply_filter("alpha")
    src_group = win._tree.topLevelItem(0)
    names = [src_group.child(i).text(0) for i in range(src_group.childCount())]
    hidden = [src_group.child(i).isHidden() for i in range(src_group.childCount())]
    assert names == ["alpha_pkg", "beta_pkg"]
    assert hidden == [False, True], "alpha 命中、beta 应被隐藏"
    win._apply_filter("")
    assert all(not src_group.child(i).isHidden() for i in range(src_group.childCount()))


def test_launch_refuses_when_args_not_ready(app, tmp_path):
    """回归 S2：表单未对应当前 launch 时，启动必须拒绝（防旧参数串台）。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    a = str(tmp_path / "wb")
    win._scans[a] = _scan(a, ["p"])
    win._workspaces = [a]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._rebuild_tree()
    win._on_pkg_clicked(win._tree.topLevelItem(0).child(0), 0)
    from fast_ros2_launch.core.workspace import LaunchFile
    lf = LaunchFile(pkg="p", path="/tmp/x.py", relpath="launch/x.py", source="src")
    win._current_launch = lf
    win._args_source = None              # 模拟解析未完成
    before = len(win._pm.all())
    win._launch()
    assert len(win._pm.all()) == before, "参数未就绪时不得启动"


def test_stop_returns_real_exit_code_zero(app):
    """回归 L1：已退出且退出码 0 的进程，stop() 曾返回 -1。"""
    import time as _t
    from fast_ros2_launch.core.proc import ProcessManager
    pm = ProcessManager()
    h = pm.start(["python3", "-c", "raise SystemExit(0)"])
    _t.sleep(0.5)
    pm.prune()
    assert h.exit_code == 0
    assert pm.stop(h) == 0, "退出码 0 不应被 or -1 吃掉"


def test_clear_row_rejects_stopping(app):
    """回归 B3：停止中的行不得被清除（否则行消失、进程还活着、注册表丢引用）。"""
    import time as _t
    from fast_ros2_launch.core.proc import ProcessManager
    from fast_ros2_launch.gui.run_panel import RunPanel
    pm = ProcessManager()
    panel = RunPanel(pm)
    h = pm.start(["python3", "-c",
                  "import signal,time; signal.signal(signal.SIGINT,signal.SIG_IGN); time.sleep(30)"],
                 label="stopper")
    panel.register(h)
    panel.stop_one(h.uid)                  # 进入停止中（worker 正在分级停）
    assert _pump(app, 5.0, cond=lambda: h.uid in panel._pending_stop), "应进入停止中"
    panel.clear_row(h.uid)                 # 必须被拒绝
    assert panel._table.rowCount() == 1, "停止中的行不得被清除"
    assert pm.get(h.uid) is not None
    _pump(app, 20.0, cond=lambda: h.proc.poll() is not None)
    panel.shutdown()


def test_double_click_opens_live_log_dialog(app):
    """回归 B1：双击运行行应打开非模态日志窗并立即显示历史输出。"""
    import time as _t
    from fast_ros2_launch.core.proc import ProcessManager
    from fast_ros2_launch.gui.run_panel import RunPanel
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    h = win._pm.start(["python3", "-c",
                       "import time\nfor i in range(50):\n print('tick',i,flush=True); time.sleep(0.05)"],
                      label="loggy")
    win._run_panel.register(h)
    _pump(app, 1.6)                       # 等一次 1s 轮询把输出读进缓冲
    assert win._run_panel.log_tail(h.uid), "前置条件：缓冲里应已有输出"
    win._on_row_double_clicked(0, 0)
    assert win._log_dialog is not None
    assert "tick" in win._log_text.toPlainText(), "日志窗应预填历史输出"
    # 非模态：不能是 exec()（否则会阻塞）
    import inspect
    src = inspect.getsource(MainWindow._on_row_double_clicked)
    assert ".exec()" not in src
    win._log_dialog.close()
    _pump(app, 3.0, cond=lambda: h.proc.poll() is not None)
    win.shutdown()


def test_switch_pkg_clears_form(app, tmp_path):
    """回归 B4：换包后不得残留上一个包的参数表单。"""
    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    a = str(tmp_path / "wc")
    win._scans[a] = _scan(a, ["pkg_a", "pkg_b"])
    win._workspaces = [a]
    win._refresh_ws_combo()
    win._ws_combo.setCurrentIndex(0)
    win._rebuild_tree()
    grp = win._tree.topLevelItem(0)
    win._on_pkg_clicked(grp.child(0), 0)
    win._arg_form.set_args([], title="dummy")   # 模拟已加载过参数
    win._on_pkg_clicked(grp.child(1), 0)        # 换包
    assert win._current_launch is None
    assert not win._arg_form._launch_btn.isEnabled(), "换包后启动按钮应禁用"


def test_raw_toggle_back_preserves_edited_values(app):
    """回归（UX 高）：切自由输入再切回，用户改过的值不得被默认值覆盖。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    from fast_ros2_launch.gui.arg_form import ArgForm
    f = ArgForm()
    f.set_args([LaunchArg(name="world", default_raw="test_course.sdf")], title="t")
    f._widgets["world"].setText("my_course.sdf")        # 用户改过
    f._toggle_raw(True)
    f._toggle_raw(False)
    assert f._widgets["world"].text() == "my_course.sdf"
    assert f.collect() == {"world": "my_course.sdf"}


def test_required_enum_without_default_blocks_launch(app):
    """回归（M8）：必填 enum 无默认值不得自动提交首项。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    from fast_ros2_launch.gui.arg_form import ArgForm
    f = ArgForm()
    f.set_args([LaunchArg(name="mode", default_raw=None, choices=["sim", "real"], required=True)], title="t")
    assert f.collect() == {}
    assert f.missing_required() == ["mode"]


def test_dynamic_default_with_choices_not_prefilled(app):
    """回归（M7）：动态默认（$(env …)）不得被当成枚举真值传给 launch。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    from fast_ros2_launch.gui.arg_form import ArgForm
    f = ArgForm()
    f.set_args([LaunchArg(name="mode", default_raw="$(env MODE)", choices=["sim", "real"],
                          default_is_dynamic=True)], title="t")
    assert f.collect() == {}


def test_window_worker_receivers_are_bound_methods(app, tmp_path):
    """哨兵：Worker 信号接收者必须是 QObject 绑定方法（闭包/默认参数会在窗口 GC 后
    变成缺参克隆 → 迟到 done 触发 TypeError → PyQt6 qFatal → abort）。"""
    import re
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1] / "fast_ros2_launch" / "gui"
    bad = []
    for f in src.glob("*.py"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith(("#", '"', "'")) or "用法：" in line:
                continue                     # 跳过注释与 docstring 示例
            if re.search(r"\.(done|failed|finished_any|event)\.connect\(\s*(lambda|_|\w+\))", line):
                bad.append(f"{f.name}:{i}: {line.strip()}")
    assert not bad, "跨线程信号必须连绑定方法，不允许闭包：\n" + "\n".join(bad)


def test_manually_stopped_row_stays_normal_across_multiple_polls(app):
    """U5：主动停止后退出码 1/254 不得在下一次轮询翻成「异常（退出码 …）」；状态要稳定。"""
    from fast_ros2_launch.core.proc import ProcessManager
    from fast_ros2_launch.gui.run_panel import RunPanel
    pm = ProcessManager()
    panel = RunPanel(pm)
    panel.stop_polling()                     # 手动调 _poll，排除 1s 定时器时序
    h = pm.start(["python3", "-c", "import sys; sys.exit(1)"], label="exit1-after-stop")
    panel.register(h)
    panel._pending_stop.add(h.uid)           # 模拟用户点了停止（协议会话/单行停止）
    assert _pump(app, 5.0, cond=lambda: h.proc.poll() is not None), "进程未退出"
    panel._poll()
    first = panel._table.item(0, 0).text()
    panel._poll()                            # pending 已被清掉；必须仍视为正常停止
    second = panel._table.item(0, 0).text()
    name = panel._table.item(0, 1).text()
    assert "已停" in first and "已停" in second, (first, second)
    assert "退出码" not in name, f"主动停止不应标异常退出码：{name!r}"
    assert _action_text(panel, 0) == "清除"
    panel.shutdown()
