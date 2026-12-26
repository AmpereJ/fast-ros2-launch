"""OpenSSH 二进制通道。主机密钥、用户认证由系统 OpenSSH 管理。"""

import asyncio
import base64
import json
from contextlib import asynccontextmanager, suppress
import os
from pathlib import Path
import re
import shlex
import subprocess

from .payload import payload


def ssh_command(target: str, root: str) -> list[str]:
    """从 SSH 别名或 user@host、远端绝对或 home 相对目录构造 argv，拒绝选项和控制符。"""
    if not re.fullmatch(r"(?:[\w][\w.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*", target, re.ASCII):
        raise ValueError("请填 SSH 别名、主机名或 user@host。自定义端口请用 SSH 配置。")
    root = root.removeprefix("~/")
    if not root or not root.isprintable() or root.startswith("~"):
        raise ValueError("请输入远端软件目录，例如 ~/Codes/ROS/fast-ros2-launch")
    command = f"cd -- {shlex.quote(root)} && exec python3 scripts/frl-session.py"
    ssh = "ssh"
    if os.name == "nt":
        # 部分 Win32-OpenSSH 版本接入双向管道会阻塞，优先使用 Git 的 OpenSSH。
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/ssh.exe"
        native = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
        ssh = str(git if git.is_file() else native)
    return [
        ssh,
        "-T",
        "-x",
        "-a",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oClearAllForwardings=yes",
        "-oConnectTimeout=10",
        "-oServerAliveInterval=10",
        "-oServerAliveCountMax=3",
        "--",
        target,
        command,
    ]


async def _drain(reader, errors):
    while data := await reader.read(4096):
        errors.extend(data)
        del errors[:-4096]


def _script(name):
    code = Path(__file__).with_name("host_" + name + ".py").read_text(encoding="utf-8")
    return "exec /usr/bin/python3 -I -u -c " + shlex.quote(code)


async def _open(argv):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    pipe = asyncio.subprocess.PIPE
    return await asyncio.create_subprocess_exec(
        *argv, stdin=pipe, stdout=pipe, stderr=pipe, creationflags=flags
    )


async def command(data):
    """通过独立 SSH 执行固定操作，参数只经 stdin 发送。每次限时 45 秒。"""
    op = data["op"]
    argv = ssh_command(data["target"], ".")
    if op in ("status", "install", "remove", "enable", "disable"):
        argv[-1] = _script("service")
        data = {"op": op}
        if op == "install":
            data["archive"] = base64.b64encode(payload()[1].split(b"\n", 1)[1]).decode()
    elif op in ("list", "read", "download", "write", "mkdir", "upload"):
        argv[-1] = _script("files")
    else:
        raise ValueError("未知操作")
    proc = await _open(argv)
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(data, ensure_ascii=False).encode()), 45)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    if proc.returncode:
        raise ValueError(err[-2048:].decode("utf-8", "replace").strip() or "SSH 操作失败")
    return json.loads(out)


@asynccontextmanager
async def tunnel(target, root, *, mode="full"):
    """建立图形、临时代理、按需服务或 PTY 通道，验证握手并回收子进程。"""
    headers = {
        "lite": b"FRL-AGENT-1\n",
        "managed": b"FRL-AGENT-1\n",
        "terminal": b"FRL-SHELL-1\n",
        "full": b"RFB 003.008\n",
    }
    expected = headers[mode]
    argv = ssh_command(target, root if mode == "full" else ".")
    if mode == "lite":
        argv[-1], body = payload()
    elif mode == "managed":
        argv[-1] = _script("service") + " relay"
    elif mode == "terminal":
        argv[-1] = _script("terminal")
    proc = await _open(argv)
    errors = bytearray()
    task = asyncio.create_task(_drain(proc.stderr, errors))
    try:
        try:
            if mode == "lite":
                proc.stdin.write(body)
                await asyncio.wait_for(proc.stdin.drain(), 15)
            banner = await asyncio.wait_for(proc.stdout.readexactly(len(expected)), 35)
        except (asyncio.IncompleteReadError, BrokenPipeError, ConnectionResetError):
            await asyncio.wait_for(task, 2)
            raise ValueError(errors.decode("utf8", "replace").strip() or "SSH 会话已结束") from None
        if banner != expected:
            raise ValueError("远端握手异常，请检查登录脚本是否额外输出了文字")
        yield proc, banner if mode == "full" else b""
    finally:
        proc.stdin.close()
        if proc.returncode is None:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 10 if mode == "lite" else 1.5)
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await proc.communicate()
