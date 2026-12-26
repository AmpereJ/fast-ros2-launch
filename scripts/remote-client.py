"""Windows 可执行文件入口。保留命令行模式，双击时隐藏独立控制台。"""

import ctypes
import sys

from fast_ros2_launch.remote.client import main

if __name__ == "__main__":
    if sys.platform == "win32" and "--no-browser" not in sys.argv:
        kernel = ctypes.windll.kernel32
        kernel.GetConsoleWindow.restype = ctypes.c_void_p
        if kernel.GetConsoleProcessList((ctypes.c_uint32 * 2)(), 2) == 1:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(kernel.GetConsoleWindow()), 0)
        try:
            main()
        except Exception as exc:
            ctypes.windll.user32.MessageBoxW(None, str(exc), "Fast ROS 2 Launch", 16)
    else:
        main()
