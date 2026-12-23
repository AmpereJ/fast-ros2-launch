"""协议编辑专用控件、字段校验与显示格式。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.protocol import (
    AutoSpec,
    Step,
    Variable,
)


# ---------------------------------------------------------------------------
# 纯函数小工具（便于单测；不依赖 widget）
# ---------------------------------------------------------------------------
def _scalar_text(value: Any) -> str:
    """把 args/ros_args/变量默认值里的 JSON 标量转成编辑框文本。

    bool → ``"true"/"false"``（PROTOCOL §4 的边界字符串化规则）；float 用 ``repr``
    保留最短可往返表示；None → 空串。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _number_text(value: Any) -> str:
    """秒数等数值的显示文本：float 且是整数时去掉 ``.0``（6.0 → "6"）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _json_equal(a: Any, b: Any) -> bool:
    """JSON 值比较：bool 与 int 不相等（Python 里 ``True == 1``，JSON 里不是）。"""
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _slug_step_id(text: str) -> str:
    """把任意文本清洗成合法步骤 id（``^[A-Za-z0-9][A-Za-z0-9_.-]*$``，PROTOCOL §7.1）。"""
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", (text or "").strip()).strip("-.")
    if not slug:
        return "step"
    if not slug[0].isalnum():
        slug = "step-" + slug
    return slug


def _base_step_id(kind: str, package: str, launch_file: str, executable: str) -> str:
    """由启动对象推导步骤 id 基名（唯一化由 `ProtocolPanel._unique_step_id` 负责）。"""
    if kind == "launch":
        name = Path(launch_file).name if launch_file else ""
        for suffix in (".launch.py", ".launch.xml", ".launch.yaml", ".launch.yml",
                       "_launch.py", ".launch"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        return _slug_step_id(name or package or "launch")
    if kind == "run":
        return _slug_step_id(executable or package or "run")
    return _slug_step_id(package or kind or "step")


def _step_display_name(step: Step) -> str:
    """步骤显示名：``step.name``，空则退回 ``step.id``。"""
    return step.name or step.id


def _item_text(step: Step, state: str) -> str:
    """步骤列表项文本：``[状态] 名称 · kind [· 可选]``。"""
    flag = " · 可选" if step.optional else ""
    return f"[{state or 'pending'}] {_step_display_name(step)} · {step.kind}{flag}"


def _var_tooltip(var: Variable) -> str:
    """变量 tooltip：name + description + 单位 + 范围 + choices（全部展示信息）。"""
    parts = [var.name]
    if var.description:
        parts.append(var.description)
    if var.unit:
        parts.append(f"单位：{var.unit}")
    if var.type in ("int", "float") and (var.min is not None or var.max is not None):
        lo = "−∞" if var.min is None else _scalar_text(var.min)
        hi = "+∞" if var.max is None else _scalar_text(var.max)
        parts.append(f"范围：{lo}–{hi}")
    if var.choices:
        parts.append("可选值：" + " / ".join(_scalar_text(c) for c in var.choices))
    return "\n".join(parts)


def _auto_tooltip(var: Variable) -> str:
    """「自动」勾选框的 tooltip（说明 generator 与保存语义）。"""
    gen = var.auto.generator if var.auto is not None else ""
    return (f"自动生成（generator={gen}）：勾选时保存会把 default 写为 null，"
            "启动时由核心按当前环境即时计算；取消勾选则用手填值。")


def _var_placeholder(var: Variable) -> str:
    """输入框占位提示（自动变量提示「自动生成」，数值变量提示范围）。"""
    if var.auto is not None and var.default is None:
        return "自动生成"
    if var.type in ("int", "float") and (var.min is not None or var.max is not None):
        lo = "" if var.min is None else _scalar_text(var.min)
        hi = "" if var.max is None else _scalar_text(var.max)
        return f"范围 {lo}–{hi}"
    return ""


def _ready_summary(step: Step) -> str:
    """就绪检查的只读摘要（无则说明只按等待秒数）。"""
    ready = step.ready
    if ready is None:
        return "无（只用上面的等待秒数）"
    return (f"{ready.kind} {ready.name} · 超时 {_number_text(ready.timeout_seconds)} 秒 · "
            f"间隔 {_number_text(ready.interval_seconds)} 秒")


def _target_summary(step: Step) -> str:
    """步骤「类型/目标」只读摘要（launch/run 的包、可执行或 launch 文件）。"""
    if step.kind == "launch":
        target = step.launch_file or step.path or "（未指定 launch 文件）"
        return f"launch · 包 {step.package or '（缺）'} · {target} · prefer={step.prefer}"
    if step.kind == "run":
        exe = getattr(step, "executable", "") or "（缺）"
        return f"run · 包 {step.package or '（缺）'} · 可执行 {exe}"
    if step.kind == "exec":
        return "exec · 直接以 argv 启动（shell=False，不经 shell）"
    if step.kind == "write":
        return "write · 原子写文件（content 支持 ${var} 模板）"
    return step.kind


def _validate_raw_value(var: Variable, value: Any) -> Optional[str]:
    """按 PROTOCOL §6「文件内类型」校验一个 JSON 原生值；返回错误文案或 None（合法）。

    用于预设应用 / 保存预设（避免把非法值写进 presets）。范围含端点；int 收 int32。
    """
    t = var.type
    if t == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"需要整数（JSON int），收到 {value!r}"
        if not (-2**31 <= value <= 2**31 - 1):
            return f"超出 int32 范围（-2147483648..2147483647）：{value}"
    elif t == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"需要数字（JSON number），收到 {value!r}"
        if value != value or value in (float("inf"), float("-inf")):
            return f"不是有限数字：{value!r}"
    elif t == "bool":
        if not isinstance(value, bool):
            return f"需要 true/false，收到 {value!r}"
    elif t == "string":
        if not isinstance(value, str):
            return f"需要字符串，收到 {value!r}"
    elif t == "enum":
        if not any(_json_equal(value, c) for c in var.choices):
            opts = " / ".join(_scalar_text(c) for c in var.choices)
            return f"{value!r} 不在 choices（{opts}）里"
        return None
    else:
        return f"未识别的变量类型 {t!r}"
    if t in ("int", "float"):
        if var.min is not None and value < var.min:
            return f"{value} 小于最小值 {var.min}"
        if var.max is not None and value > var.max:
            return f"{value} 大于最大值 {var.max}"
    return None


def _set_widget_error(widget: QWidget, has_error: bool) -> None:
    """切换控件 `error` 动态属性（主题 QSS 有 ``QLineEdit[error="true"]`` 红边）。"""
    widget.setProperty("error", "true" if has_error else "false")
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _form_label(text: str) -> QLabel:
    """带 ``form_label`` objectName 的标签（颜色/字号由主题 QSS 给）。"""
    label = QLabel(text)
    label.setObjectName("form_label")
    return label


# ---------------------------------------------------------------------------
# 可复用控件
# ---------------------------------------------------------------------------
class _KeyValueTable(QWidget):
    """两列键值表（键 + 值）+「＋ 添加 / － 删除」按钮；空 key 行忽略。

    用于 launch `args`、run `ros_args`、`environment.vars`。值按字符串原样保存
    （args/ros_args 允许字符串/数字/布尔，边界统一字符串化，PROTOCOL §4）。
    """

    changed = pyqtSignal()

    def __init__(self, key_header: str = "键", value_header: str = "值",
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._loading = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([key_header, value_header])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(84)
        self.table.setMaximumHeight(180)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._on_item_changed)

        self.add_button = QPushButton("＋ 添加")
        self.add_button.setObjectName("kvAddBtn")
        self.add_button.setProperty("variant", "plain")
        self.add_button.clicked.connect(self._on_add_clicked)
        self.remove_button = QPushButton("－ 删除")
        self.remove_button.setObjectName("kvRemoveBtn")
        self.remove_button.setProperty("variant", "plain")
        self.remove_button.clicked.connect(self._on_remove_clicked)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)

        root.addLayout(buttons)
        root.addWidget(self.table)

    # -- 槽（全部绑定方法） ------------------------------------------------
    def _on_item_changed(self, _item: QTableWidgetItem) -> None:
        if self._loading:
            return
        self.changed.emit()

    def _on_add_clicked(self) -> None:
        self.add_row("", "")

    def _on_remove_clicked(self) -> None:
        self.remove_selected_row()

    # -- 数据 --------------------------------------------------------------
    def add_row(self, key: str = "", value: str = "") -> None:
        """追加一行（空 key/空 value 也可），并通知宿主 ``changed``。"""
        self._loading = True
        try:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(key))
            self.table.setItem(row, 1, QTableWidgetItem(value))
        finally:
            self._loading = False
        self.changed.emit()

    def remove_selected_row(self) -> None:
        """删除当前选中行（无选中删最后一行）；通知宿主 ``changed``。"""
        row = self.table.currentRow()
        if row < 0:
            row = self.table.rowCount() - 1
        if row < 0:
            return
        self._loading = True
        try:
            self.table.removeRow(row)
        finally:
            self._loading = False
        self.changed.emit()

    def clear(self) -> None:
        """清空整表（不通知宿主）。"""
        self._loading = True
        try:
            self.table.setRowCount(0)
        finally:
            self._loading = False

    def set_rows(self, mapping: Mapping[str, Any]) -> None:
        """整表替换（不触发 ``changed``）；值用 `_scalar_text` 显示。"""
        self._loading = True
        try:
            self.table.setRowCount(0)
            for key, value in mapping.items():
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(str(key)))
                self.table.setItem(row, 1, QTableWidgetItem(_scalar_text(value)))
        finally:
            self._loading = False

    def values(self) -> dict[str, str]:
        """当前键值（按行序；跳过空 key；值原样不 strip）。"""
        out: dict[str, str] = {}
        for row in range(self.table.rowCount()):
            k_item = self.table.item(row, 0)
            v_item = self.table.item(row, 1)
            key = (k_item.text() if k_item is not None else "").strip()
            if not key:
                continue
            out[key] = v_item.text() if v_item is not None else ""
        return out



def _mtime_ns(path: Optional[str]) -> Optional[int]:
    """文件 mtime（纳秒）；不存在/无权限返回 None。用于「外部修改后保存」的冲突检测。"""
    if not path:
        return None
    try:
        return os.stat(path).st_mtime_ns
    except (OSError, ValueError):
        return None


class _VarRow:
    """单个变量的控件组。

    - string / int / float → `QLineEdit`（不用 QSpinBox/QDoubleSpinBox，避免 int32 与精度问题）
    - bool → `QCheckBox`
    - enum → `QComboBox`（显示 choices 的字符串）
    - auto 可用 → 「自动」`QCheckBox`（勾选=default null 由核心生成）+ 手填框（取消自动时启用）
    """

    def __init__(self, var: Variable) -> None:
        self.var = var
        self.kind = var.type
        self.label = QLabel(var.label or var.name)
        self.label.setObjectName("form_label")
        tip = _var_tooltip(var)
        self.label.setToolTip(tip)
        self.edit: Optional[QLineEdit] = None
        self.combo: Optional[QComboBox] = None
        self.check: Optional[QCheckBox] = None
        self.auto_cb: Optional[QCheckBox] = None
        self.container = QWidget()
        lay = QHBoxLayout(self.container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        if var.auto is not None:
            self.auto_cb = QCheckBox("自动")
            self.auto_cb.setChecked(var.is_auto())
            self.auto_cb.setToolTip(_auto_tooltip(var))
            lay.addWidget(self.auto_cb)

        if var.type == "bool":
            self.check = QCheckBox("")
            self.check.setChecked(bool(var.default) if var.default is not None else False)
            self.check.setToolTip(tip)
            lay.addWidget(self.check)
        elif var.type == "enum":
            self.combo = QComboBox()
            self.combo.addItems([_scalar_text(c) for c in var.choices])
            if var.default is not None:
                idx = self.combo.findText(_scalar_text(var.default))
                if idx >= 0:
                    self.combo.setCurrentIndex(idx)
            self.combo.setToolTip(tip)
            lay.addWidget(self.combo, 1)
        else:
            self.edit = QLineEdit()
            if var.default is not None:
                self.edit.setText(_scalar_text(var.default))
            self.edit.setPlaceholderText(_var_placeholder(var))
            self.edit.setToolTip(tip)
            lay.addWidget(self.edit, 1)
        self.sync_enabled()

    def sync_enabled(self) -> None:
        """按「自动」勾选状态启用/禁用值控件（勾选=自动生成时手填框不可编辑）。"""
        if self.auto_cb is None:
            return
        enabled = not self.auto_cb.isChecked()
        for widget in (self.edit, self.combo, self.check):
            if widget is not None:
                widget.setEnabled(enabled)

    def is_auto_checked(self) -> bool:
        """「自动」勾选框是否勾选（无 auto 定义时恒 False）。"""
        return self.auto_cb is not None and self.auto_cb.isChecked()

    def value(self) -> Optional[str]:
        """当前值字符串；「自动」勾选（无论 default 是否 null）返回 None（调用方应省略）。

        F5 语义：带 ``auto`` 的变量即使 ``default`` 现在是显式值（自动只是备选），用户把
        「自动」勾上就是「本次用自动」——本次启动不传覆盖值（保存时 default 写回 null，
        由核心生成）；取消勾选才是手填值。
        """
        if self.auto_cb is not None and self.auto_cb.isChecked():
            return None
        if self.check is not None:
            return "true" if self.check.isChecked() else "false"
        if self.combo is not None:
            return self.combo.currentText().strip()
        if self.edit is not None:
            return self.edit.text().strip()
        return None

    def set_value(self, value: Any) -> None:
        """把 JSON 原生值写进控件（应用预设时用；auto 变量会被切为手填）。"""
        if self.auto_cb is not None:
            self.auto_cb.setChecked(False)
        if self.check is not None:
            if isinstance(value, str):
                self.check.setChecked(value.strip().lower() in ("true", "1", "yes", "on"))
            else:
                self.check.setChecked(bool(value))
        elif self.combo is not None:
            idx = self.combo.findText(_scalar_text(value))
            if idx >= 0:
                self.combo.setCurrentIndex(idx)
        elif self.edit is not None:
            self.edit.setText(_scalar_text(value))
        self.sync_enabled()


class _StepListWidget(QListWidget):
    """步骤列表：内部拖动排序；拖放结束后回调宿主按行重建 `protocol.steps`。

    QListWidget 的 InternalMove 不保证发 ``rowsMoved``（通常 insert+remove），
    所以用 dropEvent 收口；`_sync_steps_from_list` 是幂等的，重复调用无害。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.reorder_callback: Optional[Callable[[], None]] = None

    def dropEvent(self, event: Any) -> None:  # noqa: N802 —— Qt 命名
        """拖放完成后回调宿主（回调内部按当前列表行序同步 protocol.steps）。"""
        super().dropEvent(event)
        if self.reorder_callback is not None:
            self.reorder_callback()


