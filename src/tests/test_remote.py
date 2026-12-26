"""SSH 参数、回环鉴权、临时代码包与轻量任务的生命周期。"""

import asyncio
import json
import shlex
import subprocess
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from fast_ros2_launch.core.protocol import Protocol, Step, EnvironmentSpec, save_protocol
from fast_ros2_launch.remote import client
from fast_ros2_launch.remote.agent import Agent
from fast_ros2_launch.remote.payload import payload
from fast_ros2_launch.remote.transport import ssh_command


@pytest.mark.parametrize(
    "bad", ["-oProxyCommand=x", "host -V", "user@-t", "a@b@c", "bad\nhost", "host;id", ""]
)
def test_host(bad):
    with pytest.raises(ValueError):
        ssh_command(bad, "~/robot")


def test_command():
    root = "~/中文目录/a'b; echo $(date)"
    argv = ssh_command("dev@host-2", root)
    assert argv[-3:-1] == ["--", "dev@host-2"]
    assert "-oStrictHostKeyChecking=yes" in argv
    assert "-oBatchMode=yes" in argv
    assert shlex.split(argv[-1])[:3] == ["cd", "--", root[2:]]
    with pytest.raises(ValueError):
        ssh_command("host", "/tmp/\n")


def test_loopback(monkeypatch):
    monkeypatch.setattr(client, "_assets", lambda: {"index.html": b"html"})

    async def run():
        bridge = client.Client("127.0.0.1:8000", "pi", "~/robot")
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", bridge.serve)
        async with TestClient(TestServer(app)) as http:
            assert (await http.get("/")).status == 403
            headers = {"Host": bridge.address, "Origin": "http://invalid", "X-FRL": bridge.token}
            assert (await http.post("/alive", headers=headers)).status == 403
            headers["Origin"] = "http://" + bridge.address
            assert (await http.post("/alive", headers=headers)).status == 200
            headers.pop("X-FRL")
            assert (await http.post("/alive", headers=headers)).status == 403
            ws = await http.ws_connect("/session", headers=headers)
            await ws.send_json(dict(token="wrong", target="pi", root="."))
            await ws.receive()
            assert ws.closed and not bridge.active

    asyncio.run(run())


def test_no_install(tmp_path):
    import os

    command, body = payload()
    messages = [
        {"op": "scan", "path": str(tmp_path)},
        {"op": "open", "path": "note.yaml"},
        {"op": "save", "path": "note.yaml", "text": "远程\n"},
    ]
    (tmp_path / "note.yaml").write_bytes(b"old\r\n")
    command = shlex.split(command)
    assert command[:2] == ["exec", "python3"]
    result = subprocess.run(
        [sys.executable, *command[2:]],
        cwd=tmp_path,
        env=dict(os.environ, TMPDIR=str(tmp_path)),
        input=body + b"".join(json.dumps(m).encode() + b"\n" for m in messages),
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert result.stdout.startswith(b"FRL-AGENT-1\n")
    assert (tmp_path / "note.yaml").read_bytes() == "远程\r\n".encode()
    assert not list(tmp_path.glob("frl-*"))


def test_agent_stop_and_conflict(tmp_path):
    proto = Protocol(
        str(tmp_path / "fast_ros2_launch.json"),
        name="test",
        environment=EnvironmentSpec(setups=[]),
        steps=[Step("wait", "exec", argv=[sys.executable, "-c", "import time; time.sleep(60)"])],
    )
    save_protocol(proto)
    agent = Agent()
    agent.dispatch(dict(op="scan", path=str(tmp_path)))
    (tmp_path / "test.yaml").write_text("old")
    agent.dispatch(dict(op="open", path="test.yaml"))
    (tmp_path / "test.yaml").write_text("other")
    with pytest.raises((ValueError, RuntimeError, OSError)):
        agent.dispatch(dict(op="save", path="test.yaml", text="new"))
    assert (tmp_path / "test.yaml").read_text() == "other"
    with pytest.raises(ValueError):
        agent.dispatch(dict(op="files", path=".."))
    try:
        agent.dispatch(dict(op="launch", steps=["wait"], values={}))
        for _ in range(100):
            if agent.manager.all():
                break
            time.sleep(0.03)
        assert agent.manager.all()[0].running
        with pytest.raises(ValueError):
            agent.dispatch(dict(op="build", package=""))
    finally:
        agent.stop()
        agent.thread.join(10)
    assert not agent.busy and not agent.manager.all()[0].running


def test_launch_from_scan(tmp_path, monkeypatch):
    src = tmp_path / "src/robot"
    src.mkdir(parents=True)
    (src / "package.xml").write_text("<package><name>robot</name></package>")
    (src / "demo.launch.py").write_text("# demo")
    agent = Agent()
    agent.dispatch(dict(op="scan", path=str(tmp_path)))
    assert agent.targets[0][1].package == "robot"
    monkeypatch.setattr(agent, "_work", lambda: None)
    agent.dispatch(dict(op="run", index=0, args={"value": "robot"}))
    agent.thread.join()
