"""主窗口（P0 完整）：工具栏 + 侧栏包树 + 中部启动对象列表 + 右侧参数表单 + 底部运行面板。

用户旅程：添加工作区 → 扫描（后台）→ 点包 → 选 launch/可执行 → 参数表单 →
启动（自动环境快照）→ 运行面板管理。
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTabWidget,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.launch_cmd import (
    build_launch_argv as build_launch_command,
    build_run_argv as build_run_command,
    launch_label,
)
from fast_ros2_launch.core.launch_parser import parse_launch_file_args
from fast_ros2_launch.core.proc import ProcessManager
from fast_ros2_launch.core.protocol import Protocol, load_for_workspace
from fast_ros2_launch.core.runner import LaunchSession
from fast_ros2_launch.core.workspace import LaunchFile, PackageInfo, scan_workspace

from .arg_form import ArgForm
from .dev_tools import DevTools
from .protocol_panel import ProtocolPanel
from .protocol_worker import ProtocolWorker
from .run_panel import RunPanel
from .workers import Worker

# 配置目录（配置目录约定）
# FRL_CONFIG_DIR 可注入：测试/冒烟脚本必须指到临时目录，绝不许删用户真实配置
CONFIG_DIR = Path(
    os.environ.get("FRL_CONFIG_DIR")
    or (Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "fast_ros2_launch")
)
WS_LIST_FILE = CONFIG_DIR / "workspaces.json"


class MainWindow(QMainWindow):
    """fast-ros2-launch 主窗口。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("fast-ros2-launch")
        area = self.screen().availableGeometry()
        self.resize(min(1450, area.width() - 24), min(960, area.height() - 64))
        self._tools = DevTools(self)
        self._parse_seq = 0
        self._ws_seq = 0

        self._workspaces: List[str] = []
        self._last_ws_dir: str | None = None
        self._scanning: set[str] = set()
        self._rescan_pending: set[str] = set()
        self._args_source: str | None = None   # 表单当前对应的 launch/exe（防参数串台）
        self._starting: bool = False
        self._launch_after_parse: bool = False   # 双击启动：等参数解析完成后再起
        self._closing: bool = False
        self._scans: Dict[str, object] = {}          # ws_root → WorkspaceScan
        self._pm = ProcessManager()
        self._workers: List[Worker] = []
        self._current_pkg: Optional[PackageInfo] = None
        self._current_launch: Optional[LaunchFile] = None
        self._current_executable: Optional[str] = None

        # 启动协议（V2）：当前工作区 → 已加载协议 → 活跃会话
        self._current_ws: str | None = None
        self._protocol_path: str | None = None
        self._protocol_mtime: float | None = None
        self._protocol_load_seq: int = 0
        self._session: Optional[LaunchSession] = None
        self._session_worker: Optional[ProtocolWorker] = None
        self._session_proto: Optional[Protocol] = None

        self._build_ui()
        self._load_workspaces()
        if not self._workspaces:
            self._status("就绪")

    # ================================================================ UI
    def _build_ui(self) -> None:
        """搭建主窗口并连接运行面板。"""
        self._build_toolbar()
        self._build_panels()
        self._status_bar = self.statusBar()
        self._log_dialog = None
        self._run_panel._table.cellDoubleClicked.connect(self._on_row_double_clicked)

    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setFloatable(False)
        self.addToolBar(tb)

        self._ws_combo = QComboBox()
        self._ws_combo.setMinimumWidth(180)
        self._ws_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._ws_combo.setMinimumContentsLength(18)
        self._ws_combo.setToolTip("工作区列表：选择后左侧栏显示该工作区详情")
        self._ws_combo.currentIndexChanged.connect(self._on_ws_changed)
        tb.addWidget(QLabel(" 工作区 "))
        tb.addWidget(self._ws_combo)

        def button(text, slot, variant="plain", key=None):
            btn = QPushButton(text)
            btn.setObjectName(variant)
            btn.setProperty("variant", variant)
            if slot is not None:
                btn.clicked.connect(slot)
            if key:
                btn.setToolTip(f"{text}  ·  {key}")
                QShortcut(QKeySequence(key), self, activated=slot)
            tb.addWidget(btn)
            return btn

        button("＋ 添加", self._add_workspace)
        button("－ 移除", self._remove_current_workspace).setToolTip("仅从列表中移除")
        button("重新扫描", self._on_rescan_clicked, "tinted", "F5")
        tb.addSeparator()
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索包 / launch / 可执行…")
        self._search.setMinimumWidth(130)
        self._search.setClearButtonEnabled(True)
        self._search.setToolTip("Ctrl+F")
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._search.setFocus)
        self._search.textChanged.connect(self._apply_filter)
        tb.addWidget(self._search)

        tb.addSeparator()
        button("信息流图", self._tools.tabs.show_graph, "filled", "Ctrl+G")
        button("话题采样", self._tools.show_monitor, "tinted", "Ctrl+M")
        button("ROS 工具", None).setMenu(self._tools.tabs.menu())
        button("编辑与构建", self._tools.show_editor, "tinted", "Ctrl+B")
        button("主题", self._toggle_theme)
        if not os.environ.get("FRL_REMOTE_SESSION"):
            button("SSH", self._remote, "tinted", "Ctrl+Shift+R")

    def _remote(self):
        import sys
        from PyQt6.QtCore import QProcess
        from PyQt6.QtWidgets import QMessageBox

        assets = Path(__file__).parents[1] / "remote"
        if not all((assets / name).is_file() for name in ("novnc.tgz", "xterm.tgz", "addon-fit.tgz")):
            QMessageBox.warning(self, "SSH", "请先运行 python scripts/prepare-remote.py 安装远程资源。")
            return
        ok, _ = QProcess.startDetached(sys.executable, ["-m", "fast_ros2_launch.remote.client"])
        if not ok:
            QMessageBox.warning(self, "SSH", "无法启动远程客户端，请检查 remote 依赖。")

    def _build_panels(self):
        # ---------- 侧栏包树
        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setColumnCount(1)
        self._tree.setWordWrap(True)        # 提示/长名字换行，不用省略号截断
        self._tree.itemClicked.connect(self._on_pkg_clicked)
        self._tree.setMinimumWidth(165)

        # ---------- 中部：launch / 可执行 列表
        self._list = QListWidget()
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.itemDoubleClicked.connect(self._on_item_double_clicked)
        QShortcut(QKeySequence("Return"), self._list, activated=self._activate_selected,
                  context=Qt.ShortcutContext.WidgetShortcut)
        self._list.setMinimumWidth(160)

        mid_header = QHBoxLayout()
        self._mid_title = QLabel("选择启动对象")
        self._mid_title.setObjectName("sectionTitle")
        self._mid_title.setWordWrap(True)
        mid_header.addWidget(self._mid_title)
        mid_header.addStretch(1)
        add_proto_btn = QPushButton("＋ 加入协议")
        add_proto_btn.setObjectName("plain")
        add_proto_btn.setProperty("variant", "plain")
        add_proto_btn.setToolTip("把当前选中的 launch / 可执行（连同参数表单里的值）加入启动协议序列")
        add_proto_btn.clicked.connect(self._on_add_to_protocol)
        mid_header.addWidget(add_proto_btn)
        mid_widget = QWidget()
        mid_layout = QVBoxLayout(mid_widget)
        mid_layout.setContentsMargins(10, 8, 10, 4)
        mid_layout.addLayout(mid_header)
        mid_layout.addWidget(self._list)

        # ---------- 右侧参数表单
        self._arg_form = ArgForm()
        self._arg_form.set_launch_handler(self._launch)   # 一次性绑定「启动」按钮
        self._arg_form.clear_selection()                  # 初始：未选择占位 + 禁用启动

        # ---------- 右侧 tab：启动对象（v1 参数表单）| 启动协议（V2）
        self._protocol_panel = ProtocolPanel()
        self._protocol_panel.start_requested.connect(self._on_protocol_start)
        self._protocol_panel.stop_requested.connect(self._on_protocol_stop)
        self._protocol_panel.add_current_requested.connect(self._on_add_to_protocol)
        self._protocol_panel.saved.connect(self._on_protocol_saved)
        self._protocol_panel.dirty_changed.connect(self._on_protocol_dirty_changed)
        self._protocol_panel.message.connect(self._on_protocol_message)
        self._right_tabs = QTabWidget()
        self._right_tabs.addTab(self._arg_form, "启动对象")
        self._right_tabs.addTab(self._protocol_panel, "启动协议")

        # 中部 + 右侧 splitter
        right_split = QSplitter(Qt.Orientation.Horizontal)
        right_split.addWidget(mid_widget)
        right_split.addWidget(self._right_tabs)
        right_split.setSizes([280, 740])

        # 上（左树 + 右区）+ 下（运行面板）
        top_split = QSplitter(Qt.Orientation.Horizontal)
        top_split.addWidget(self._tree)
        top_split.addWidget(right_split)
        top_split.setSizes([245, 1020])

        central = QSplitter(Qt.Orientation.Vertical)
        self._tools.tabs.install_home(top_split)
        central.addWidget(self._tools.tabs)
        self._run_panel = RunPanel(self._pm)
        self._run_panel.set_stop_hook(self._runpanel_stop_hook)
        central.addWidget(self._run_panel)
        central.setCollapsible(0, False)
        central.setSizes([655, 225])
        self.setCentralWidget(central)
        self._run_panel.log_ready.connect(self._on_log)

    # ================================================================ 工作区
    def _load_workspaces(self) -> None:
        """读取工作区并保留暂不可达的目录。"""
        from fast_ros2_launch.core.workspace_registry import load_workspaces
        # **不过滤**不存在的目录：外接盘/临时卸载时触发一次保存就把条目永久删掉（M22）。
        # 改为保留并在下拉里标「（缺失）」，由用户自己移除。
        self._workspaces = list(load_workspaces(WS_LIST_FILE))
        self._refresh_ws_combo()
        if self._workspaces:
            # combo 刷新屏蔽了信号，这里显式进入"当前工作区"流程（清表单 + 触发扫描）
            self._on_ws_changed(self._ws_combo.currentIndex())
            self._scan_all_background()
        else:
            self._rebuild_tree()       # 冷启动无工作区：显示「点＋添加」引导（UX 实测曾全空白）
        missing = [w for w in self._workspaces if not Path(w).is_dir()]
        if missing:
            self._status(f"有 {len(missing)} 个工作区目录不存在（保留在列表，可点「－移除」）")

    def _save_workspaces(self) -> None:
        """保存工作区列表（写盘由 core.workspace_registry 负责）；失败只提示。"""
        from fast_ros2_launch.core.workspace_registry import save_workspaces
        try:
            save_workspaces(WS_LIST_FILE, self._workspaces)
        except OSError as e:
            self._status(f"保存工作区列表失败：{e}")

    def _ws_labels(self) -> Dict[str, str]:
        """工作区显示名（规则见 core.workspace_registry.display_labels）。"""
        from fast_ros2_launch.core.workspace_registry import display_labels
        return display_labels(self._workspaces)

    def _refresh_ws_combo(self) -> None:
        """刷新工作区下拉（**屏蔽信号**：addItem/currentIndexChanged 不得副作用触发扫描）。

        副作用清在调用方：`_on_ws_changed()` / `_scan_current()` 显式调用。
        否则单测/界面刷新会凭空起扫描 Worker（窗口销毁后仍活 → 迟到信号崩）。
        """
        labels = self._ws_labels()
        blocked = self._ws_combo.blockSignals(True)
        try:
            self._ws_combo.clear()
            for ws in self._workspaces:
                text = labels.get(ws, Path(ws).name)
                if not Path(ws).is_dir():
                    text += "（缺失）"          # 保留条目但标出来（M22）
                self._ws_combo.addItem(text, ws)
                self._ws_combo.setItemData(self._ws_combo.count() - 1, ws,
                                           Qt.ItemDataRole.ToolTipRole)
        finally:
            self._ws_combo.blockSignals(blocked)
        self._ws_combo.setEnabled(bool(self._workspaces))

    def _add_workspace(self) -> None:
        if self._session is not None:
            self._status("协议会话运行中：先停止协议再添加/切换工作区")
            return
        start = self._last_ws_dir or str(Path.home() / "Codes" / "ROS")
        if not Path(start).is_dir():
            start = str(Path.home())
        path = QFileDialog.getExistingDirectory(self, "选择 ROS 2 工作区根目录（含 src/）", start)
        if path:
            self._last_ws_dir = str(Path(path).parent)
        if not path:
            return
        path = str(Path(path).resolve())
        if not Path(path).is_dir():
            # Qt 对话框回车可能"创建空目录"并接受；这里拒绝加入并明确说原因
            self._status(f"目录不存在：{path}（未加入工作区）")
            return
        if path in self._workspaces:
            self._status(f"已在列表：{path}")
            return
        self._workspaces.append(path)
        self._save_workspaces()
        self._refresh_ws_combo()
        index = self._workspaces.index(path)
        if self._ws_combo.currentIndex() == index:
            self._on_ws_changed(index)
        else:
            self._ws_combo.setCurrentIndex(index)

    def _remove_current_workspace(self) -> None:
        """从列表中移除当前工作区（仅移除，不删磁盘目录）。"""
        if self._session is not None:
            self._status("协议会话运行中：先停止协议再移除工作区")
            return
        if not self._tools.leave_editor():
            return
        if self._protocol_panel.is_dirty():
            answer = self._ask_protocol_dirty()
            if answer == "cancel":
                return
            if answer == "save" and not self._protocol_panel.save():
                return
            # 已处理未保存修改：清掉 dirty，避免 _on_ws_changed 再问一次
            self._protocol_panel.clear()
            self._reset_protocol_state()
        ws = self._ws_combo.currentData() if self._ws_combo.count() else None
        if ws and ws in self._workspaces:
            self._workspaces.remove(ws)
            self._scans.pop(ws, None)
            self._save_workspaces()
            self._refresh_ws_combo()
            self._on_ws_changed(0)
            self._status(f"已移除工作区：{ws}")

    def _on_rescan_clicked(self) -> None:
        """「重新扫描」按钮（绑定方法，不用 lambda：避免同样生命周期隐患）。"""
        self._scan_current(force=True)

    def _scan_current(self, force: bool = False) -> None:
        """扫描当前工作区。

        参数
        ----
        force : bool
            `True`（「重新扫描」按钮）丢弃旧结果强制重扫；扫描在飞时排队一次，
            完成后再自动重扫（扫描约定：手动重扫不得被去重吞掉）。
        """
        ws = self._ws_combo.currentData() if self._ws_combo.count() else None
        if not ws:
            return
        if force:
            self._scans.pop(ws, None)
        elif ws in self._scans:
            self._rebuild_tree()
            return
        if ws in self._scanning:
            if force:
                self._rescan_pending.add(ws)
                self._status(f"扫描中，完成后自动重扫 {ws}")
            return
        self._status(f"扫描 {ws} …")
        self._start_scan(ws, quiet=False)

    def _scan_all_background(self) -> None:
        """启动时后台扫描所有已保存工作区，切过去不再空白（不打扰状态栏）。"""
        for ws in list(self._workspaces):
            if ws in self._scans or ws in self._scanning:
                continue
            self._start_scan(ws, quiet=True)

    def _start_scan(self, ws: str, *, quiet: bool) -> None:
        """起一个扫描 Worker（唯一入口，避免 done/failed 逻辑写两遍）。

        参数
        ----
        ws : str
            工作区绝对路径；结果按**该路径**归属（不依赖 `scan.root`，防 resolve 失配）。
        quiet : bool
            `True` 时不写状态栏（后台预热用），但失败仍记入状态栏（不再静默吞错）。
        """
        self._scanning.add(ws)
        w = Worker(scan_workspace, ws)
        w.tag = ("scan", ws, quiet)
        # 接收者必须是 **QObject 的绑定方法**：闭包/默认参数会被 PyQt 复制成
        # 无 defaults 的"克隆函数"，窗口被 GC 后迟到的 done 调到它会缺参数抛
        # TypeError → qFatal → abort（v1.0.0 的偶发崩溃根因）。
        w.done.connect(self._on_scan_done)
        w.failed.connect(self._on_scan_failed)
        self._track_worker(w)

    def _on_scan_done(self, scan) -> None:
        """扫描 Worker 完成（绑定方法）：上下文从 `sender().tag` 取。"""
        tag = getattr(self.sender(), "tag", None)
        if not tag:
            return
        _, ws, quiet = tag
        self._scanning.discard(ws)
        if self._closing or ws not in self._workspaces:
            self._rescan_pending.discard(ws)
            return
        self._scans[ws] = scan
        if not quiet:
            n = len(scan.packages)
            err = f"，{len(scan.errors)} 个错误" if scan.errors else ""
            if n == 0:
                self._status(f"未找到包：{ws}（可能缺 src/ 或 package.xml{err}）")
            else:
                self._status(f"扫描完成：{ws}（{n} 包{err}）")
        if ws in self._rescan_pending:
            self._rescan_pending.discard(ws)
            self._scans.pop(ws, None)
            # 注意扫的是 **ws 自己**（不能用 _scan_current：它扫"当前下拉选中的"，
            # 用户在等重扫期间切了工作区就会扫错 —— M10）
            self._start_scan(ws, quiet=False)
            return
        if self._ws_combo.currentData() == ws:
            self._rebuild_tree()
            self._start_protocol_load(ws)

    def _on_scan_failed(self, typ: str, msg: str) -> None:
        tag = getattr(self.sender(), "tag", None)
        if not tag:
            return
        _, ws, _quiet = tag
        self._scanning.discard(ws)
        if ws in self._rescan_pending:
            self._rescan_pending.discard(ws)
            if not self._closing and ws in self._workspaces:
                self._start_scan(ws, quiet=False)
                return
        self._status(f"扫描失败 {ws}：{msg}")   # 后台扫描失败也可见

    def _rebuild_tree(self) -> None:
        """渲染当前工作区（单一视图，不累积）。渲染细节见 gui.workspace_tree。"""
        ws = self._ws_combo.currentData() if self._ws_combo.count() else None
        scan = self._scans.get(ws) if ws else None
        if ws is None:
            from fast_ros2_launch.gui.workspace_tree import render_no_workspace
            render_no_workspace(self._tree)
            return
        if scan is None or not scan.packages:
            from fast_ros2_launch.gui.workspace_tree import render_empty_workspace
            render_empty_workspace(self._tree, ws, suggestions=self._sub_ws_suggestions(ws))
            return
        from fast_ros2_launch.gui.workspace_tree import populate_tree
        populate_tree(self._tree, scan, ws=ws)
        self._apply_filter(self._search.text())

    def _sub_ws_suggestions(self, ws: str) -> list:
        """列出 ws 下一层里看起来像工作区的子目录（供空工作区提示用）。"""
        from fast_ros2_launch.core.discovery import is_workspace_root
        out = []
        try:
            for child in sorted(Path(ws).iterdir()):
                if child.is_dir() and not child.name.startswith(".") and is_workspace_root(child):
                    out.append(str(child))
        except OSError:
            pass
        return out

    def _use_suggested_ws(self, new_path: str) -> None:
        """把子目录工作区**加为额外工作区**（用户选的目录原样保留，永不替换）。"""
        if self._session is not None:
            self._status("协议会话运行中：先停止协议再切换工作区")
            return
        if new_path not in self._workspaces:
            self._workspaces.append(new_path)
            self._save_workspaces()
        self._refresh_ws_combo()
        self._ws_combo.setCurrentIndex(self._workspaces.index(new_path))
        if new_path not in self._scans:
            self._scan_current(force=True)
        else:
            self._rebuild_tree()
        self._status(f"已添加子工作区：{new_path}")

    # ================================================================ 启动协议（V2）
    def _revert_ws_combo(self, old_ws: str | None) -> None:
        """把工作区下拉回滚到 old_ws（屏蔽信号，防递归触发切换）。"""
        idx = 0 if old_ws is None else self._ws_combo.findData(old_ws)
        if idx is None or idx < 0:
            return
        blocked = self._ws_combo.blockSignals(True)
        try:
            self._ws_combo.setCurrentIndex(idx)
        finally:
            self._ws_combo.blockSignals(blocked)

    def _ask_protocol_dirty(self) -> str:
        """协议有未保存修改时询问：返回 'save' / 'discard' / 'cancel'。"""
        from PyQt6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setWindowTitle("启动协议有未保存修改")
        box.setText("启动协议有未保存的修改，先保存吗？")
        box.setIcon(QMessageBox.Icon.Question)
        save_btn = box.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        discard_btn = box.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return "save"
        if clicked is discard_btn:
            return "discard"
        if clicked is cancel_btn:
            return "cancel"
        return "cancel"

    def _reset_protocol_state(self) -> None:
        """清掉当前工作区的协议缓存状态，并使在飞的加载结果失效。"""
        self._protocol_path = None
        self._protocol_mtime = None
        self._protocol_load_seq += 1

    @staticmethod
    def _safe_mtime(path: str | None) -> float | None:
        if not path:
            return None
        try:
            return os.path.getmtime(path)
        except OSError:
            return None

    def _infer_workspace_rel(self, ws: str) -> str:
        """从扫描结果推断协议默认 `workspace`。

        优先唯一 ws_rel；多根项目（如 `SACBot-better` 含 `jazzy` 与 `reference/*`）优先
        「有 install/setup.bash 的相对根」，其次包数最多者，最后 "."。这样协议草稿默认
        写到 `<project_root>/fast_ros2_launch.json` 时，`workspace` 才是可启动的 colcon 根。
        """
        scan = self._scans.get(ws)
        if scan is None or not getattr(scan, "packages", None):
            return "."
        counts: dict[str, int] = {}
        for package in scan.packages:
            rel = getattr(package, "ws_rel", "") or "."
            counts[rel] = counts.get(rel, 0) + 1
        if len(counts) == 1:
            return next(iter(counts))
        root = Path(ws)
        install_roots = []
        for rel in counts:
            base = root if rel == "." else root / rel
            if (base / "install" / "setup.bash").is_file():
                install_roots.append(rel)
        pool = install_roots or list(counts)
        return max(pool, key=lambda rel: (counts[rel], rel == ".", rel == "jazzy"))

    def _update_protocol_tab_label(self) -> None:
        label = "启动协议"
        if self._protocol_panel.is_dirty():
            label += " *"
        self._right_tabs.setTabText(1, label)

    def _start_protocol_load(self, ws: str) -> None:
        """后台发现+加载当前工作区的协议（Worker；接收者绑定方法；tag 带 seq 防过期）。"""
        if not ws or self._session is not None:
            return
        if self._protocol_panel.is_dirty():
            return                       # 不覆盖用户未保存的编辑
        self._protocol_load_seq += 1
        seq = self._protocol_load_seq
        w = Worker(load_for_workspace, ws)
        w.tag = ("protocol", ws, seq)
        w.done.connect(self._on_protocol_loaded)
        w.failed.connect(self._on_protocol_load_failed)
        self._track_worker(w)

    def _on_protocol_loaded(self, result) -> None:
        """协议加载 Worker 完成（绑定方法）：有效则加载，否则展示问题，不覆盖脏编辑。"""
        tag = getattr(self.sender(), "tag", None)
        if not tag or tag[0] != "protocol":
            return
        _, ws, seq = tag
        if seq != self._protocol_load_seq:
            return
        if self._ws_combo.currentData() != ws:
            return
        if self._session is not None:
            return
        try:
            proto, problems = result
        except Exception:  # noqa: BLE001 —— 结果形状异常也不能崩 GUI 槽
            proto, problems = None, ["协议加载结果格式异常"]
        problems = list(problems or [])
        default_rel = self._infer_workspace_rel(ws)
        if proto is not None:
            if self._protocol_panel.is_dirty():
                return
            mtime = self._safe_mtime(proto.path)
            same = (self._protocol_panel.has_protocol()
                    and self._protocol_panel.protocol_path() == proto.path
                    and mtime == self._protocol_mtime)
            if same:
                return
            self._protocol_panel.set_context(
                workspace=ws, protocol=proto, path=proto.path,
                default_workspace_rel=default_rel, problems=problems)
            self._protocol_path = proto.path
            self._protocol_mtime = mtime
            self._update_protocol_tab_label()
            self._right_tabs.setCurrentWidget(self._protocol_panel)
            extra = f"；{len(problems)} 条提示（见协议面板）" if problems else ""
            self._status(f"已加载启动协议：{proto.name}（{proto.path}）{extra}")
            return
        # 没有可用协议（或文件存在但无效）
        if self._protocol_panel.is_dirty():
            return
        # 「未发现 xxx」是正常空态，不是错误；横幅只显示真正的错误/坏候选
        real_problems = [str(p) for p in problems if not str(p).startswith("未发现 ")]
        self._protocol_panel.set_context(
            workspace=ws, protocol=None, path=None,
            default_workspace_rel=default_rel, problems=real_problems)
        self._protocol_path = None
        self._protocol_mtime = None
        self._update_protocol_tab_label()
        if self._right_tabs.currentWidget() is self._protocol_panel:
            self._right_tabs.setCurrentWidget(self._arg_form)
        if real_problems:
            self._status(f"启动协议未加载：{real_problems[0]}")
        else:
            self._status("未发现 fast_ros2_launch.json（可点「＋ 加入协议」新建）")

    def _on_protocol_load_failed(self, typ: str, msg: str) -> None:
        """协议加载 Worker 异常（绑定方法）。`load_for_workspace` 约定不抛，这里是兜底。"""
        tag = getattr(self.sender(), "tag", None)
        if not tag or tag[0] != "protocol":
            return
        _, ws, seq = tag
        if seq != self._protocol_load_seq or self._ws_combo.currentData() != ws:
            return
        self._protocol_path = None
        self._protocol_mtime = None
        self._protocol_panel.set_context(
            workspace=ws, protocol=None, path=None,
            default_workspace_rel=self._infer_workspace_rel(ws),
            problems=[f"协议加载失败：{typ}: {msg}"])
        self._update_protocol_tab_label()
        self._status(f"协议加载失败：{msg}")

    def _on_protocol_saved(self, path: str) -> None:
        """协议面板保存成功：更新缓存路径/mtime 与标签。"""
        self._protocol_path = path
        self._protocol_mtime = self._safe_mtime(path)
        self._update_protocol_tab_label()
        self._status(f"启动协议已保存：{path}")

    def _on_protocol_dirty_changed(self, dirty: bool) -> None:
        self._update_protocol_tab_label()
        if dirty:
            # 避免状态栏还停留在上次「启动协议已保存」而面板已标未保存（用户截图可见）
            self._status("启动协议有未保存修改")

    def _on_protocol_message(self, msg: str) -> None:
        self._status(msg)

    # ---- 编排：把当前选中的启动对象加入协议 ---------------------------------
    def _on_add_to_protocol(self) -> None:
        """「＋加入协议」入口（绑定方法）：把当前 launch/可执行 + 参数表单值加入序列。"""
        try:
            self._add_to_protocol_impl()
        except Exception as e:  # noqa: BLE001 —— 槽内异常绝不外泄
            self._status(f"加入协议失败：{type(e).__name__}: {e}")

    def _add_to_protocol_impl(self) -> None:
        if self._session is not None:
            self._status("协议会话运行中：先停止协议再修改序列")
            return
        pkg = self._current_pkg
        if pkg is None:
            self._status("先选择一个包与 launch / 可执行")
            return
        want = (self._current_launch.path if self._current_launch is not None
                else f"exe:{pkg.name}:{self._current_executable}")
        if self._args_source != want:
            self._status("参数解析中，请稍候再加入协议")
            return
        args = self._arg_form.collect()
        if self._arg_form.last_error:
            self._status(f"参数格式错误：{self._arg_form.last_error}")
            return
        if self._current_launch is not None:
            lf = self._current_launch
            self._protocol_panel.add_step_from_current(
                kind="launch", package=pkg.name, launch_file=lf.relpath,
                prefer=lf.source, args=dict(args))
            self._status(f"已加入启动协议：{pkg.name} / {lf.relpath}")
        elif self._current_executable is not None:
            exe = self._current_executable
            self._protocol_panel.add_step_from_current(
                kind="run", package=pkg.name, executable=exe,
                args=[], ros_args=dict(args))
            self._status(f"已加入启动协议：ros2 run {pkg.name} {exe}")
        else:
            self._status("先选择一个 launch / 可执行")

    # ---- 协议会话：启动/停止/事件/收尾 ---------------------------------------
    def _on_protocol_start(self) -> None:
        """协议面板「启动全部」（绑定方法）：异常兜底，真正逻辑在 _start_protocol_impl。"""
        try:
            self._start_protocol_impl()
        except Exception as e:  # noqa: BLE001
            import traceback
            try:
                from fast_ros2_launch.log import get_logger
                get_logger("fast_ros2_launch.gui").error(
                    "协议启动异常：%s\n%s", e, traceback.format_exc())
            except Exception:
                pass
            self._protocol_panel.set_busy(False)
            self._status(f"协议启动失败（内部错误）：{type(e).__name__}: {e}")

    def _start_protocol_impl(self) -> None:
        if self._session is not None:
            self._status("协议会话已在运行中")
            return
        if self._starting:
            self._status("正在准备手动启动，请稍候")
            return
        prepared = self._protocol_panel.prepare_start()
        if prepared is None:
            self._status("启动协议有错误，请先按面板提示修正")
            return
        proto, values, disabled = prepared
        # 面板把「自动」勾选的变量从 values 里省略；若协议里还留着旧的显式 default，
        # 直接用 proto 会重新用旧值（用户勾自动但没保存就启动 → 失效）。
        # 启动用深拷贝：对 auto 变量设 default=None 强制本次生成，面板/文件不受影响。
        launch_proto = copy.deepcopy(proto)
        for var in launch_proto.variables:
            if getattr(var, "auto", None) is not None and var.name not in values:
                var.default = None
        enabled = [s for s in launch_proto.steps if s.enabled and s.id not in disabled]
        if not enabled:
            self._status("协议没有启用的步骤")
            return
        session = LaunchSession(launch_proto, manager=self._pm, values=values,
                                disabled_steps=disabled)
        worker = ProtocolWorker(session)
        worker.tag = ("protocol_session", session.session_id)
        worker.event.connect(self._on_protocol_event)
        worker.done.connect(self._on_protocol_done)
        worker.failed.connect(self._on_protocol_worker_failed)
        self._session = session
        self._session_worker = worker
        self._session_proto = launch_proto
        self._run_panel.set_stop_waits(
            launch_proto.stop.interrupt_wait_seconds, launch_proto.stop.term_wait_seconds)
        self._protocol_panel.set_busy(True, "启动中…")
        self._protocol_panel.set_step_states(
            {sid: "pending" for sid in self._protocol_panel.step_ids()})
        self._status(f"启动协议：{proto.name}（{len(enabled)} 步）")
        self._track_worker(worker)

    def _on_protocol_stop(self) -> None:
        """协议面板「停止」/ RunPanel「全部停止」转交：只置取消事件，由 runner 逆序停。

        用 `_session is not None` 而不是 `alive`：启动线程尚未置 alive 的极短窗口里，
        停止请求也必须被记住，否则会出现「点了停止，下一步照起」。
        """
        if self._session is None:
            self._status("没有运行中的协议会话")
            return
        try:
            if self._session_worker is not None:
                self._session_worker.cancel()
            else:
                self._session.request_stop()
        except Exception as e:  # noqa: BLE001
            self._status(f"停止请求失败：{e}")
            return
        self._protocol_panel.set_busy(True, "停止中…")
        try:
            self._run_panel.mark_stopping(self._session.handles())
        except Exception:
            pass
        self._status("正在停止协议（逆序）…")

    def _runpanel_stop_hook(self) -> bool:
        """RunPanel「全部停止」钩子：有协议会话对象时由会话接管，避免下一步照起。"""
        if self._session is not None:
            self._on_protocol_stop()
            return True
        return False

    def _on_protocol_event(self, ev) -> None:
        """协议会话事件（绑定方法）：只做 UI 同步，详情/状态由 runner 决定。"""
        session = self._session
        if session is None:
            return
        if getattr(ev, "session_id", "") != session.session_id:
            return
        kind = getattr(ev, "kind", "")
        state = getattr(ev, "state", "")
        step_id = getattr(ev, "step_id", "")
        message = getattr(ev, "message", "")
        if kind == "step":
            handle = getattr(ev, "handle", None)
            if state == "running" and handle is not None:
                self._run_panel.register(handle)
                self._run_panel.select_row(handle.uid)
            try:
                self._protocol_panel.mark_step(step_id, state, message)
            except Exception:
                pass
            if state == "failed":
                self._status(f"步骤失败：{step_id} — {message}")
            elif state == "optional_failed":
                self._status(f"可选步骤失败（继续）：{step_id} — {message}")
        elif kind == "session":
            if state == "env_ready":
                self._tools.follow_session()
            elif state == "stopping":
                self._protocol_panel.set_busy(True, "停止中…")
                try:
                    self._run_panel.mark_stopping(session.handles())
                except Exception:
                    pass
                self._status("正在停止协议（逆序）…")
            elif state == "running":
                self._protocol_panel.set_busy(True, "运行中")
                name = self._session_proto.name if self._session_proto is not None else ""
                self._status(f"协议运行中：{name}")
            elif state == "failed":
                self._status(f"协议失败：{message}")

    def _on_protocol_done(self, result) -> None:
        """协议 SessionResult 到达（绑定方法）：收尾、清会话、更新步骤状态。"""
        tag = getattr(self.sender(), "tag", None)
        if not tag or tag[0] != "protocol_session":
            return
        session = self._session
        if session is None:
            return
        if getattr(result, "session_id", "") != session.session_id:
            return
        name = self._session_proto.name if self._session_proto is not None else ""
        self._session = None
        self._session_worker = None
        self._session_proto = None
        self._run_panel.set_stop_waits()
        self._protocol_panel.set_busy(False)
        try:
            states = {s.step_id: s.state for s in getattr(result, "states", [])}
            messages = {s.step_id: getattr(s, "message", "") for s in getattr(result, "states", [])}
            if states:
                self._protocol_panel.set_step_states(states, messages)
        except Exception:
            pass
        status = getattr(result, "status", "")
        message = getattr(result, "message", "")
        if status == "finished":
            self._status(f"协议完成：{name}" + (f"（{message}）" if message else ""))
        elif status == "cancelled":
            self._status(f"协议已停止：{name}")
        else:
            self._status(f"协议失败：{name} — {message or status}")

    def _on_protocol_worker_failed(self, typ: str, msg: str) -> None:
        """协议 Worker 意外异常（`LaunchSession.run` 兜不住的 bug）：恢复 UI 并提示。"""
        tag = getattr(self.sender(), "tag", None)
        if not tag or tag[0] != "protocol_session":
            return
        self._session = None
        self._session_worker = None
        self._session_proto = None
        self._run_panel.set_stop_waits()
        self._protocol_panel.set_busy(False)
        self._status(f"协议会话异常：{typ}: {msg}")

    def _on_ws_changed(self, _index: int) -> None:
        """切换工作区：清空选中/列表/表单，重建当前工作区树；未扫描则自动扫描。

        协议相关守卫（V2）：
        - 协议会话活跃时拒绝切换（回滚下拉）；
        - 协议有未保存修改时询问 保存/放弃/取消；
        - 切换成功才清掉旧工作区的协议状态。
        """
        ws = self._ws_combo.currentData() if self._ws_combo.count() else None
        old_ws = self._current_ws
        switching = ws != old_ws
        if switching and self._session is not None:
            self._revert_ws_combo(old_ws)
            self._status("协议会话运行中：先停止协议再切换工作区")
            return
        if switching and self._protocol_panel.is_dirty():
            answer = self._ask_protocol_dirty()
            if answer == "cancel":
                self._revert_ws_combo(old_ws)
                return
            if answer == "save" and not self._protocol_panel.save():
                self._revert_ws_combo(old_ws)
                return
        if switching:
            if not self._tools.leave_editor():
                self._revert_ws_combo(old_ws)
                return
            self._ws_seq += 1
            self._tools.shutdown()
        self._current_ws = ws
        self._current_pkg = None
        self._current_launch = None
        self._current_executable = None
        self._list.clear()
        self._mid_title.setText("选择启动对象")
        self._arg_form.clear_selection()
        if switching:
            self._reset_protocol_state()
            if ws:
                # 先建立「工作区上下文」（空态也带 workspace/默认保存路径），协议加载完成后再覆盖
                self._protocol_panel.set_context(
                    workspace=ws, protocol=None, path=None,
                    default_workspace_rel=self._infer_workspace_rel(ws), problems=[])
            else:
                self._protocol_panel.clear()
        if ws and ws not in self._scans:
            self._tree.clear()
            self._tree.addTopLevelItem(QTreeWidgetItem(["扫描中…"]))
            self._scan_current()
            return
        self._rebuild_tree()
        if ws:
            self._start_protocol_load(ws)

    def _apply_filter(self, text: str) -> None:
        """按文本过滤左侧包树与中部 launch/可执行列表（同一个词）。空串=全显。"""
        self._filter_text = text.strip().lower()
        from fast_ros2_launch.gui.workspace_tree import apply_text_filter
        apply_text_filter(self._tree, text, self._scans)
        self._apply_list_filter()      # 输入即生效，不用再点一次包

    def _pkg_by_name(self, ws: str, name: str, path: Optional[str] = None) -> Optional[PackageInfo]:
        """按 (ws, name) 取包；给了 `path` 就按路径精确匹配（同名源码包取对的那一个）。"""
        scan = self._scans.get(ws)
        if scan is None:
            return None
        if path:
            for p in scan.packages:
                if p.path == path:
                    return p
        return scan.by_name().get(name)

    # ================================================================ 选中
    def _on_pkg_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        """左树点击分发：`switch_ws` 提示项→加为额外工作区；`pkg`→填充中部列表。"""

        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(data, dict) and data.get("kind") == "switch_ws":
            self._use_suggested_ws(data["path"])
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or data.get("kind") != "pkg":
            return
        pkg = self._pkg_by_name(data["ws"], data["pkg"], data.get("path"))
        if pkg is None:
            return
        self._current_pkg = pkg
        self._mid_title.setText(f"{pkg.name} — 选择启动对象")
        self._right_tabs.setCurrentWidget(self._arg_form)
        # 换包即回「未选择」：清空选中与表单，避免上一个包的参数残留
        self._current_launch = None
        self._current_executable = None
        self._args_source = None
        self._arg_form.clear_selection()
        self._list.clear()
        # 可执行（ros2 run）
        for exe in pkg.executables:
            it = QListWidgetItem(f"▸  {exe}")
            it.setData(Qt.ItemDataRole.UserRole, {"kind": "exe", "name": exe})
            it.setToolTip(f"ros2 run {pkg.name} {exe}")
            self._list.addItem(it)
        # launch 文件（带来源徽标）
        for lf in pkg.launch_files:
            badge = "src" if lf.source == "src" else "inst"
            it = QListWidgetItem(f"◈  {lf.relpath}   [{badge}]")
            it.setData(Qt.ItemDataRole.UserRole, {"kind": "launch", "launch": lf})
            it.setToolTip(lf.path)
            self._list.addItem(it)
        self._apply_list_filter()

    def _apply_list_filter(self) -> None:
        """按搜索词过滤中部 launch/可执行列表。

        搜索词同时用于「包树（包名/描述）」与「本列表（launch 路径）」。
        若搜索词匹配**当前包名/描述**，说明用户是在找包 → 该包下所有启动对象
        都应可见，不再按路径过滤（否则搜包名时列表会全空，误以为包没有 launch）。
        """
        text = getattr(self, "_filter_text", "").lower()
        pkg = self._current_pkg
        if text and pkg is not None:
            hay = f"{pkg.name} {pkg.description}".lower()
            if text in hay:
                text = ""
        for i in range(self._list.count()):
            item = self._list.item(i)
            item.setHidden(bool(text) and text not in item.text().lower())

    def _on_item_clicked(self, item: QListWidgetItem, *, auto_launch: bool = False) -> None:
        """中部列表点击：launch → 后台解析参数并**先清旧表单**；可执行 → 直接可启动。

        参数
        ----
        auto_launch : bool
            `True` 表示来自**双击**：等参数解析完成后自动调用 `_launch()`。
            （双击时参数还没解析完，直接 `_launch()` 会被「参数解析中」拒绝——v1.0.0
            实测：双击 launch 永远启动不了。）
        """
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        self._right_tabs.setCurrentWidget(self._arg_form)
        if data["kind"] == "launch":
            if auto_launch and self._current_launch == data["launch"] and self._args_source is None:
                self._launch_after_parse = True
                return
            self._current_launch = data["launch"]
            self._current_executable = None
            # 关键：立刻清空旧表单，避免解析完成前按「启动」把上一个 launch 的参数带进来
            self._args_source = None
            self._launch_after_parse = auto_launch
            self._arg_form.clear_selection()
            self._load_launch_args(data["launch"])
        elif data["kind"] == "exe":
            self._current_executable = data["name"]
            self._current_launch = None
            self._arg_form.set_args([], title=f"ros2 run {self._current_pkg.name} {data['name']}")
            self._args_source = f"exe:{self._current_pkg.name}:{data['name']}"

    def _activate_selected(self):
        item = self._list.currentItem()
        if item is not None and not item.isHidden():
            self._on_item_clicked(item)

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        """双击启动：launch 等解析完成后自动启动；可执行立即启动。"""
        data = item.data(Qt.ItemDataRole.UserRole)
        if data and data.get("kind") == "launch":
            self._on_item_clicked(item, auto_launch=True)
            return
        self._on_item_clicked(item)
        self._launch()

    # ================================================================ launch 参数
    def _load_launch_args(self, lf: LaunchFile) -> None:
        self._status(f"解析参数：{lf.relpath} …")
        w = Worker(parse_launch_file_args, lf.path)
        self._parse_seq += 1
        w.tag = ("parse", lf, self._parse_seq)
        w.done.connect(self._on_parse_done)
        w.failed.connect(self._on_parse_failed)
        self._track_worker(w)

    def _on_parse_done(self, res) -> None:
        """参数解析完成（绑定方法；过期结果由 `_on_args_parsed` 内部丢弃）。"""
        tag = getattr(self.sender(), "tag", None)
        if tag and tag[2] == self._parse_seq and not self._closing:
            self._on_args_parsed(res, tag[1])

    def _on_parse_failed(self, typ: str, msg: str) -> None:
        tag = getattr(self.sender(), "tag", None)
        if tag and tag[2] == self._parse_seq and not self._closing:
            self._on_args_failed(typ, msg, tag[1])

    def _on_args_parsed(self, res, lf: LaunchFile) -> None:
        # 慢解析回来时用户可能已改选别的 launch：过期的结果**整份丢弃**，
        # 否则表单会被上一个 launch 的参数覆盖 → 用 A 的参数启动 B（参数串台，v1.0.0 实测）
        if self._current_launch is not lf:
            return
        self._arg_form.set_args(res.args, title=lf.relpath)
        self._args_source = lf.path
        if res.partial:
            self._launch_after_parse = False
            reason = res.errors[0] if res.errors else "参数不完整"
            self._status(f"{reason}，请确认后手动启动或使用自由输入")
        else:
            self._status(f"参数就绪：{len(res.args)} 个")
        if self._launch_after_parse:
            self._launch_after_parse = False
            self._launch()

    def _on_args_failed(self, typ: str, msg: str, lf: LaunchFile) -> None:
        if self._current_launch is not lf:
            return
        self._launch_after_parse = False
        self._arg_form.set_args([], title=lf.relpath)
        self._args_source = lf.path     # 允许直接启动（用 launch 默认值）或自由输入
        self._status(f"参数解析失败：{msg}（可用自由输入，或直接启动用默认值）")

    # ================================================================ 启动
    def _launch(self) -> None:
        """启动总入口（唯一）——**槽内异常绝不外泄**（PyQt6 会 abort）。

        流程：参数源校验（防串台）→ 同 label 已在运行则拒绝 → 重入保护 →
        参数收集（格式/必填校验）→ 构造 argv → 后台环境快照 → `_do_start`。
        任何失败只改状态栏并 return。
        """
        try:
            self._launch_impl()
        except Exception as e:  # noqa: BLE001 —— 兜住槽内任何异常，记录并提示
            import traceback
            try:
                from fast_ros2_launch.log import get_logger
                get_logger("fast_ros2_launch.gui").error("启动异常：%s\n%s", e, traceback.format_exc())
            except Exception:
                pass
            self._starting = False
            self._status(f"启动失败（内部错误）：{type(e).__name__}: {e}")

    def _launch_impl(self) -> None:
        """`_launch` 的实际实现（由 `_launch` 包一层异常兜底）。"""
        pkg = self._current_pkg
        if pkg is None:
            self._status("先选择包")
            return
        if self._session is not None:
            self._status("协议会话运行中：先停止协议再手动启动")
            return

        # 参数串台防护：表单必须对应当前 launch/exe
        want = (self._current_launch.path if self._current_launch is not None
                else f"exe:{pkg.name}:{self._current_executable}")
        if self._args_source != want:
            self._status("参数解析中，请稍候再点启动")
            return

        # 防重复启动：同一 label 已在运行则拒绝
        label_preview = (f"{pkg.name}::{self._current_launch.relpath}"
                         if self._current_launch is not None
                         else f"{pkg.name}::{self._current_executable}")
        for h in self._pm.running():
            if h.label == label_preview:
                self._status(f"已在运行：{label_preview}（先停止再启动）")
                return
        if self._starting:
            self._status("正在启动中…")
            return

        # 参数收集：自由输入的引号/格式错误与必填缺失都在这里拦下，不抛异常
        args = self._arg_form.collect()
        if self._arg_form.last_error:
            self._status(f"参数格式错误：{self._arg_form.last_error}")
            return
        missing = self._arg_form.missing_required()
        if missing:
            self._status(f"缺少必填参数：{', '.join(missing)}")
            return
        argv: List[str]
        if self._current_launch is not None:
            argv = build_launch_command(
                pkg=pkg.name,
                launch_path=self._current_launch.path,
                relpath=self._current_launch.relpath,
                source=self._current_launch.source,
                args=list(args.items()),
            )
            label = launch_label(pkg.name, self._current_launch.relpath)
        elif self._current_executable is not None:
            argv = build_run_command(
                pkg=pkg.name,
                executable=self._current_executable,
                args=list(args.items()),
            )
            label = launch_label(pkg.name, self._current_executable)
        else:
            return

        # 环境快照（后台）成功后启动
        self._status("准备环境快照 …")
        self._starting = True
        ws = self._ws_combo.currentData()
        ws_rel = (pkg.ws_rel or "") if pkg is not None else ""
        w = Worker(self._make_env, ws, ws_rel)
        w.tag = ("env", argv, label, self._ws_seq)
        w.done.connect(self._on_env_ready)
        w.failed.connect(self._on_env_failed)
        self._track_worker(w)

    def _on_env_ready(self, env) -> None:
        """环境快照完成（绑定方法）→ 真正启动。"""
        tag = getattr(self.sender(), "tag", None)
        self._starting = False
        if self._closing or not tag or tag[3] != self._ws_seq:
            return
        self._do_start(tag[1], tag[2], env)

    def _on_env_failed(self, typ: str, msg: str) -> None:
        self._starting = False
        self._status(f"环境快照失败：{msg}")

    def _make_env(self, ws: Optional[str] = None, ws_rel: str = "") -> Dict[str, str]:
        """构造子进程环境：ROS 发行版 + 工作区 setup.bash（运行环境约定）。

        **参数由 GUI 线程传入**（worker 线程里不许读 QComboBox：跨线程访问控件 +
        用户中途切工作区会用错 env）。`ws_rel` 指向子工作区（自动深入扫描时）。
        无工作区时只 source 发行版；异常由 `EnvSnapshotError` 表示。
        """
        import os

        from fast_ros2_launch.core.env import detect_distro_setups, snapshot_env, source_env_for_ws
        if ws:
            return source_env_for_ws(ws, ws_rel=ws_rel)
        setups = detect_distro_setups()
        if not setups:
            # 机器上没有 ROS：降级为继承当前环境，仍然允许启动自定义命令
            return dict(os.environ)
        return snapshot_env(setups)

    def _do_start(self, argv: List[str], label: str, env: Dict[str, str]) -> None:
        """真正 Popen 并登记到运行面板；启动失败转状态栏提示。"""

        self._starting = False
        try:
            handle = self._pm.start(argv, env=env, label=label)
        except Exception as e:  # noqa: BLE001
            self._status(f"启动失败：{e}")
            return
        self._run_panel.register(handle)
        self._run_panel.select_row(handle.uid)   # 自动选中，输出区立刻有内容
        self._status(f"已启动：{' '.join(argv[:4])} …（PID {handle.proc.pid}）")

    # ================================================================ 日志
    def _on_log(self, uid: str, text: str) -> None:
        """日志累计 → 若该进程的日志窗开着，实时刷新（非模态，不阻塞）。"""
        if (self._log_dialog is not None and self._log_dialog.isVisible()
                and uid == getattr(self, "_log_uid", None)):
            self._log_text.setPlainText(text)
            sb = self._log_text.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        """双击运行行打开日志窗：复用同一对象、立刻显示历史输出、之后实时追加。"""
        uid = self._run_panel.uid_at_row(row)
        if not uid:
            return
        from PyQt6.QtWidgets import QDialog, QTextEdit, QVBoxLayout
        if self._log_dialog is None:
            dlg = QDialog(self)
            dlg.setWindowTitle("进程日志")
            dlg.resize(760, 420)
            self._log_text = QTextEdit(dlg)
            self._log_text.setReadOnly(True)
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self._log_text)
            self._log_dialog = dlg        # 必须先赋值，否则打开期间收不到追加
        self._log_uid = uid
        self._log_text.setPlainText(self._run_panel.log_tail(uid))
        self._log_dialog.show()
        self._log_dialog.raise_()
        self._log_dialog.activateWindow()

    # ================================================================ 杂项
    def _status(self, msg: str) -> None:
        self._status_bar.showMessage(msg, 8000)

    def _retire_workers(self) -> None:
        """回收已结束的后台线程（GUI 线程；由 finished_any / QThread.finished 触发）。

        **不能只看 isRunning() 就丢引用**：A 的 finished_any 先到、B 的线程也已结束但
        B 的 done 信号仍在队列里时，提前丢 B → `_on_scan_done`/`_on_protocol_loaded`
        里 `sender()` 变 None → 结果被丢、`_scanning` 永久卡住（reviewer-tests 实测）。
        这里给每个 Worker 打「自己的终态信号已投递」标记；只有打过标记且线程已结束
        才 retire，其它已完成但信号未投递的继续留在 `_workers`。
        """
        sender = self.sender()
        if sender is not None:
            try:
                sender._final_signal_delivered = True
            except Exception:
                pass
        alive = []
        for w in self._workers:
            if w.isRunning() or not getattr(w, "_final_signal_delivered", False):
                alive.append(w)
                continue
            w.retire()
        self._workers = alive

    def _track_worker(self, w: Worker) -> None:
        """启动后台任务并登记；结束后由 `_retire_workers` 在 GUI 线程收尾。

        接收者必须是 QObject 绑定方法：闭包会被 PyQt 当 direct 连接在 worker 线程执行，
        在里面 wait() 同一个 QThread 会导致段错误（v0.9.0 实测根因）。
        """
        w.finished_any.connect(self._retire_workers)
        w.finished.connect(self._retire_workers)
        self._workers.append(w)
        w.start()

    def _toggle_theme(self) -> None:
        """亮/暗切换。应用到 QApplication（不是 self），否则弹窗等顶层窗口不跟随。"""
        from PyQt6.QtWidgets import QApplication

        from . import themes
        self._theme = "dark" if getattr(self, "_theme", "light") == "light" else "light"
        themes.apply_theme(QApplication.instance() or self, self._theme)

    def shutdown(self) -> None:
        """关停定时器/进程/后台线程（窗口销毁前调用，防定时器访问已析构控件）。

        协议会话先置取消事件（runner 会逆序停自己的进程），再走原兜底 stop_all；
        `stop_many` 与 per-handle 锁保证并发停止幂等。
        """
        self._closing = True
        self._tools.shutdown()
        if self._session is not None:
            try:
                self._session.request_stop()
            except Exception:
                pass
        try:
            self._run_panel.shutdown()
        except Exception:
            pass
        try:
            self._pm.stop_all()
        except Exception:
            pass
        # 先让 queued 信号落地（否则 GUI 线程阻塞在 wait 上，worker 的结果投递不进来）
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
        stuck = []
        for w in list(self._workers):
            try:
                if not w.wait(30000):     # ms；env 快照超时上限 20s，留余量
                    stuck.append(w)       # 仍在跑：**不**丢弃引用（否则 QThread 被 GC → abort）
            except Exception:
                pass
        self._workers = stuck

    def closeEvent(self, event) -> None:  # noqa: N802
        """退出时：有运行中进程先确认，再停止全部本工具进程（不杀外部）。"""
        if self._closing:            # 后台停止完成后二次进入：收口后台线程后再放行
            self.shutdown()
            event.accept()
            return
        if not self._tools.leave_editor():
            event.ignore()
            return
        if self._protocol_panel.is_dirty():
            answer = self._ask_protocol_dirty()
            if answer == "cancel":
                event.ignore()
                return
            if answer == "save" and not self._protocol_panel.save():
                event.ignore()
                return
        running = [h for h in self._pm.all() if h.proc.poll() is None]   # 含"停止中"
        if running:
            from PyQt6.QtWidgets import QMessageBox
            names = "\n".join(f"· {h.label}" for h in running[:8])
            more = f"\n… 共 {len(running)} 个" if len(running) > 8 else ""
            box = QMessageBox(self)
            box.setWindowTitle("确认退出")
            box.setText(f"还有 {len(running)} 个进程在运行，退出将一并停止：\n{names}{more}\n\n确定退出吗？")
            box.setIcon(QMessageBox.Icon.Question)
            yes_btn = box.addButton("退出", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(box.buttons()[-1])
            box.exec()
            if box.clickedButton() is not yes_btn:
                event.ignore()
                return
            # 分级停止可能耗时数秒（SIGINT→SIGTERM→SIGKILL），放后台避免关窗冻结
            event.ignore()
            self._closing = True
            self.setEnabled(False)
            self._status("正在停止所有进程 …")
            session = self._session

            def _shutdown():
                if session is not None:
                    try:
                        session.request_stop()
                    except Exception:
                        pass
                self._pm.stop_all()

            w = Worker(_shutdown)
            w.finished_any.connect(self.close)
            self._track_worker(w)
            return
        self.shutdown()      # 停轮询 + 等后台线程结束 + 清进程（防 QThread 销毁竞态）
        event.accept()