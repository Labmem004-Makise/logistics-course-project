# -*- coding: utf-8 -*-
"""界面截图工具（自检用）：自动登录并截取主窗口各页面。

用法：python tests/capture_ui.py [输出目录] [--offscreen]
默认使用真实桌面平台（中文正常显示）；加 --offscreen 则离屏渲染。
"""
from __future__ import annotations

import os
import sys

if "--offscreen" in sys.argv:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.argv = [a for a in sys.argv if a != "--offscreen"]
else:
    os.environ.pop("QT_QPA_PLATFORM", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app import config, db, security  # noqa: E402


def main() -> int:
    out_dir = sys.argv[1] if len(sys.argv) > 1 else str(config.BASE_DIR / "data" / "screenshots")
    os.makedirs(out_dir, exist_ok=True)

    app = QApplication.instance() or QApplication([])
    db.init_db()
    security.login("op001", "123456")

    from app.ui.main_window import MainWindow
    window = MainWindow()
    window.resize(1500, 950)
    window.show()
    app.processEvents()

    for index, name in enumerate(window.page_order):
        window.nav.setCurrentRow(index)
        app.processEvents()
        for _ in range(6):
            app.processEvents()
        path = os.path.join(out_dir, f"{index:02d}_{name}.png")
        window.grab().save(path)
        print(f"saved: {path}")
    window.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
