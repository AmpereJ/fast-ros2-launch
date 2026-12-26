"""Linux SSH 入口。标准输入输出只传 RFB，关 SSH 保留图形会话。"""

import fcntl
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
PREFIX = ROOT / ".venv/remote/usr"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
STATE = CACHE / "fast_ros2_launch/ssh"
SOCK = STATE / "display.sock"
READY = STATE / "ready"
LOG = STATE / "session.log"


def _environment():
    env = os.environ.copy()
    for key in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "SESSION_MANAGER"):
        env.pop(key, None)
    env.update(
        QT_QPA_PLATFORM="xcb",
        XDG_SESSION_TYPE="x11",
        FRL_REMOTE_SESSION="1",
        XAUTHORITY=str(STATE / "Xauthority"),
    )
    if PREFIX.exists():
        for key, value, default in [
            ("PATH", PREFIX / "bin", "/usr/bin:/bin"),
            ("LD_LIBRARY_PATH", PREFIX / "lib/x86_64-linux-gnu", ""),
            ("XDG_DATA_DIRS", PREFIX / "share", "/usr/local/share:/usr/share"),
            ("XDG_CONFIG_DIRS", PREFIX.parent / "etc/xdg", "/etc/xdg"),
        ]:
            env[key] = os.pathsep.join(filter(None, (str(value), env.get(key) or default)))
    return env


def _supervise():
    env = _environment()
    display = next(
        f":{n}"
        for n in range(101, 201)
        if not Path(f"/tmp/.X{n}-lock").exists() and not Path(f"/tmp/.X11-unix/X{n}").exists()
    )
    env["DISPLAY"] = display
    auth = Path(env["XAUTHORITY"])
    auth.write_bytes(b"")
    subprocess.run(
        ["xauth", "-q"], input=f"add {display} . {secrets.token_hex(16)}\n", text=True, env=env, check=True
    )
    children = []

    def start(*args):
        child = subprocess.Popen(args, env=env, cwd=STATE if args[0] == "Xtigervnc" else ROOT)
        children.append(child)
        return child

    try:
        server = start(
            "Xtigervnc",
            display,
            "-auth",
            auth,
            "-nolisten",
            "tcp",
            "-rfbunixpath",
            SOCK.name,
            "-rfbunixmode",
            "0600",
            "-rfbport",
            "-1",
            "-SecurityTypes",
            "None",
            "-desktop",
            "Fast ROS 2 Launch",
            "-geometry",
            "1600x960",
            "-depth",
            "24",
            "-AlwaysShared",
            "-SendPrimary=0",
            "-SetPrimary=0",
        )
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("Xtigervnc 启动失败")
            if (
                SOCK.exists()
                and subprocess.run(["xdpyinfo"], env=env, stdout=subprocess.DEVNULL).returncode == 0
            ):
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("X11 未就绪")
        wm = start("openbox", "--sm-disable")
        start("tigervncconfig", "-nowin")
        app = start("dbus-run-session", "--", ROOT / "scripts/fast-ros2-launch.sh")
        time.sleep(0.6)
        if any(p.poll() is not None for p in (wm, app, server)):
            raise RuntimeError("图形组件异常退出")
        READY.write_text(display)
        app.wait()
    finally:
        READY.unlink(missing_ok=True)
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        SOCK.unlink(missing_ok=True)
        auth.unlink(missing_ok=True)


def _ensure():
    env = _environment()
    required = ["xauth", "xdpyinfo", "Xtigervnc", "openbox", "tigervncconfig", "dbus-run-session"]
    missing = [exe for exe in required if not shutil.which(exe, path=env["PATH"])]
    if missing or not (ROOT / ".venv/bin/python").exists():
        raise RuntimeError(f"请在远端完成安装，检查 .venv 和依赖 {missing}")
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            daemon = None
        else:
            READY.unlink(missing_ok=True)
            SOCK.unlink(missing_ok=True)
            with LOG.open("w") as log:
                daemon = subprocess.Popen(
                    [sys.executable, __file__, "--session"],
                    cwd=ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    pass_fds=(lock.fileno(),),
                    start_new_session=True,
                )
    for _ in range(150):
        if daemon and daemon.poll() is not None:
            break
        if READY.exists() and SOCK.exists():
            return
        time.sleep(0.1)
    raise RuntimeError(f"远端桌面启动失败，请查看 {LOG} 及其上级目录的 launch.log")


def _relay():
    with socket.socket(socket.AF_UNIX) as conn:
        os.chdir(STATE)
        conn.connect(SOCK.name)

        def upload():
            try:
                while data := os.read(0, 65536):
                    conn.sendall(data)
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        threading.Thread(target=upload, daemon=True).start()
        while data := conn.recv(65536):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077:
        sys.exit(f"需要当前账户专用的 0700 目录 {STATE}")
    if sys.argv[1:] == ["--session"]:
        _supervise()
    else:
        try:
            _ensure()
            _relay()
        except (RuntimeError, OSError) as exc:
            sys.exit(str(exc))
