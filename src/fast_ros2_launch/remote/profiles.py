"""连接记忆。只保存明确列出的非凭据字段，单一自动连接目标。"""

import json
import os
from pathlib import Path
import sys
import tempfile

from .transport import ssh_command


def default_path():
    """Windows 便携版跟随 exe；源码版使用当前配置目录，测试可注入。"""
    if os.environ.get("FRL_CONFIG_DIR"):
        return Path(os.environ["FRL_CONFIG_DIR"]) / "connections.json"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).with_name("connections.json")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "fast_ros2_launch/connections.json"


def _clean(row):
    target = row["target"].strip()
    mode = row["mode"]
    root = row["root"].strip()
    workspace = row.get("workspace", "").strip()
    domain = str(row.get("domain", "")).strip()
    if mode not in ("lite", "managed", "full") or not isinstance(target, str):
        raise ValueError("连接方式无效")
    ssh_command(target, root if mode == "full" else ".")
    if len(workspace) > 4096 or not (workspace or ".").isprintable() or len(target) > 256:
        raise ValueError("工作区或主机名无效")
    if domain and (not domain.isascii() or not domain.isdigit() or int(domain) > 232):
        raise ValueError("ROS 域应在 0 至 232 之间")
    return dict(
        target=target,
        mode=mode,
        root=root,
        workspace=workspace,
        domain=domain,
        watch=row.get("watch") is True and bool(workspace),
        auto=row.get("auto") is True,
        retry=row.get("retry") is True,
    )


class Profiles:
    """管理最近 20 个连接，每台主机保留一份首选配置。"""

    def __init__(self, path=None):
        self.path = path or default_path()

    def load(self):
        """只读取有效结构，损坏时拒绝静默覆盖。"""
        if not self.path.exists():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(rows, list):
                raise ValueError()
            return [_clean(row) for row in rows[:20]]
        except (AttributeError, TypeError, KeyError, ValueError) as exc:
            raise ValueError(f"配置文件格式错误，请检查 {self.path}") from exc

    def update(self, action, data):
        """保存或忘记目标，原子替换文件，返回更新后列表。"""
        target = data["target"].strip()
        rows = [r for r in self.load() if r["target"] != target]
        if action == "remember":
            row = _clean(data)
            if row["auto"]:
                for other in rows:
                    other["auto"] = False
            rows = [row, *rows][:20]
        elif action != "forget":
            raise ValueError("无效操作")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return rows
