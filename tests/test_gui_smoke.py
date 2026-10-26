# -*- coding: utf-8 -*-
"""界面冒烟测试：离屏构建主窗口与全部页面，验证无运行时异常。"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app import config, db, security  # noqa: E402


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


def test_login_dialog_builds(app):
    from app.ui.main_window import LoginDialog
    dlg = LoginDialog()
    assert dlg.username.text() == "op001"
    dlg.close()


def test_main_window_builds_all_pages(app):
    from app.ui.main_window import MainWindow
    security.login("op001", "123456")
    window = MainWindow()
    try:
        assert window.nav.count() >= 10
        for name in window.page_order:
            page = window.pages[name]
            page.refresh()          # 每个页面都做一次真实数据加载
        window.run_tracking([])     # 触发一次跟踪任务（QThread）
        app.processEvents()
    finally:
        window.controller.stop()
        window.close()


def test_permission_menu_for_merchant(app):
    from app.ui.main_window import MainWindow
    security.login("mch001", "123456")
    window = MainWindow()
    try:
        names = list(window.pages.keys())
        assert "审计日志" not in names
        assert "异常规则" not in names
        assert "运单管理" in names
    finally:
        window.close()
    security.login("op001", "123456")


def test_exception_page_import_button_path(app, tmp_path, monkeypatch):
    """回归用例：异常处理页「批量导入异常」按钮的处理链路可正常跑通。

    历史缺陷：按钮连接的 `self.on_import` 方法缺失，EXE 启动即崩。
    """
    from app.ui.pages_flow import ExceptionPage
    from app import services

    monkeypatch.setattr("app.ui.pages_flow.show_info", lambda *a, **k: None)
    security.login("op001", "123456")
    services.create_waybill({"waybill_no": "UI-IMP-001", "tenant": "A轮电商"})

    csv_path = tmp_path / "exc.csv"
    csv_path.write_text(
        "运单号,异常类型,级别,描述\nUI-IMP-001,人工登记异常,高,界面导入回归测试\n",
        encoding="utf-8")

    page = ExceptionPage()
    try:
        page._do_import(str(csv_path))
        rows = services.list_exceptions(keyword="UI-IMP-001")
        assert len(rows) == 1
        assert rows[0]["level"] == "高"
    finally:
        page.close()