class _VariableDialog(QDialog):
    """「添加变量」最小表单（GUI 作者能力，exp-0011）。

    只收集创建变量所需的定义字段；更细的校验仍在 `validate_protocol`（保存时）做。
    字段：name / label / type / group / default / choices / min / max / auto / description。
    """

    _TYPES = ("string", "int", "float", "bool", "enum")

    def __init__(self, parent: Optional[QWidget] = None, *, groups: Sequence[str] = ()) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加变量")
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        form.setVerticalSpacing(8)

        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("变量名（^[A-Za-z_][A-Za-z0-9_]*$）")
        self._label_edit = QLineEdit()
        self._label_edit.setPlaceholderText("显示名（留空 = 变量名）")
        self._type_combo = QComboBox()
        self._type_combo.addItems(self._TYPES)
        self._group_combo = QComboBox()
        self._group_combo.setEditable(True)
        for group in (groups or ("参数",)):
            if group and self._group_combo.findText(group) < 0:
                self._group_combo.addItem(group)
        if not self._group_combo.currentText():
            self._group_combo.setEditText("参数")
        self._default_edit = QLineEdit()
        self._default_edit.setPlaceholderText("留空 = default:null（必须选自动生成器）")
        self._choices_edit = QLineEdit()
        self._choices_edit.setPlaceholderText("enum 选项，逗号分隔")
        self._min_edit = QLineEdit()
        self._min_edit.setPlaceholderText("int/float 可选")
        self._max_edit = QLineEdit()
        self._max_edit.setPlaceholderText("int/float 可选")
        self._auto_combo = QComboBox()
        self._auto_combo.addItems(["无", "free_ros_domain_id", "run_id"])
        self._description_edit = QLineEdit()
        self._description_edit.setPlaceholderText("参数说明（可选）")

        form.addRow("变量名", self._name_edit)
        form.addRow("显示名", self._label_edit)
        form.addRow("类型", self._type_combo)
        form.addRow("分组", self._group_combo)
        form.addRow("默认值", self._default_edit)
        form.addRow("枚举选项", self._choices_edit)
        form.addRow("最小值", self._min_edit)
        form.addRow("最大值", self._max_edit)
        form.addRow("自动生成器", self._auto_combo)
        form.addRow("说明", self._description_edit)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self._auto_combo.currentTextChanged.connect(self._on_auto_changed)

    def _on_auto_changed(self, generator: str) -> None:
        """自动生成器决定类型：domain id=int，run_id=string。"""
        if generator == "free_ros_domain_id":
            self._type_combo.setCurrentText("int")
        elif generator == "run_id":
            self._type_combo.setCurrentText("string")

    @staticmethod
    def _parse_number(text: str, kind: str) -> Any:
        """按 int/float 解析；空串返回 None。"""
        text = text.strip()
        if not text:
            return None
        try:
            if kind == "int":
                if not re.fullmatch(r"[+-]?\d+", text):
                    raise ValueError
                return int(text)
            value = float(text)
            if not (-float("inf") < value < float("inf")):
                raise ValueError
            return value
        except ValueError as exc:
            raise ValueError(f"「{text}」不是合法的 {kind} 数值") from exc

    def variable(self) -> "Variable":
        """按控件内容构造变量；输入不完整/类型不符时抛 ValueError（对话框不关闭）。"""
        name = self._name_edit.text().strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("变量名需匹配 ^[A-Za-z_][A-Za-z0-9_]*$")
        if name in {"project_root", "workspace_root", "run_id", "env", "pkg_prefix", "pkg_share"}:
            raise ValueError(f"{name!r} 是保留名")
        kind = self._type_combo.currentText()
        choices_text = self._choices_edit.text().strip()
        choices: list[Any] = []
        if kind == "enum":
            choices = [part.strip() for part in re.split(r"[,，]", choices_text) if part.strip()]
            if not choices:
                raise ValueError("enum 变量必须至少提供一个选项（逗号分隔）")
        default_text = self._default_edit.text().strip()
        generator = self._auto_combo.currentText()
        auto: Optional[AutoSpec] = None
        if generator != "无":
            if generator == "run_id" and kind != "string":
                raise ValueError("run_id 自动生成器只能用于 string 变量")
            if generator == "free_ros_domain_id" and kind != "int":
                raise ValueError("free_ros_domain_id 自动生成器只能用于 int 变量")
            if generator == "free_ros_domain_id":
                lo = self._parse_number(self._min_edit.text(), "int")
                hi = self._parse_number(self._max_edit.text(), "int")
                auto = AutoSpec(generator="free_ros_domain_id",
                                min=130 if lo is None else lo, max=229 if hi is None else hi)
            else:
                auto = AutoSpec(generator="run_id")
        if default_text == "":
            if auto is None:
                raise ValueError("默认值不能为空（除非选择自动生成器）")
            default: Any = None
        elif kind == "bool":
            lowered = default_text.lower()
            if lowered not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                raise ValueError("bool 默认值只能是 true/false/1/0/yes/no/on/off")
            default = lowered in ("true", "1", "yes", "on")
        elif kind == "int":
            parsed = self._parse_number(default_text, "int")
            if parsed is None:
                raise ValueError("int 默认值不能为空")
            default = parsed
        elif kind == "float":
            parsed = self._parse_number(default_text, "float")
            if parsed is None:
                raise ValueError("float 默认值不能为空")
            default = parsed
        elif kind == "enum":
            if default_text not in choices:
                raise ValueError("enum 默认值必须是选项之一")
            default = default_text
        else:
            default = default_text
        minimum = self._parse_number(self._min_edit.text(), kind) if kind in ("int", "float") else None
        maximum = self._parse_number(self._max_edit.text(), kind) if kind in ("int", "float") else None
        if auto is not None and auto.generator == "free_ros_domain_id":
            minimum, maximum = auto.min, auto.max
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError("最小值不能大于最大值")
        label = self._label_edit.text().strip() or name
        return Variable(
            name=name,
            type=kind,
            default=default,
            label=label,
            description=self._description_edit.text().strip(),
            group=self._group_combo.currentText().strip() or "参数",
            choices=choices,
            min=minimum,
            max=maximum,
            auto=auto,
        )

    def accept(self) -> None:  # noqa: D401 —— Qt 覆盖
        """校验通过才关闭；不通过弹提示并保留输入。"""
        try:
            self.variable()
        except ValueError as exc:
            QMessageBox.warning(self, "变量定义有误", str(exc))
            return
        super().accept()


# ---------------------------------------------------------------------------
# 主面板
# ---------------------------------------------------------------------------
