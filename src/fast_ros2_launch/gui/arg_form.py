"""参数表单（P0 F4 核心差异化）：按 launch 参数类型生成控件。

控件映射（参数格式化约定 + 设计规范）：
- bool → QCheckBox（开关）
- enum（有 choices）→ QComboBox
- int → QSpinBox
- float → QDoubleSpinBox
- yaml（列表/字典）→ QLineEdit（原始输入，argv 模式原样直传）
- str/any/dynamic → QLineEdit（预填默认值）
必填参数（required）标红「*」；留空/与默认值相同 → 不传（launch 用默认）。
提供「切换自由输入 raw key:=value」——P0 §10 开放问题 4，默认表单优先。
"""
from __future__ import annotations

from typing import Dict, List, Optional

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.launch_args import LaunchArg


def _decimal_places(text: str) -> int:
    """浮点文本的小数位数（无小数点 → 0；科学计数法按尾数算）。"""
    core = text.strip().split("e")[0].split("E")[0]
    return len(core.split(".", 1)[1]) if "." in core else 0


class ArgForm(QWidget):
    """launch 参数表单：生成控件、收集值、必填校验。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("argForm")
        self._saved_args: list = []    # 进入 raw 模式前的参数备份
        self.last_error: Optional[str] = None   # 最近一次 collect 的参数格式错误（供 UI 提示）
        self._raw_edit = None          # 自由输入控件；被 removeRow 后必须置 None（曾致 collect 读已析构对象崩溃）
        self._args: List[LaunchArg] = []
        self._widgets: Dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 14, 18, 14)   # 左边距加大，避免贴中间页边沿
        root.setSpacing(6)

        # 头：标题 + raw 切换
        self._head = QHBoxLayout()
        self._title = QLabel("未选择 launch")
        self._title.setObjectName("formTitle")
        self._title.setWordWrap(True)
        self._title.setStyleSheet("font-weight: 600; font-size: 14px;")
        self._raw_btn = QPushButton("自由输入 key:=value")
        self._raw_btn.setObjectName("plain")
        self._raw_btn.setProperty("variant", "plain")
        self._raw_btn.setCheckable(True)
        self._raw_btn.clicked.connect(self._toggle_raw)
        self._head.addWidget(self._title, 1)
        self._head.addWidget(self._raw_btn)
        root.addLayout(self._head)

        # 必填提示 + 空状态占位
        self._hint = QLabel("")
        self._hint.setObjectName("form_hint")      # 颜色由主题 QSS 给（禁内联硬编码色）
        self._hint.setWordWrap(True)
        root.addWidget(self._hint)
        self._empty = QLabel("◌  从左侧选择 launch 文件，\n参数表单会在此展开")
        self._empty.setObjectName("emptyState")     # 颜色/字号由主题 QSS 给
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self._empty, 1)

        # 滚动区承载表单
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._body = QWidget()
        self._form = QFormLayout(self._body)
        self._form.setContentsMargins(0, 8, 8, 8)
        self._form.setHorizontalSpacing(10)
        self._form.setVerticalSpacing(8)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._scroll.setWidget(self._body)
        root.addWidget(self._scroll, 1)

        # 底部：启动按钮
        self._launch_btn = QPushButton("启动")
        self._launch_btn.setObjectName("filled")
        self._launch_btn.setProperty("variant", "filled")
        self._launch_btn.setMinimumHeight(30)
        self._launch_btn.clicked.connect(self._handle_launch)
        root.addWidget(self._launch_btn)

        self._on_launch_clicked: Optional[callable] = None

    # ------------------------------------------------------------ 回调
    def _handle_launch(self) -> None:
        if self._on_launch_clicked is not None:
            self._on_launch_clicked()

    # ------------------------------------------------------------ 设置
    def clear_selection(self) -> None:
        """未选择任何启动对象：显示占位、禁用启动。"""
        while self._form.rowCount():
            self._form.removeRow(0)
        self._widgets.clear()
        self._args = []
        self._title.setText("未选择 launch")
        self._raw_btn.setChecked(False)
        self._raw_btn.setText("自由输入 key:=value")
        self._saved_args = []
        self.last_error = None
        self._raw_edit = None
        self._hint.setText("")
        self._empty.setVisible(True)
        self._scroll.setVisible(False)
        self._launch_btn.setEnabled(False)

    def set_args(self, args: List[LaunchArg], title: str = "", *,
                 launchable: bool = True) -> None:
        """已选中一个启动对象（launch 或可执行）。

        - 无论是否有声明参数，都隐藏「未选择」占位（避免与标题矛盾）。
        - 零参数 launch 仍可启动（launchable=True）；按钮启用与否由 launchable 决定。
        """
        while self._form.rowCount():
            self._form.removeRow(0)
        self._widgets.clear()
        self._args = list(args)
        self._title.setText(title or "参数")
        self._raw_btn.setChecked(False)
        self._raw_btn.setText("自由输入 key:=value")
        self._saved_args = []
        self.last_error = None
        self._raw_edit = None
        has_args = bool(args)
        self._empty.setVisible(False)          # 已选中 → 永不显示「未选择」占位
        self._scroll.setVisible(has_args)
        self._launch_btn.setEnabled(launchable)

        if not args:
            self._hint.setText("该 launch 未声明参数：可直接启动（用默认值），或改用自由输入。")
        else:
            required = [a.name for a in args if a.required]
            extra = f" · 必填：{', '.join(required)}" if required else ""
            self._hint.setText(f"共 {len(args)} 个参数（留空=用 launch 默认）{extra}")

        for a in args:
            w = self._make_widget(a)
            if a.required:
                label = QLabel(f"* {a.name}")
                label.setObjectName("required_mark")   # 红色由主题 QSS 给
            else:
                label = QLabel(a.name)
            label.setToolTip(a.description or a.name)
            label.setMinimumWidth(110)
            self._form.addRow(label, w)
            self._widgets[a.name] = w

    def _make_widget(self, a: LaunchArg) -> QWidget:
        # 默认值字符串（去引号，仅展示用）
        default = (a.default_raw or "").strip("'\"") if a.default_raw else ""
        t = a.inferred_type
        if t == "bool":
            w = QCheckBox()
            w.setChecked(default.lower() in ("true", "1", "yes"))
        elif t == "enum" and a.choices:
            w = QComboBox()
            w.setEditable(True)           # 允许输入 choices 之外的值
            choices = [str(c) for c in a.choices]      # choices 可能是 int/bool（addItems 要 str）
            w.addItems(choices)
            if default and default in choices:
                w.setCurrentText(default)
            elif a.required and not default:
                w.setCurrentIndex(-1)     # 必填且无默认：不自动选首项（否则被当成已填，M8）
            elif a.default_is_dynamic:
                w.setCurrentIndex(-1)     # 动态默认：不把占位文本当真值预填（M7）
            elif default:
                w.setCurrentText(default)
        elif t == "int":
            # QSpinBox 只有 int32：超出范围/非数字的默认值若塞进去会被静默 clamp，
            # 于是"用户没改"也会传出被改写的值 → 这种情况改用文本框（保留原值）
            iv: Optional[int] = None
            if default:
                try:
                    iv = int(float(default))
                except (ValueError, OverflowError):
                    iv = None
            if iv is None and default:
                w = QLineEdit(default)
                w.setPlaceholderText(default)
            elif iv is not None and not (-2**31 <= iv <= 2**31 - 1):
                w = QLineEdit(default)
                w.setPlaceholderText(f"超出输入框范围，原样保留：{default}")
            else:
                w = QSpinBox()
                w.setRange(-2**31, 2**31 - 1)
                if iv is not None:
                    w.setValue(iv)
        elif t == "float":
            # QDoubleSpinBox 固定 6 位小数 + ±1e9：精度更高/更大的默认值会被舍入，
            # 同样会被误判成"改过"并传出错误值 → 这种情况改用文本框
            fv: Optional[float] = None
            if default:
                try:
                    fv = float(default)
                except (ValueError, OverflowError):
                    fv = None
            too_precise = (_decimal_places(default) > 6 or "e" in default.lower()
                           or default.lower().strip("+-") == "nan")
            if default and (fv is None or abs(fv) > 1e9 or too_precise):
                w = QLineEdit(default)
                w.setPlaceholderText(default)
            else:
                w = QDoubleSpinBox()
                w.setRange(-1e9, 1e9)
                w.setDecimals(6)
                if fv is not None:
                    w.setValue(fv)
        else:  # yaml / str / any
            w = QLineEdit(default if not a.default_is_dynamic else "")
            w.setPlaceholderText(a.default_raw or ("必填" if a.required else ""))
            if a.default_is_dynamic:
                w.setToolTip(f"动态默认：{a.default_raw}。留空=launch 运行时求值")
        # 屏蔽"未聚焦时的滚轮"：滚动长表单时鼠标经过数值框会静默改值（UX 实测）
        if isinstance(w, (QSpinBox, QDoubleSpinBox, QComboBox, QCheckBox)):
            w.installEventFilter(self)
        return w

    def eventFilter(self, obj, event):          # noqa: N802
        """未聚焦时吞掉滚轮事件（防止滚页面把参数滚改）。"""
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            return True
        return super().eventFilter(obj, event)

    def _apply_raw_values(self, vals: dict) -> None:
        """把自由输入解析出的值写回表单控件（退出 raw 模式时用，避免被默认值覆盖）。"""
        for name, value in vals.items():
            w = self._widgets.get(name)
            if w is None:
                continue
            text = str(value).strip()
            try:
                if isinstance(w, QCheckBox):
                    w.setChecked(text.lower() in ("true", "1", "yes", "on"))
                elif isinstance(w, QComboBox):
                    idx = w.findText(text)
                    if idx >= 0:
                        w.setCurrentIndex(idx)
                    elif w.isEditable():
                        w.setCurrentText(text)
                elif isinstance(w, QSpinBox):
                    w.setValue(int(float(text)))
                elif isinstance(w, QDoubleSpinBox):
                    w.setValue(float(text))
                elif isinstance(w, QLineEdit):
                    w.setText(text)
            except (ValueError, OverflowError, RuntimeError):
                continue        # 类型不兼容：保留默认值，用户可继续用自由输入

    # ------------------------------------------------------------ 取值
    def collect(self) -> Dict[str, str]:
        """收集当前参数值 → {name: value}。

        - 表单模式：跳过与默认值相同/未填写的项（launch 用默认）。
        - raw 模式：解析自由输入文本（shlex 分词，key:=value）。
        """
        self.last_error = None
        # 模式以按钮状态为准；控件可能已被 removeRow 删除 → 用 try 兜底
        raw_edit = self._raw_edit if (self._raw_btn.isChecked() and self._raw_edit is not None) else None
        if raw_edit is not None:
            return self._collect_raw(raw_edit.text())
        out: Dict[str, str] = {}
        for a in self._args:
            w = self._widgets.get(a.name)
            if w is None:
                continue
            try:
                value = self._widget_value(w)
            except RuntimeError:           # 控件已析构（防御）
                continue
            if not value:
                continue          # 留空 = 用 launch 默认（与界面提示一致）；空必填由 missing_required 拦
            # 等于默认值 → 不传（launch 用默认，等价语义）
            if a.default_raw is not None and a.default_is_dynamic is False:
                default_text = a.default_raw.strip("'\"")
                # bool 的默认值可能写成 Python 风格 True/False，比较需忽略大小写
                same = value.lower() == default_text.lower() if a.inferred_type == "bool" else value == default_text
                if same:
                    continue
            out[a.name] = value
        return out

    def _collect_raw(self, text: str) -> Dict[str, str]:
        """解析自由输入 `key:=value ...`。

        用 `shlex.split` 分词（允许引号包住带空格的值）。**引号未配对会抛
        ValueError**——这里必须捕获并写进 `last_error`，否则异常会从按钮槽
        冒到 PyQt6 → 进程 abort（v1.0.0 实测）。解析失败时返回已解析的前缀，
        由调用方根据 `last_error` 拒绝启动。
        """
        import shlex
        out: Dict[str, str] = {}
        try:
            tokens = shlex.split(text)
        except ValueError as e:
            self.last_error = f"自由输入引号未配对或格式错误（{e}）"
            return out
        for tok in tokens:
            k, sep, v = tok.partition(":=")
            if not sep or not k.strip():
                self.last_error = f"参数需写成 key:=value：{tok}"
                break
            out[k.strip()] = v
        return out

    def missing_required(self) -> List[str]:
        """返回「必填但没填」的参数名列表（launch 要求必填却留空）。

        判定：`LaunchArg.required` 为真，且控件取值为空（文本/下拉空串）。
        布尔/数值控件恒有值，不会出现在列表里。
        """
        if self._raw_btn.isChecked():
            values = self.collect()
            return [a.name for a in self._saved_args if a.required and not values.get(a.name)]
        missing: List[str] = []
        for a in self._args:
            if not a.required:
                continue
            w = self._widgets.get(a.name)
            if w is None:
                continue
            try:
                value = self._widget_value(w)
            except RuntimeError:
                continue
            if value is None or value == "":
                missing.append(a.name)
        return missing

    def _widget_value(self, w: QWidget) -> Optional[str]:
        if isinstance(w, QCheckBox):
            return "true" if w.isChecked() else "false"
        if isinstance(w, QComboBox):
            text = w.currentText().strip()
            return text if text else None
        if isinstance(w, (QSpinBox, QDoubleSpinBox)):
            return str(w.value())
        if isinstance(w, QLineEdit):
            text = w.text().strip()
            return text if text else None
        return None

    # ------------------------------------------------------------ raw 切换
    def _toggle_raw(self, checked: bool) -> None:
        """切换到自由输入 key:=value（P0 §10 开放问题 4：默认表单优先，可切换）。"""
        if checked:
            self._raw_btn.setChecked(True)   # 直接调用槽时也保持状态一致（collect 依赖 isChecked）
            self._raw_btn.setText("切回参数表单")
            # 当前表单值 → raw 文本。
            # 这里回填的是"供用户再编辑、之后用 shlex.split 解析"的文本，必须按
            # **shell 语义**加引号（format_launch_value）——用 argv 语义会导致
            # 带空格的值被截断（如 hello world → 只留 hello，v1.0.0 实测）。
            from fast_ros2_launch.core.launch_args import format_launch_value
            pairs = [f"{k}:={format_launch_value(v)}" for k, v in self.collect().items()]
            self._scroll.setVisible(True)   # 零参数 launch 时滚动区是隐藏的，必须显式打开
            self._raw_edit = QLineEdit("  ".join(pairs))
            self._raw_edit.setPlaceholderText("key:=value  key2:=value2  （空格分隔）")
            # 替换表单内容：清空 + 单行
            while self._form.rowCount():
                self._form.removeRow(0)
            self._widgets.clear()          # 控件已被删，字典必须同步清空（否则 collect 访问已析构对象）
            self._saved_args = list(self._args)   # 备份：退出 raw 模式要恢复原表单
            self._args = []                # raw 模式下参数由文本决定
            self._raw_label = QLabel("原始参数")
            self._form.addRow(self._raw_label, self._raw_edit)
            self._hint.setText("自由输入模式：key:=value；值里有空格请用引号包住（如 world:='my map.sdf'）。")
        else:
            self._raw_btn.setText("自由输入 key:=value")
            # 退出 raw：先解析 raw 文本里的当前值（用户可能改过），恢复表单后**回填**
            # 这些值。只恢复 LaunchArg 定义（默认值）会把用户改过的值静默重置（v1.0.0 实测）。
            self.last_error = None
            vals: dict = {}
            if self._raw_edit is not None:
                try:
                    vals = self._collect_raw(self._raw_edit.text())
                except RuntimeError:
                    vals = {}
            saved = list(getattr(self, "_saved_args", [])) or list(self._args)
            extra = set(vals) - {a.name for a in saved}
            if self.last_error or extra:
                self._raw_btn.setChecked(True)
                self._raw_btn.setText("切回参数表单")
                self._hint.setText(self.last_error or "表单无这些字段，已保留自由输入：" + ", ".join(sorted(extra)))
                return
            self.set_args(saved, self._title.text())
            if vals and not self.last_error:
                self._apply_raw_values(vals)

    def set_launch_handler(self, cb: callable) -> None:
        """绑定「启动」点击回调（由 MainWindow 注入）。"""
        self._on_launch_clicked = cb