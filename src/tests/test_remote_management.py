"""远程管理回归。所有文件和用户服务均隔离，不修改真实配置或 systemd。"""

import asyncio
import base64
import importlib.util
import json
import os
import subprocess
import sys

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from fast_ros2_launch.remote import client, host_service, host_files, host_terminal
from fast_ros2_launch.remote.profiles import Profiles
from fast_ros2_launch.remote.payload import payload

ROW = dict(
    target="user@robot", mode="managed", root="~/frl", watch=True, workspace="~/ws", domain="12", auto=True
)


def test_saved_fields(tmp_path):
    store = Profiles(tmp_path / "list")
    store.update("remember", dict(ROW, password="private", token="secret"))
    assert "private" not in store.path.read_text() and "secret" not in store.path.read_text()
    assert store.path.stat().st_mode & 0o077 == 0
    store.update("remember", dict(ROW, target="second"))
    assert [r["auto"] for r in store.load()] == [True, False]
    store.update("forget", ROW)
    assert [r["target"] for r in store.load()] == ["second"]
    store.path.write_text("broken")
    with pytest.raises(ValueError):
        store.update("remember", ROW)
    assert store.path.read_text() == "broken"


@pytest.mark.parametrize(
    "bad", [dict(target="-option"), dict(mode="bad"), dict(domain="233"), dict(root="\n", mode="full")]
)
def test_invalid_profile(tmp_path, bad):
    with pytest.raises(ValueError):
        Profiles(tmp_path / "list").update("remember", dict(ROW, **bad))


def test_file_tools(tmp_path):
    run = host_files.execute
    run(dict(op="mkdir", path=str(tmp_path), name="新目录"))
    path = tmp_path / "新目录"
    raw = b"\xef\xbb\xbfhello\r\n"
    put = dict(op="upload", path=str(path), name="a b", data=base64.b64encode(raw).decode())
    run(put)
    with pytest.raises(ValueError):
        run(put)
    with pytest.raises(ValueError):
        run(dict(put, name="../elsewhere"))
    doc = path / "a b"
    doc.chmod(0o640)
    data = run(dict(path=str(doc), op="read"))
    assert data["text"] == "hello\n"
    save = dict(op="write", path=str(doc), tag=data["tag"], text="你好\n")
    run(save)
    expected = b"\xef\xbb\xbf" + "你好\r\n".encode()
    assert doc.read_bytes() == expected and doc.stat().st_mode & 0o777 == 0o640
    assert base64.b64decode(run(dict(op="download", path=str(doc)))["data"]) == expected
    with pytest.raises(ValueError, match="外部修改"):
        run(save)
    assert doc.read_bytes() == expected


def test_special_files(tmp_path):
    for name in ["fifo", "link", "dir", "huge"]:
        path = tmp_path / name
        if name == "fifo":
            os.mkfifo(path)
        elif name == "link":
            path.symlink_to(tmp_path / "fifo")
        elif name == "dir":
            path.mkdir()
        else:
            with path.open("wb") as f:
                f.truncate(host_files.LIMIT + 1)
        with pytest.raises(ValueError):
            host_files.execute(dict(op="download", path=str(path)))


def test_paged_directory(tmp_path):
    for i in range(155):
        (tmp_path / str(i)).touch()
    (tmp_path / ".internal").touch()
    data = dict(op="list", path=str(tmp_path))
    assert len(host_files.execute(data)["rows"]) == 150
    assert len(host_files.execute(dict(data, offset=150))["rows"]) == 5
    assert host_files.execute(dict(data, hidden=True, query="INTER"))["total"] == 1


def test_scoped_service(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = importlib.util.spec_from_file_location("isolated", host_service.__file__)
    svc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(svc)
    assert svc.BASE.is_relative_to(tmp_path)
    svc.RUNTIME = tmp_path

    def fail(*args, check=True):
        if args[0] == "enable":
            raise RuntimeError("offline")
        return ""

    svc._ctl = fail
    archive = payload()[1].split(b"\n", 1)[1]
    request = dict(op="install", archive=base64.b64encode(archive).decode())
    with pytest.raises(RuntimeError, match="offline"):
        svc.manage(request)
    assert not svc.ARCHIVE.exists() and not any(p.exists() for p in svc.FILES)
    other = svc.UNITS / svc.NAME
    other.write_text("unrelated")
    for op in ["install", "remove", "disable"]:
        with pytest.raises(ValueError, match="保护"):
            svc.manage(dict(request, op=op))
    assert other.read_text() == "unrelated"


def test_private_socket_only():
    assert "ListenStream=%t/" in host_service.SOCKET
    assert "SocketMode=0600" in host_service.SOCKET
    assert "Accept=yes" in host_service.SOCKET
    assert "StandardInput=socket" in host_service.SERVICE
    assert "KillMode=control-group" in host_service.SERVICE


def test_terminal_interactive(tmp_path):
    # 使用不加载用户初始化文件的测试 shell，控制字符经 PTY 传递。
    code = f"""import runpy,pwd,types
pwd.getpwuid=lambda _:types.SimpleNamespace(pw_shell='/bin/sh')
runpy.run_path({host_terminal.__file__!r},run_name='__main__')"""
    env = dict(os.environ, HOME=str(tmp_path), HISTFILE="/dev/null")
    proc = subprocess.Popen(
        [sys.executable, "-I", "-u", "-c", code], env=env, stdin=-1, stdout=-1, cwd=tmp_path
    )

    def send(data):
        proc.stdin.write((json.dumps(data) + "\n").encode())
        proc.stdin.flush()

    try:
        assert proc.stdout.readline() == b"FRL-SHELL-1\n"
        send({"rows": 33, "cols": 91})
        send({"input": base64.b64encode(b"stty size; tty; exit\n").decode()})
        proc.wait(timeout=6)
        out = proc.stdout.read()
        assert b"33 91" in out and b"/dev/pts/" in out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_action_auth(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "_assets", lambda: {})
    monkeypatch.setenv("FRL_CONFIG_DIR", str(tmp_path))

    async def run():
        bridge = client.Client("127.0.0.1:8345", "", "")
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", bridge.serve)
        async with TestClient(TestServer(app)) as http:
            data = dict(ROW, op="remember")
            headers = {"Host": bridge.address, "Origin": "http://" + bridge.address}
            assert (await http.post("/action", headers=headers, json=data)).status == 403
            headers["X-FRL"] = bridge.token
            headers["Origin"] = "http://other"
            assert (await http.post("/action", headers=headers, json=data)).status == 403
            assert not bridge.profiles.path.exists()
            headers["Origin"] = "http://" + bridge.address
            assert (await http.post("/action", headers=headers, json=data)).status == 200
            assert bridge.profiles.load()[0]["target"] == ROW["target"]
            assert (await http.post("/action", headers=headers, json=dict(data, op="unknown"))).status == 400

    asyncio.run(run())
