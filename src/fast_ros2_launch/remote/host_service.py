"""在 Linux 登录用户下管理 systemd 套接字。通过 SSH 调用，不需要管理员权限。"""

import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import zipfile

HOME = Path.home()
BASE = HOME / ".local/share/fast-ros2-launch/ssh"
UNITS = HOME / ".config/systemd/user"
NAME = "frl-agent.socket"
RUNTIME = Path(f"/run/user/{os.getuid()}")
SOCK = RUNTIME / "frl-agent/session"
TAG = "# Fast ROS 2 Launch managed unit v1\n"
SOCKET = (
    TAG
    + """[Unit]
Description=Fast ROS 2 Launch SSH session socket
[Socket]
ListenStream=%t/frl-agent/session
Accept=yes
SocketMode=0600
DirectoryMode=0700
RemoveOnStop=yes
MaxConnections=8
[Install]
WantedBy=sockets.target
"""
)
SERVICE = (
    TAG
    + """[Unit]
Description=Fast ROS 2 Launch SSH session
[Service]
StandardInput=socket
StandardOutput=socket
StandardError=journal
ExecStart=/usr/bin/python3 -I -u %h/.local/share/fast-ros2-launch/ssh/start.py
WorkingDirectory=%h
KillMode=control-group
TimeoutStopSec=15
UMask=0077
UnsetEnvironment=DISPLAY WAYLAND_DISPLAY SSH_AUTH_SOCK
"""
)
START = (
    TAG
    + """from pathlib import Path
import sys, tempfile, zipfile
with tempfile.TemporaryDirectory(prefix='frl-') as folder:
    with zipfile.ZipFile(Path(__file__).with_name('agent.zip')) as archive:
        archive.extractall(folder)
    sys.path.insert(0, folder)
    from agent import main
    main()
"""
)
FILES = {UNITS / NAME: SOCKET, UNITS / "frl-agent@.service": SERVICE, BASE / "start.py": START}
ARCHIVE = BASE / "agent.zip"
MARK = BASE / "version"


def _ctl(*args, check=True):
    env = dict(os.environ, XDG_RUNTIME_DIR=str(RUNTIME))
    result = subprocess.run(
        ["systemctl", "--user", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=12,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or "systemd 用户服务不可用，请选择临时 SSH")
    return result.stdout.strip()


def _status():
    enabled = _ctl("is-enabled", NAME, check=False) == "enabled"
    active = _ctl("is-active", NAME, check=False) == "active" and SOCK.is_socket()
    installed = all(p.is_file() for p in (*FILES, MARK, ARCHIVE))
    ok = installed and MARK.read_text().strip() == hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()
    return dict(
        installed=installed,
        enabled=enabled,
        active=active,
        verified=ok,
        directory=str(BASE),
        socket=str(SOCK),
        python=sys.version.split()[0],
    )


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def manage(data):
    """查询或改变本产品单元状态，拒绝覆盖同名非产品文件。"""
    if sys.version_info < (3, 10):
        raise ValueError("需要系统 Python 3.10+")
    op = data["op"]
    if op == "status":
        return _status()
    if not RUNTIME.is_dir():
        raise RuntimeError("没有 systemd 用户运行目录，请使用临时模式")
    with (RUNTIME / "frl-agent.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if BASE.is_symlink() or any(p.is_symlink() for p in (*FILES, ARCHIVE, MARK)):
            raise ValueError("安装路径含同名链接，请检查")
        for path in FILES:
            if path.exists() and not path.read_bytes().startswith(TAG.encode()):
                raise ValueError(f"保护同名文件 {path}")
        if (ARCHIVE.exists() or MARK.exists()) and not (BASE / "start.py").exists():
            raise ValueError("安装目录已有其他文件")
        if op == "install":
            archive = base64.b64decode(data["archive"], validate=True)
            with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                if "agent.py" not in bundle.namelist() or bundle.testzip():
                    raise ValueError("脚本包不完整")
            old = {p: p.read_bytes() if p.exists() else None for p in (*FILES, ARCHIVE, MARK)}
            previous = _status()
            try:
                _write(ARCHIVE, archive)
                _write(MARK, hashlib.sha256(archive).hexdigest().encode())
                for path, text in FILES.items():
                    _write(path, text.encode())
                _ctl("daemon-reload")
                _ctl("enable", "--now", NAME)
                if not _status()["active"]:
                    raise RuntimeError("服务未就绪")
            except Exception:
                if not previous["enabled"]:
                    _ctl("disable", "--now", NAME, check=False)
                for p, content in old.items():
                    if content is None:
                        p.unlink(missing_ok=True)
                    else:
                        _write(p, content)
                _ctl("daemon-reload", check=False)
                raise
        elif op in ("enable", "disable"):
            if not _status()["verified"]:
                raise ValueError("请先安装或修复脚本")
            _ctl(op, "--now", NAME)
        elif op == "remove":
            if (UNITS / NAME).exists():
                _ctl("disable", "--now", NAME)
            for p in (*FILES, ARCHIVE, MARK):
                p.unlink(missing_ok=True)
            _ctl("daemon-reload")
            if BASE.is_dir() and not any(BASE.iterdir()):
                BASE.rmdir()
        else:
            raise ValueError("无效的服务操作")
        return _status()


def relay():
    """通过已登录的 SSH 标准流接入当前用户私有的按需实例。"""
    import select

    with socket.socket(socket.AF_UNIX) as conn:
        if not SOCK.is_socket() or SOCK.stat().st_uid != os.getuid():
            raise RuntimeError("托管服务未启动，请在「远端服务」检查或选择临时 SSH")
        conn.connect(str(SOCK))
        while True:
            ready = select.select([0, conn], [], [])[0]
            if 0 in ready:
                part = os.read(0, 65536)
                if not part:
                    return
                conn.sendall(part)
            if conn in ready:
                part = conn.recv(65536)
                if not part:
                    return
                sys.stdout.buffer.write(part)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["relay"]:
            relay()
        else:
            os.umask(0o077)
            print(json.dumps(manage(json.load(sys.stdin))))
    except Exception as exc:
        sys.exit(str(exc))
