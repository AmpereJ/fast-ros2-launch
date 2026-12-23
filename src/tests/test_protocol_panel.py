"""协议面板（V2）回归：加载/空态/问题横幅、草稿与保存往返、步骤编排、参数编辑、
prepare_start、预设、忙碌态、步骤状态、保存失败回滚、ProtocolWorker 接线。

全部 offscreen（conftest 的 session 级单例 QApplication + `app` fixture）；文件只写
`tmp_path`（不碰真实工作区/配置目录）。
"""
import json
import os
import shlex
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QModelIndex, Qt

from fast_ros2_launch.core.protocol import (
    EnvironmentSpec,
    Preset,
    Protocol,
    Step,
    Variable,
    load_protocol,
)
from fast_ros2_launch.gui.protocol_panel import STEP_STATES, ProtocolPanel


# ---------------------------------------------------------------------------
# 测试夹具（协议字典最小但覆盖 4 种 kind + 5 种变量 + auto + 预设 + 未知字段）
# ---------------------------------------------------------------------------
def _base_dict():
    """返回一份合法协议 dict（每个用例 deep-copy 一份再改）。"""
    return {
        "protocol": "fast-ros2-launch/protocol",
        "version": "1.0",
        "name": "演示协议",
        "workspace": ".",
        "environment": {
            "setups": ["/opt/ros/${ros_distro}/setup.bash"],
            "vars": {"DRLNAV_STAGE": "${stage}", "PYTHONUNBUFFERED": "1"},
        },
        "variables": [
            {"name": "ros_distro", "type": "enum", "choices": ["jazzy"], "default": "jazzy", "group": "基础"},
            {"name": "ros_domain_id", "type": "int", "default": None, "min": 130, "max": 229,
             "auto": {"generator": "free_ros_domain_id", "min": 130, "max": 229},
             "group": "基础", "unit": "无量纲", "description": "DDS 域"},
            {"name": "stage", "type": "int", "default": 4, "min": 1, "max": 10, "group": "基础",
             "label": "世界阶段", "description": "阶段号"},
            {"name": "lr", "type": "float", "default": 0.0003, "min": 0.000001, "max": 0.001,
             "group": "训练"},
            {"name": "reward", "type": "enum", "choices": ["A", "B"], "default": "B", "group": "训练"},
            {"name": "verbose", "type": "bool", "default": False, "group": "训练"},
            {"name": "note", "type": "string", "default": "hi", "group": "训练"},
        ],
        "steps": [
            {"id": "stage-file", "name": "写 stage", "kind": "write", "path": "out/x.txt",
             "content": "${stage}\n"},
            {"id": "gz", "name": "Gazebo", "kind": "exec",
             "argv": ["gz", "sim", "-r", "-s", "2"], "settle_seconds": 6},
            {"id": "bridge", "name": "bridge", "kind": "run", "package": "ros_gz_bridge",
             "executable": "parameter_bridge",
             "args": ["/world/default/set_pose@ros_gz_interfaces/srv/SetEntityPose"],
             "ros_args": {"use_sim_time": True},
             "ready": {"kind": "topic", "name": "/clock", "timeout_seconds": 30,
                       "interval_seconds": 1}},
            {"id": "launch-step", "name": "env launch", "kind": "launch",
             "package": "turtlebot3_drl", "launch_file": "launch/drlnav_env.launch.py",
             "args": {"stage": "${stage}"}},
        ],
        "presets": [
            {"name": "默认", "description": "默认参数", "values": {"stage": 4, "reward": "B"},
             "steps": {"gz": True, "bridge": True}},
            {"name": "只起栈", "values": {"stage": 2}, "steps": {"bridge": False}},
        ],
    }


