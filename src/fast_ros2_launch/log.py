"""启动/运行日志（第 4 轮打底：可观测性）。

任何一次启动（含桌面双击）都落盘到 ~/.cache/fast_ros2_launch/app.log，
便于事后排查「点了没反应」。日志只追加，带时间戳与 PID。
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

__all__ = ["get_logger", "log_dir"]


def log_dir() -> Path:
    """日志目录：`$XDG_CACHE_HOME/fast_ros2_launch`（缺省 `~/.cache/...`），不存在则创建。"""
    base = os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))
    d = Path(base) / "fast_ros2_launch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_logger(name: str = "fast_ros2_launch") -> logging.Logger:
    """取双通道日志器（追加落盘 `app.log` + stderr）。

    幂等：同一 name 已有 handler 时直接返回（重复调用不会叠加 handler）。
    """
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter(
        f"%(asctime)s [%(levelname)s] pid={os.getpid()} %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        fh = logging.FileHandler(log_dir() / "app.log", encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError:
        pass
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger