"""pytest 全局夹具：**整个会话只创建一个 QApplication**。

为什么必须这样：PyQt6 在 `QApplication` 被销毁后再次创建，会出现随机 abort/段错误
（进程退出期最明显）。此前各测试文件各自 `QApplication.instance() or QApplication([])`，
module-scope 夹具结束后对象被 GC → 跑全量时偶发崩溃（v0.9.0 实测 ~5%）。

同时这里统一设置：
- `QT_QPA_PLATFORM=offscreen`：无显示器也能跑 GUI 逻辑
- `FRL_CONFIG_DIR`：指向临时目录，**绝不碰用户真实 workspaces.json**（配置目录约定）
"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FRL_CONFIG_DIR", tempfile.mkdtemp(prefix="frl-test-config-"))

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session")
def app():
    """会话级 QApplication（不销毁，避免 PyQt 重建崩溃）。"""
    return QApplication.instance() or QApplication([])