def _write_protocol(tmp_path, data=None, filename="fast_ros2_launch.json"):
    """把协议 dict 写到 tmp_path 并加载；返回 (Protocol, 绝对路径字符串)。"""
    path = tmp_path / filename
    path.write_text(json.dumps(data or _base_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return load_protocol(str(path)), str(path)


@pytest.fixture
def panel(app):
    """每个用例一个独立面板（不 display；offscreen 下 isEnabled/isHidden 已足够）。"""
    widget = ProtocolPanel()
    yield widget
    widget.deleteLater()


def _load(panel, tmp_path, data=None):
    """便捷：加载 base 协议并 set_context；返回 (protocol, path)。"""
    protocol, path = _write_protocol(tmp_path, data)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    return protocol, path


# ---------------------------------------------------------------------------
# 1. 加载 / 空态 / 问题横幅
# ---------------------------------------------------------------------------
def test_set_context_shows_steps_variables_env_and_presets(panel, tmp_path):
    protocol, path = _load(panel, tmp_path)

    assert panel.has_protocol() is True
    assert panel.protocol() is protocol
    assert panel.protocol_path() == path
    assert panel.is_dirty() is False
    assert panel._stack.currentIndex() == 1

    # 步骤列表：4 项、只存 id 在 UserRole、首项选中、文本带状态前缀
    assert panel.step_ids() == ["stage-file", "gz", "bridge", "launch-step"]
    assert panel._step_list.count() == 4
    assert panel._step_list.currentRow() == 0
    assert panel.selected_step_id() == "stage-file"
    first = panel._step_list.item(0)
    assert first.data(Qt.ItemDataRole.UserRole) == "stage-file"
    assert "pending" in first.text() and "写 stage" in first.text()
    assert first.checkState() == Qt.CheckState.Checked
    # item 不存 widget（要求：不用 setItemWidget）
    assert panel._step_list.itemWidget(first) is None

    # 变量控件：按 group 分组；类型映射正确；auto 勾选且手填框禁用
    assert set(panel._var_rows) == {"ros_distro", "ros_domain_id", "stage", "lr", "reward",
                                    "verbose", "note"}
    stage_row = panel._var_rows["stage"]
    assert stage_row.label.text() == "世界阶段"
    assert "阶段号" in stage_row.label.toolTip()
    assert stage_row.edit.text() == "4"
    assert panel._var_rows["reward"].combo.currentText() == "B"
    assert panel._var_rows["verbose"].check.isChecked() is False
    auto_row = panel._var_rows["ros_domain_id"]
    assert auto_row.auto_cb.isChecked() is True
    assert auto_row.edit.isEnabled() is False
    assert auto_row.edit.text() == ""
    assert "无量纲" in auto_row.label.toolTip()
    assert panel._var_rows["lr"].edit.text() == "0.0003"
    group_titles = [panel._vars_layout.itemAt(i).widget().title()
                    for i in range(panel._vars_layout.count())
                    if panel._vars_layout.itemAt(i).widget() is not None]
    assert group_titles == ["基础", "训练"]

    # 环境 tab：setups 多行 + vars 表
    assert panel._setups_edit.toPlainText() == "/opt/ros/${ros_distro}/setup.bash"
    assert panel._env_table.values() == {"DRLNAV_STAGE": "${stage}", "PYTHONUNBUFFERED": "1"}
    assert panel._setups_edit.isEnabled() is True
    assert panel._setups_empty_cb.isChecked() is False

    # 预设下拉
    assert [panel._preset_combo.itemText(i) for i in range(panel._preset_combo.count())] == \
        ["默认", "只起栈"]
    assert panel._preset_combo.currentText() == "默认"

    # 头部
    assert panel._title_label.text() == "演示协议"
    assert path in panel._path_label.text()
    assert panel._status_label.text() == "已保存"
    # 加载不置 dirty
    assert panel.is_dirty() is False
    assert panel._banner.isHidden() is True or panel._banner.text() == ""


def test_empty_state_problems_banner_and_clear(panel, tmp_path):
    problems = ["未发现 fast_ros2_launch.json（已检查 1 个候选）", "候选 /x/fast_ros2_launch.json 解析失败"]
    panel.set_context(workspace=str(tmp_path), protocol=None, path=None, problems=problems)

    assert panel.has_protocol() is False
    assert panel.protocol() is None
    assert panel._stack.currentIndex() == 0
    assert "未发现 fast_ros2_launch.json" in panel._empty_label.text()
    assert panel._banner.text() == "\n".join(problems)
    assert panel._banner.isHidden() is False
    assert panel._banner.wordWrap() is True
    assert panel._save_btn.isEnabled() is False
    assert panel._start_btn.isEnabled() is False
    assert panel._empty_add_btn.isEnabled() is True
    assert panel.step_ids() == [] and panel.values() == {}

    # 有协议但带 problems（加载 warning）→ 同样显示横幅
    protocol, path = _write_protocol(tmp_path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path,
                      problems=["steps[0]: 未知字段 future（did you mean …）"])
    assert panel._banner.isHidden() is False
    assert "未知字段" in panel._banner.text()

    panel.clear()
    assert panel.has_protocol() is False
    assert panel.protocol_path() is None
    assert panel._stack.currentIndex() == 0
    assert panel._banner.text() == ""
    assert panel._banner.isHidden() is True
    assert panel.is_dirty() is False


# ---------------------------------------------------------------------------
# 2. 草稿（add_step_from_current）+ 保存往返
# ---------------------------------------------------------------------------
def test_add_step_from_current_creates_draft_and_unique_ids(panel, tmp_path):
    ws = tmp_path / "ws"
    (ws / "jazzy" / "install").mkdir(parents=True)
    (ws / "jazzy" / "install" / "setup.bash").write_text("# setup\n", encoding="utf-8")
    panel.set_context(workspace=str(ws), protocol=None, path=None, default_workspace_rel="jazzy")

    panel.add_step_from_current(kind="launch", package="turtlebot3_drl",
                                launch_file="launch/drlnav_env.launch.py",
                                args={"use_sim_time": "true"})
    protocol = panel.protocol()
    assert protocol is not None
    assert panel.has_protocol() is True
    assert panel._stack.currentIndex() == 1
    assert protocol.name == "ws"
    assert protocol.workspace == "jazzy"
    assert protocol.path == str((ws / "fast_ros2_launch.json").resolve())
    assert panel.protocol_path() == protocol.path
    # setups = 自动探测的发行版 setup（若有）+ 存在的工作区 setup 模板
    from fast_ros2_launch.core.env import detect_distro_setups
    expected = list(detect_distro_setups())
    assert protocol.environment.setups[: len(expected)] == expected
    assert protocol.environment.setups[-1] == "${workspace_root}/install/setup.bash"
    assert panel.step_ids() == ["drlnav_env"]
    assert panel.selected_step_id() == "drlnav_env"
    assert panel.is_dirty() is True
    step = protocol.step("drlnav_env")
    assert step.kind == "launch" and step.package == "turtlebot3_drl"
    assert step.launch_file == "launch/drlnav_env.launch.py"
    assert step.args == {"use_sim_time": "true"}
    assert panel._step_list.item(0).data(Qt.ItemDataRole.UserRole) == "drlnav_env"

    # 追加 run（带位置参数/ros_args）；同可执行名再追加 → id 唯一
    panel.add_step_from_current(kind="run", package="turtlebot3_drl", executable="environment",
                                args=["ddpg"], ros_args={"use_sim_time": "true"})
    panel.add_step_from_current(kind="run", package="turtlebot3_drl", executable="environment")
    assert panel.step_ids() == ["drlnav_env", "environment", "environment-2"]
    assert panel.selected_step_id() == "environment-2"
    run_step = protocol.step("environment")
    assert run_step.kind == "run" and run_step.executable == "environment"
    assert run_step.args == ["ddpg"]
    assert run_step.ros_args == {"use_sim_time": "true"}
    assert panel._step_list.count() == 3
    assert panel._step_list.item(2).checkState() == Qt.CheckState.Checked

    # 保存成功（draft → 真实文件），清 dirty
    saved = []
    panel.saved.connect(saved.append)
    assert panel.save() is True
    assert saved == [protocol.path]
    assert panel.is_dirty() is False
    assert (ws / "fast_ros2_launch.json").is_file()
    reloaded = load_protocol(protocol.path)
    assert [s.id for s in reloaded.steps] == ["drlnav_env", "environment", "environment-2"]
    assert reloaded.step("environment").executable == "environment"
    assert reloaded.step("drlnav_env").args == {"use_sim_time": "true"}
    assert reloaded.environment.setups[-1] == "${workspace_root}/install/setup.bash"


def test_save_reload_roundtrip_preserves_unknown_fields_and_auto(panel, tmp_path):
    data = _base_dict()
    data["future_stuff"] = {"a": 1}
    data["x-custom"] = {"keep": True}
    data["steps"][1]["extra_step_field"] = "keep-me"
    data["variables"][2]["future_var_field"] = 7
    protocol, path = _write_protocol(tmp_path, data)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)

    # auto 变量（default null）不出现在 values；其它变量按声明顺序给出字符串
    values = panel.values()
    assert "ros_domain_id" not in values
    assert values["stage"] == "4"
    assert values["ros_distro"] == "jazzy"
    assert values["lr"] == "0.0003"
    assert values["reward"] == "B"
    assert values["verbose"] == "false"
    assert values["note"] == "hi"
    assert list(values)[:2] == ["ros_distro", "stage"]

    assert panel.save() is True
    assert panel.is_dirty() is False
    # 保存不改别的文件；目标就是原路径
    assert panel.protocol_path() == path
    reloaded = load_protocol(path)
    out = reloaded.to_dict()
    assert out["future_stuff"] == {"a": 1}
    assert out["x-custom"] == {"keep": True}
    gz = next(s for s in out["steps"] if s["id"] == "gz")
    assert gz["extra_step_field"] == "keep-me"
    stage_var = next(v for v in out["variables"] if v["name"] == "stage")
    assert stage_var["future_var_field"] == 7
    # 未知字段保留不改变语义
    assert reloaded.variable("stage").default == 4
    domain_var = reloaded.variable("ros_domain_id")
    assert domain_var.default is None
    assert domain_var.auto is not None and domain_var.auto.generator == "free_ros_domain_id"
    # presets.steps / values 保存
    assert [(p.name, p.values, p.steps) for p in reloaded.presets] == [
        ("默认", {"stage": 4, "reward": "B"}, {"gz": True, "bridge": True}),
        ("只起栈", {"stage": 2}, {"bridge": False}),
    ]
    assert reloaded.environment.setups == ["/opt/ros/${ros_distro}/setup.bash"]
    assert reloaded.environment.vars == {"DRLNAV_STAGE": "${stage}", "PYTHONUNBUFFERED": "1"}


def test_save_defaults_toggle_and_manual_auto_value(panel, tmp_path):
    protocol, path = _write_protocol(tmp_path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)

    # 1) 自动变量保持自动：保存后 default 仍为 null，auto 定义保留
    assert panel.save() is True
    assert load_protocol(path).variable("ros_domain_id").default is None

    # 2) 取消自动、手填 150 → 保存后 default 为原生 int（auto 定义保留）
    protocol = load_protocol(path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    row = panel._var_rows["ros_domain_id"]
    row.auto_cb.setChecked(False)
    assert row.edit.isEnabled() is True
    row.edit.setText("150")
    assert panel.values()["ros_domain_id"] == "150"
    assert panel.is_dirty() is True
    assert panel.save() is True
    saved_var = load_protocol(path).variable("ros_domain_id")
    assert saved_var.default == 150
    assert type(saved_var.default) is int
    assert saved_var.auto is not None and saved_var.auto.generator == "free_ros_domain_id"
    # 重新加载：default 非 null → 自动勾选取消、手填框可编辑并显示 150
    protocol = load_protocol(path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    row = panel._var_rows["ros_domain_id"]
    assert row.auto_cb.isChecked() is False
    assert row.edit.isEnabled() is True
    assert row.edit.text() == "150"

    # 3) 取消「保存当前参数为默认值」→ 改 stage 8 不写回 default
    panel._save_defaults_cb.setChecked(False)
    panel._var_rows["stage"].edit.setText("8")
    assert panel.is_dirty() is True
    assert panel.save() is True
    assert load_protocol(path).variable("stage").default == 4
    # 但结构/步骤仍被保存（文件可加载、值没变）
    assert load_protocol(path).variable("ros_domain_id").default == 150

    # 4) 重新勾选 → 当前 stage=8 写回 default（int 原生）
    protocol = load_protocol(path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    panel._save_defaults_cb.setChecked(True)
    panel._var_rows["stage"].edit.setText("8")
    assert panel.save() is True
    saved_stage = load_protocol(path).variable("stage")
    assert saved_stage.default == 8 and type(saved_stage.default) is int


def test_auto_with_explicit_default_checked_means_use_auto(panel, tmp_path):
    """F5 / lead 裁决：带 auto 但 default 是显式值的变量，勾「自动」= 本次用自动。

    → `values()` 不含它、`prepare_start()` 仍能过；保存后 default 写回 null（自动生效）。
    """
    data = _base_dict()
    data["variables"].append({
        "name": "partition", "type": "string", "default": "fixed-partition",
        "auto": {"generator": "run_id"}, "group": "基础",
    })
    protocol, path = _write_protocol(tmp_path, data)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)

    row = panel._var_rows["partition"]
    # default 显式 → 初始不勾自动、手填框可编辑、values 含它
    assert row.auto_cb.isChecked() is False
    assert row.edit.isEnabled() is True
    assert row.edit.text() == "fixed-partition"
    assert panel.values()["partition"] == "fixed-partition"

    # 勾上「自动」→ 视为本次用自动：values 不含、手填框禁用、prepare_start 仍能过
    row.auto_cb.setChecked(True)
    assert row.edit.isEnabled() is False
    assert "partition" not in panel.values()
    result = panel.prepare_start()
    assert result is not None
    assert "partition" not in result[1]

    # 保存（默认勾选“保存当前为默认值”）→ default 写回 null，auto 定义保留
    assert panel.save() is True
    reloaded_var = load_protocol(path).variable("partition")
    assert reloaded_var.default is None
    assert reloaded_var.auto is not None and reloaded_var.auto.generator == "run_id"
    # 重新加载 → 自动勾选（default 为 null）
    protocol = load_protocol(path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    assert panel._var_rows["partition"].auto_cb.isChecked() is True
    assert "partition" not in panel.values()


# ---------------------------------------------------------------------------
# 3. 步骤重排 / 启用 / 删除
# ---------------------------------------------------------------------------
def test_step_reorder_enable_and_delete(panel, tmp_path):
    protocol, path = _load(panel, tmp_path)
    assert panel.step_ids() == ["stage-file", "gz", "bridge", "launch-step"]

    # 上移/下移：选中 bridge，上移一位 → 顺序变化、选中不变、dirty
    panel.select_step("bridge")
    panel._on_move_up()
    assert panel.step_ids() == ["stage-file", "bridge", "gz", "launch-step"]
    assert panel.selected_step_id() == "bridge"
    assert panel.is_dirty() is True
    assert panel._step_list.currentRow() == 1
    panel._on_move_down()
    assert panel.step_ids() == ["stage-file", "gz", "bridge", "launch-step"]
    assert panel.selected_step_id() == "bridge"

    # 拖放模型路径 1：takeItem + insertItem 后调用内部重排回调（模拟 dropEvent 终态）
    item = panel._step_list.takeItem(0)
    panel._step_list.insertItem(3, item)
    panel._on_rows_dropped()
    expected = [panel._step_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(panel._step_list.count())]
    assert panel.step_ids() == expected
    assert expected[0] == "gz" and expected[-1] == "stage-file"

    # 拖放模型路径 2：QAbstractItemModel.moveRow → rowsMoved → 同步
    model = panel._step_list.model()
    moved = model.moveRow(QModelIndex(), 0, QModelIndex(), 2)
    assert moved is True
    row_ids = [panel._step_list.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(panel._step_list.count())]
    assert panel.step_ids() == row_ids

    # 勾选 enabled：模型 setter + 列表项勾选→模型
    panel.set_step_enabled("gz", False)
    assert protocol.step("gz").enabled is False
    gz_item = panel._step_items["gz"]
    assert gz_item.checkState() == Qt.CheckState.Unchecked
    panel.select_step("gz")
    gz_item = panel._step_items["gz"]
    gz_item.setCheckState(Qt.CheckState.Checked)
    assert protocol.step("gz").enabled is True
    assert panel.selected_step_id() == "gz"

    # 删除当前步
    panel.select_step("gz")
    panel._on_remove_selected_step()
    assert "gz" not in panel.step_ids()
    assert all("gz" not in p.steps for p in protocol.presets), "删步要同步清理 presets.steps"
    assert panel._step_list.count() == len(panel.step_ids())
    assert panel._step_editor_scroll.parent() is not None
    assert panel.is_dirty() is True
    # 删除后仍有选中项（编辑器可用）；全删光则回占位
    while panel._step_list.count():
        panel._on_remove_selected_step()
    assert panel.step_ids() == []
    assert panel._editor_stack.currentIndex() == 0


# ---------------------------------------------------------------------------
# 4. 步骤参数编辑
# ---------------------------------------------------------------------------
def test_step_editor_args_positional_argv_write_and_settle(panel, tmp_path):
    protocol, path = _load(panel, tmp_path)

    # ---- launch args 键值表 ----
    panel.select_step("launch-step")
    args_table = panel._step_args_table
    assert args_table.values() == {"stage": "${stage}"}
    args_table.add_row("use_sim_time", "true")
    assert protocol.step("launch-step").args == {"stage": "${stage}", "use_sim_time": "true"}
    # 改已有行值（直接改 cell 文本 → itemChanged → changed）
    args_table.table.item(0, 1).setText("5")
    assert protocol.step("launch-step").args["stage"] == "5"
    assert panel.is_dirty() is True
    # 删除行
    args_table.table.setCurrentCell(1, 0)
    args_table.remove_selected_row()
    assert "use_sim_time" not in protocol.step("launch-step").args

    # ---- run 位置参数（shlex）+ ros_args 表 ----
    panel.select_step("bridge")
    panel._step_positional_edit.setText("'hello world' foo \"bar baz\"")
    assert protocol.step("bridge").args == ["hello world", "foo", "bar baz"]
    ros_table = panel._step_ros_args_table
    assert ros_table.values() == {"use_sim_time": "true"}
    ros_table.add_row("clock_topic", "/clock")
    assert protocol.step("bridge").ros_args["clock_topic"] == "/clock"
    # 引号未配对：显示错误、不写模型、不崩
    before = list(protocol.step("bridge").args)
    panel._step_positional_edit.setText("'oops")
    assert protocol.step("bridge").args == before
    assert "引号" in panel._step_error_label.text()
    assert panel._step_error_label.isHidden() is False
    # 修好 → 错误清除
    panel._step_positional_edit.setText("ddpg")
    assert protocol.step("bridge").args == ["ddpg"]
    assert panel._step_error_label.text() == ""
    assert panel._step_error_label.isHidden() is True

    # ---- exec argv（shlex，带空格的项要加引号）----
    panel.select_step("gz")
    panel._step_exec_argv_edit.setText(shlex.join(["gz", "sim", "-r", "a b"]))
    assert protocol.step("gz").argv == ["gz", "sim", "-r", "a b"]
    panel._step_exec_argv_edit.setText('"unterminated')
    assert protocol.step("gz").argv == ["gz", "sim", "-r", "a b"]
    assert "argv" in panel._step_error_label.text()
    panel._step_exec_argv_edit.setText("gz sim -r")
    assert protocol.step("gz").argv == ["gz", "sim", "-r"]

    # ---- write path/content ----
    panel.select_step("stage-file")
    panel._step_write_path_edit.setText("out/stage.txt")
    panel._step_write_content_edit.setPlainText("5\n")
    write_step = protocol.step("stage-file")
    assert write_step.path == "out/stage.txt"
    assert write_step.content == "5\n"

    # ---- settle_seconds：非数字/越界拒绝并显示错误；合法值写回 ----
    panel.select_step("gz")
    panel._step_settle_edit.setText("abc")
    assert protocol.step("gz").settle_seconds == 6
    assert "settle_seconds" in panel._step_error_label.text()
    assert panel._step_settle_edit.property("error") == "true"
    panel._step_settle_edit.setText("700")
    assert protocol.step("gz").settle_seconds == 6
    assert "0–600" in panel._step_error_label.text()
    panel._step_settle_edit.setText("-1")
    assert protocol.step("gz").settle_seconds == 6
    panel._step_settle_edit.setText("12.5")
    assert protocol.step("gz").settle_seconds == 12.5
    assert panel._step_error_label.text() == ""
    assert panel._step_settle_edit.property("error") == "false"
    # 非数字拒绝后同样不许 prepare_start（错误未清除）
    panel._step_settle_edit.setText("oops")
    assert panel.prepare_start() is None
    assert "settle_seconds" in panel.banner_text()
    panel._step_settle_edit.setText("6")

    # ---- 只读摘要 + 名称 ----
    panel.select_step("bridge")
    assert "topic /clock" in panel._step_ready_label.text()
    assert "30 秒" in panel._step_ready_label.text()
    assert "run" in panel._step_kind_label.text() and "parameter_bridge" in panel._step_kind_label.text()
    panel._step_name_edit.setText("桥")
    assert protocol.step("bridge").name == "桥"
    assert "桥" in panel._step_items["bridge"].text()
    panel._step_optional_cb.setChecked(True)
    assert protocol.step("bridge").optional is True
    assert "可选" in panel._step_items["bridge"].text()
    panel._step_cwd_edit.setText("sub/dir")
    assert protocol.step("bridge").cwd == "sub/dir"

    # save（flush 幂等：不因未改动而报错）
    assert panel.save() is True
    assert panel.is_dirty() is False
    reloaded = load_protocol(path)
    assert reloaded.step("bridge").args == ["ddpg"]
    assert reloaded.step("bridge").name == "桥"
    assert reloaded.step("bridge").cwd == "sub/dir"
    assert reloaded.step("gz").settle_seconds == 6
    assert reloaded.step("stage-file").path == "out/stage.txt"
    assert reloaded.step("stage-file").content == "5\n"
    assert reloaded.step("launch-step").args == {"stage": "5"}


# ---------------------------------------------------------------------------
# 5. prepare_start
# ---------------------------------------------------------------------------
def test_prepare_start_ok_disabled_and_errors(panel, tmp_path):
    protocol, path = _load(panel, tmp_path)

    result = panel.prepare_start()
    assert result is not None
    proto, values, disabled = result
    assert proto is protocol
    assert "ros_domain_id" not in values  # 自动变量不出现
    assert values["stage"] == "4"
    assert disabled == set()
    assert panel.is_dirty() is False  # 只读校验不改 dirty

    # disabled 集合来自 enabled=False
    panel.set_step_enabled("bridge", False)
    result = panel.prepare_start()
    assert result is not None and result[2] == {"bridge"}

    # 类型/范围错误（变量 UI 值）：prepare_start 返回 None 且不抛
    panel._var_rows["stage"].edit.setText("99")
    assert panel.prepare_start() is None
    assert "stage" in panel.banner_text()
    panel._var_rows["stage"].edit.setText("4")
    assert panel.prepare_start() is not None

    # 枚举非法：通过控件无法选非法值；直接构造手填非法值（伪造 edit 文本不可能），改用字面量协议：
    bad = Protocol(
        path=str(tmp_path / "bad.json"),
        name="坏协议",
        steps=[
            Step(id="x", kind="exec", argv=[]),
            Step(id="y", kind="launch", package=""),
        ],
        variables=[Variable(name="n", type="int", default=None)],
    )
    panel.set_context(workspace=str(tmp_path), protocol=bad, path=str(tmp_path / "bad.json"))
    assert panel.prepare_start() is None
    text = panel._error_label.text().lower()
    assert panel._error_label.isHidden() is False
    assert "argv" in text or "exec" in text
    assert "n" in text or "launch" in text
    assert "Traceback" not in text


# ---------------------------------------------------------------------------
# 6. 预设
# ---------------------------------------------------------------------------
def test_presets_apply_validation_and_save_as(panel, tmp_path, monkeypatch):
    protocol, path = _load(panel, tmp_path)
    original_text = open(path, encoding="utf-8").read()

    # ---- 合法预设：值 + steps 开关都改；不写盘 ----
    panel._var_rows["stage"].edit.setText("9")
    panel._var_rows["reward"].combo.setCurrentText("A")
    panel.set_step_enabled("gz", False)
    panel.set_step_enabled("bridge", True)
    assert panel.is_dirty() is True
    panel._preset_combo.setCurrentText("默认")
    panel._on_apply_preset_clicked()
    assert panel._var_rows["stage"].edit.text() == "4"
    assert panel._var_rows["reward"].combo.currentText() == "B"
    assert protocol.step("gz").enabled is True
    assert protocol.step("bridge").enabled is True
    assert panel._step_items["gz"].checkState() == Qt.CheckState.Checked
    assert panel.is_dirty() is True
    assert open(path, encoding="utf-8").read() == original_text  # 预设不写盘

    # steps 里为 False 的预设（只起栈：bridge=False）
    panel._preset_combo.setCurrentText("只起栈")
    panel._on_apply_preset_clicked()
    assert panel._var_rows["stage"].edit.text() == "2"
    assert protocol.step("bridge").enabled is False
    assert panel._step_items["bridge"].checkState() == Qt.CheckState.Unchecked

    # ---- 预设覆盖 auto 变量：自动勾选被取消、值生效 ----
    protocol.presets.append(Preset(name="手填domain", values={"ros_domain_id": 150}))
    panel._rebuild_presets()
    panel._preset_combo.setCurrentText("手填domain")
    panel._on_apply_preset_clicked()
    auto_row = panel._var_rows["ros_domain_id"]
    assert auto_row.auto_cb.isChecked() is False
    assert auto_row.edit.isEnabled() is True
    assert auto_row.edit.text() == "150"
    assert panel.values()["ros_domain_id"] == "150"
    # 此时 prepare_start 的 values 里应包含手填的 auto 变量
    result = panel.prepare_start()
    assert result is not None and result[1]["ros_domain_id"] == "150"

    # ---- 无效预设：未知变量 / 非法类型 / 未知步骤 / 非 bool 开关 → 拒绝且不改界面 ----
    panel._var_rows["stage"].edit.setText("7")
    protocol.presets.extend([
        Preset(name="坏变量", values={"nope": 1}),
        Preset(name="坏类型", values={"stage": "abc"}),
        Preset(name="坏范围", values={"stage": 999}),
        Preset(name="坏步骤", steps={"ghost": False}),
        Preset(name="坏开关", steps={"gz": "yes"}),
    ])
    panel._rebuild_presets()
    for bad_name, expected in (("坏变量", "nope"), ("坏类型", "stage"), ("坏范围", "stage"),
                               ("坏步骤", "ghost"), ("坏开关", "gz")):
        panel._preset_combo.setCurrentText(bad_name)
        panel._on_apply_preset_clicked()
        assert panel._error_label.isHidden() is False, bad_name
        assert expected in panel._error_label.text(), bad_name
        assert panel._var_rows["stage"].edit.text() == "7", bad_name  # 界面未被部分修改
        assert panel._preset_combo.count() == len(protocol.presets)

    # 去掉故意构造的非法预设（保存协议前会校验 presets），再做保存/保存为预设
    bad_names = {"坏变量", "坏类型", "坏范围", "坏步骤", "坏开关"}
    protocol.presets = [p for p in protocol.presets if p.name not in bad_names]
    panel._rebuild_presets()

    # ---- 保存为预设（同名覆盖；值为原生类型；含全部步骤开关）----
    panel._var_rows["stage"].edit.setText("3")
    panel._var_rows["verbose"].check.setChecked(True)
    panel._var_rows["ros_domain_id"].auto_cb.setChecked(True)  # 回到自动 → 不写入预设 values
    panel.set_step_enabled("gz", False)
    assert panel._save_preset_as("") is False
    assert panel._save_preset_as("我的预设") is True
    mine = next(p for p in protocol.presets if p.name == "我的预设")
    assert mine.values["stage"] == 3 and type(mine.values["stage"]) is int
    assert mine.values["verbose"] is True
    assert "ros_domain_id" not in mine.values  # 仍为自动的变量不写入
    assert mine.steps == {s.id: bool(s.enabled) for s in protocol.steps}
    assert mine.steps["gz"] is False
    assert panel.is_dirty() is True
    assert panel._preset_combo.currentText() == "我的预设"

    # 通过 QInputDialog 入口保存（monkeypatch 对话框）
    monkeypatch.setattr(
        "fast_ros2_launch.gui.protocol_panel.QInputDialog.getText",
        lambda *a, **k: ("来自对话框", True),
    )
    panel._on_save_preset_clicked()
    assert any(p.name == "来自对话框" for p in protocol.presets)
    # 同名再次保存 → 覆盖而不是重复
    count_before = len(protocol.presets)
    panel._save_preset_as("我的预设")
    assert len(protocol.presets) == count_before

    # 保存-重载：presets.steps 完整保存
    assert panel.save() is True
    reloaded = load_protocol(path)
    saved_mine = next(p for p in reloaded.presets if p.name == "我的预设")
    assert saved_mine.steps == mine.steps
    assert saved_mine.values["verbose"] is True


# ---------------------------------------------------------------------------
# 7. set_busy / set_step_states / mark_step
# ---------------------------------------------------------------------------
def test_set_busy_disables_editing_and_keeps_stop(panel, tmp_path):
    protocol, path = _load(panel, tmp_path)
    started = []

    def on_start():
        started.append(True)

    panel.start_requested.connect(on_start)

    panel.set_busy(True, "会话运行中…")
    assert panel._save_btn.isEnabled() is False
    assert panel._start_btn.isEnabled() is False
    assert panel._save_defaults_cb.isEnabled() is False
    assert panel._stop_btn.isEnabled() is True
    # 启动序列 tab 保持只读可滚动；参数/环境页与编辑器禁用
    assert panel._seq_tab.isEnabled() is True
    assert panel._step_list.isEnabled() is True
    assert panel._step_list.dragEnabled() is False
    assert panel._add_exec_btn.isEnabled() is False
    assert panel._add_write_btn.isEnabled() is False
    assert panel._step_editor_scroll.isEnabled() is False
    assert panel._params_tab.isEnabled() is False
    assert panel._env_tab.isEnabled() is False
    assert panel._save_preset_btn.isEnabled() is False
    assert panel._status_label.text() == "会话运行中…"

    # 运行中点勾选框：视觉拨回，模型不变（只读）
    item = panel._step_list.item(0)
    sid = panel.step_ids()[0]
    before_enabled = panel.protocol().step(sid).enabled
    item.setCheckState(Qt.CheckState.Unchecked if before_enabled else Qt.CheckState.Checked)
    assert panel.protocol().step(sid).enabled == before_enabled
    assert item.checkState() == (Qt.CheckState.Checked if before_enabled else Qt.CheckState.Unchecked)

    # 忙碌时：启动信号不发、加步被忽略、保存不写盘
    panel._on_start_clicked()
    assert started == []
    before_ids = panel.step_ids()
    panel.add_step_from_current(kind="run", package="pkg", executable="exe")
    assert panel.step_ids() == before_ids
    assert panel.save() is False

    panel.set_busy(False)
    assert panel._save_btn.isEnabled() is True
    assert panel._start_btn.isEnabled() is True
    assert panel._save_defaults_cb.isEnabled() is True
    assert panel._step_list.dragEnabled() is True
    assert panel._add_exec_btn.isEnabled() is True
    assert panel._add_write_btn.isEnabled() is True
    assert panel._stop_btn.isEnabled() is True
    assert panel._seq_tab.isEnabled() is True
    assert panel._params_tab.isEnabled() is True
    assert panel._env_tab.isEnabled() is True
    assert panel._step_list.isEnabled() is True
    assert panel._status_label.text() in ("已保存", "未保存的修改")

    # 空闲时点击启动 → 发信号；停止始终发信号
    stops = []

    def on_stop():
        stops.append(True)

    panel.stop_requested.connect(on_stop)
    panel._on_start_clicked()
    assert len(started) == 1
    panel._on_stop_clicked()
    assert len(stops) == 1


def test_step_states_are_displayed_and_idempotent(panel, tmp_path):
    _load(panel, tmp_path)

    panel.set_step_states({"gz": "running", "bridge": "done"}, {"gz": "6 秒 settle"})
    assert "running" in panel._step_items["gz"].text()
    assert panel._step_items["gz"].text().startswith("[running]")
    assert "done" in panel._step_items["bridge"].text()
    assert "pending" in panel._step_items["stage-file"].text()
    panel.select_step("gz")
    assert "running" in panel._step_state_label.text()
    assert "6 秒 settle" in panel._step_state_label.text()

    # 幂等：重复调用文本不变
    text_once = panel._step_items["gz"].text()
    panel.set_step_states({"gz": "running", "bridge": "done"}, {"gz": "6 秒 settle"})
    assert panel._step_items["gz"].text() == text_once

    # mark_step 单步更新 + 未知 id 忽略
    panel.mark_step("bridge", "failed", "exit code 1")
    assert "failed" in panel._step_items["bridge"].text()
    panel.select_step("bridge")
    assert "failed" in panel._step_state_label.text()
    assert "exit code 1" in panel._step_state_label.text()
    panel.mark_step("ghost", "failed", "boom")
    assert "ghost" not in panel._step_items

    # 整体替换：未列出的步骤回到 pending；不给 messages → 上一轮消息清空
    panel.set_step_states({"gz": "pending"})
    assert "pending" in panel._step_items["bridge"].text()
    assert "pending" in panel._step_items["gz"].text()
    assert panel._step_state_label.text() == "步骤状态：pending"

    # 运行器可能发出的全部状态都能显示；空 message 覆盖/清除旧消息
    panel.select_step("gz")
    for state in STEP_STATES:
        panel.mark_step("gz", state, "")
        assert state in panel._step_items["gz"].text()
        assert f"步骤状态：{state}" in panel._step_state_label.text()
    panel.mark_step("gz", "ready", "等待 /clock")
    assert "等待 /clock" in panel._step_state_label.text()
    panel.mark_step("gz", "ready")
    assert panel._step_state_label.text() == "步骤状态：ready"

    # 状态变化不置 dirty、不写盘
    assert panel.is_dirty() is False

    # 重新 set_context 后状态清空
    protocol, path = _write_protocol(tmp_path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    assert panel._step_items["gz"].text().startswith("[pending]")
    assert panel._step_state_label.text().startswith("步骤状态：pending")


# ---------------------------------------------------------------------------
# 8. 保存失败：不丢 dirty、不写半文件、default 回滚
# ---------------------------------------------------------------------------
def test_save_failure_keeps_dirty_and_rolls_back(panel, tmp_path):
    protocol, path = _write_protocol(tmp_path)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    original_bytes = open(path, "rb").read()

    # ---- (a) 非法协议：validate 失败 → 不写盘、dirty 保留、default 回滚 ----
    panel._var_rows["stage"].edit.setText("8")
    protocol.steps[0].id = "bad id!"          # 非法 id（空格/感叹号）
    assert panel.save() is False
    assert panel.is_dirty() is True
    assert panel._error_label.isHidden() is False
    assert "保存失败" in panel._error_label.text()
    assert open(path, "rb").read() == original_bytes      # 原文件未被改写
    assert protocol.variable("stage").default == 4        # 写回的 default 已回滚
    assert panel.protocol_path() == path
    # 不产生临时/半文件
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fast_ros2_launch.json"]

    # ---- (b) 只读目录：写盘失败 → dirty 保留、无文件、default 回滚 ----
    protocol.steps[0].id = "stage-file"
    ro = tmp_path / "ro"
    ro.mkdir()
    os.chmod(ro, 0o500)
    try:
        if os.geteuid() == 0:
            pytest.skip("root 可写只读目录，无法验证写盘失败路径")
        assert panel.save(path=str(ro / "fast_ros2_launch.json")) is False
        assert panel.is_dirty() is True
        assert "保存失败" in panel._error_label.text()
        assert list(ro.iterdir()) == []                   # 没留下半文件/临时文件
        assert protocol.variable("stage").default == 4    # 回滚
        assert panel.protocol_path() == path              # 路径没被改成失败目标
    finally:
        os.chmod(ro, 0o755)

    # ---- (c) 变量值无法转成默认值（int 收到 abc）→ 拒绝保存且不写盘 ----
    panel._var_rows["stage"].edit.setText("abc")
    assert panel.save() is False
    assert panel.is_dirty() is True
    assert "保存失败" in panel._error_label.text()
    assert open(path, "rb").read() == original_bytes
    assert protocol.variable("stage").default == 4
    panel._var_rows["stage"].edit.setText("8")

    # ---- 修好后保存成功 → dirty 清、文件更新 ----
    assert panel.save() is True
    assert panel.is_dirty() is False
    assert panel._error_label.isHidden() is True
    assert load_protocol(path).variable("stage").default == 8


# ---------------------------------------------------------------------------
# 9. ProtocolWorker 接线
# ---------------------------------------------------------------------------
class _FakeSession:
    """假的 LaunchSession：只验证 emit 接线与 cancel 转交。"""

    def __init__(self, app_):
        self.emit = None
        self.stop_requested = False
        self.app = app_

    def run(self):
        return "ok"

    def request_stop(self):
        self.stop_requested = True


def test_dirty_changed_signal_transitions(panel, tmp_path):
    """dirty_changed 只在状态变化时发；set_context/save/clear 都能把 dirty 归零。"""
    events = []

    def on_dirty(flag):
        events.append(flag)

    protocol, path = _write_protocol(tmp_path)
    panel.dirty_changed.connect(on_dirty)
    panel.set_context(workspace=str(tmp_path), protocol=protocol, path=path)
    assert events == []                       # 加载干净协议不置 dirty
    panel.set_step_enabled("gz", False)
    assert events == [True]
    panel.set_step_enabled("gz", False)       # 幂等：不重复发
    assert events == [True]
    assert panel.save() is True
    assert events == [True, False]
    panel._var_rows["stage"].edit.setText("8")
    assert events == [True, False, True]
    panel.clear()
    assert events == [True, False, True, False]


def test_protocol_worker_wires_session_emit_and_cancel(app):
    from fast_ros2_launch.gui.protocol_worker import ProtocolWorker

    session = _FakeSession(app)
    worker = ProtocolWorker(session)
    assert worker.session is session
    assert session.emit is not None

    events = []

    def on_event(event):
        events.append(event)

    worker.event.connect(on_event)
    session.emit("runner-event")            # 会话把事件交给 emit → 信号 → 槽
    assert events == ["runner-event"]

    worker.cancel()
    assert session.stop_requested is True
    # 线程未启动：cancel 只置停止标志，不阻塞
    assert worker.isRunning() is False


def test_save_detects_external_change_and_offers_cancel_reload_overwrite(panel, tmp_path, monkeypatch):
    """C1：外部手改协议后点保存 → 不静默覆盖；取消/重新加载/覆盖三路语义。"""
    protocol, path = _load(panel, tmp_path)
    panel.set_step_enabled("gz", False)          # 界面有未保存修改

    def _external_change(remove_extra: bool = False, description: str = "external-1") -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for v in data["variables"]:
            if v["name"] == "stage":
                v["default"] = 9
        if remove_extra:
            data["variables"] = [v for v in data["variables"] if v["name"] != "extra"]
        else:
            data["variables"].append({"name": "extra", "type": "string", "default": "disk"})
        data["description"] = description
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.utime(path, None)

    # 1) 取消：不写盘，外部修改与 dirty 都保留
    _external_change()
    monkeypatch.setattr(panel, "_ask_external_change", lambda: "cancel")
    assert panel.save() is False
    disk = json.loads(Path(path).read_text(encoding="utf-8"))
    assert any(v["name"] == "extra" for v in disk["variables"])
    assert disk["description"] == "external-1"
    assert panel.is_dirty() is True

    # 2) 重新加载：放弃界面修改，加载磁盘版本（含 extra），不写盘
    monkeypatch.setattr(panel, "_ask_external_change", lambda: "reload")
    assert panel.save() is False
    assert panel.protocol() is not None and panel.protocol().variable("extra") is not None
    assert panel.is_dirty() is False
    disk = json.loads(Path(path).read_text(encoding="utf-8"))
    assert disk["description"] == "external-1"

    # 3) 覆盖：外部再改（删 extra / 改 description），确认后写入界面模型（有 extra、回到面板描述）
    panel.set_step_enabled("gz", False)
    _external_change(remove_extra=True, description="external-2")
    monkeypatch.setattr(panel, "_ask_external_change", lambda: "overwrite")
    assert panel.save() is True
    disk = json.loads(Path(path).read_text(encoding="utf-8"))
    assert any(v["name"] == "extra" for v in disk["variables"]), "覆盖保存应写回界面模型（含 extra）"
    assert disk["description"] != "external-2"


def test_step_items_are_not_drop_targets_and_desync_refuses_save(panel, tmp_path):
    """U2：步骤项不能是 drop target（否则 Qt OnItem 拖放会覆盖丢步）；列表/模型不一致必须拒存拒启。"""
    protocol, path = _load(panel, tmp_path)
    item = panel._step_list.item(0)
    assert not (item.flags() & Qt.ItemFlag.ItemIsDropEnabled), "item 不能开启 ItemIsDropEnabled"

    before = Path(path).read_text(encoding="utf-8")
    lost = panel._step_list.takeItem(0)              # 模拟拖放中间态/丢步
    assert lost is not None and panel._list_sync_error()
    assert panel.prepare_start() is None, "列表与模型不一致时必须拒绝启动"
    assert panel.save() is False, "列表与模型不一致时必须拒绝保存"
    assert "不一致" in panel.banner_text()
    assert Path(path).read_text(encoding="utf-8") == before, "拒绝保存不能写盘"
    panel._step_list.insertItem(0, lost)             # 复原（供 fixture 清理）


def test_gui_authoring_blank_draft_custom_steps_ready_and_variables(panel, tmp_path):
    """V2.1 GUI 作者：空态新建 -> exec/write -> ready 编辑 -> 加变量 -> 保存往返。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    panel.set_context(workspace=str(ws), protocol=None, path=None, default_workspace_rel=".")
    assert panel.new_draft_protocol() is True
    assert panel.has_protocol() and panel._stack.currentIndex() == 1
    assert panel._tabs.currentIndex() == 0 and panel.is_dirty() is True
    assert panel.step_ids() == []

    assert panel.add_custom_step("exec") == "exec"
    assert panel.add_custom_step("write") == "write"
    assert panel.step_ids() == ["exec", "write"]

    # exec：名称、settle、argv、ready（此前 ready 只能只读展示）
    panel.select_step("exec")
    panel._step_name_edit.setText("sleep-step")
    panel._step_settle_edit.setText("0.1")
    panel._step_exec_argv_edit.setText("sleep 0.2")
    panel._step_ready_kind.setCurrentText("topic")
    panel._step_ready_name_edit.setText("/clock")
    panel._step_ready_timeout.setValue(2.5)
    panel._step_ready_interval.setValue(0.5)
    panel._flush_editors()
    ex = panel.protocol().step("exec")
    assert ex.name == "sleep-step" and ex.argv == ["sleep", "0.2"]
    assert ex.settle_seconds == 0.1
    assert ex.ready is not None
    assert (ex.ready.kind, ex.ready.name, ex.ready.timeout_seconds, ex.ready.interval_seconds) == \
        ("topic", "/clock", 2.5, 0.5)
    assert "topic /clock" in panel._step_ready_label.text()

    # write：路径与内容
    panel.select_step("write")
    panel._step_write_path_edit.setText("note.txt")
    panel._step_write_content_edit.setPlainText("hello\n")
    panel._flush_editors()
    wr = panel.protocol().step("write")
    assert wr.path == "note.txt" and wr.content == "hello\n"

    # 变量定义：经过公开 add_variable（对话框同一入口）
    assert panel.add_variable(Variable(name="foo", type="string", default="bar", group="测试")) is True
    assert "foo" in panel._var_rows
    assert panel.add_variable(Variable(name="foo", type="string", default="x")) is False

    # 保存 → GUI 生成的 JSON 往返
    assert panel.save() is True
    saved = load_protocol(str(ws / "fast_ros2_launch.json"))
    assert [s.kind for s in saved.steps] == ["exec", "write"]
    assert saved.step("exec").ready is not None and saved.step("exec").ready.name == "/clock"
    assert saved.variable("foo") is not None and saved.variable("foo").default == "bar"
    assert panel.is_dirty() is False
    prepared = panel.prepare_start()
    assert prepared is not None


def test_add_remove_variable_preserves_value_and_prunes_presets(panel, tmp_path):
    """加/删变量不得丢当前界面值；删变量时同步清理预设里对它的覆盖。"""
    protocol, _ = _load(panel, tmp_path)
    panel._var_rows["lr"].edit.setText("0.0005")            # 未保存的当前值
    assert panel.add_variable(Variable(name="extra", type="int", default=3, group="测试"))
    assert panel._var_rows["lr"].edit.text() == "0.0005"
    assert panel._var_rows["extra"].edit.text() == "3"

    protocol.presets[0].values["note"] = "preset-override"
    assert panel.remove_variable("note") is True
    assert panel.protocol().variable("note") is None
    assert "note" not in protocol.presets[0].values
    assert panel._var_rows["lr"].edit.text() == "0.0005"
    assert panel.remove_variable("does-not-exist") is False


def test_variable_dialog_builds_auto_and_enum_variables(app):
    """变量定义对话框：auto 域变量（int/null/区间）与 enum 变量（choices/default）解析正确。"""
    from fast_ros2_launch.gui.protocol_panel import _VariableDialog
    dlg = _VariableDialog(groups=["基础", "训练"])
    dlg._name_edit.setText("domain")
    dlg._group_combo.setCurrentText("基础")
    dlg._auto_combo.setCurrentText("free_ros_domain_id")
    dlg._min_edit.setText("130")
    dlg._max_edit.setText("160")
    dlg._default_edit.setText("")
    var = dlg.variable()
    assert var.name == "domain" and var.type == "int"
    assert var.default is None and var.auto is not None
    assert (var.auto.generator, var.auto.min, var.auto.max) == ("free_ros_domain_id", 130, 160)
    assert (var.min, var.max) == (130, 160)
    dlg.deleteLater()

    dlg2 = _VariableDialog()
    dlg2._name_edit.setText("reward")
    dlg2._type_combo.setCurrentText("enum")
    dlg2._choices_edit.setText("A, B, E")
    dlg2._default_edit.setText("B")
    dlg2._group_combo.setCurrentText("训练")
    var2 = dlg2.variable()
    assert var2.type == "enum" and var2.choices == ["A", "B", "E"] and var2.default == "B"
    dlg2.deleteLater()


def test_protocol_meta_fields_edit_name_workspace_description(panel, tmp_path):
    """协议属性（名称/工作区/说明）必须可编辑并写回模型；保存后重载保留。"""
    protocol, path = _load(panel, tmp_path)
    panel._proto_name_edit.setText("新协议名")
    panel._proto_workspace_edit.setText(" jazzy ")
    panel._proto_desc_edit.setText("一句话说明")
    panel._flush_editors()
    assert protocol.name == "新协议名"
    assert protocol.workspace == "jazzy"
    assert protocol.description == "一句话说明"
    assert panel._title_label.text() == "新协议名"
    assert panel.is_dirty() is True
    panel._proto_workspace_edit.setText(".")
    assert panel.save() is True
    saved = load_protocol(path)
    assert saved.name == "新协议名" and saved.description == "一句话说明"


def _agent_protocol():
    data = _base_dict()
    data["variables"].append({"name": "test_session", "type": "string", "default": ""})
    for role in ("train", "test"):
        data["steps"].append({"id": role, "kind": "exec", "argv": ["echo", role],
                              "enabled": role == "train", "x-agent-mode": role})
    return data


def test_agent_modes_and_missing_session(panel, tmp_path, app):
    proto, path = _load(panel, tmp_path, _agent_protocol())
    assert panel._mode_combo.currentText() == "训练"
    panel._mode_combo.setCurrentText("测试")
    app.processEvents()
    assert panel._tabs.currentIndex() == 1
    assert not proto.step("train").enabled and proto.step("test").enabled
    assert panel.prepare_start() is None
    panel._var_rows["test_session"].edit.setText("run-1")
    assert panel.prepare_start()[2] == {"train"}
    panel._step_items["train"].setCheckState(Qt.CheckState.Checked)
    assert panel._mode_combo.currentText() == "训练"
    assert not proto.step("test").enabled
    panel._mode_combo.setCurrentText("仅仿真")
    assert panel.prepare_start()[2] == {"train", "test"}
    assert panel.save()
    assert load_protocol(path).step("test").extra["x-agent-mode"] == "test"
    panel.set_busy(True)
    assert not panel._mode_combo.isEnabled()
    panel.set_busy(False)
    assert panel._apply_preset(Preset("评估", steps={"test": True}))
    assert panel._mode_combo.currentText() == "测试"
    panel.clear()
    assert panel._mode_combo.isHidden()


def test_agent_modes_reject_conflicting_flags(panel, tmp_path):
    proto, _ = _load(panel, tmp_path, _agent_protocol())
    panel.set_step_enabled("test", True)
    assert panel.prepare_start() is None
    assert "不能同时" in panel.banner_text()
    proto.step("test").extra["x-agent-mode"] = "train"
    assert panel.prepare_start() is None
    assert "最多一个" in panel.banner_text()


def test_agent_algorithm_and_session(panel, tmp_path):
    data = _agent_protocol()
    data["variables"].append({"name": "algorithm", "type": "string", "default": "ddpg"})
    _load(panel, tmp_path, data)
    panel._mode_combo.setCurrentText("测试")
    panel._var_rows["test_session"].edit.setText("examples/td3_0_stage9")
    assert panel.prepare_start() is None
    assert "算法不匹配" in panel.banner_text()
    panel._var_rows["test_session"].edit.setText("examples/ddpg_0_stage9")
    assert panel.prepare_start()
