# -*- coding: utf-8 -*-
"""主窗口：登录、主导航、权限菜单、QThread 跟踪任务调度与队列缓存。"""
from __future__ import annotations

import queue
import threading
from typing import Any

from PyQt6.QtCore import QObject, QThread, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel,
                             QLineEdit, QListWidget, QListWidgetItem,
                             QMainWindow, QMessageBox, QProgressBar,
                             QPushButton, QSizePolicy, QStackedWidget,
                             QVBoxLayout, QWidget)

from .. import config, db, security, services
from ..workers import PipelineEngine
from .pages_base import ChannelPage, ReplyPage, RulePage, TrackPage, WaybillPage
from .pages_flow import (ExceptionPage, ReminderPage, TimelinessPage,
                         WorkflowPage)
from .pages_stats import AuditPage, DashboardPage, StatsPage, TaskPage
from .widgets import show_error, show_info


# ================================================================ 登录
class LoginDialog(QDialog):
    """登录对话框：账号密码 + 角色说明。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{config.APP_NAME} · 登录")
        self.setFixedWidth(420)
        self.session = None
        layout = QVBoxLayout(self)

        title = QLabel(config.APP_NAME)
        title.setStyleSheet("font-size:20px;font-weight:bold;color:#1a237e;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        sub = QLabel(config.APP_SUBTITLE)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("color:#607d8b;")
        layout.addWidget(sub)

        form = QFormLayout()
        self.username = QLineEdit()
        self.username.setPlaceholderText("请输入账号")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("请输入密码")
        form.addRow("账号", self.username)
        form.addRow("密码", self.password)
        layout.addLayout(form)

        hint = QLabel(config.DEMO_USERS_HINT)
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#78909c;font-size:11px;")
        layout.addWidget(hint)

        self.message = QLabel("")
        self.message.setStyleSheet("color:#c62828;")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        buttons = QHBoxLayout()
        self.login_btn = QPushButton("登 录")
        self.login_btn.setStyleSheet("background:#1a73e8;color:white;padding:7px;border-radius:4px;")
        self.login_btn.clicked.connect(self.do_login)
        self.quit_btn = QPushButton("退 出")
        self.quit_btn.clicked.connect(self.reject)
        buttons.addWidget(self.login_btn)
        buttons.addWidget(self.quit_btn)
        layout.addLayout(buttons)

        self.username.setText("op001")
        self.password.setText("123456")
        self.username.returnPressed.connect(self.do_login)
        self.password.returnPressed.connect(self.do_login)

    def do_login(self) -> None:
        username = self.username.text().strip()
        password = self.password.text()
        if not username or not password:
            self.message.setText("请输入账号和密码。")
            return
        try:
            self.session = security.login(username, password)
        except Exception as exc:  # noqa: BLE001
            self.message.setText(str(exc))
            return
        self.accept()


# ================================================================ 任务线程
class TrackingWorker(QObject):
    """在 QThread 中执行跟踪流水线（线程池拉取 + 进程池分析）。"""

    progress = pyqtSignal(int, int, str)
    message = pyqtSignal(str)
    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, waybills: list[dict]) -> None:
        super().__init__()
        self.waybills = waybills
        self.engine = PipelineEngine(on_progress=self.progress.emit,
                                     on_message=self.message.emit)

    @pyqtSlot()
    def run(self) -> None:
        try:
            summary = self.engine.run(self.waybills)
            self.finished.emit(summary)
        except Exception as exc:  # noqa: BLE001
            import traceback
            self.failed.emit(f"{exc}\n{traceback.format_exc()}")


class TrackingController(QObject):
    """跟踪任务控制器：QThread 调度 + 队列缓存。"""

    progress = pyqtSignal(int, int, str)
    message = pyqtSignal(str)
    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: TrackingWorker | None = None
        self.cache: "queue.Queue[dict]" = queue.Queue(maxsize=config.QUEUE_MAX)
        self.running = False

    @property
    def is_running(self) -> bool:
        return self.running

    def start(self, waybills: list[dict]) -> bool:
        if self.running:
            self.message.emit("已有跟踪任务在执行中，请稍候…")
            return False
        self._thread = QThread()
        self._worker = TrackingWorker(waybills)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self.progress)
        self._worker.message.connect(self.message)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self.running = True
        self._thread.start()
        return True

    @pyqtSlot(dict)
    def _on_finished(self, summary: dict) -> None:
        self.running = False
        if self._thread:
            self._thread.quit()
            self._thread.wait(3000)
            self._thread = None
        self._worker = None
        self.finished.emit(summary)

    @pyqtSlot(str)
    def _on_failed(self, message: str) -> None:
        self.running = False
        if self._thread:
            self._thread.quit()
            self._thread.wait(3000)
            self._thread = None
        self._worker = None
        self.failed.emit(message)

    def stop(self) -> None:
        if self._worker:
            self._worker.engine.stop()

    def shutdown(self) -> None:
        """关闭窗口时安全停止任务（避免线程仍在运行时被销毁）。"""
        self.stop()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.quit()
            thread.wait(20000)
        self._worker = None
        self.running = False


# ================================================================ 主窗口
class MainWindow(QMainWindow):
    """主窗口：左侧导航 + 右侧内容 + 状态栏进度。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{config.APP_NAME} v{config.APP_VERSION}")
        self.resize(1440, 900)
        self.pages: dict[str, Any] = {}
        self.page_order: list[str] = []
        self.controller = TrackingController(self)
        self._build_ui()
        try:
            self._build_pages()
        except Exception as exc:  # noqa: BLE001
            # 即便个别页面出问题，程序也要能正常启动
            self.status_label.setText(f"部分页面加载失败：{exc}")
            security.audit("主窗口初始化", "main_window", 0, f"页面构建异常：{exc}", result="失败")
        self._connect()

    # -- 界面骨架 ------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.nav = QListWidget()
        self.nav.setFixedWidth(180)
        self.nav.setStyleSheet(
            "QListWidget{background:#1a237e;color:#e8eaf6;border:none;padding-top:6px}"
            "QListWidget::item{padding:11px 16px}"
            "QListWidget::item:selected{background:#3949ab;color:white}")
        layout.addWidget(self.nav)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # 顶部工具条
        toolbar = self.addToolBar("主工具栏")
        toolbar.setMovable(False)
        self.user_label = QLabel("")
        self.user_label.setStyleSheet("color:#37474f;padding:0 12px;")
        toolbar.addWidget(self.user_label)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        act_refresh = QAction("刷新全部轨迹", self)
        act_refresh.triggered.connect(lambda: self.run_tracking([]))
        toolbar.addAction(act_refresh)
        act_logout = QAction("退出登录", self)
        act_logout.triggered.connect(self.on_logout)
        toolbar.addAction(act_logout)
        act_about = QAction("关于", self)
        act_about.triggered.connect(self.on_about)
        toolbar.addAction(act_about)

        # 状态栏
        self.status_label = QLabel("就绪")
        self.statusBar().addWidget(self.status_label)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(220)
        self.progress.setVisible(False)
        self.statusBar().addPermanentWidget(self.progress)
        self.cache_label = QLabel("队列缓存 0")
        self.statusBar().addPermanentWidget(self.cache_label)

        # 队列缓存轮询
        self.cache_timer = QTimer(self)
        self.cache_timer.setInterval(500)
        self.cache_timer.timeout.connect(self._drain_cache)

    def _build_pages(self) -> None:
        session = security.get_session()
        # 页面 -> 进入该页面所需的权限（按角色动态过滤菜单）
        definitions = [
            ("数据看板", DashboardPage, config.P_STATS_VIEW),
            ("业务流程办理", WorkflowPage, config.P_TRACK_VIEW),
            ("运单管理", WaybillPage, config.P_WB_VIEW),
            ("轨迹查询", TrackPage, config.P_TRACK_VIEW),
            ("异常处理", ExceptionPage, config.P_EXC_VIEW),
            ("时效分析", TimelinessPage, config.P_TIME_VIEW),
            ("提醒与超时", ReminderPage, config.P_TASK_VIEW),
            ("客服话术", ReplyPage, config.P_REPLY_VIEW),
            ("渠道管理", ChannelPage, config.P_CH_VIEW),
            ("异常规则", RulePage, config.P_RULE_VIEW),
            ("统计报表", StatsPage, config.P_STATS_VIEW),
            ("审计日志", AuditPage, config.P_AUDIT_VIEW),
            ("任务管理", TaskPage, config.P_TASK_VIEW),
        ]
        for name, cls, perm in definitions:
            if not session.can(perm):
                continue
            try:
                page = cls(self)
            except Exception as exc:  # noqa: BLE001
                # 单个页面构建失败不得影响整个程序启动
                self.status_label.setText(f"页面「{name}」加载失败：{exc}")
                security.audit("页面加载", name, 0, f"页面构建失败：{exc}", result="失败")
                continue
            self.pages[name] = page
            self.page_order.append(name)
            item = QListWidgetItem(name)
            self.nav.addItem(item)
            self.stack.addWidget(page)
        if self.nav.count():
            self.nav.setCurrentRow(0)

    def _connect(self) -> None:
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.controller.progress.connect(self._on_progress)
        self.controller.message.connect(self._on_message)
        self.controller.finished.connect(self._on_finished)
        self.controller.failed.connect(self._on_failed)
        self.cache_timer.start()
        # 首次进入默认页：主动加载一次数据（信号连接前设置的行不会触发信号）
        if self.nav.count():
            self._on_nav_changed(0)

    # -- 事件 ----------------------------------------------------------
    def _on_nav_changed(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            page = self.stack.widget(index)
            try:
                page.refresh()
            except Exception as exc:  # noqa: BLE001
                show_error(self, exc, "加载失败")

    def _drain_cache(self) -> None:
        """把队列缓存中的结果消费掉（队列缓存机制演示）。"""
        count = 0
        try:
            while count < 500:
                item = self.controller.cache.get_nowait()
                count += 1
        except queue.Empty:
            pass
        self.cache_label.setText(f"队列缓存 {count}")

    def _on_progress(self, done: int, total: int, message: str) -> None:
        self.progress.setVisible(True)
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.progress.setFormat(f"{done}/{total}")
        self.status_label.setText(message)

    def _on_message(self, message: str) -> None:
        self.status_label.setText(message)

    def _on_finished(self, summary: dict) -> None:
        self.progress.setVisible(False)
        self.status_label.setText(
            f"跟踪完成：{summary.get('done', 0)} 单，轨迹 {summary.get('merged_tracks', 0)} 条，"
            f"新增异常 {summary.get('exceptions', 0)} 条，用时 {summary.get('elapsed', 0)} 秒")
        security.audit("跟踪任务完成", "pipeline", 0,
                       f"{summary.get('done')} 单，耗时 {summary.get('elapsed')}s，"
                       f"异常 {summary.get('exceptions')} 条")
        for page in self.pages.values():
            try:
                page.refresh()
            except Exception:  # noqa: BLE001
                pass
        QMessageBox.information(
            self, "跟踪完成",
            f"处理运单：{summary.get('done', 0)}\n合并轨迹：{summary.get('merged_tracks', 0)} 条\n"
            f"新增异常：{summary.get('exceptions', 0)} 条\n"
            f"异常标记最大时延：{summary.get('exception_mark_max_seconds', 0)} 秒\n"
            f"总耗时：{summary.get('elapsed', 0)} 秒")

    def _on_failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self.status_label.setText("任务失败")
        QMessageBox.critical(self, "任务失败", message)

    # -- 对外接口 ------------------------------------------------------
    def run_tracking(self, waybill_nos: list[str] | None = None) -> None:
        """启动跟踪任务（传入运单号列表；空列表表示全部运单）。"""
        try:
            security.check_permission(config.P_TRACK_FETCH, "刷新轨迹")
            if waybill_nos:
                placeholders = ",".join("?" for _ in waybill_nos)
                rows = db.query(f"SELECT * FROM waybill WHERE waybill_no IN ({placeholders})",
                                list(waybill_nos))
            else:
                rows = db.query("SELECT * FROM waybill WHERE status != '已撤回'")
            if not rows:
                show_info(self, "没有需要跟踪的运单。")
                return
            if self.controller.start([dict(r) for r in rows]):
                self.status_label.setText(f"正在跟踪 {len(rows)} 个运单…")
        except Exception as exc:  # noqa: BLE001
            show_error(self, exc, "无法启动跟踪任务")

    def open_track_page(self, waybill_no: str) -> None:
        """跳转到轨迹查询页并定位运单。"""
        if "轨迹查询" not in self.pages:
            return
        index = self.page_order.index("轨迹查询")
        self.nav.setCurrentRow(index)
        page = self.pages["轨迹查询"]
        page.waybill_no.setText(waybill_no)
        page.refresh()

    def on_logout(self) -> None:
        if QMessageBox.question(self, "退出登录", "确认退出当前账号？") == \
                QMessageBox.StandardButton.Yes:
            security.logout()
            self.close()

    def on_about(self) -> None:
        session = security.get_session()
        QMessageBox.about(
            self, "关于",
            f"<b>{config.APP_NAME}</b> v{config.APP_VERSION}<br><br>"
            f"{config.APP_SUBTITLE}<br><br>"
            f"技术栈：PyQt6 + SQLite + requests + pandas + ThreadPoolExecutor + matplotlib<br>"
            f"当前用户：{session.display_name}（数据范围：{session.tenant_scope}）<br>"
            f"数据文件：{config.DB_PATH}")

    def closeEvent(self, event) -> None:  # noqa: N802
        self.controller.shutdown()
        self.cache_timer.stop()
        try:
            security.logout()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
