# -*- coding: utf-8 -*-
"""统计类页面：数据看板、统计报表、审计日志、任务管理（含性能压测）。"""
from __future__ import annotations

import os
import time
from typing import Any

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (QComboBox, QFileDialog, QGridLayout, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QProgressBar,
                             QPushButton, QTableWidget, QTableWidgetItem,
                             QTextEdit, QVBoxLayout, QWidget)

from .. import config, db, security, services, stats
from .widgets import (BasePage, ChartCanvas, DataTable, FilterBar, FormDialog,
                      confirm, export_rows, make_button, print_html, show_error,
                      show_info)

# ================================================================ 数据看板
class DashboardPage(BasePage):
    title = "数据看板"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)

        top = QHBoxLayout()
        self.range_combo = QComboBox()
        self.range_combo.addItems(["近 7 天", "近 30 天", "近 90 天", "全部"])
        self.range_combo.setCurrentIndex(1)
        self.range_combo.currentIndexChanged.connect(self.refresh)
        top.addWidget(QLabel("统计区间"))
        top.addWidget(self.range_combo)
        top.addWidget(make_button("刷新", self.refresh, primary=True))
        top.addStretch(1)
        layout.addLayout(top)

        self.kpi_box = QGroupBox("关键指标")
        self.kpi_layout = QGridLayout(self.kpi_box)
        layout.addWidget(self.kpi_box)

        charts = QGridLayout()
        charts.setSpacing(8)
        self.chart_trend = ChartCanvas()
        self.chart_status = ChartCanvas()
        self.chart_exception = ChartCanvas()
        self.chart_node = ChartCanvas()
        chart_widgets = ((self.chart_trend, "每日运单/异常趋势"),
                         (self.chart_status, "运单状态分布"),
                         (self.chart_exception, "异常类型 TOP"),
                         (self.chart_node, "时效节点平均耗时"))
        for i, (w, t) in enumerate(chart_widgets):
            w.setMinimumHeight(200)
            w.setMaximumHeight(280)
            box = QGroupBox(t)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(6, 6, 6, 6)
            bl.addWidget(w)
            charts.addWidget(box, i // 2, i % 2)
            charts.setRowStretch(i // 2, 1)
        charts.setColumnStretch(0, 1)
        charts.setColumnStretch(1, 1)
        layout.addLayout(charts, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("导出看板报表", self.on_export))
        bar.addWidget(make_button("打印看板", self.on_print))
        bar.addStretch(1)
        layout.addLayout(bar)

    def _range(self) -> tuple[str, str]:
        idx = self.range_combo.currentIndex()
        today = QDate.currentDate()
        if idx == 0:
            start = today.addDays(-6)
        elif idx == 1:
            start = today.addDays(-29)
        elif idx == 2:
            start = today.addDays(-89)
        else:
            return "", ""
        return start.toString("yyyy-MM-dd"), today.toString("yyyy-MM-dd")

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        date_from, date_to = self._range()
        metrics = stats.overview_metrics(date_from, date_to)
        self._render_kpi(metrics)

        trend = stats.daily_trend(date_from, date_to)
        self.chart_trend.draw_from_frame("每日运单/异常趋势", trend, "日期", "运单量", kind="line")
        self._draw_trend(trend)

        status = stats.status_distribution()
        self.chart_status.draw_from_frame("运单状态分布", status, "状态", "数量", kind="pie")

        exc = stats.exception_type_distribution().head(8)
        self.chart_exception.draw_from_frame("异常类型 TOP8", exc, "异常类型", "数量")

        node = stats.node_duration_report()
        self.chart_node.draw_from_frame("时效节点平均耗时", node, "节点", "实际平均(小时)")

    def _draw_trend(self, trend) -> None:
        def plotter(ax):
            if trend is None or not len(trend):
                return
            labels = [str(v) for v in trend["日期"].tolist()]
            ax.plot(labels, trend["运单量"].tolist(), marker="o", label="运单量", color="#1a73e8")
            ax.plot(labels, trend["异常量"].tolist(), marker="s", label="异常量", color="#e53935")
            ax.legend(loc="upper left", fontsize=8)
            ax.tick_params(axis="x", rotation=45, labelsize=8)
            ax.grid(alpha=0.3)
        self.chart_trend.draw("每日运单/异常趋势", plotter)

    def _render_kpi(self, metrics: dict) -> None:
        while self.kpi_layout.count():
            item = self.kpi_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        keys = list(metrics.keys())
        for i, key in enumerate(keys):
            box = QLabel(str(metrics[key]))
            box.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.setStyleSheet(
                "background:#fff;border:1px solid #e0e0e0;border-radius:6px;"
                "padding:8px;font-size:18px;font-weight:bold;color:#1a237e")
            cap = QLabel(key)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap.setStyleSheet("color:#607d8b;font-size:12px")
            holder = QWidget()
            hl = QVBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addWidget(cap)
            hl.addWidget(box)
            self.kpi_layout.addWidget(holder, i // 6, i % 6)

    def on_export(self) -> None:
        self.guard(self._export)

    def _export(self) -> None:
        date_from, date_to = self._range()
        path, _ = QFileDialog.getSaveFileName(
            self, "导出看板报表", str(config.EXPORT_DIR / "数据看板.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        extra = {
            "每日趋势": stats.daily_trend(date_from, date_to),
            "状态分布": stats.status_distribution(),
            "异常类型": stats.exception_type_distribution(),
            "渠道分布": stats.channel_distribution(),
            "租户分布": stats.tenant_distribution(),
            "节点统计": stats.node_duration_report(),
        }
        stats.export_excel(path, date_from, date_to, extra=extra)
        show_info(self, f"已导出：\n{path}")

    def on_print(self) -> None:
        self.guard(self._print)

    def _print(self) -> None:
        date_from, date_to = self._range()
        sections = [("每日趋势", stats.daily_trend(date_from, date_to)),
                    ("状态分布", stats.status_distribution()),
                    ("异常类型分布", stats.exception_type_distribution()),
                    ("渠道分布", stats.channel_distribution()),
                    ("时效节点统计", stats.node_duration_report())]
        html_text = stats.build_report_html("物流监控数据看板", sections, date_from, date_to)
        print_html(self, html_text, "数据看板")


# ================================================================ 统计报表
class StatsPage(BasePage):
    title = "统计报表"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

        self.dim = QComboBox()
        self.dim.addItems(list(stats.DIMENSIONS.keys()))
        self.dim.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("统计维度", self.dim)

        self.date_from = QComboBox()
        self.date_from.addItem("全部时间", "")
        for i in (7, 30, 90, 180, 365):
            self.date_from.addItem(f"近 {i} 天", str(i))
        self.date_from.setCurrentIndex(2)
        self.date_from.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("时间范围", self.date_from)

        self.tenant = QComboBox()
        self.tenant.addItem("全部租户", "")
        for t in db.query("SELECT DISTINCT tenant FROM waybill ORDER BY tenant"):
            self.tenant.addItem(t["tenant"], t["tenant"])
        self.tenant.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("租户", self.tenant)

        self.filter_bar.add_button("刷新", self.refresh)
        self.filter_bar.add_spacer()

        self.table = QTableWidget()
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("导出Excel", self.on_export, primary=True))
        bar.addWidget(make_button("打印报表", self.on_print))
        bar.addWidget(make_button("生成全部维度报表", self.on_export_all))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._frame = None

    def _range(self) -> tuple[str, str]:
        days = self.date_from.currentData()
        if not days:
            return "", ""
        today = QDate.currentDate()
        start = today.addDays(-int(days) + 1)
        return start.toString("yyyy-MM-dd"), today.toString("yyyy-MM-dd")

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        date_from, date_to = self._range()
        frame = stats.dimension_report(self.dim.currentText(), date_from, date_to,
                                       self.tenant.currentData() or "")
        self._frame = frame
        self.table.clear()
        self.table.setColumnCount(len(frame.columns))
        self.table.setHorizontalHeaderLabels([str(c) for c in frame.columns])
        self.table.setRowCount(len(frame))
        for r in range(len(frame)):
            for c in range(len(frame.columns)):
                item = QTableWidgetItem(str(frame.iloc[r, c]))
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()

    def on_export(self) -> None:
        self.guard(self._export)

    def _export(self) -> None:
        if self._frame is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出统计报表", str(config.EXPORT_DIR / "统计报表.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        date_from, date_to = self._range()
        stats.export_excel(path, date_from, date_to,
                           self.tenant.currentData() or "",
                           extra={self.dim.currentText(): self._frame})
        show_info(self, f"已导出：\n{path}")

    def on_export_all(self) -> None:
        self.guard(self._export_all)

    def _export_all(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出全部维度报表", str(config.EXPORT_DIR / "全维度统计报表.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        date_from, date_to = self._range()
        stats.export_excel(path, date_from, date_to, self.tenant.currentData() or "")
        show_info(self, f"已导出：\n{path}")

    def on_print(self) -> None:
        self.guard(self._print)

    def _print(self) -> None:
        date_from, date_to = self._range()
        sections = [(dim, stats.dimension_report(dim, date_from, date_to,
                                                 self.tenant.currentData() or ""))
                    for dim in stats.DIMENSIONS]
        html_text = stats.build_report_html("物流监控统计报表", sections, date_from, date_to)
        print_html(self, html_text, "统计报表")


# ================================================================ 审计日志
class AuditPage(BasePage):
    title = "审计日志"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("ts", "时间", 150), ("user", "操作人", 90), ("role", "角色", 90),
            ("action", "操作", 140), ("entity", "对象", 90), ("entity_id", "对象ID", 70),
            ("result", "结果", 80), ("detail", "详情", 520), ("thread", "线程", 60),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("操作/详情关键字")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)
        self.result = QComboBox()
        self.result.addItems(["全部", "成功", "失败"])
        self.result.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("结果", self.result)
        self.user = QLineEdit()
        self.user.setPlaceholderText("操作人")
        self.user.returnPressed.connect(self.refresh)
        self.filter_bar.add("操作人", self.user)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addWidget(make_button("打印", self.on_print))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        self._rows = services.list_audit_logs(
            keyword=self.keyword.text().strip(),
            result=self.result.currentText() if self.result.currentIndex() else "",
            user=self.user.text().strip())
        self.table.load(self._rows)

    def on_export(self) -> None:
        export_rows(self, self._rows, "审计日志.xlsx", "审计日志")

    def on_print(self) -> None:
        frame = stats.pd.DataFrame(self._rows) if self._rows else None
        html_text = stats.build_report_html("审计日志", [("审计明细", frame)])
        print_html(self, html_text, "审计日志")


# ================================================================ 任务管理
class TaskPage(BasePage):
    title = "任务管理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("task_no", "任务号", 190), ("task_type", "类型", 110),
            ("status", "状态", 90), ("total", "总数", 60), ("done", "完成", 60),
            ("retry_count", "重试次数", 80), ("operator", "操作人", 80),
            ("created_at", "创建时间", 150), ("updated_at", "更新时间", 150),
            ("error", "错误信息", 320), ("result", "结果", 260),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.filter_bar.add_button("刷新", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("新建跟踪任务", self.on_new_task, primary=True))
        bar.addWidget(make_button("重试任务", self.on_retry))
        bar.addWidget(make_button("回滚导入批次", self.on_rollback))
        bar.addWidget(make_button("性能压测（1000 单）", self.on_benchmark))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        self._rows = services.list_tasks(200)
        self.table.load(self._rows)

    def on_new_task(self) -> None:
        dlg = FormDialog("新建跟踪任务", [
            {"name": "scope", "label": "范围", "type": "combo",
             "items": ["全部运单", "仅未跟踪运单", "仅异常运单"], "value": "仅未跟踪运单"},
        ], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        scope = dlg.values()["scope"]
        rows = services.list_waybills()
        if scope == "仅未跟踪运单":
            rows = [r for r in rows if r["status"] in ("待跟踪",)]
        elif scope == "仅异常运单":
            rows = [r for r in rows if r["status"] == "异常处理中"]
        nos = [r["waybill_no"] for r in rows]
        if not nos:
            show_info(self, "没有符合条件的运单。")
            return
        task_id = services.create_task("fetch_track", {"scope": scope, "count": len(nos)}, len(nos))
        services.update_task(task_id, status="执行中")
        security.audit("创建任务", "task", task_id, f"跟踪任务：{scope} 共 {len(nos)} 单")
        if self.main is not None:
            self.main.run_tracking(nos)
        self.refresh()

    def on_retry(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择任务。")
            return
        if row["status"] == "成功":
            show_info(self, "该任务已成功，无需重试。")
            return
        services.update_task(row["id"], status="待执行", retry_count=(row["retry_count"] or 0) + 1,
                              error=None)
        security.audit("重试任务", "task", row["id"], f"重试任务 {row['task_no']}")
        show_info(self, "任务已标记为待执行，可通过「刷新轨迹」重新执行。")
        self.refresh()

    def on_rollback(self) -> None:
        batches = services.list_batches(100)
        if not batches:
            show_info(self, "暂无导入批次。")
            return
        dlg = FormDialog("回滚导入批次", [
            {"name": "batch", "label": "批次", "type": "combo",
             "items": [f"{b['batch_no']}（{b['status']}）" for b in batches]},
        ], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        batch_no = dlg.values()["batch"].split("（")[0]
        batch = next(b for b in batches if b["batch_no"] == batch_no)
        if not confirm(self, f"确认回滚批次 {batch_no}？该批次导入的运单将被删除。", "回滚确认"):
            return
        self.guard(lambda: services.rollback_batch(batch["id"]))
        self.refresh()

    def on_benchmark(self) -> None:
        """性能压测：生成 1000 单并执行全量跟踪，验证非功能指标。"""
        if not confirm(self, "将生成 1000 条测试运单并执行多源跟踪刷新，"
                             "用于验证「1000 单 2 分钟内更新、异常 10 秒内标记」。\n确认继续？",
                       "性能压测"):
            return
        self.guard(self._benchmark)

    def _benchmark(self) -> None:
        from .. import performance
        dlg = QWidget()
        lay = QVBoxLayout(dlg)
        info = QTextEdit()
        info.setReadOnly(True)
        bar = QProgressBar()
        bar.setRange(0, 100)
        lay.addWidget(info)
        lay.addWidget(bar)
        dlg.resize(640, 420)
        dlg.setWindowTitle("性能压测")
        dlg.show()

        def log(text: str) -> None:
            info.append(text)

        def progress(done: int, total: int, message: str) -> None:
            bar.setValue(int(done * 100 / max(1, total)))
            bar.setFormat(f"{done}/{total}")

        result = performance.run_benchmark(progress=progress, log=log)
        log("")
        log(f"压测完成：{result}")

    def on_export(self) -> None:
        export_rows(self, self._rows, "任务列表.xlsx", "任务")
