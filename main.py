# -*- coding: utf-8 -*-
"""程序入口：跨境电商物流轨迹跟踪与异常诊断桌面端。

用法：
    python main.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    from PyQt6.QtWidgets import QApplication, QMessageBox

    from app import config, db, security
    from app.ui.main_window import LoginDialog, MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setApplicationVersion(config.APP_VERSION)

    try:
        db.init_db()
    except Exception as exc:  # noqa: BLE001
        QMessageBox.critical(None, "初始化失败", f"数据库初始化失败：\n{exc}")
        traceback.print_exc()
        return 1

    login = LoginDialog()
    auto_login = os.environ.get("LOGI_AUTO_LOGIN", "").strip()
    if auto_login:
        # 演示 / 截图模式：跳过登录框直接进入主窗口
        try:
            security.login(auto_login, os.environ.get("LOGI_AUTO_PASSWORD", "123456"))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(None, "自动登录失败", str(exc))
            return 1
    elif login.exec() != login.DialogCode.Accepted:
        return 0

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
