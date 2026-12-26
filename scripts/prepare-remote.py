"""预下载并校验图形及终端资源，运行时无 CDN 依赖。"""

import hashlib
from pathlib import Path
from urllib.request import urlopen

root = Path(__file__).resolve().parents[1] / "src/fast_ros2_launch/remote"
for group, name, version, digest in [
    ("novnc", "novnc", "1.7.0", "32689f18d6abe96bc6530828a6bd0b9ae33bda07c083a6575ed255b5a8f2e903"),
    ("xterm", "xterm", "5.5.0", "bd954fa721872170188cc5d7e83e88db3c83c9a18a4e8d24c2783d26491f59d2"),
    ("xterm", "addon-fit", "0.10.0", "917ac44972453d5eed52edc1e50260c76398ce48cf2290c2e60671102bba0b33"),
]:
    dest = root / (name + ".tgz")
    if not dest.exists() or hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
        with urlopen(
            f"https://registry.npmjs.org/@{group}/{name}/-/{name}-{version}.tgz", timeout=60
        ) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit(f"{name} 下载校验失败")
        dest.write_bytes(data)
    print(name, version, "OK")
