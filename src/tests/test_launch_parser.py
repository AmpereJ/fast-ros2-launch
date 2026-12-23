"""core.launch_parser 单测：真实 launch 库静态解析参数（无 ROS 环境时自动 skip）。

需要 launch 库可导入（/opt/ros/jazzy 等），否则 skip —— 单元级环境友好。
"""
from pathlib import Path

import pytest

from fast_ros2_launch.core.launch_parser import parse_launch_file_args

try:
    import launch  # noqa: F401
    HAS_LAUNCH = True
except ImportError:
    HAS_LAUNCH = False

pytestmark = pytest.mark.skipif(not HAS_LAUNCH, reason="launch 库不可用（需 ROS 环境）")

_SIMPLE_LAUNCH = '''\
"""test launch: 参数声明覆盖。"""
from launch import LaunchDescription
from launch.substitutions import EnvironmentVariable
from launch.actions import DeclareLaunchArgument


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("sim_time", default_value="false", description="Use sim time"),
        DeclareLaunchArgument("model", description="Robot model (required)"),
        DeclareLaunchArgument("mode", default_value="sim", choices=["sim", "real"],
                              description="Run mode"),
        DeclareLaunchArgument("literal", default_value="$(find pkg)/x"),
        DeclareLaunchArgument("dynamic_default", default_value=EnvironmentVariable("HOME"), description=""),
    ])
'''


def test_parse_simple_launch(tmp_path: Path):
    f = tmp_path / "simple.launch.py"
    f.write_text(_SIMPLE_LAUNCH, encoding="utf-8")
    res = parse_launch_file_args(f)

    assert not res.partial
    assert res.errors == []
    by_name = {a.name: a for a in res.args}
    assert set(by_name) == {"sim_time", "model", "mode", "dynamic_default", "literal"}
    assert not by_name["literal"].default_is_dynamic

    sim = by_name["sim_time"]
    assert sim.default_raw == "false"
    assert sim.required is False
    assert "Use sim time" in sim.description

    model = by_name["model"]
    assert model.default_raw is None
    assert model.required is True
    assert model.inferred_type == "any"

    mode = by_name["mode"]
    assert mode.choices == ["sim", "real"]
    assert mode.inferred_type == "enum"
    assert mode.default_raw == "sim"

    dyn = by_name["dynamic_default"]
    assert dyn.default_is_dynamic is True
    assert dyn.required is False


def test_parse_missing_file(tmp_path: Path):
    res = parse_launch_file_args(tmp_path / "nope.launch.py")
    assert res.partial is True
    assert res.errors  # 静态加载失败有提示
    assert res.args == []


def test_parse_broken_launch(tmp_path: Path):
    f = tmp_path / "broken.launch.py"
    f.write_text("def generate_launch_description(:\n", encoding="utf-8")
    res = parse_launch_file_args(f)
    assert res.partial is True
    assert res.args == []


def test_hanging_python_launch_is_killed(tmp_path):
    path = tmp_path / "hang.launch.py"
    path.write_text("import time\ntime.sleep(30)\n")
    result = parse_launch_file_args(path, timeout=0.8)
    assert result.partial and "超时" in result.errors[0]
