"""共享的 UTF-8 原子写入，写盘失败时保留原文件。"""

import os
import stat
import tempfile
from contextlib import suppress
from pathlib import Path


def atomic_text(path: str | Path, text: str, *, mode: int = 0o600, expected: bytes | None = None) -> None:
    """同目录替换 path，继承已有权限，新文件用 mode。expected 为编辑前原始字节，冲突抛 OSError。"""
    target = Path(path)
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if expected is not None:
            with target.open("rb") as current:
                if current.read(len(expected) + 1) != expected:
                    raise OSError("文件已在外部修改，请复制当前修改后重新打开")
        os.replace(tmp, target)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
    with suppress(OSError):
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
