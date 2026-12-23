# 参与贡献

欢迎 issue 与 pull request。提之前先看下面几条，能省掉来回。

## 报告问题

- 环境：Ubuntu 版本、ROS 2 发行版（`echo $ROS_DISTRO`）、Python 版本、PyQt6 版本。
- 复现：最小工作区（哪些包/launch 文件）、点了什么、期望什么、实际什么。
- 证据：`~/.cache/fast_ros2_launch/app.log`（GUI 异常栈）与 `launch.log`（启动包装器），
  以及 `ros2 launch` / `ros2 run` 的原始输出。日志贴关键片段即可，别贴整本。
- 非 ROS 相关的问题，先确认 `ruff check src/` 与 `python -m pytest -q` 是绿的。

## 开发环境

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[gui,dev]"
```

需要 ROS 2 的测试（launch 参数解析）在没有 `/opt/ros/<distro>` 的环境会自动 skip，不算失败。

```bash
# 代码规范（必须零问题）
.venv/bin/ruff check src/

# 单测（offscreen，无需显示器）
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q

# 装了 ROS 2 之后的全量回归
source /opt/ros/jazzy/setup.bash && QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
```

## 代码约定

- `core/` 不 import Qt（保持可单测、可移植）；`gui/` 只依赖 `core/`，方向单向。
- 公共函数/类必须有 docstring，写清「做什么 + 参数含义 + 返回/异常」，数值参数写单位。
- 主题颜色一律走 `gui/themes.py` 的 `TOKENS`，禁止手写魔法色。
- 进程只能按进程组/句柄清理，禁止 `pkill -f` 批量误杀。
- 新增模块要补 `docs/ARCHITECTURE.md` 的模块表。
- 行为变更请同步更新 `docs/PROTOCOL.md`（协议格式）或 `README.md`（用户可见行为）。

## 提交与 PR

- 一个 PR 一件事，附上「为什么」与验证方式（命令 + 输出）。
- 改了行为就补测试；修了 bug 就写回归测试。
- 代码规范与测试都必须绿。
- 协议格式（`fast_ros2_launch.json`）的改动属于破坏性变更，需要单独讨论。

## 安全边界

本工具会执行 `ros2 launch` / `ros2 run`，会运行工程里的 Python launch 代码，
也能按协议执行 `exec` 与写文件。**只打开自己信任的工程**——协议文件等价于工程里的脚本。
