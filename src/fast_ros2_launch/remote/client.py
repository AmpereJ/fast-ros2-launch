"""浏览器仅访问随机回环端口，凭本次启动口令经 OpenSSH 转发完整图形会话。"""

import argparse
import asyncio
import json
from pathlib import Path
import secrets
import socket
import sys
import tarfile
import time
import webbrowser

from aiohttp import web, WSMsgType
from fast_ros2_launch.remote.transport import tunnel, command
from fast_ros2_launch.remote.profiles import Profiles

BASE = Path(__file__).parent
DEFAULT_ROOT = "~/Codes/ROS/fast-ros2-launch"


def _assets():
    files = {p.name: p.read_bytes() for p in (BASE / "web").iterdir() if p.is_file()}
    with tarfile.open(BASE / "novnc.tgz") as tar:
        for entry in tar:
            if entry.isfile() and entry.name.endswith((".js", ".txt")):
                files[entry.name.removeprefix("package/")] = tar.extractfile(entry).read()
    for name, entries in {
        "xterm": ["lib/xterm.js", "css/xterm.css", "LICENSE"],
        "addon-fit": ["lib/addon-fit.js", "LICENSE"],
    }.items():
        with tarfile.open(BASE / (name + ".tgz")) as tar:
            for entry in entries:
                files[name + "/" + entry] = tar.extractfile("package/" + entry).read()
    return files


async def _download(ws, proc):
    while data := await proc.stdout.read(65536):
        await ws.send_bytes(data)


async def _upload(ws, proc):
    async for message in ws:
        if message.type != WSMsgType.BINARY:
            break
        proc.stdin.write(message.data)
        await proc.stdin.drain()


async def _keepalive(ws, proc):
    while True:
        await asyncio.sleep(15)
        proc.stdin.write(b'{"op":"ping"}\n')
        await proc.stdin.drain()


async def _bridge(ws, proc, banner, mode):
    await ws.send_str("ready")
    if banner:
        await ws.send_bytes(banner)
    funcs = (_upload, _download, _keepalive) if mode in ("lite", "managed") else (_upload, _download)
    tasks = [asyncio.create_task(fn(ws, proc)) for fn in funcs]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[1] in done and not ws.closed:
            try:
                code = await asyncio.wait_for(proc.wait(), 1)
            except asyncio.TimeoutError:
                code = 1
            await ws.close(code=1000 if code == 0 else 1011)
    finally:
        for job in tasks:
            job.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class Client:
    """每个实例只监听本机，校验 Host、Origin 与随机口令。"""

    def __init__(self, address, target, root):
        self.address = address
        self.token = secrets.token_urlsafe(32)
        self.defaults = {"target": target, "root": root}
        self.last = time.monotonic()
        self.active = 0
        self.files = _assets()
        self.profiles = Profiles()
        self.defaults["explicit"] = False

    async def serve(self, request):
        """仅提供内存内资源、会话保活和 SSH 通道。"""
        if request.host != self.address:
            raise web.HTTPForbidden()
        if request.path in ("/session", "/alive", "/action"):
            if request.headers.get("Origin") != f"http://{self.address}":
                raise web.HTTPForbidden()
            if request.path == "/session":
                return await self.session(request)
            if request.method != "POST" or request.headers.get("X-FRL") != self.token:
                raise web.HTTPForbidden()
            self.last = time.monotonic()
            if request.path == "/action":
                return await self.action(request)
            return web.json_response(self.defaults)
        path = request.path[1:] or "index.html"
        if path not in self.files:
            raise web.HTTPNotFound()
        mime = {".js": "text/javascript", ".html": "text/html", ".css": "text/css"}
        return web.Response(
            body=self.files[path],
            content_type=mime.get(Path(path).suffix, "text/plain"),
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                "img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                f"connect-src 'self' ws://{self.address}; object-src 'none'",
            },
        )

    async def action(self, request):
        """本机配置和远端操作也需同源随机口令。"""
        try:
            data = await asyncio.wait_for(request.json(), 12)
            if not isinstance(data, dict):
                raise ValueError("无效请求")
            op = data["op"]
            if op == "profiles":
                return web.json_response(dict(profiles=self.profiles.load()))
            if op in ("remember", "forget"):
                return web.json_response(dict(profiles=self.profiles.update(op, data)))
            return web.json_response(await command(data))
        except (OSError, asyncio.TimeoutError, KeyError, ValueError, AttributeError, TypeError) as exc:
            return web.json_response(dict(error=str(exc) or "操作超时，请核对远端状态"), status=400)

    async def session(self, request):
        """认证后连接 SSH，一条 WebSocket 绑定一个子进程，失败反馈 stderr。"""
        ws = web.WebSocketResponse(max_msg_size=8 * 2**20, heartbeat=30, compress=False)
        await ws.prepare(request)
        try:
            data = await asyncio.wait_for(ws.receive_json(), 8)
            if not isinstance(data, dict) or data.get("token") != self.token:
                return ws
            self.active += 1
            try:
                mode = data.get("mode", "lite" if data.get("lite") else "full")
                async with tunnel(str(data["target"]), str(data.get("root", ".")), mode=mode) as (
                    proc,
                    banner,
                ):
                    await _bridge(ws, proc, banner, mode)
            finally:
                self.active -= 1
                self.last = time.monotonic()
        except (OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as exc:
            if not ws.closed:
                await ws.send_str(str(exc) or "SSH 或远端显示启动超时，请检查网络与依赖。")
        finally:
            await ws.close()
        return ws


async def _run(args):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = "127.0.0.1:%s" % sock.getsockname()[1]
        client = Client(address, args.target, args.root)
        client.defaults["explicit"] = args.explicit
        app = web.Application(client_max_size=13 * 2**20)
        app.router.add_route("*", "/{path:.*}", client.serve)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.SockSite(runner, sock).start()
        url = f"http://{address}/#{client.token}"
        try:
            if args.no_browser:
                print(url, flush=True)
            elif not webbrowser.open(url):
                raise RuntimeError("无法打开默认浏览器，请检查浏览器设置。")
            while client.active or time.monotonic() - client.last < 120:
                await asyncio.sleep(3)
        finally:
            await runner.cleanup()


def main():
    """命令行或桌面入口。仅显式保存的自动连接配置可在启动时使用。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="")
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    args.explicit = bool(args.target)
    if getattr(sys, "frozen", False) and not args.target and not Profiles().path.exists():
        config = Path(sys.executable).with_name("connection.json")
        if config.is_file():
            preset = json.loads(config.read_text("utf-8-sig"))
            args.target = preset.get("target", "")
            args.root = preset.get("root", args.root)
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
