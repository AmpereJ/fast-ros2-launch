"""只发送受版本管理的 Python 源码，目标无需安装启动器或 GUI。"""

from io import BytesIO
from pathlib import Path
import shlex
from zipfile import ZipFile, ZIP_DEFLATED

BOOT = """import sys,tempfile,zipfile,io
assert sys.version_info>=(3,10), 'Python 3.10+ required'
stream=sys.stdin.buffer
with tempfile.TemporaryDirectory(prefix='frl-') as folder:
    payload=stream.read(int(stream.readline()))
    zipfile.ZipFile(io.BytesIO(payload)).extractall(folder)
    sys.path.insert(0,folder)
    from agent import main
    main()
"""


def payload():
    """返回标准库引导命令、带字节长度的压缩源码。"""
    root = Path(__file__).parent.parent
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        for src in [root / "__init__.py", *sorted((root / "core").glob("*.py"))]:
            archive.write(src, "fast_ros2_launch/" + src.relative_to(root).as_posix())
        archive.write(root / "remote/agent.py", "agent.py")
    body = data.getvalue()
    return "exec python3 -I -u -c " + shlex.quote(BOOT), str(len(body)).encode() + b"\n" + body
