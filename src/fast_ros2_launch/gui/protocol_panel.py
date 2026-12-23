"""启动协议面板（V2）：展示 / 编排 / 保存 ``fast_ros2_launch.json``。

协议语义唯一来源 ``docs/PROTOCOL.md``（v1.0）；分层与数据流见 ``docs/ARCHITECTURE.md``。

设计要点
--------
- **唯一事实 = `Protocol` 对象**：步骤的 name/settle/optional/cwd/args/argv/content、
  环境 setups/vars 的编辑都即时写回模型并置 dirty；列表（`QListWidget`）只存
  step id（UserRole），顺序以 widget 行为准，拖放/上移/下移后按行重建 `protocol.steps`。
  变量当前值是界面状态（协议里只存 `default`），但编辑同样置 dirty：
  点「保存协议」且勾选「保存当前参数为默认值」时才按声明类型写回 `default`。
- **无协议空态**：显示「未发现 fast_ros2_launch.json」+ 引导；`add_step_from_current`
  会先建草稿（`<workspace>/fast_ros2_launch.json`）。
- **启动**：本面板不启动进程，只发 `start_requested`；宿主（MainWindow）调
  `prepare_start()` 拿 `(protocol, values, disabled_ids)` 再生成 `LaunchSession`。
- **保存**：`validate_protocol` → `save_protocol`（核心保证原子写）；失败回滚
  「当前参数写回 default」的改动，绝不丢 dirty、不写半文件。
- **线程**：跨线程事件接收者在 MainWindow（`ProtocolWorker.event`），本模块的
  connect 全部是 QObject 绑定方法（不用 lambda/闭包，见线程约定）。
- **颜色**：不写魔法色值；按钮只用已有 `variant`（filled/tinted/plain），
  文本类样式用既有 objectName（form_label / form_hint / required_mark / emptyState）。

长度/时间单位：`settle_seconds` 为**秒**（0–600）；`ready.timeout_seconds` /
`interval_seconds` 可编辑，单位也是秒。
"""
from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.env import detect_distro_setups, workspace_setup_path
from fast_ros2_launch.core.protocol import (
    PROTOCOL_FILENAME,
    EnvironmentSpec,
    Preset,
    Protocol,
    ProtocolError,
    ReadySpec,
    Step,
    Variable,
    load_protocol,
    resolve_values,
    save_protocol,
    validate_protocol,
    value_to_default_json,
)

from .protocol_widgets import (
    _base_step_id,
    _form_label,
    _item_text,
    _KeyValueTable,
    _mtime_ns,
    _number_text,
    _ready_summary,
    _scalar_text,
    _set_widget_error,
    _StepListWidget,
    _target_summary,
    _validate_raw_value,
    _VariableDialog,
    _VarRow,
)

__all__ = ["ProtocolPanel", "STEP_STATES"]

#: 运行器（`core/runner.py`）对步骤可能发出的状态；界面原样显示（未知状态也照显，不拦）。
STEP_STATES: tuple[str, ...] = (
    "pending",
    "starting",
    "running",
    "ready",
    "done",
    "skipped",
    "optional_failed",
    "failed",
    "stopped",
)


