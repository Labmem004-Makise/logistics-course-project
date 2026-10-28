# -*- coding: utf-8 -*-
"""角色登录回归：四个角色都能正常启动，并只看到自己有权限的页面。

历史缺陷：财务（fin001）登录后，「业务流程办理」页在构建阶段调用了需要
`track.view` 权限的服务函数，越权异常没有被捕获，程序启动即崩溃：
    [PERMISSION] 越权操作：当前角色「财务」没有「track.view」权限，操作已被拦截
根因：页面访问权限与页面内部用到的服务权限不一致，且页面构建过程没有兜底。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app import security  # noqa: E402

# 各角色登录后应看到的页面（按 app/config.py 的权限矩阵推导）
ROLE_PAGES = {
    "op001": {"数据看板", "业务流程办理", "运单管理", "轨迹查询", "异常处理",
              "时效分析", "提醒与超时", "客服话术", "渠道管理", "异常规则",
              "统计报表", "审计日志", "任务管理"},
    "cs001": {"数据看板", "业务流程办理", "运单管理", "轨迹查询", "异常处理",
              "时效分析", "提醒与超时", "客服话术", "统计报表", "任务管理"},
    "mch001": {"数据看板", "业务流程办理", "运单管理", "轨迹查询", "异常处理",
               "时效分析", "客服话术", "统计报表"},
    "fin001": {"数据看板", "运单管理", "时效分析", "渠道管理", "统计报表"},
}

# 各角色「业务流程办理」页应出现的节点标签
ROLE_WORKFLOW_TABS = {
    "op001": ["运单导入", "多源轨迹合并", "异常规则诊断", "时效分析", "客服话术"],
    "cs001": ["运单导入", "多源轨迹合并", "异常规则诊断", "时效分析", "客服话术"],
    "mch001": ["多源轨迹合并", "异常规则诊断", "时效分析", "客服话术"],
    "fin001": [],
}


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def no_modal(monkeypatch):
    """拦截弹窗：出错时记录而不是阻塞测试。"""
    import app.ui.pages_base as pages_base
    import app.ui.pages_flow as pages_flow
    import app.ui.pages_stats as pages_stats
    import app.ui.widgets as widgets

    errors: list[str] = []

    def _record(parent, exc, title="操作失败"):
        errors.append(f"{title}: {exc}")

    for mod in (widgets, pages_base, pages_flow, pages_stats):
        if hasattr(mod, "show_error"):
            monkeypatch.setattr(mod, "show_error", _record)
    monkeypatch.setattr(widgets, "show_info", lambda *a, **k: None)
    for mod in (pages_base, pages_flow, pages_stats):
        if hasattr(mod, "show_info"):
            monkeypatch.setattr(mod, "show_info", lambda *a, **k: None)
    return errors


@pytest.mark.parametrize("username", sorted(ROLE_PAGES))
def test_login_and_build_window_for_role(app, no_modal, username):
    from app.ui.main_window import MainWindow

    security.login(username, "123456")
    window = MainWindow()
    try:
        names = set(window.pages.keys())
        assert names == ROLE_PAGES[username], f"{username} 页面集合不符：{names}"
        for name in window.page_order:
            window.pages[name].refresh()
        assert not no_modal, f"{username} 刷新页面时出现错误：{no_modal}"
    finally:
        window.close()
    security.login("op001", "123456")


@pytest.mark.parametrize("username", sorted(ROLE_WORKFLOW_TABS))
def test_workflow_tabs_follow_permissions(app, no_modal, username):
    """流程页节点按权限动态装配，缺权限的节点不出现。"""
    from app.ui.main_window import MainWindow

    security.login(username, "123456")
    window = MainWindow()
    try:
        if username == "fin001":
            assert "业务流程办理" not in window.pages
        else:
            page = window.pages["业务流程办理"]
            titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
            assert titles == ROLE_WORKFLOW_TABS[username]
    finally:
        window.close()
    security.login("op001", "123456")


def test_finance_role_cannot_read_tracks(app):
    """财务角色越权查询轨迹必须被拦截（并写审计）。"""
    from app import services

    security.login("fin001", "123456")
    try:
        with pytest.raises(security.BusinessError) as exc:
            services.list_tracks()
        assert exc.value.code == security.E_PERMISSION
        assert "track.view" in str(exc.value)
    finally:
        security.login("op001", "123456")
