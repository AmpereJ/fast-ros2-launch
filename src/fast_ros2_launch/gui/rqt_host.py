"""由系统 Python 单独运行。通过 rqt 的 Main 加载原生插件，向宿主报告自己的 X11 窗口。"""

import sys


def _main(plugin):
    from rqt_gui.main import Main

    class Host(Main):
        def create_application(self, argv):
            """沿用 rqt 的应用初始化，在插件加载后报告 XID。"""
            app = super().create_application(argv)
            from python_qt_binding.QtCore import Qt, QTimer
            from python_qt_binding.QtWidgets import QAbstractButton, QComboBox, QMainWindow, QPushButton, QTreeView

            def attach():
                window = next(
                    (w for w in app.topLevelWidgets() if isinstance(w, QMainWindow) and w.isVisible()), None
                )
                if window is None:
                    return
                window.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.X11BypassWindowManagerHint)
                window.show()
                print(f"FRL_XID={int(window.winId())}", flush=True)
                # DDS 在插件初始化时通常还没发现同行，首次发现后再刷新一次。
                buttons = {"rqt_reconfigure": "_refresh_button", "rqt_image_view": "refresh_topics_push_button"}
                if plugin in buttons:
                    button = window.findChild(QAbstractButton, buttons[plugin])
                    if button:
                        QTimer.singleShot(1600, button.click)
                    if plugin == "rqt_reconfigure":
                        for tree in window.findChildren(QTreeView):
                            tree.setMinimumWidth(215)
                if plugin == "rqt_graph":
                    mode = window.findChild(QComboBox, "graph_type_combo_box")
                    refresh = window.findChild(QPushButton, "refresh_graph_push_button")
                    if mode and mode.currentIndex() == 0:
                        mode.setCurrentIndex(1)
                    if refresh:
                        timer = QTimer(window)
                        timer.timeout.connect(refresh.click)
                        timer.start(3000)
                        QTimer.singleShot(900, refresh.click)

            QTimer.singleShot(0, attach)
            return app

    # 使用单独的设置名，不改用户日常 rqt 布局。
    return Host(settings_filename=f"fast_ros2_launch_{plugin}").main([sys.argv[0], "-ht"], standalone=plugin)


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1]))
