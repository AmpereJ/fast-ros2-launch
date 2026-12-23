"""gui.arg_form 状态逻辑回归（offscreen）。

第 3 轮纠错：分离「未选择」与「已选零参数 launch」两态——
零参数 launch 仍可启动；占位仅在未选择时显示。
"""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fast_ros2_launch.core.launch_args import LaunchArg  # noqa: E402
from fast_ros2_launch.gui.arg_form import ArgForm  # noqa: E402


def test_clear_selection_shows_placeholder_disables_launch(app):
    f = ArgForm()
    f.clear_selection()
    assert not f._empty.isHidden()      # 占位可见
    assert f._scroll.isHidden()         # 表单区隐藏
    assert not f._launch_btn.isEnabled()  # 未选择不可启动


def test_zero_arg_launch_is_launchable_no_placeholder(app):
    f = ArgForm()
    f.set_args([], title="launch/sim.launch.py", launchable=True)
    assert f._empty.isHidden()          # 已选中 → 占位必须隐藏（修矛盾）
    assert f._launch_btn.isEnabled()    # 零参数 launch 仍可启动（修误禁用）
    assert "未声明参数" in f._hint.text()


def test_with_args_shows_form(app):
    f = ArgForm()
    f.set_args([LaunchArg(name="rate", default_raw="1.0")], title="x.launch.py")
    assert f._empty.isHidden()
    assert not f._scroll.isHidden()
    assert f._launch_btn.isEnabled()
    assert "rate" in f._widgets


def test_launchable_false_disables(app):
    f = ArgForm()
    f.set_args([], title="解析失败", launchable=False)
    assert not f._launch_btn.isEnabled()


def test_collect_skips_default(app):
    f = ArgForm()
    f.set_args([LaunchArg(name="sim", default_raw="true")], title="x")
    assert f.collect() == {}            # 与默认相同 → 不传
    f._widgets["sim"].setChecked(False)
    assert f.collect() == {"sim": "false"}

def test_raw_unbalanced_quote_does_not_raise(app):
    """回归：自由输入里奇数引号曾让 shlex 抛 ValueError → 按钮槽内未捕获 → 进程 abort。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    f = ArgForm()
    f.set_args([LaunchArg(name="world", default_raw="x")], title="t")
    f._toggle_raw(True)
    f._raw_edit.setText('world:="abc')
    got = f.collect()                      # 不得抛异常
    assert isinstance(got, dict)
    assert f.last_error and "引号" in f.last_error
    # 合法输入后错误应被清除
    f._raw_edit.setText('world:="abc"')
    assert f.collect() == {"world": "abc"}
    assert f.last_error is None


def test_missing_required_reports_unfilled(app):
    """回归：必填参数留空时不再直接启动，而是可查询到缺失项。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    f = ArgForm()
    req = LaunchArg(name="speed", default_raw=None, required=True)
    opt = LaunchArg(name="count", default_raw="1")
    f.set_args([req, opt], title="t")
    assert f.missing_required() == ["speed"]
    f._widgets["speed"].setText("2.5")
    assert f.missing_required() == []


def test_bool_default_comparison_case_insensitive(app):
    """bool 默认值写成 Python 风格 True/False 时不应被误判为"改过"。"""
    from fast_ros2_launch.core.launch_args import LaunchArg
    f = ArgForm()
    f.set_args([LaunchArg(name="use_sim_time", default_raw="False")], title="t")
    assert f.collect() == {}, "未改动时不应传出参数"


def test_oversized_int_uses_text_input_not_clamped(app):
    """回归：超出 int32 的默认值曾被 QSpinBox 静默 clamp → 未改也传出错值。"""
    from PyQt6.QtWidgets import QLineEdit
    from fast_ros2_launch.core.launch_args import LaunchArg
    f = ArgForm()
    f.set_args([LaunchArg(name="big", default_raw="1099511627776")], title="t")
    assert isinstance(f._widgets["big"], QLineEdit)
    assert f.collect() == {}, "未改动不应传出参数（更不能是被 clamp 的值）"


def test_high_precision_float_uses_text_input(app):
    """回归：6 位小数的 QDoubleSpinBox 会舍入更高精度的默认值。"""
    from PyQt6.QtWidgets import QLineEdit
    from fast_ros2_launch.core.launch_args import LaunchArg
    f = ArgForm()
    f.set_args([LaunchArg(name="prec", default_raw="0.123456789")], title="t")
    assert isinstance(f._widgets["prec"], QLineEdit)
    assert f.collect() == {}
    f._widgets["prec"].setText("0.987654321")
    assert f.collect() == {"prec": "0.987654321"}


def test_theme_apply_and_current_tokens(app):
    """回归：themes.apply_theme 曾因漏定义 _CURRENT 直接在启动时 NameError。"""
    from fast_ros2_launch.gui import themes
    themes.apply_theme(app, "light")
    assert themes.current_tokens()["success_green"]
    assert len(themes.build_qss("dark")) > 1000
    themes.apply_theme(app, "dark")
    assert themes.current_tokens() is themes.TOKENS["dark"]
    themes.apply_theme(app, "light")
