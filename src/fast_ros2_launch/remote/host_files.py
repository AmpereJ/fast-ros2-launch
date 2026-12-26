"""独立的远端文件操作，路径以 JSON 传递。仅编辑已有的普通文本文件。"""

import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

LIMIT = 8 * 1024 * 1024
TEXT = 1024 * 1024


def _regular(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("仅支持普通文件，不跟随文件链接")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("不是普通文件")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"文件超出 {limit // 1048576} MiB 上限")
    return raw, info


def _list(folder, data):
    folder = folder.resolve(strict=True)
    query = data.get("query", "").casefold()
    offset = max(0, int(data.get("offset", 0)))
    rows = []
    with os.scandir(folder) as items:
        for item in items:
            if (item.name.startswith(".") and not data.get("hidden")) or query not in item.name.casefold():
                continue
            try:
                kind = (
                    "link" if item.is_symlink() else "dir" if item.is_dir(follow_symlinks=False) else "file"
                )
            except OSError:
                continue
            rows.append((kind, item.name))
    rows.sort()
    results = []
    for kind, name in rows[offset : offset + 150]:
        try:
            info = (folder / name).lstat()
            results.append(dict(kind=kind, name=name, size=info.st_size, mtime=int(info.st_mtime)))
        except OSError:
            continue
    return dict(path=str(folder), parent=str(folder.parent), rows=results, total=len(rows), offset=offset)


def _read(path):
    raw, info = _regular(path, TEXT)
    if b"\0" in raw:
        raise ValueError("二进制文件请下载")
    text = raw.decode("utf-8-sig")
    crlf = b"\r\n" in raw
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized or (crlf and normalized.count("\n") != text.count("\r\n")):
        raise ValueError("混合换行，请下载后处理")
    return dict(
        text=normalized,
        tag=hashlib.sha256(raw).hexdigest(),
        path=str(path),
        writable=info.st_uid == os.getuid()
        and info.st_nlink == 1
        and os.access(path, os.W_OK)
        and not info.st_mode & 0o7000,
    )


def _put(path, data):
    upload = data["op"] == "upload"
    if upload:
        content = base64.b64decode(data["data"], validate=True)
        mode = 0o600
    else:
        snapshot = _read(path)
        if not snapshot["writable"]:
            raise ValueError("文件只读或包含特殊权限")
        raw, info = _regular(path, TEXT)
        if hashlib.sha256(raw).hexdigest() != data["tag"]:
            raise ValueError("文件已在外部修改，请保留编辑内容并重新打开")
        mode = info.st_mode & 0o777
        content = data["text"].encode()
        if b"\0" in content or b"\r" in content:
            raise ValueError("仅支持 LF 文本")
        if b"\r\n" in raw:
            content = content.replace(b"\n", b"\r\n")
        if raw.startswith(b"\xef\xbb\xbf"):
            content = b"\xef\xbb\xbf" + content
    if len(content) > (LIMIT if upload else TEXT):
        raise ValueError("内容超过大小限制")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
            if upload:
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    raise ValueError("同名文件已存在，上传未覆盖原文件") from None
            else:
                current = path.lstat()
                if (info.st_ino, info.st_ctime_ns) != (current.st_ino, current.st_ctime_ns):
                    raise ValueError("保存冲突，请重新打开")
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return dict(tag=hashlib.sha256(content).hexdigest())


def execute(data):
    """按当前 SSH 用户原有权限浏览、读取、保存、下载、上传或创建目录。"""
    path = Path(data["path"]).expanduser()
    op = data["op"]
    if op == "list":
        return _list(path, data)
    if op == "read":
        return _read(path)
    if op == "download":
        return dict(data=base64.b64encode(_regular(path, LIMIT)[0]).decode())
    if op in ("mkdir", "upload"):
        name = data["name"]
        if not name or name in (".", "..") or "/" in name:
            raise ValueError("请输入单个文件名")
        path = path / name
        if op == "mkdir":
            path.mkdir(mode=0o700)
            return {}
    if op in ("upload", "write"):
        return _put(path, data)
    raise ValueError("未知文件操作")


if __name__ == "__main__":
    try:
        print(json.dumps(execute(json.load(sys.stdin))))
    except Exception as exc:
        sys.exit(str(exc))
