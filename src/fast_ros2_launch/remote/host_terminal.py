"""交互式 SSH 终端。使用远端 PTY 保持作业控制、信号与终端尺寸。"""

import base64
import fcntl
import json
import os
import pty
import pwd
import select
import signal
import struct
import sys
import termios


def main():
    """读取带长度边界的输入行，原样转出 PTY 字节。"""
    shell = pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm-256color"
        os.environ["COLORTERM"] = "truecolor"
        os.execv(shell, [shell, "-il"])
    pending = b""
    print("FRL-SHELL-1", flush=True)
    try:
        while True:
            ready = select.select([0, fd], [], [])[0]
            if fd in ready:
                part = os.read(fd, 32768)
                if not part:
                    break
                sys.stdout.buffer.write(part)
                sys.stdout.buffer.flush()
            if 0 in ready:
                part = os.read(0, 32768)
                if not part:
                    break
                pending += part
                if len(pending) > 2**20:
                    break
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    msg = json.loads(line)
                    if "cols" in msg:
                        cols = max(10, min(1000, int(msg["cols"])))
                        rows = max(2, min(500, int(msg["rows"])))
                        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                    else:
                        data = memoryview(base64.b64decode(msg["input"], validate=True))
                        while data:
                            data = data[os.write(fd, data) :]
    except OSError:
        pass
    finally:
        os.close(fd)
        try:
            os.kill(pid, signal.SIGHUP)
        except ProcessLookupError:
            pass


if __name__ == "__main__":
    main()