class ProtocolPanel(QWidget):
    """启动协议面板（V2）。公开接口见 API_FREEZE §6。

    信号
    ----
    start_requested :
        用户点「▶ 启动全部」（宿主应调 `prepare_start()` 再创建会话）。
    stop_requested :
        用户点「■ 停止」（宿主把 `session.request_stop()` 投到后台）。
    add_current_requested :
        用户点「＋ 加入当前启动对象」（宿主用当前选中的 launch/可执行调
        `add_step_from_current(...)`）。
    saved(str) :
        保存成功，参数为最终文件路径。
    dirty_changed(bool) :
        未保存修改标志变化。
    message(str) :
        给状态栏的提示文本（保存成功 / 应用预设等）。
    """

    start_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    add_current_requested = pyqtSignal()
    saved = pyqtSignal(str)
    dirty_changed = pyqtSignal(bool)
    message = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("protocolPanel")

        # ---- 状态 ----
        self._workspace: str = ""
        self._default_workspace_rel: str = "."
        self._protocol: Optional[Protocol] = None
        self._path: Optional[str] = None
        self._file_mtime_ns: Optional[int] = None   # 上次加载/保存时的 mtime（外部修改检测）
        self._dirty: bool = False
        self._is_draft: bool = False
        self._busy: bool = False
        self._busy_text: str = ""
        self._loading: bool = False          # 程序化填充期间屏蔽模型写入/dirty
        self._updating_list: bool = False    # 程序化改列表项文本/勾选期间屏蔽 itemChanged
        self._context_problems: list[str] = []
        self._step_states: dict[str, str] = {}
        self._step_messages: dict[str, str] = {}
        self._step_errors: dict[str, str] = {}   # 当前编辑器的字段级错误（field → message）
        self._var_rows: dict[str, _VarRow] = {}
        self._step_items: dict[str, QListWidgetItem] = {}

        self._build_ui()
        self._rebuild_views()
        self._apply_state()

    # =====================================================================
    # 构建 UI
    # =====================================================================
    def _build_ui(self) -> None:
        """搭建顶部标题/按钮/横幅 + 三子 tab + 空态页。"""
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        # ---- 顶部：标题 + 路径 + 状态/问题横幅 + 按钮 ----
        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(2)
        self._title_label = QLabel("启动协议")
        self._title_label.setObjectName("formTitle")
        self._title_label.setStyleSheet("font-weight: 600; font-size: 15px;")
        self._path_label = QLabel("")
        self._path_label.setObjectName("form_hint")
        self._path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for label in (self._path_label, self._title_label):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        titles.addWidget(self._title_label)
        titles.addWidget(self._path_label)
        head.addLayout(titles, 1)

        self._save_btn = QPushButton("保存协议")
        self._save_btn.setObjectName("saveProtocolBtn")
        self._save_btn.setProperty("variant", "filled")
        self._save_btn.clicked.connect(self._on_save_clicked)
        self._start_btn = QPushButton("▶ 启动全部")
        self._start_btn.setObjectName("startProtocolBtn")
        self._start_btn.setProperty("variant", "tinted")
        self._start_btn.clicked.connect(self._on_start_clicked)
        self._stop_btn = QPushButton("■ 停止")
        self._stop_btn.setObjectName("stopProtocolBtn")
        self._stop_btn.setProperty("variant", "plain")
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        self._mode_combo = QComboBox()
        self._mode_combo.installEventFilter(self)
        self._mode_combo.setToolTip("运行模式 · 训练和测试互斥，仅仿真将关闭两个入口")
        self._mode_combo.addItems(["仅仿真", "训练", "测试"])
        self._mode_combo.currentIndexChanged.connect(self._choose_mode)
        head.addWidget(self._mode_combo)
        head.addWidget(self._save_btn)
        head.addWidget(self._start_btn)
        head.addWidget(self._stop_btn)
        root.addLayout(head)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        self._save_defaults_cb = QCheckBox("保存当前参数为默认值")
        self._save_defaults_cb.setChecked(True)
        self._save_defaults_cb.setToolTip(
            "勾选时点「保存协议」会把变量当前值按声明类型写回 default（仍为自动的保持 null）；"
            "取消勾选则只保存结构/步骤/环境，不动 default。"
        )
        self._status_label = QLabel("未加载协议")
        self._status_label.setObjectName("form_hint")
        meta.addWidget(self._save_defaults_cb)
        meta.addStretch(1)
        meta.addWidget(self._status_label)
        root.addLayout(meta)

        self._banner = QLabel("")
        self._banner.setObjectName("form_hint")
        self._banner.setWordWrap(True)
        self._banner.setVisible(False)
        root.addWidget(self._banner)
        self._error_label = QLabel("")
        self._error_label.setObjectName("required_mark")
        self._error_label.setWordWrap(True)
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)
        for notice in (self._banner, self._error_label):
            notice.setMaximumHeight(40)
            notice.setTextFormat(Qt.TextFormat.PlainText)

        # ---- 空态页 / 内容页 ----
        self._stack = QStackedWidget()
        empty_page = QWidget()
        empty_lay = QVBoxLayout(empty_page)
        empty_lay.setContentsMargins(0, 0, 0, 0)
        empty_lay.setSpacing(10)
        self._empty_label = QLabel(
            "未发现 fast_ros2_launch.json\n\n"
            "可在当前工作区根或工程根放一份协议文件；或用下方按钮从当前选中的 launch / 可执行创建草稿，"
            "或新建空白协议后手动加入 launch / run / exec / write 步骤。"
        )
        self._empty_label.setObjectName("emptyState")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_add_btn = QPushButton("＋ 加入当前启动对象")
        self._empty_add_btn.setObjectName("emptyAddStepBtn")
        self._empty_add_btn.setProperty("variant", "tinted")
        self._empty_add_btn.clicked.connect(self._on_add_clicked)
        self._empty_new_btn = QPushButton("新建空白协议")
        self._empty_new_btn.setObjectName("emptyNewProtocolBtn")
        self._empty_new_btn.setProperty("variant", "plain")
        self._empty_new_btn.setToolTip("从零编排：可手动加入 launch / run / exec / write 步骤并定义变量")
        self._empty_new_btn.clicked.connect(self._on_new_draft_clicked)
        empty_lay.addStretch(1)
        empty_lay.addWidget(self._empty_label)
        empty_lay.addWidget(self._empty_add_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addWidget(self._empty_new_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addStretch(1)
        self._stack.addWidget(empty_page)

        self._tabs = QTabWidget()
        self._seq_tab = self._build_sequence_tab()
        self._params_tab = self._build_params_tab()
        self._env_tab = self._build_env_tab()
        self._tabs.addTab(self._seq_tab, "启动序列")
        for page, title in ((self._params_tab, "参数"), (self._env_tab, "环境")):
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self._tabs.addTab(scroll, title)
        self._stack.addWidget(self._tabs)
        root.addWidget(self._stack, 1)

    def _build_sequence_tab(self) -> QWidget:
        """启动序列 tab：步骤列表（可拖动/勾选启用）+ 工具条 + 选中步骤编辑器。"""
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._add_step_btn = QPushButton("＋ 当前对象")
        self._add_step_btn.setObjectName("addStepBtn")
        self._add_step_btn.setProperty("variant", "tinted")
        self._add_step_btn.clicked.connect(self._on_add_clicked)
        self._add_exec_btn = QPushButton("＋ exec")
        self._add_exec_btn.setObjectName("addExecStepBtn")
        self._add_exec_btn.setProperty("variant", "plain")
        self._add_exec_btn.setToolTip("追加一个直接命令步骤（argv，shell=False）")
        self._add_exec_btn.clicked.connect(self._on_add_exec_clicked)
        self._add_write_btn = QPushButton("＋ write")
        self._add_write_btn.setObjectName("addWriteStepBtn")
        self._add_write_btn.setProperty("variant", "plain")
        self._add_write_btn.setToolTip("追加一个原子写文件步骤")
        self._add_write_btn.clicked.connect(self._on_add_write_clicked)
        self._up_btn = QPushButton("上移")
        self._up_btn.setObjectName("stepUpBtn")
        self._up_btn.setProperty("variant", "plain")
        self._up_btn.clicked.connect(self._on_move_up)
        self._down_btn = QPushButton("下移")
        self._down_btn.setObjectName("stepDownBtn")
        self._down_btn.setProperty("variant", "plain")
        self._down_btn.clicked.connect(self._on_move_down)
        self._delete_step_btn = QPushButton("删除")
        self._delete_step_btn.setObjectName("stepDeleteBtn")
        self._delete_step_btn.setProperty("variant", "plain")
        self._delete_step_btn.clicked.connect(self._on_remove_selected_step)
        bar.addWidget(self._add_step_btn)
        bar.addWidget(self._add_exec_btn)
        bar.addWidget(self._add_write_btn)
        bar.addStretch(1)
        bar.addWidget(self._up_btn)
        bar.addWidget(self._down_btn)
        bar.addWidget(self._delete_step_btn)
        lay.addLayout(bar)

        self._step_list = _StepListWidget()
        self._step_list.setObjectName("stepList")
        self._step_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._step_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._step_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._step_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._step_list.setMinimumHeight(78)
        self._step_list.currentRowChanged.connect(self._on_current_row_changed)
        self._step_list.itemChanged.connect(self._on_item_changed)
        # 内部拖动（InternalMove）可能是「插入副本 + 删除源行」或「先删源行 + 再插入」：
        # rowsMoved 只在 moveRow 时发；rowsRemoved 兜住前一种收尾；dropEvent 回调兜住后一种终态。
        self._step_list.model().rowsMoved.connect(self._on_rows_moved)
        self._step_list.model().rowsRemoved.connect(self._on_rows_moved)
        self._step_list.reorder_callback = self._on_rows_dropped

        # 编辑器栈：无选中 → 占位；有选中 → 滚动区
        self._editor_stack = QStackedWidget()
        self._step_placeholder = QLabel("选择上方的步骤以编辑参数（可拖动排序、勾选启用）")
        self._step_placeholder.setObjectName("emptyState")
        self._step_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._step_placeholder.setWordWrap(True)
        self._editor_stack.addWidget(self._step_placeholder)

        self._step_editor_scroll = QScrollArea()
        self._step_editor_scroll.setWidgetResizable(True)
        self._step_editor_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._step_editor = self._build_step_editor()
        self._step_editor_scroll.setWidget(self._step_editor)
        self._editor_stack.addWidget(self._step_editor_scroll)
        self._editor_stack.setMinimumHeight(100)
        # 列表与编辑器垂直分隔：用户可拖动分隔条（默认给列表 2/5、编辑器 3/5）
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._step_list)
        splitter.addWidget(self._editor_stack)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([300, 360])
        lay.addWidget(splitter, 1)
        return tab

    def _build_step_editor(self) -> QWidget:
        """选中步骤的编辑器：公共字段 + 按 kind 切换的专属区（launch/run/exec/write）。"""
        ed = QWidget()
        v = QVBoxLayout(ed)
        v.setContentsMargins(4, 4, 8, 4)
        v.setSpacing(6)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self._step_name_edit = QLineEdit()
        self._step_name_edit.setPlaceholderText("显示名（留空=用步骤 id）")
        self._step_name_edit.textChanged.connect(self._on_step_name_changed)

        self._step_settle_edit = QLineEdit()
        self._step_settle_edit.setPlaceholderText("0–600（秒）")
        self._step_settle_edit.setToolTip("进程启动后等这么多秒再进入下一步（0–600 秒，可被取消打断）")
        self._step_settle_edit.textChanged.connect(self._on_settle_changed)
        self._step_settle_edit.installEventFilter(self)

        self._step_optional_cb = QCheckBox("可选步骤（失败不中止会话）")
        self._step_optional_cb.toggled.connect(self._on_step_optional_toggled)
        self._step_optional_cb.installEventFilter(self)

        self._step_cwd_edit = QLineEdit()
        self._step_cwd_edit.setPlaceholderText("留空 = 协议文件所在目录；相对路径以它为基准")
        self._step_cwd_edit.textChanged.connect(self._on_step_cwd_changed)

        # 就绪检查：V2.1 起 GUI 可编辑（此前只读展示，导致协议作者无法新建/修改 ready）。
        self._step_ready_label = QLabel("无")
        self._step_ready_label.setObjectName("form_hint")
        self._step_ready_label.setWordWrap(True)
        self._step_ready_kind = QComboBox()
        self._step_ready_kind.addItems(["无", "topic", "service", "node"])
        self._step_ready_kind.setToolTip("无 = 只看 settle_seconds；topic/service/node 需填精确名称")
        self._step_ready_kind.currentIndexChanged.connect(self._on_ready_changed)
        self._step_ready_kind.installEventFilter(self)
        self._step_ready_name_edit = QLineEdit()
        self._step_ready_name_edit.setPlaceholderText("精确名称，如 /clock、/step_comm、/obstacle_driver")
        self._step_ready_name_edit.textChanged.connect(self._on_ready_changed)
        self._step_ready_timeout = QDoubleSpinBox()
        self._step_ready_timeout.setRange(0.5, 600.0)
        self._step_ready_timeout.setDecimals(1)
        self._step_ready_timeout.setSingleStep(0.5)
        self._step_ready_timeout.setSuffix(" 秒")
        self._step_ready_timeout.setValue(30.0)
        self._step_ready_timeout.valueChanged.connect(self._on_ready_changed)
        self._step_ready_timeout.installEventFilter(self)
        self._step_ready_interval = QDoubleSpinBox()
        self._step_ready_interval.setRange(0.5, 60.0)
        self._step_ready_interval.setDecimals(1)
        self._step_ready_interval.setSingleStep(0.5)
        self._step_ready_interval.setSuffix(" 秒")
        self._step_ready_interval.setValue(1.0)
        self._step_ready_interval.valueChanged.connect(self._on_ready_changed)
        self._step_ready_interval.installEventFilter(self)
        self._step_ready_ctrl = QWidget()
        ready_v = QVBoxLayout(self._step_ready_ctrl)
        ready_v.setContentsMargins(0, 0, 0, 0)
        ready_v.setSpacing(4)
        ready_row = QHBoxLayout()
        ready_row.setSpacing(6)
        ready_row.addWidget(self._step_ready_kind)
        ready_row.addWidget(self._step_ready_name_edit, 1)
        ready_v.addLayout(ready_row)
        ready_time = QHBoxLayout()
        ready_time.setSpacing(6)
        ready_time.addWidget(QLabel("超时"))
        ready_time.addWidget(self._step_ready_timeout)
        ready_time.addWidget(QLabel("间隔"))
        ready_time.addWidget(self._step_ready_interval)
        ready_time.addStretch(1)
        ready_v.addLayout(ready_time)
        ready_v.addWidget(self._step_ready_label)

        self._step_kind_label = QLabel("")
        self._step_kind_label.setObjectName("form_hint")
        self._step_kind_label.setWordWrap(True)

        form.addRow(_form_label("名称"), self._step_name_edit)
        form.addRow(_form_label("等待（秒）"), self._step_settle_edit)
        form.addRow(_form_label(""), self._step_optional_cb)
        form.addRow(_form_label("工作目录"), self._step_cwd_edit)
        form.addRow(_form_label("就绪检查"), self._step_ready_ctrl)
        form.addRow(_form_label("类型/目标"), self._step_kind_label)
        v.addLayout(form)

        self._step_state_label = QLabel("")
        self._step_state_label.setObjectName("form_hint")
        self._step_state_label.setWordWrap(True)
        v.addWidget(self._step_state_label)
        self._step_error_label = QLabel("")
        self._step_error_label.setObjectName("required_mark")
        self._step_error_label.setWordWrap(True)
        self._step_error_label.setVisible(False)
        v.addWidget(self._step_error_label)

        # ---- launch：args 键值表 ----
        self._step_args_box = QWidget()
        args_lay = QVBoxLayout(self._step_args_box)
        args_lay.setContentsMargins(0, 0, 0, 0)
        args_lay.setSpacing(4)
        args_lay.addWidget(_form_label("launch 参数（name → 值，启动时写成 name:=value）"))
        self._step_args_table = _KeyValueTable("参数名", "值")
        self._step_args_table.changed.connect(self._on_launch_args_changed)
        args_lay.addWidget(self._step_args_table)
        v.addWidget(self._step_args_box)

        # ---- run：位置参数一行（shlex）+ ros_args 键值表 ----
        self._step_run_box = QWidget()
        run_lay = QVBoxLayout(self._step_run_box)
        run_lay.setContentsMargins(0, 0, 0, 0)
        run_lay.setSpacing(4)
        run_lay.addWidget(_form_label("位置参数（一行，带空格的项用引号包住）"))
        self._step_positional_edit = QLineEdit()
        self._step_positional_edit.setPlaceholderText('例如：ddpg  "world name"')
        self._step_positional_edit.textChanged.connect(self._on_run_positional_changed)
        run_lay.addWidget(self._step_positional_edit)
        run_lay.addWidget(_form_label("ROS 参数（--ros-args -p，name → 值）"))
        self._step_ros_args_table = _KeyValueTable("参数名", "值")
        self._step_ros_args_table.changed.connect(self._on_run_ros_args_changed)
        run_lay.addWidget(self._step_ros_args_table)
        v.addWidget(self._step_run_box)

        # ---- exec：argv 一行（shlex） ----
        self._step_exec_box = QWidget()
        exec_lay = QVBoxLayout(self._step_exec_box)
        exec_lay.setContentsMargins(0, 0, 0, 0)
        exec_lay.setSpacing(4)
        exec_lay.addWidget(_form_label("argv（一行，按 shell 引号规则拆分；不经 shell 执行）"))
        self._step_exec_argv_edit = QLineEdit()
        self._step_exec_argv_edit.setPlaceholderText('例如：gz sim -r -s -v 2 "/path/with space.sdf"')
        self._step_exec_argv_edit.textChanged.connect(self._on_exec_argv_changed)
        exec_lay.addWidget(self._step_exec_argv_edit)
        v.addWidget(self._step_exec_box)

        # ---- write：path + content ----
        self._step_write_box = QWidget()
        write_lay = QVBoxLayout(self._step_write_box)
        write_lay.setContentsMargins(0, 0, 0, 0)
        write_lay.setSpacing(4)
        write_lay.addWidget(_form_label("写入路径（相对=协议文件所在目录；不得逃出）"))
        self._step_write_path_edit = QLineEdit()
        self._step_write_path_edit.setPlaceholderText("例如：/tmp/drlnav_current_stage.txt")
        self._step_write_path_edit.textChanged.connect(self._on_write_path_changed)
        write_lay.addWidget(self._step_write_path_edit)
        write_lay.addWidget(_form_label("写入内容（支持 ${var} 模板）"))
        self._step_write_content_edit = QPlainTextEdit()
        self._step_write_content_edit.setMinimumHeight(72)
        self._step_write_content_edit.setPlaceholderText("例如：${stage}\\n")
        self._step_write_content_edit.textChanged.connect(self._on_write_content_changed)
        write_lay.addWidget(self._step_write_content_edit)
        v.addWidget(self._step_write_box)
        v.addStretch(1)
        return ed

    def _build_params_tab(self) -> QWidget:
        """参数 tab：预设行 + 按 group 分组的变量控件（滚动区）。"""
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(_form_label("预设"))
        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(180)
        self._preset_combo.setPlaceholderText("选择预设…")
        preset_row.addWidget(self._preset_combo, 1)
        self._apply_preset_btn = QPushButton("应用")
        self._apply_preset_btn.setObjectName("applyPresetBtn")
        self._apply_preset_btn.setProperty("variant", "tinted")
        self._apply_preset_btn.clicked.connect(self._on_apply_preset_clicked)
        self._save_preset_btn = QPushButton("保存为预设")
        self._save_preset_btn.setObjectName("savePresetBtn")
        self._save_preset_btn.setProperty("variant", "plain")
        self._save_preset_btn.clicked.connect(self._on_save_preset_clicked)
        preset_row.addWidget(self._apply_preset_btn)
        preset_row.addWidget(self._save_preset_btn)
        lay.addLayout(preset_row)

        hint = QLabel("预设只改当前界面选择（变量值 + 步骤启用开关），不写盘；"
                      "点「保存协议」时才按勾选把当前变量值写回默认值。")
        hint.setObjectName("form_hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        var_row = QHBoxLayout()
        var_row.setSpacing(6)
        self._add_var_btn = QPushButton("＋ 添加变量")
        self._add_var_btn.setObjectName("addVariableBtn")
        self._add_var_btn.setProperty("variant", "tinted")
        self._add_var_btn.clicked.connect(self._on_add_variable_clicked)
        self._del_var_btn = QPushButton("－ 删除变量")
        self._del_var_btn.setObjectName("delVariableBtn")
        self._del_var_btn.setProperty("variant", "plain")
        self._del_var_btn.clicked.connect(self._on_delete_variable_clicked)
        var_row.addWidget(self._add_var_btn)
        var_row.addWidget(self._del_var_btn)
        var_row.addStretch(1)
        lay.addLayout(var_row)

        meta_box = QGroupBox("协议属性")
        meta_form = QFormLayout(meta_box)
        meta_form.setHorizontalSpacing(10)
        meta_form.setVerticalSpacing(6)
        self._proto_name_edit = QLineEdit()
        self._proto_name_edit.setPlaceholderText("协议名（显示在面板标题）")
        self._proto_name_edit.textChanged.connect(self._on_protocol_meta_changed)
        self._proto_workspace_edit = QLineEdit()
        self._proto_workspace_edit.setPlaceholderText("相对协议文件目录的 colcon 工作区根，如 jazzy 或 .")
        self._proto_workspace_edit.textChanged.connect(self._on_protocol_meta_changed)
        self._proto_desc_edit = QLineEdit()
        self._proto_desc_edit.setPlaceholderText("一句话说明（可选）")
        self._proto_desc_edit.textChanged.connect(self._on_protocol_meta_changed)
        meta_form.addRow("名称", self._proto_name_edit)
        meta_form.addRow("工作区", self._proto_workspace_edit)
        meta_form.addRow("说明", self._proto_desc_edit)
        lay.addWidget(meta_box)

        self._vars_body = QWidget()
        self._vars_layout = QVBoxLayout(self._vars_body)
        self._vars_layout.setContentsMargins(0, 4, 8, 4)
        self._vars_layout.setSpacing(10)
        # 整个参数页已有滚动区，保持单一滚动条以便定位测试会话。
        lay.addWidget(self._vars_body, 1)
        return tab

    def _build_env_tab(self) -> QWidget:
        """环境 tab：setups（多行）+ environment.vars 键值表。"""
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        head = _form_label("setup 脚本（一行一个，按顺序 source；留空 = 自动回退到发行版 + 工作区 setup）")
        head.setWordWrap(True)
        lay.addWidget(head)
        self._setups_edit = QPlainTextEdit()
        self._setups_edit.setMinimumHeight(84)
        self._setups_edit.setMaximumHeight(160)
        self._setups_edit.setPlaceholderText(
            "例如：\n/opt/ros/${ros_distro}/setup.bash\n${workspace_root}/install/setup.bash"
        )
        self._setups_edit.textChanged.connect(self._on_setups_changed)
        lay.addWidget(self._setups_edit)
        self._setups_empty_cb = QCheckBox("显式不 source（setups = []，直接继承 app 环境）")
        self._setups_empty_cb.setToolTip(
            "协议里 setups 缺省 = 自动回退；显式 [] = 完全不 source（只用于不依赖 ROS 的步骤）。"
            "这个勾选框用来区分两者。"
        )
        self._setups_empty_cb.toggled.connect(self._on_setups_empty_toggled)
        lay.addWidget(self._setups_empty_cb)
        env_head = _form_label("环境变量覆盖（environment.vars，支持 ${var} / ${pkg_share:PKG} 模板）")
        env_head.setWordWrap(True)
        lay.addWidget(env_head)
        self._env_table = _KeyValueTable("变量名", "值")
        self._env_table.changed.connect(self._on_env_table_changed)
        lay.addWidget(self._env_table)
        lay.addStretch(1)
        return tab

    # =====================================================================
    # 公开 API（API_FREEZE §6）
    # =====================================================================
    def set_context(self, *, workspace: str, protocol: Optional[Protocol], path: Optional[str],
                    default_workspace_rel: str = ".", problems: Sequence[str] = ()) -> None:
        """显示一个工作区的协议上下文（或空态）。

        参数
        ----
        workspace : str
            当前工作区根目录（草稿默认保存到 ``<workspace>/fast_ros2_launch.json``）。
        protocol : Protocol | None
            已加载的协议；None 表示未发现/未加载（显示空态）。
        path : str | None
            协议文件路径；None 时用 ``protocol.path``（非 ``<memory>``）或默认保存路径。
        default_workspace_rel : str
            新建草稿时写入的 ``workspace`` 字段（相对协议文件目录的工作区根）。
        problems : Sequence[str]
            加载阶段的问题/警告（显示在横幅里）。

        副作用：清空步骤状态、清 dirty（新上下文覆盖旧编辑），重建全部控件。
        """
        self._workspace = str(workspace or "")
        self._default_workspace_rel = default_workspace_rel or "."
        self._protocol = protocol
        self._context_problems = [str(p) for p in problems if str(p).strip()]
        if protocol is not None:
            raw = str(path) if path else ""
            if not raw and protocol.path and protocol.path != "<memory>":
                raw = protocol.path
            if not raw:
                raw = self.default_save_path()
            self._path = raw
            self._is_draft = not Path(raw).is_file()
            for warning in list(getattr(protocol, "warnings", []) or []):
                text = str(warning).strip()
                if text and text not in self._context_problems:
                    self._context_problems.append(text)
        else:
            self._path = str(path) if path else None
            self._is_draft = False
        self._file_mtime_ns = _mtime_ns(self._path) if self._path else None
        self._step_states.clear()
        self._step_messages.clear()
        self._step_errors.clear()
        self._rebuild_views()
        self._set_error([])
        self._set_banner(self._context_problems)
        self._set_dirty(False)
        self._apply_state()

    def clear(self) -> None:
        """清空面板到无协议空态（保留 workspace 供下次建草稿）。"""
        self._protocol = None
        self._path = None
        self._file_mtime_ns = None
        self._is_draft = False
        self._context_problems = []
        self._step_states.clear()
        self._step_messages.clear()
        self._step_errors.clear()
        self._rebuild_views()
        self._set_error([])
        self._set_banner([])
        self._set_dirty(False)
        self._apply_state()

    def has_protocol(self) -> bool:
        """当前是否展示了协议（False = 无协议空态）。"""
        return self._protocol is not None

    def protocol(self) -> Optional[Protocol]:
        """当前协议对象（唯一事实；空态返回 None）。"""
        return self._protocol

    def protocol_path(self) -> Optional[str]:
        """当前协议文件路径（草稿=默认保存路径；空态返回 None）。"""
        return self._path

    def is_dirty(self) -> bool:
        """是否有未保存的修改。"""
        return self._dirty

    def values(self) -> dict[str, str]:
        """界面当前变量值（name → 字符串；按 variables 声明顺序）。

        「自动」勾选的变量一律省略（本次用自动，由核心在启动时生成；即使 ``default`` 是
        显式值也如此——F5：auto 只是备选）；其它变量（含被预设显式覆盖的 auto 变量）给出
        当前字符串值。
        """
        out: dict[str, str] = {}
        if self._protocol is None:
            return out
        for var in self._protocol.variables:
            row = self._var_rows.get(var.name)
            if row is None:
                continue
            value = row.value()
            if value is None:
                continue
            out[var.name] = value
        return out

    def step_ids(self) -> list[str]:
        """当前协议步骤 id（按列表顺序）；空态返回空列表。"""
        if self._protocol is None:
            return []
        return [s.id for s in self._protocol.steps]

    def select_step(self, step_id: str) -> None:
        """选中某步骤（未知 id 忽略），并加载它的编辑器。"""
        item = self._step_items.get(step_id)
        if item is None:
            return
        self._step_list.setCurrentItem(item)

    def selected_step_id(self) -> Optional[str]:
        """当前选中的步骤 id；无选中返回 None。"""
        item = self._step_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def variable_groups(self) -> list[str]:
        """当前协议变量已有分组（去重保序）；供添加变量对话框预填。"""
        if self._protocol is None:
            return []
        out: list[str] = []
        for var in self._protocol.variables:
            group = var.group or "参数"
            if group not in out:
                out.append(group)
        return out

    def add_variable(self, variable: Variable) -> bool:
        """向当前协议添加变量定义并重建控件（保留界面现有值）。

        参数
        ----
        variable : Variable
            已构造好的变量定义；保存前仍由 `validate_protocol` 做完整校验。

        返回
        ----
        bool
            True = 已加入；False = 忙碌、重名或协议为空时不可用（协议为空会自动建草稿）。
        """
        if self._busy:
            return False
        protocol = self._ensure_draft()
        if any(v.name == variable.name for v in protocol.variables):
            self.message.emit(f"变量已存在：{variable.name}")
            return False
        old_values = self.values()
        protocol.variables.append(variable)
        self._rebuild_variables()
        self._restore_var_values(old_values)
        self._set_dirty(True)
        self._apply_state()
        self.message.emit(f"已添加变量：{variable.name}")
        return True

    def remove_variable(self, name: str) -> bool:
        """删除变量定义（同时清理 presets 里对该变量的覆盖），保留其余界面值。"""
        if self._busy or self._protocol is None:
            return False
        if not any(v.name == name for v in self._protocol.variables):
            return False
        old_values = self.values()
        self._protocol.variables = [v for v in self._protocol.variables if v.name != name]
        for preset in self._protocol.presets:
            preset.values.pop(name, None)
        self._rebuild_variables()
        self._restore_var_values(old_values)
        self._set_dirty(True)
        self._apply_state()
        self.message.emit(f"已删除变量：{name}")
        return True

    def _restore_var_values(self, values: Mapping[str, str]) -> None:
        """重建变量控件后回填旧值（不触发 dirty；自动勾选状态保持新建行的默认）。"""
        if not values:
            return
        prev = self._loading
        self._loading = True
        try:
            for name, value in values.items():
                row = self._var_rows.get(name)
                if row is not None:
                    row.set_value(value)
        finally:
            self._loading = prev

    def _on_add_variable_clicked(self) -> None:
        """「＋ 添加变量」按钮槽：弹变量定义对话框，确认后加入。"""
        if self._busy:
            return
        self._ensure_draft()
        dialog = _VariableDialog(self, groups=self.variable_groups())
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return
        try:
            variable = dialog.variable()
        except ValueError as exc:
            QMessageBox.warning(self, "变量定义有误", str(exc))
            return
        if not self.add_variable(variable):
            QMessageBox.warning(self, "无法添加变量", "变量名已存在或协议正在启动。")

    def _on_delete_variable_clicked(self) -> None:
        """「－ 删除变量」按钮槽：从变量列表选择并删除。"""
        if self._busy or self._protocol is None or not self._protocol.variables:
            return
        names = [var.name for var in self._protocol.variables]
        name, ok = QInputDialog.getItem(self, "删除变量", "选择要删除的变量：", names, 0, False)
        if ok and name:
            self.remove_variable(str(name))

    def _mode_steps(self):
        if self._protocol is None:
            return {}
        return {s.extra["x-agent-mode"]: s for s in self._protocol.steps
                if s.extra.get("x-agent-mode") in ("train", "test")}

    def _sync_mode(self):
        steps = self._mode_steps()
        self._mode_combo.setVisible(len(steps) == 2)
        active = [i for i, key in enumerate(("train", "test"), 1) if key in steps and steps[key].enabled]
        index = active[0] if len(active) == 1 else (-1 if active else 0)
        self._mode_combo.blockSignals(True)
        self._mode_combo.setCurrentIndex(index)
        self._mode_combo.blockSignals(False)

    def _choose_mode(self, index):
        if self._loading or self._busy or index < 0:
            return
        for key, step in self._mode_steps().items():
            self.set_step_enabled(step.id, key == ("", "train", "test")[index])
        self._preset_combo.setCurrentIndex(-1)
        if index == 2:
            self._show_test_params()

    def _show_test_params(self):
        row = self._var_rows.get("test_session")
        if row and row.edit is not None:
            self._tabs.setCurrentIndex(1)
            QTimer.singleShot(0, self._focus_session)

    def _focus_session(self):
        row = self._var_rows.get("test_session")
        if row and row.edit is not None and not self._busy and self._tabs.currentIndex() == 1:
            row.edit.setFocus()
            row.edit.selectAll()
            self._tabs.widget(1).ensureWidgetVisible(row.edit, 20, 85)

    def set_step_enabled(self, step_id: str, enabled: bool) -> None:
        """设置某步 ``enabled``（模型 + 列表复选框，幂等；未知 id 忽略）。"""
        if self._protocol is None:
            return
        step = self._protocol.step(step_id)
        item = self._step_items.get(step_id)
        if step is None or item is None:
            return
        self._updating_list = True
        try:
            item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
        finally:
            self._updating_list = False
        if step.enabled != bool(enabled):
            step.enabled = bool(enabled)
            self._set_dirty(True)
            self._sync_mode()

    def prepare_start(self) -> Optional[tuple[Protocol, dict[str, str], set[str]]]:
        """启动前收口：刷新当前编辑器 → 校验协议与当前变量值 → 返回启动参数。

        返回
        ----
        (protocol, values, disabled_ids) | None
            ``values`` 为界面当前变量值（自动变量已省略）；``disabled_ids`` 为未启用步骤 id 集合。
            协议/变量/字段任一校验失败时，把错误显示在面板横幅并返回 ``None``（不抛异常、不写盘）。
        """
        protocol = self._protocol
        if protocol is None:
            self._set_error(["尚未加载协议：请先加入一个启动对象创建草稿，或打开含协议的工程。"])
            return None
        if self._busy:
            return None
        self._flush_editors()
        errors: list[str] = list(self._step_errors.values())
        sync_error = self._list_sync_error()
        if sync_error:
            errors.append(sync_error)
        try:
            errors.extend(validate_protocol(protocol))
        except Exception as exc:  # noqa: BLE001 —— 校验器异常也不许从按钮槽冒出
            errors.append(f"协议校验异常：{exc}")
        values = self.values()
        try:
            resolved = resolve_values(protocol, values)
            errors.extend(resolved.errors)
            test = self._mode_steps().get("test")
            if test and test.enabled and resolved.errors:
                self._show_test_params()
        except Exception as exc:  # noqa: BLE001 —— 同上（值解析失败=拒绝启动，不崩）
            errors.append(f"变量值校验异常：{exc}")
        unique: list[str] = []
        seen: set[str] = set()
        for err in errors:
            text = str(err).strip()
            if text and text not in seen:
                seen.add(text)
                unique.append(text)
        if unique:
            self._set_error(unique)
            self.message.emit("协议校验未通过，已取消启动")
            return None
        self._set_error([])
        self._set_banner(self._context_problems)
        disabled = {s.id for s in protocol.steps if not s.enabled}
        return protocol, values, disabled

    def save(self, *, path: Optional[str] = None) -> bool:
        """保存协议（校验 → 可选把当前变量值写回 default → 原子写盘）。

        参数
        ----
        path : str | None
            目标路径；None 时用已加载路径，草稿用 ``<workspace>/fast_ros2_launch.json``。

        行为
        ----
        - 勾选「保存当前参数为默认值」时：非自动变量按声明类型写回 ``default``（原生 JSON 标量），
          仍为自动的变量写 ``null``；取消勾选则不动 ``default``。
        - 先 ``validate_protocol`` 再 ``save_protocol``；任一步失败 → 回滚 default/path 改动，
          横幅显示错误、dirty 保持、返回 False（``save_protocol`` 自身保证原子写，不留半文件）。
        - 保存前若发现**磁盘文件已被外部修改**（mtime 与加载/上次保存时不同）→ 弹
          「覆盖保存 / 重新加载 / 取消」三选一；取消或重新加载返回 False，不写盘。
        - 成功 → 更新路径/mtime、清 dirty、发 ``saved(path)`` 与 ``message``，返回 True。
        """
        protocol = self._protocol
        if protocol is None:
            self._set_error(["尚未加载协议：没有可保存的内容。"])
            return False
        if self._busy:
            return False
        self._flush_editors()
        if self._step_errors:
            self._set_error(list(self._step_errors.values()))
            return False
        target = str(path) if path else (self._path or self.default_save_path())
        if self._external_change(target):
            choice = self._ask_external_change()
            if choice == "cancel":
                return False
            if choice == "reload":
                return self._reload_from_disk(target)
        old_path = protocol.path
        old_defaults = {name: row.var.default for name, row in self._var_rows.items()}
        try:
            if self._save_defaults_cb.isChecked():
                self._apply_current_values_as_defaults()
            errors = validate_protocol(protocol)
            # 拖放中间态/丢步：列表与模型不一致时拒绝写盘（优先报协议本身的错误）
            sync_error = self._list_sync_error()
            if sync_error:
                errors.append(sync_error)
            if errors:
                raise ProtocolError("\n".join(errors))
            saved_path = save_protocol(protocol, target)
        except (ProtocolError, ValueError, TypeError, OSError, RuntimeError) as exc:
            for name, value in old_defaults.items():
                self._var_rows[name].var.default = value
            protocol.path = old_path
            self._set_error([f"保存失败：{exc}"])
            return False
        protocol.path = str(saved_path)
        self._path = str(saved_path)
        self._file_mtime_ns = _mtime_ns(self._path)
        self._is_draft = False
        self._set_error([])
        self._set_dirty(False)
        self._update_header()
        self._apply_state()
        self.saved.emit(self._path)
        self.message.emit(f"已保存协议：{self._path}")
        return True

    # ---- 外部修改冲突（保存前 mtime 检查；防静默覆盖手改）----------------------
    def _external_change(self, target: str) -> bool:
        """目标文件是否在本次加载/上次保存之后被外部改动（含删除/新建同名文件）。"""
        if self._file_mtime_ns is None or not self._path:
            return False
        try:
            same = os.path.abspath(target) == os.path.abspath(self._path)
        except (TypeError, ValueError):
            return False
        if not same:
            return False
        cur = _mtime_ns(target)
        return cur is None or cur != self._file_mtime_ns

    def _ask_external_change(self) -> str:
        """弹出冲突对话框；返回 'overwrite' | 'reload' | 'cancel'（默认取消）。"""
        box = QMessageBox(self)
        box.setWindowTitle("协议文件已被外部修改")
        box.setText(
            "磁盘上的协议文件在你打开后发生了变化（可能被手改，或另一个窗口保存过）。\n\n"
            "覆盖保存会丢弃外部修改；重新加载会丢弃界面里尚未保存的修改。"
        )
        box.setIcon(QMessageBox.Icon.Warning)
        overwrite = box.addButton("覆盖保存", QMessageBox.ButtonRole.AcceptRole)
        reload_btn = box.addButton("重新加载", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is overwrite:
            return "overwrite"
        if clicked is reload_btn:
            return "reload"
        return "cancel"

    def _reload_from_disk(self, target: str) -> bool:
        """放弃界面未保存修改，从磁盘重新加载协议；成功返回 False（本次不写盘）。"""
        try:
            proto = load_protocol(target)
        except Exception as exc:  # noqa: BLE001 —— 加载失败显示错误，不抛进 Qt 槽
            self._set_error([f"重新加载失败：{exc}"])
            return False
        self.set_context(
            workspace=self._workspace, protocol=proto, path=target,
            default_workspace_rel=self._default_workspace_rel,
            problems=list(getattr(proto, "warnings", []) or []))
        self.message.emit("已从磁盘重新加载协议（界面未保存修改已丢弃）")
        return False

    def set_busy(self, busy: bool, text: str = "") -> None:
        """会话运行期间禁用编辑/启动/保存（只留「停止」）；``text`` 显示在状态位。"""
        self._busy = bool(busy)
        self._busy_text = str(text or "")
        self._apply_state()

    def set_step_states(self, states: Mapping[str, str], messages: Optional[Mapping[str, str]] = None) -> None:
        """批量设置步骤状态（幂等）：刷新列表项前缀与选中步的状态行。

        ``states`` 是完整的新状态集合；``messages`` 为 None 时消息清空（新一轮启动
        不需要上一轮的“exit 1”残留），给了就整体替换。未知 id 忽略。
        """
        self._step_states = {str(k): str(v) for k, v in states.items()}
        self._step_messages = {}
        if messages is not None:
            self._step_messages = {str(k): str(v) for k, v in messages.items()}
        for step_id in list(self._step_items):
            if self._protocol is None or self._protocol.step(step_id) is None:
                continue
            self._refresh_step_item(step_id)
        self._update_step_state_label()

    def mark_step(self, step_id: str, state: str, message: str = "") -> None:
        """更新单个步骤的状态（幂等）；未知 id 忽略。"""
        if self._protocol is None or self._protocol.step(step_id) is None:
            return
        self._step_states[step_id] = str(state)
        self._step_messages[step_id] = str(message)
        self._refresh_step_item(step_id)
        self._update_step_state_label()

    def add_step_from_current(self, *, kind: str, package: str, launch_file: str = "",
                              executable: str = "", prefer: str = "inst",
                              args: Optional[Mapping[str, Any]] = None,
                              ros_args: Optional[Mapping[str, Any]] = None) -> None:
        """从当前启动对象追加一个步骤（id 唯一）并选中；无协议时先建草稿。

        参数
        ----
        kind : str
            ``"launch"`` 或 ``"run"``（其它值忽略并发 message）。
        package : str
            包名（launch/run 必填）。
        launch_file : str
            launch 文件相对包根的路径（``launch`` 用）。
        executable : str
            可执行名（``run`` 用）。
        prefer : str
            ``"inst"`` 或 ``"src"``（launch 的解析偏好）。
        args : Mapping | None
            launch 的参数表（name → 标量）；run 时为位置参数序列（也接受 Mapping 之外的 list）。
        ros_args : Mapping | None
            run 的 ``--ros-args -p`` 参数表。

        草稿默认值：name=工作区目录名；workspace=``default_workspace_rel``；
        setups=[自动探测的发行版 setup, 存在的 ``${workspace_root}/install/setup.bash``]。
        """
        if self._busy:
            return
        if kind not in ("launch", "run"):
            self.message.emit(f"不支持的步骤类型：{kind}")
            return
        protocol = self._ensure_draft()
        base = _base_step_id(kind, package, launch_file, executable)
        step_id = self._unique_step_id(base)
        if kind == "launch":
            step = Step(id=step_id, kind="launch", package=package, launch_file=launch_file,
                              prefer=prefer or "inst", args=dict(args or {}),
                              ros_args=dict(ros_args or {}))
        else:
            run_args = list(args) if isinstance(args, (list, tuple)) else []
            step = Step(id=step_id, kind="run", package=package, executable=executable,
                              args=run_args, ros_args=dict(ros_args or {}))
        protocol.steps.append(step)
        prev = self._loading
        self._loading = True
        try:
            self._append_step_item(step)
            self._step_list.setCurrentRow(self._step_list.count() - 1)
        finally:
            self._loading = prev
        self._load_step_editor(step_id)
        self._set_dirty(True)
        self.message.emit(f"已加入步骤：{step_id}")

    def _ensure_draft(self) -> Protocol:
        """确保有草稿协议（空态时按当前工作区创建），返回当前协议对象。"""
        if self._protocol is None:
            self._protocol = self._make_draft()
            self._path = self._protocol.path
            self._is_draft = True
            self._context_problems = []
            self._set_banner([])
            self._rebuild_views()
            self._apply_state()
            self._set_dirty(True)
        return self._protocol

    def new_draft_protocol(self) -> bool:
        """GUI 作者入口：从空态新建空白协议草稿（不保存）。

        返回
        ----
        bool
            True = 新建成功；False = 忙碌或已有协议（避免覆盖当前内容）。
        """
        if self._busy or self._protocol is not None:
            return False
        self._ensure_draft()
        self._tabs.setCurrentIndex(0)
        self.message.emit("已新建空白协议草稿")
        return True

    def _on_new_draft_clicked(self) -> None:
        """空态「新建空白协议」按钮槽。"""
        self.new_draft_protocol()

    def _on_add_exec_clicked(self) -> None:
        """「＋ exec」按钮槽。"""
        self.add_custom_step("exec")

    def _on_add_write_clicked(self) -> None:
        """「＋ write」按钮槽。"""
        self.add_custom_step("write")

    def add_custom_step(self, kind: str) -> Optional[str]:
        """追加一个 exec/write 自定义步骤（GUI 作者能力，V2.1）。

        参数
        ----
        kind : str
            只能是 ``"exec"`` 或 ``"write"``；launch/run 走 ``add_step_from_current``。

        返回
        ----
        str | None
            新步骤 id（唯一化后）；忙碌或 kind 不支持时 None。占位字段保持为空，
            保存前必须由用户填 argv（exec）或 path（write），校验失败会拒绝保存。
        """
        if self._busy or kind not in ("exec", "write"):
            return None
        protocol = self._ensure_draft()
        step_id = self._unique_step_id(kind)
        if kind == "exec":
            step = Step(id=step_id, kind="exec", name="exec 步骤", argv=[])
        else:
            step = Step(id=step_id, kind="write", name="write 步骤", path="", content="")
        protocol.steps.append(step)
        prev = self._loading
        self._loading = True
        try:
            self._append_step_item(step)
            self._step_list.setCurrentRow(self._step_list.count() - 1)
        finally:
            self._loading = prev
        self._load_step_editor(step_id)
        self._set_dirty(True)
        self.message.emit(f"已加入步骤：{step_id}")
        return step_id

    def default_save_path(self) -> str:
        """草稿的默认保存路径（绝对）：``<workspace>/fast_ros2_launch.json``。"""
        base = Path(self._workspace) if self._workspace else Path.cwd()
        return str((base / PROTOCOL_FILENAME).resolve())

    def banner_text(self) -> str:
        """当前横幅文本（问题横幅 + 错误横幅，按显示顺序拼接）——供宿主/测试查询。"""
        parts: list[str] = []
        if self._banner.text() and not self._banner.isHidden():
            parts.append(self._banner.text())
        if self._error_label.text() and not self._error_label.isHidden():
            parts.append(self._error_label.text())
        return "\n".join(parts)

    # =====================================================================
    # 视图重建
    # =====================================================================
    def _list_sync_error(self) -> str:
        """列表行 id 多重集与协议模型不一致时返回错误文案（否则空串）。

        拖放是 Qt 的「插入克隆 + 删除源行」多步过程，中间态可能暂时不一致；但**保存/启动前**
        必须一致：不一致时宁可拒绝，也不能拿旧顺序/少一步的列表去写盘或启动。
        """
        if self._protocol is None:
            return ""
        ids = [str(self._step_list.item(i).data(Qt.ItemDataRole.UserRole) or "")
               for i in range(self._step_list.count())]
        model_ids = [s.id for s in self._protocol.steps]
        if sorted(ids) != sorted(model_ids):
            return ("步骤列表与协议模型不一致（拖拽可能异常，列表 %d 项 / 模型 %d 步）；"
                    "请重新拖拽或重新加载协议后再保存/启动" % (len(ids), len(model_ids)))
        return ""

    def _rebuild_views(self) -> None:
        """按当前 protocol 重建全部控件（清空状态；不碰 dirty/busy）。"""
        self._loading = True
        try:
            while self._step_list.count():
                self._step_list.takeItem(0)
            self._step_items.clear()
            self._editor_stack.setCurrentIndex(0)
            self._step_errors.clear()
            self._clear_step_errors_ui()
            self._clear_var_rows()
            self._preset_combo.clear()
            self._env_table.clear()
            self._setups_edit.setPlainText("")
            self._setups_empty_cb.setChecked(False)
            protocol = self._protocol
            if protocol is None:
                self._proto_name_edit.setText("")
                self._proto_workspace_edit.setText("")
                self._proto_desc_edit.setText("")
                self._update_header()
                return
            self._proto_name_edit.setText(protocol.name or "")
            self._proto_workspace_edit.setText(protocol.workspace or ".")
            self._proto_desc_edit.setText(protocol.description or "")
            for step in protocol.steps:
                self._append_step_item(step)
            environment = protocol.environment
            if environment.setups:
                self._setups_edit.setPlainText("\n".join(str(s) for s in environment.setups))
            self._setups_empty_cb.setChecked(environment.setups is not None and not environment.setups)
            self._setups_edit.setEnabled(not self._setups_empty_cb.isChecked())
            self._env_table.set_rows(environment.vars or {})
            self._rebuild_variables()
            self._rebuild_presets()
            if self._step_list.count():
                self._step_list.setCurrentRow(0)
            else:
                self._load_step_editor(None)
            self._update_header()
        finally:
            self._loading = False
        self._update_step_state_label()

    def _rebuild_variables(self) -> None:
        """按 ``var.group`` 分组重建变量控件（QGroupBox + QFormLayout）。"""
        self._clear_var_rows()
        protocol = self._protocol
        if protocol is None:
            return
        groups: dict[str, list[Variable]] = {}
        for var in protocol.variables:
            groups.setdefault(var.group or "参数", []).append(var)
        if not groups:
            empty = QLabel("此协议没有声明变量")
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._vars_layout.addWidget(empty)
            self._vars_layout.addStretch(1)
            return
        for group_name, group_vars in groups.items():
            box = QGroupBox(group_name)
            form = QFormLayout(box)
            form.setHorizontalSpacing(10)
            form.setVerticalSpacing(8)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            for var in group_vars:
                row = _VarRow(var)
                self._var_rows[var.name] = row
                form.addRow(row.label, row.container)
                if row.edit is not None:
                    row.edit.textChanged.connect(self._on_var_text_changed)
                    row.edit.installEventFilter(self)
                if row.combo is not None:
                    row.combo.currentIndexChanged.connect(self._on_var_combo_changed)
                    row.combo.installEventFilter(self)
                if row.check is not None:
                    row.check.toggled.connect(self._on_var_toggled)
                    row.check.installEventFilter(self)
                if row.auto_cb is not None:
                    row.auto_cb.toggled.connect(self._on_var_toggled)
                    row.auto_cb.installEventFilter(self)
            self._vars_layout.addWidget(box)
        self._vars_layout.addStretch(1)

    def _clear_var_rows(self) -> None:
        """清空变量控件区与 `_var_rows` 映射。"""
        self._var_rows.clear()
        while self._vars_layout.count():
            item = self._vars_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_presets(self) -> None:
        """重建预设下拉（按 protocol.presets 顺序；无预设禁用「应用」）。"""
        self._preset_combo.clear()
        protocol = self._protocol
        names = [preset.name for preset in protocol.presets] if protocol is not None else []
        self._preset_combo.addItems(names)
        self._preset_combo.setCurrentIndex(0 if names and not self._mode_steps() else -1)
        self._apply_preset_btn.setEnabled(
            bool(names) and self._protocol is not None and not self._busy
        )

    def _update_header(self) -> None:
        """刷新顶部标题/路径/状态文本。"""
        protocol = self._protocol
        if protocol is None:
            self._title_label.setText("启动协议")
            self._path_label.setText("")
            self._path_label.setToolTip("")
            self._status_label.setText("未加载协议")
            return
        self._title_label.setText(protocol.name or "（未命名协议）")
        self._path_label.setText(self._path or "（未保存）")
        self._path_label.setToolTip(self._path_label.text())
        self._path_label.setToolTip(self._path or "")
        self._update_status()

    def _update_status(self) -> None:
        """按 busy/dirty/草稿 更新状态位文本。"""
        if self._protocol is None:
            text = "未加载协议"
        elif self._busy:
            text = self._busy_text or "运行中…"
        elif self._dirty:
            text = "未保存的修改"
        elif self._is_draft:
            text = "草稿（未保存）"
        else:
            text = "已保存"
        self._status_label.setText(text)

    def _apply_state(self) -> None:
        """按 has_protocol / busy 统一启用/禁用控件并切换空态页。"""
        has_protocol = self._protocol is not None
        busy = self._busy
        self._stack.setCurrentIndex(1 if has_protocol else 0)
        self._save_btn.setEnabled(has_protocol and not busy)
        self._start_btn.setEnabled(has_protocol and not busy)
        self._save_defaults_cb.setEnabled(has_protocol and not busy)
        self._mode_combo.setEnabled(has_protocol and not busy)
        self._sync_mode()
        self._stop_btn.setEnabled(True)
        # 运行中：参数/环境页整页禁用；启动序列页保持只读可滚动（列表留 Enabled，
        # 只禁编辑/拖拽/增删），这样 9 步也能滚着看（用户反馈 U4/U7）。
        self._seq_tab.setEnabled(has_protocol)
        self._params_tab.setEnabled(has_protocol and not busy)
        self._env_tab.setEnabled(has_protocol and not busy)
        for btn in (self._add_step_btn, self._add_exec_btn, self._add_write_btn,
                    self._up_btn, self._down_btn, self._delete_step_btn):
            btn.setEnabled(has_protocol and not busy)
        self._step_editor_scroll.setEnabled(has_protocol and not busy)
        self._step_placeholder.setEnabled(has_protocol and not busy)
        self._step_list.setDragEnabled(not busy)
        self._step_list.setAcceptDrops(not busy)
        self._step_list.setDropIndicatorShown(not busy)
        self._empty_add_btn.setEnabled(not busy)
        self._empty_new_btn.setEnabled(not busy)
        for edit in (self._proto_name_edit, self._proto_workspace_edit, self._proto_desc_edit):
            edit.setEnabled(has_protocol and not busy)
        self._add_var_btn.setEnabled(has_protocol and not busy)
        self._del_var_btn.setEnabled(
            has_protocol and not busy and bool(self._protocol and self._protocol.variables)
        )
        self._save_preset_btn.setEnabled(has_protocol and not busy)
        self._apply_preset_btn.setEnabled(
            has_protocol and not busy and self._preset_combo.count() > 0
        )
        self._update_status()

    # =====================================================================
    # 横幅 / dirty
    # =====================================================================
    def _set_banner(self, lines: Sequence[str]) -> None:
        """显示/隐藏问题横幅（warning/错误原文，wordWrap）。"""
        text = "\n".join(str(x) for x in lines if str(x).strip())
        self._banner.setText(text)
        self._banner.setToolTip(text)
        self._banner.setVisible(bool(text))

    def _set_error(self, lines: Sequence[str]) -> None:
        """显示/隐藏错误横幅（校验/保存失败；红色 required_mark）。"""
        text = "\n".join(str(x) for x in lines if str(x).strip())
        self._error_label.setText(text)
        self._error_label.setToolTip(text)
        self._error_label.setVisible(bool(text))

    def _set_dirty(self, flag: bool) -> None:
        """设置 dirty 并在变化时发 ``dirty_changed``。"""
        flag = bool(flag)
        if self._dirty == flag:
            return
        self._dirty = flag
        self.dirty_changed.emit(flag)
        self._update_status()

    # =====================================================================
    # 步骤列表
    # =====================================================================
    def _append_step_item(self, step: Step) -> QListWidgetItem:
        """为步骤创建列表项（只存 id 在 UserRole；勾选=enabled）并加入列表。"""
        item = QListWidgetItem(_item_text(step, self._step_states.get(step.id, "pending")))
        item.setData(Qt.ItemDataRole.UserRole, step.id)
        item.setFlags(
            item.flags()
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsDragEnabled
            # 不能给 item 加 ItemIsDropEnabled：Qt 6.12 的 InternalMove 在 OnItem 落点会
            # 「覆盖目标项」而不是插入（9 行拖成 8 行，用户实测）；去掉后落点只在行间。
        )
        item.setCheckState(Qt.CheckState.Checked if step.enabled else Qt.CheckState.Unchecked)
        self._step_list.addItem(item)
        self._step_items[step.id] = item
        return item

    def _refresh_step_item(self, step_id: str) -> None:
        """刷新某步骤列表项文本（状态前缀/名称/可选标记）；不触发 dirty。"""
        protocol = self._protocol
        item = self._step_items.get(step_id)
        if protocol is None or item is None:
            return
        step = protocol.step(step_id)
        if step is None:
            return
        self._updating_list = True
        try:
            item.setText(_item_text(step, self._step_states.get(step_id, "pending")))
        finally:
            self._updating_list = False

    def _sync_steps_from_list(self) -> None:
        """按列表行序重建 `protocol.steps`（幂等；id 集合不一致/重复时跳过中间态）。"""
        protocol = self._protocol
        if protocol is None or self._loading:
            return
        ids = [self._step_list.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(self._step_list.count())]
        if len(ids) != len(set(ids)):
            return
        by_id = {step.id: step for step in protocol.steps}
        if set(ids) != set(by_id):
            return
        if [step.id for step in protocol.steps] == ids:
            return
        protocol.steps = [by_id[step_id] for step_id in ids]
        self._set_dirty(True)
        self._update_step_state_label()

    def _on_rows_moved(self, *_args: Any) -> None:
        """`rowsMoved` 槽：模型 moveRow/拖放后重建步骤顺序。"""
        self._sync_steps_from_list()

    def _on_rows_dropped(self) -> None:
        """`_StepListWidget.dropEvent` 回调：拖放结束后重建步骤顺序。"""
        self._sync_steps_from_list()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        """列表项变化槽：勾选 state ↔ `step.enabled`（程序化更新期间忽略）。"""
        if self._loading or self._updating_list:
            return
        step_id = item.data(Qt.ItemDataRole.UserRole)
        if not step_id or self._protocol is None:
            return
        step = self._protocol.step(str(step_id))
        if step is None:
            return
        if self._busy:
            # 运行中列表只读：鼠标点到勾选框时把视觉状态拨回模型值（不写协议）。
            self._updating_list = True
            try:
                item.setCheckState(Qt.CheckState.Checked if step.enabled
                                   else Qt.CheckState.Unchecked)
            finally:
                self._updating_list = False
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        if step.enabled != enabled:
            step.enabled = enabled
            self._set_dirty(True)
            modes = self._mode_steps()
            if enabled and step in modes.values():
                for other in modes.values():
                    if other is not step:
                        self.set_step_enabled(other.id, False)
            self._sync_mode()

    def _on_current_row_changed(self, _row: int) -> None:
        """选中行变化槽：加载/隐藏步骤编辑器。"""
        self._load_step_editor(self.selected_step_id())

    def _move_selected(self, delta: int) -> None:
        """把当前选中步骤上移/下移 ``delta`` 行（-1/+1），并同步 protocol.steps。"""
        if self._busy or self._protocol is None:
            return
        row = self._step_list.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self._step_list.count():
            return
        item = self._step_list.takeItem(row)
        if item is None:
            return
        self._step_list.insertItem(target, item)
        self._step_list.setCurrentItem(item)
        self._sync_steps_from_list()

    def _on_move_up(self) -> None:
        """「上移」按钮槽。"""
        self._move_selected(-1)

    def _on_move_down(self) -> None:
        """「下移」按钮槽。"""
        self._move_selected(1)

    def _on_remove_selected_step(self) -> None:
        """「删除」按钮槽：删除当前选中步骤（模型 + 列表 + 状态）。"""
        if self._busy or self._protocol is None:
            return
        row = self._step_list.currentRow()
        if row < 0:
            return
        item = self._step_list.takeItem(row)
        if item is None:
            return
        step_id = item.data(Qt.ItemDataRole.UserRole)
        if step_id:
            self._protocol.steps = [s for s in self._protocol.steps if s.id != step_id]
            # 预设的 steps 是 step id 集合；删步后不同步清理会让保存校验报「未知 step」
            for preset in self._protocol.presets:
                preset.steps.pop(str(step_id), None)
            self._step_items.pop(str(step_id), None)
            self._step_states.pop(str(step_id), None)
            self._sync_mode()
            self._step_messages.pop(str(step_id), None)
        if self._step_list.count():
            self._step_list.setCurrentRow(min(row, self._step_list.count() - 1))
        else:
            self._editor_stack.setCurrentIndex(0)
            self._update_step_state_label()
        self._set_dirty(True)

    def _unique_step_id(self, base: str) -> str:
        """在现有步骤 id 中唯一化（base、base-2、base-3 …）。"""
        existing = {s.id for s in self._protocol.steps} if self._protocol is not None else set()
        if base not in existing:
            return base
        index = 2
        while f"{base}-{index}" in existing:
            index += 1
        return f"{base}-{index}"

    def _make_draft(self) -> Protocol:
        """新建草稿协议（name=工作区名；setups=发行版 + 存在的工作区 setup 模板）。"""
        base = Path(self._workspace) if self._workspace else Path.cwd()
        rel = self._default_workspace_rel or "."
        setups: list[str] = list(detect_distro_setups())
        ws_root = base if rel in ("", ".") else base / rel
        if workspace_setup_path(str(ws_root)):
            setups.append("${workspace_root}/install/setup.bash")
        environment = EnvironmentSpec(setups=(setups if setups else None), vars={})
        return Protocol(
            path=str((base / PROTOCOL_FILENAME).resolve()),
            name=base.name or "fast-ros2-launch",
            workspace=rel,
            environment=environment,
        )

    # =====================================================================
    # 步骤编辑器
    # =====================================================================
    def _current_step(self) -> Optional[Step]:
        """当前选中步骤对象；无选中/无协议返回 None。"""
        step_id = self.selected_step_id()
        if step_id is None or self._protocol is None:
            return None
        return self._protocol.step(step_id)

    def _load_step_editor(self, step_id: Optional[str]) -> None:
        """把某步骤的字段填进编辑器（无选中则显示占位）。"""
        step = None
        if step_id is not None and self._protocol is not None:
            step = self._protocol.step(step_id)
        if step is None:
            self._editor_stack.setCurrentIndex(0)
            self._step_state_label.setText("")
            self._step_errors.clear()
            self._clear_step_errors_ui()
            return
        prev_loading = self._loading
        self._loading = True
        try:
            self._step_errors.clear()
            self._clear_step_errors_ui()
            self._step_name_edit.setText(step.name)
            self._step_settle_edit.setText(_number_text(step.settle_seconds))
            self._step_optional_cb.setChecked(bool(step.optional))
            self._step_cwd_edit.setText(step.cwd)
            ready = step.ready
            if ready is None:
                self._step_ready_kind.setCurrentText("无")
                self._step_ready_name_edit.setText("")
                self._step_ready_timeout.setValue(30.0)
                self._step_ready_interval.setValue(1.0)
            else:
                self._step_ready_kind.setCurrentText(
                    ready.kind if ready.kind in ("topic", "service", "node") else "无"
                )
                self._step_ready_name_edit.setText(ready.name)
                self._step_ready_timeout.setValue(float(ready.timeout_seconds))
                self._step_ready_interval.setValue(float(ready.interval_seconds))
            self._sync_ready_controls()
            self._step_ready_label.setText(_ready_summary(step))
            self._step_kind_label.setText(_target_summary(step))
            kind = step.kind
            self._step_args_box.setVisible(kind == "launch")
            self._step_run_box.setVisible(kind == "run")
            self._step_exec_box.setVisible(kind == "exec")
            self._step_write_box.setVisible(kind == "write")
            if kind == "launch":
                self._step_args_table.set_rows(step.args if isinstance(step.args, dict) else {})
            elif kind == "run":
                run_args = step.args if isinstance(step.args, list) else []
                self._step_positional_edit.setText(
                    shlex.join([_scalar_text(item) for item in run_args])
                )
                self._step_ros_args_table.set_rows(step.ros_args or {})
            elif kind == "exec":
                self._step_exec_argv_edit.setText(
                    shlex.join([_scalar_text(item) for item in (step.argv or [])])
                )
            elif kind == "write":
                self._step_write_path_edit.setText(step.path)
                self._step_write_content_edit.setPlainText(step.content)
        finally:
            self._loading = prev_loading
        self._editor_stack.setCurrentIndex(1)
        self._update_step_state_label()

    def _clear_step_errors_ui(self) -> None:
        """清空步骤字段错误：隐藏错误标签 + 去掉输入框 error 属性。"""
        for widget in (self._step_settle_edit, self._step_exec_argv_edit,
                       self._step_positional_edit, self._step_write_path_edit):
            _set_widget_error(widget, False)
        self._step_error_label.setText("")
        self._step_error_label.setVisible(False)

    def _set_step_error(self, field: str, message: str) -> None:
        """记录字段级错误（settle/argv/positional）并显示在步骤编辑器里。"""
        self._step_errors[field] = message
        widget = {
            "settle": self._step_settle_edit,
            "argv": self._step_exec_argv_edit,
            "positional": self._step_positional_edit,
        }.get(field)
        if widget is not None:
            _set_widget_error(widget, True)
        self._step_error_label.setText("\n".join(self._step_errors.values()))
        self._step_error_label.setVisible(True)

    def _clear_step_error(self, field: str) -> None:
        """清除某字段级错误；无剩余错误时隐藏错误标签。"""
        if self._step_errors.pop(field, None) is not None:
            widget = {
                "settle": self._step_settle_edit,
                "argv": self._step_exec_argv_edit,
                "positional": self._step_positional_edit,
            }.get(field)
            if widget is not None:
                _set_widget_error(widget, False)
        text = "\n".join(self._step_errors.values())
        self._step_error_label.setText(text)
        self._step_error_label.setVisible(bool(text))

    def _update_step_state_label(self) -> None:
        """刷新选中步的状态行（状态 + 消息）。"""
        step_id = self.selected_step_id()
        if step_id is None:
            self._step_state_label.setText("")
            return
        state = self._step_states.get(step_id, "pending")
        message = self._step_messages.get(step_id, "")
        text = f"步骤状态：{state}"
        if message:
            text += f" · {message}"
        self._step_state_label.setText(text)

    def _flush_editors(self) -> None:
        """把当前步骤编辑器的文本同步回模型（幂等；值没变不会置 dirty）。"""
        step = self._current_step()
        if step is None:
            return
        self._on_step_name_changed(self._step_name_edit.text())
        self._on_settle_changed(self._step_settle_edit.text())
        self._on_step_optional_toggled(self._step_optional_cb.isChecked())
        self._on_step_cwd_changed(self._step_cwd_edit.text())
        self._on_ready_changed()
        if step.kind == "exec":
            self._on_exec_argv_changed(self._step_exec_argv_edit.text())
        elif step.kind == "run":
            self._on_run_positional_changed(self._step_positional_edit.text())
            self._on_run_ros_args_changed()
        elif step.kind == "launch":
            self._on_launch_args_changed()
        elif step.kind == "write":
            self._on_write_path_changed(self._step_write_path_edit.text())
            self._on_write_content_changed()

    # ---------------------------------------------------------------------
    # 步骤字段槽（全部绑定方法）
    # ---------------------------------------------------------------------
    def _on_step_name_changed(self, text: str) -> None:
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        name = text.strip()
        if step.name != name:
            step.name = name
            self._refresh_step_item(step.id)
            self._set_dirty(True)

    def _on_settle_changed(self, text: str) -> None:
        """等待秒数：非数字或不在 0–600（秒）→ 拒绝写入模型并显示错误。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        raw = text.strip()
        try:
            value = float(raw)
        except ValueError:
            self._set_step_error("settle", f"settle_seconds 必须是数字（0–600 秒），收到 {raw!r}")
            return
        if not (0.0 <= value <= 600.0):
            self._set_step_error("settle", f"settle_seconds 必须在 0–600 秒之间，收到 {raw!r}")
            return
        self._clear_step_error("settle")
        if step.settle_seconds != value:
            step.settle_seconds = value
            self._set_dirty(True)

    def _on_step_optional_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        if step.optional != checked:
            step.optional = checked
            self._refresh_step_item(step.id)
            self._set_dirty(True)

    def _sync_ready_controls(self) -> None:
        """按就绪检查类型启用/禁用名称/超时/间隔控件。"""
        enabled = self._step_ready_kind.currentText() != "无"
        self._step_ready_name_edit.setEnabled(enabled)
        self._step_ready_timeout.setEnabled(enabled)
        self._step_ready_interval.setEnabled(enabled)

    def _on_ready_changed(self, *_args: Any) -> None:
        """就绪检查控件变化：写回 Step.ready（类型=无则清空）并刷新摘要。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        kind = self._step_ready_kind.currentText()
        if kind == "无":
            if step.ready is not None:
                step.ready = None
                self._set_dirty(True)
        else:
            name = self._step_ready_name_edit.text().strip()
            timeout = float(self._step_ready_timeout.value())
            interval = float(self._step_ready_interval.value())
            old = step.ready
            if (old is None or old.kind != kind or old.name != name
                    or old.timeout_seconds != timeout or old.interval_seconds != interval):
                step.ready = ReadySpec(kind=kind, name=name, timeout_seconds=timeout,
                                       interval_seconds=interval)
                self._set_dirty(True)
        self._sync_ready_controls()
        self._step_ready_label.setText(_ready_summary(step))

    def _on_step_cwd_changed(self, text: str) -> None:
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        cwd = text.strip()
        if step.cwd != cwd:
            step.cwd = cwd
            self._set_dirty(True)

    def _on_exec_argv_changed(self, text: str) -> None:
        """exec argv：一行按 shlex 拆分；引号未配对 → 错误并保留旧模型值。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None or step.kind != "exec":
            return
        try:
            tokens = shlex.split(text)
        except ValueError as exc:
            self._set_step_error("argv", f"argv 引号未配对或格式错误（{exc}）")
            return
        self._clear_step_error("argv")
        if list(step.argv or []) != tokens:
            step.argv = tokens
            self._set_dirty(True)

    def _on_run_positional_changed(self, text: str) -> None:
        """run 位置参数：一行按 shlex 拆分；空串 → 空列表。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None or step.kind != "run":
            return
        try:
            tokens = shlex.split(text)
        except ValueError as exc:
            self._set_step_error("positional", f"位置参数引号未配对或格式错误（{exc}）")
            return
        self._clear_step_error("positional")
        current = step.args if isinstance(step.args, list) else []
        if current != tokens:
            step.args = tokens
            self._set_dirty(True)

    def _on_write_path_changed(self, text: str) -> None:
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        path = text.strip()
        if step.path != path:
            step.path = path
            self._set_dirty(True)

    def _on_write_content_changed(self) -> None:
        if self._loading:
            return
        step = self._current_step()
        if step is None:
            return
        content = self._step_write_content_edit.toPlainText()
        if step.content != content:
            step.content = content
            self._set_dirty(True)

    def _on_launch_args_changed(self) -> None:
        """launch args 键值表变化槽（表值字符串 → `step.args`）。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None or step.kind != "launch":
            return
        values = self._step_args_table.values()
        if step.args != values:
            step.args = values
            self._set_dirty(True)

    def _on_run_ros_args_changed(self) -> None:
        """run ros_args 键值表变化槽（表值字符串 → `step.ros_args`）。"""
        if self._loading:
            return
        step = self._current_step()
        if step is None or step.kind != "run":
            return
        values = self._step_ros_args_table.values()
        if step.ros_args != values:
            step.ros_args = values
            self._set_dirty(True)

    # =====================================================================
    # 变量 / 预设 / 环境槽（全部绑定方法）
    # =====================================================================
    def _on_var_text_changed(self, _text: str) -> None:
        self._on_var_changed()

    def _on_var_combo_changed(self, _index: int) -> None:
        self._on_var_changed()

    def _on_var_toggled(self, _checked: bool) -> None:
        self._on_var_changed()

    def _on_var_changed(self) -> None:
        """变量控件被用户改动：同步「自动」可用性并置 dirty（值本身在 values() 现读）。"""
        if self._loading:
            return
        sender = self.sender()
        if sender is None:
            return
        for row in self._var_rows.values():
            if sender is row.auto_cb:
                row.sync_enabled()
                self._set_dirty(True)
                return
            if sender is row.edit or sender is row.combo or sender is row.check:
                self._set_dirty(True)
                return

    def _on_protocol_meta_changed(self, *_args: Any) -> None:
        """协议属性（名称/workspace/说明）编辑：写回 Protocol 并置 dirty。"""
        if self._loading or self._protocol is None:
            return
        protocol = self._protocol
        sender = self.sender()
        changed = False
        if sender is self._proto_name_edit:
            name = self._proto_name_edit.text().strip()
            if protocol.name != name:
                protocol.name = name
                changed = True
        elif sender is self._proto_workspace_edit:
            workspace = self._proto_workspace_edit.text().strip() or "."
            if protocol.workspace != workspace:
                protocol.workspace = workspace
                changed = True
        elif sender is self._proto_desc_edit:
            description = self._proto_desc_edit.text()
            if protocol.description != description:
                protocol.description = description
                changed = True
        if changed:
            self._update_header()
            self._set_dirty(True)

    def _on_env_table_changed(self) -> None:
        """environment.vars 键值表变化槽。"""
        if self._loading or self._protocol is None:
            return
        values = self._env_table.values()
        if self._protocol.environment.vars != values:
            self._protocol.environment.vars = values
            self._set_dirty(True)

    def _on_setups_changed(self) -> None:
        """setups 多行文本变化槽：空 → None（自动回退）；非空 → 显式列表。"""
        if self._loading or self._protocol is None:
            return
        new = self._setups_from_text()
        if self._protocol.environment.setups != new:
            self._protocol.environment.setups = new
            self._set_dirty(True)

    def _on_setups_empty_toggled(self, checked: bool) -> None:
        """「显式不 source」勾选槽：勾选 → ``[]``；取消 → 按文本（空则回退 None）。"""
        if self._loading:
            return
        self._setups_edit.setEnabled(not checked)
        if self._protocol is None:
            return
        new = [] if checked else self._setups_from_text()
        if self._protocol.environment.setups != new:
            self._protocol.environment.setups = new
            self._set_dirty(True)

    def _setups_from_text(self) -> Optional[list[str]]:
        """把 setups 文本框解析成列表（空 → None 表示自动回退）。"""
        lines = [line.strip() for line in self._setups_edit.toPlainText().splitlines() if line.strip()]
        return lines if lines else None

    def _apply_current_values_as_defaults(self) -> None:
        """把界面当前变量值写回 ``default``（auto 勾选 → None；手填 → 原生标量）。

        失败（`value_to_default_json` 抛错）时可能已写入部分 default——调用方负责回滚快照。
        """
        updates: dict[str, Any] = {}
        for name, row in self._var_rows.items():
            if row.is_auto_checked():
                updates[name] = None
                continue
            raw = row.value()
            if raw is None:
                updates[name] = None
                continue
            updates[name] = value_to_default_json(row.var, raw)
        for name, value in updates.items():
            self._var_rows[name].var.default = value

    def _on_apply_preset_clicked(self) -> None:
        """「应用」预设按钮槽：校验并应用当前下拉选中的预设（不写盘）。"""
        if self._busy or self._protocol is None:
            return
        name = self._preset_combo.currentText().strip()
        preset = next((p for p in self._protocol.presets if p.name == name), None)
        if preset is None:
            self._set_error(["请先在下拉框中选择一个预设。"])
            return
        self._apply_preset(preset)

    def _apply_preset(self, preset: Preset) -> bool:
        """校验并应用一个预设（变量值 + 步骤启用开关）。合法返回 True，否则显示错误并返回 False。

        校验先行（全部合法才改控件）：未知变量/步骤、非原生类型、越界、非 bool 开关 → 拒绝。
        """
        protocol = self._protocol
        if protocol is None:
            return False
        errors: list[str] = []
        values_to_apply: dict[str, Any] = {}
        for name, value in (preset.values or {}).items():
            var = protocol.variable(name)
            if var is None:
                errors.append(f"预设「{preset.name}」引用了未知变量：{name}")
                continue
            problem = _validate_raw_value(var, value)
            if problem:
                errors.append(f"预设「{preset.name}」中变量 {name}：{problem}")
                continue
            values_to_apply[name] = value
        steps_to_apply: dict[str, bool] = {}
        for step_id, enabled in (preset.steps or {}).items():
            step = protocol.step(step_id)
            if step is None:
                errors.append(f"预设「{preset.name}」引用了未知步骤：{step_id}")
                continue
            if not isinstance(enabled, bool):
                errors.append(f"预设「{preset.name}」中步骤 {step_id} 的开关必须是 true/false")
                continue
            steps_to_apply[step_id] = enabled
        if errors:
            self._set_error(errors)
            return False
        prev_loading = self._loading
        self._loading = True
        try:
            for name, value in values_to_apply.items():
                self._var_rows[name].set_value(value)
            for step_id, enabled in steps_to_apply.items():
                step = protocol.step(step_id)
                item = self._step_items.get(step_id)
                if step is not None:
                    step.enabled = enabled
                if item is not None:
                    item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
        finally:
            self._loading = prev_loading
        self._set_error([])
        self._set_dirty(True)
        self._sync_mode()
        self.message.emit(f"已应用预设：{preset.name}")
        return True

    def _on_save_preset_clicked(self) -> None:
        """「保存为预设」按钮槽：弹 QInputDialog 取名，写进 protocol.presets。"""
        if self._busy or self._protocol is None:
            return
        name, ok = QInputDialog.getText(self, "保存为预设", "预设名称：")
        if not ok:
            return
        self._save_preset_as(name)

    def _save_preset_as(self, name: str) -> bool:
        """把当前变量值与步骤启用开关保存为预设（同名覆盖）；返回是否成功。

        值先按声明类型转成 JSON 原生标量（`value_to_default_json`）并做范围/choices 校验；
        仍为自动的变量不写入 values（应用该预设时保持自动）。
        """
        protocol = self._protocol
        if protocol is None:
            return False
        preset_name = (name or "").strip()
        if not preset_name:
            self._set_error(["预设名称不能为空。"])
            return False
        errors: list[str] = []
        values: dict[str, Any] = {}
        for var_name, row in self._var_rows.items():
            raw = row.value()
            if raw is None:
                continue
            try:
                native = value_to_default_json(row.var, raw)
            except (ProtocolError, ValueError, TypeError) as exc:
                errors.append(f"变量 {var_name} 无法写入预设：{exc}")
                continue
            problem = _validate_raw_value(row.var, native)
            if problem:
                errors.append(f"变量 {var_name}：{problem}")
                continue
            values[var_name] = native
        if errors:
            self._set_error(errors)
            return False
        step_flags = {step.id: bool(step.enabled) for step in protocol.steps}
        existing = next((p for p in protocol.presets if p.name == preset_name), None)
        if existing is not None:
            existing.values = values
            existing.steps = step_flags
        else:
            protocol.presets.append(Preset(name=preset_name, values=values, steps=step_flags))
        prev_loading = self._loading
        self._loading = True
        try:
            self._rebuild_presets()
            index = self._preset_combo.findText(preset_name)
            if index >= 0:
                self._preset_combo.setCurrentIndex(index)
        finally:
            self._loading = prev_loading
        self._set_error([])
        self._set_dirty(True)
        self.message.emit(f"已保存预设：{preset_name}")
        return True

    # =====================================================================
    # 按钮槽 / 滚轮防护
    # =====================================================================
    def _on_save_clicked(self) -> None:
        """「保存协议」按钮槽。"""
        self.save()

    def _on_start_clicked(self) -> None:
        """「▶ 启动全部」按钮槽：只发信号（宿主负责 prepare_start + 建会话）。"""
        if self._busy or self._protocol is None:
            return
        self.start_requested.emit()

    def _on_stop_clicked(self) -> None:
        """「■ 停止」按钮槽。"""
        self.stop_requested.emit()

    def _on_add_clicked(self) -> None:
        """「＋ 加入当前启动对象」按钮槽（两个入口共用）。"""
        if self._busy:
            return
        self.add_current_requested.emit()

    def eventFilter(self, obj, event):  # noqa: N802 —— Qt 命名
        """未聚焦时吞掉滚轮事件（滚长表单时鼠标经过组合框/复选框不许静默改值，见 GUI 约定）。"""
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            return True
        return super().eventFilter(obj, event)
