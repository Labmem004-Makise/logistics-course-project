# -*- coding: utf-8 -*-
"""业务办理页面：五节点主流程（导入→合并→规则→时效→话术）、异常处理、时效分析、提醒。"""
from __future__ import annotations

import os
from typing import Any

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel,
                             QLineEdit, QPlainTextEdit, QSplitter, QTabWidget,
                             QTextEdit, QVBoxLayout, QWidget)

from .. import config, db, rules, security, services, stats
from .widgets import (BasePage, ChartCanvas, DataTable, FilterBar, FormDialog,
                      confirm, export_rows, make_button, print_html, show_error,
                      show_info)

STEPS = [
    ("运单导入", "① 运单导入：支持批量导入 Excel/CSV，自动做重复校验与数据校验，失败可整批回滚。"),
    ("多源轨迹合并", "② 多源轨迹合并：线程池并行调用多个渠道，按时间排序合并去重，重复上报自动幂等跳过。"),
    ("异常规则诊断", "③ 异常规则诊断：按可配置规则判定异常并标记（目标 10 秒内），支持处理/忽略闭环。"),
    ("时效分析", "④ 时效分析：按节点计算耗时与延误，生成时效报表，异常未处理不允许结案。"),
    ("客服话术", "⑤ 客服话术：按异常场景匹配话术模板，自动填充运单变量，一键复制给客户。"),
]


class _StepPanel(QWidget):
    """流程节点面板：说明 + 操作 + 数据表格 + 状态变更记录。

    每个节点声明自身的访问权限 `required_permissions`（满足其一即可查看），
    页面按当前登录角色的权限动态装配选项卡，避免越权访问导致启动崩溃。
    """

    required_permissions: tuple[str, ...] = ()

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)
        self.page = page
        self.rows: list[dict] = []
        self.load_error = ""
        self._build()
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            # 单个节点加载失败不应影响整个程序启动
            self.load_error = str(exc)
            security.audit("流程节点加载", type(self).__name__, 0,
                           f"节点加载失败：{exc}", result="失败")

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        self.desc.setStyleSheet(
            "background:#eef4ff;border-left:4px solid #1a73e8;padding:8px;color:#1b3a5c;")
        layout.addWidget(self.desc)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = DataTable(self.columns())
        splitter.addWidget(self.table)

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        lab = QLabel("状态变更记录（操作人 / 时间 / 意见）")
        lab.setStyleSheet("font-weight:bold;color:#37474f;")
        rlay.addWidget(lab)
        self.history = DataTable([
            ("created_at", "时间", 140), ("action", "动作", 90),
            ("from_status", "原状态", 90), ("to_status", "新状态", 90),
            ("operator", "操作人", 80), ("role", "角色", 80), ("opinion", "意见", 260),
        ])
        rlay.addWidget(self.history)
        splitter.addWidget(right)
        splitter.setSizes([520, 220])
        layout.addWidget(splitter, 1)

        self.action_bar = QHBoxLayout()
        layout.addLayout(self.action_bar)

    def columns(self) -> list[tuple[str, str, int]]:
        return []

    def refresh(self) -> None:
        self.table.load(self.rows)

    def reload_history(self, entity: str = "", entity_no: str = "") -> None:
        changes = services.list_status_changes(entity, entity_no, 200)
        self.history.load(changes)


# ---------------------------------------------------------------- ① 导入
class ImportStep(_StepPanel):
    required_permissions = (config.P_WB_IMPORT, config.P_TASK_VIEW)

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)

    def columns(self) -> list[tuple[str, str, int]]:
        return [("batch_no", "批次号", 190), ("filename", "文件", 160),
                ("total", "总数", 70), ("success", "成功", 70), ("failed", "失败", 70),
                ("status", "状态", 90), ("operator", "操作人", 80), ("created_at", "导入时间", 150),
                ("remark", "失败明细", 420)]

    def _build(self) -> None:
        super()._build()
        self.desc.setText(STEPS[0][1])
        self.action_bar.addWidget(make_button("批量导入运单", self.on_import, primary=True))
        self.action_bar.addWidget(make_button("下载导入模板", self.on_template))
        self.action_bar.addWidget(make_button("回滚所选批次", self.on_rollback))
        self.action_bar.addWidget(make_button("导出批次", self.on_export))
        self.action_bar.addStretch(1)

    def refresh(self) -> None:
        self.rows = services.list_batches(200)
        super().refresh()
        self.reload_history("import_batch")

    def on_import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择运单导入文件", str(config.EXPORT_DIR), "Excel/CSV (*.xlsx *.csv)")
        if not path:
            return
        self.page.guard(lambda: self._do_import(path))

    def _do_import(self, path: str) -> None:
        import pandas as pd
        if path.lower().endswith(".csv"):
            frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        else:
            frame = pd.read_excel(path, dtype=str)
        result = services.import_waybills(frame.to_dict("records"), os.path.basename(path))
        self.refresh()
        show_info(self, f"批次 {result['batch_no']}\n成功 {result['success']} 条，失败 {result['failed']} 条"
                         + ("\n\n" + "\n".join(result["details"][:10]) if result["details"] else ""))

    def on_template(self) -> None:
        import pandas as pd
        path = str(config.EXPORT_DIR / "运单导入模板.xlsx")
        pd.DataFrame([{"运单号": "CB20260011", "订单号": "SO10011", "租户": "A轮电商",
                       "分拣中心": "深圳分拣中心", "客户名称": "示例客户", "目的地": "德国柏林",
                       "优先级": "普通", "承诺时效": 168, "重量": 1.2, "运费": 68,
                       "渠道": "MOCK_4PX", "发货时间": "2026-11-01 10:00:00"}]).to_excel(
            path, index=False)
        show_info(self, f"模板已生成：{path}")

    def on_rollback(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择要回滚的批次。")
            return
        if not confirm(self, f"回滚批次 {row['batch_no']} 将删除该批次导入的运单及关联轨迹/异常，确认继续？",
                       "回滚确认"):
            return
        self.page.guard(lambda: services.rollback_batch(row["id"]))
        self.refresh()

    def on_export(self) -> None:
        export_rows(self, self.rows, "导入批次.xlsx", "导入批次")


# ---------------------------------------------------------------- ② 合并
class MergeStep(_StepPanel):
    required_permissions = (config.P_TRACK_VIEW,)

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)

    def columns(self) -> list[tuple[str, str, int]]:
        return [("waybill_no", "运单号", 140), ("source", "来源渠道", 120),
                ("event_time", "轨迹时间", 150), ("node", "节点", 90),
                ("status_code", "状态码", 130), ("location", "地点", 180),
                ("description", "描述", 360)]

    def _build(self) -> None:
        super()._build()
        self.desc.setText(STEPS[1][1])
        self.waybill = QLineEdit()
        self.waybill.setPlaceholderText("运单号（留空显示最近 500 条）")
        self.waybill.returnPressed.connect(self.refresh)
        self.action_bar.addWidget(self.waybill)
        self.action_bar.addWidget(make_button("查询合并轨迹", self.refresh, primary=True))
        self.action_bar.addWidget(make_button("执行全量跟踪刷新", self.on_fetch))
        self.action_bar.addWidget(make_button("导出", self.on_export))
        self.action_bar.addStretch(1)

    def refresh(self) -> None:
        no = self.waybill.text().strip()
        self.rows = services.list_tracks(waybill_no=no, limit=800)
        super().refresh()
        self.reload_history("waybill", no)

    def on_fetch(self) -> None:
        no = self.waybill.text().strip()
        nos = [no] if no else [r["waybill_no"] for r in services.list_waybills()][:200]
        if not nos:
            show_info(self, "没有可跟踪的运单。")
            return
        self.page.main.run_tracking(nos)

    def on_export(self) -> None:
        export_rows(self, self.rows, "合并轨迹.xlsx", "轨迹")


# ---------------------------------------------------------------- ③ 规则
class RuleStep(_StepPanel):
    required_permissions = (config.P_EXC_VIEW,)

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)

    def columns(self) -> list[tuple[str, str, int]]:
        return [("waybill_no", "运单号", 140), ("rule_code", "规则", 80),
                ("exception_type", "异常类型", 140), ("title", "标题", 200),
                ("level", "级别", 60), ("status", "状态", 90),
                ("detected_at", "发现时间", 150), ("owner", "责任人", 80),
                ("description", "描述", 400)]

    def _build(self) -> None:
        super()._build()
        self.desc.setText(STEPS[2][1])
        self.only_open = QComboBox()
        self.only_open.addItem("全部异常", "")
        self.only_open.addItem("仅未处理", "1")
        self.only_open.currentIndexChanged.connect(self.refresh)
        self.action_bar.addWidget(self.only_open)
        self.action_bar.addWidget(make_button("刷新", self.refresh, primary=True))
        self.action_bar.addWidget(make_button("立即扫描全部运单", self.on_scan))
        self.action_bar.addWidget(make_button("导出", self.on_export))
        self.action_bar.addStretch(1)

    def refresh(self) -> None:
        self.rows = services.list_exceptions(only_open=bool(self.only_open.currentData()))
        super().refresh()
        self.reload_history("exception")

    def on_scan(self) -> None:
        self.page.main.run_tracking([])  # 空列表 = 全部运单

    def on_export(self) -> None:
        export_rows(self, self.rows, "异常清单.xlsx", "异常")


# ---------------------------------------------------------------- ④ 时效
class TimelinessStep(_StepPanel):
    required_permissions = (config.P_TIME_VIEW,)

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)

    def columns(self) -> list[tuple[str, str, int]]:
        return [("waybill_no", "运单号", 140), ("node", "节点", 100), ("seq", "序号", 60),
                ("plan_at", "计划到达", 150), ("actual_at", "实际到达", 150),
                ("duration_hours", "耗时(h)", 80), ("plan_hours", "计划(h)", 80),
                ("delay_hours", "延误(h)", 80), ("node_status", "节点状态", 90)]

    def _build(self) -> None:
        super()._build()
        self.desc.setText(STEPS[3][1])
        self.waybill = QLineEdit()
        self.waybill.setPlaceholderText("运单号（可选）")
        self.waybill.returnPressed.connect(self.refresh)
        self.action_bar.addWidget(self.waybill)
        self.only_timeout = QComboBox()
        self.only_timeout.addItem("全部节点", "")
        self.only_timeout.addItem("仅超时节点", "1")
        self.only_timeout.currentIndexChanged.connect(self.refresh)
        self.action_bar.addWidget(self.only_timeout)
        self.action_bar.addWidget(make_button("刷新", self.refresh, primary=True))
        self.action_bar.addWidget(make_button("导出时效报表", self.on_export))
        self.action_bar.addWidget(make_button("打印时效报表", self.on_print))
        self.action_bar.addStretch(1)

    def refresh(self) -> None:
        self.rows = services.list_timeliness(waybill_no=self.waybill.text().strip(),
                                             only_timeout=bool(self.only_timeout.currentData()))
        super().refresh()
        self.reload_history("waybill", self.waybill.text().strip())

    def on_export(self) -> None:
        self.page.guard(self._export)

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出时效报表", str(config.EXPORT_DIR / "时效报表.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        stats.export_excel(path, extra={"时效节点明细": stats.pd.DataFrame(self.rows)})
        show_info(self, f"已导出：\n{path}")

    def on_print(self) -> None:
        self.page.guard(self._print)

    def _print(self) -> None:
        frame = stats.node_duration_report()
        detail = stats.pd.DataFrame(self.rows) if self.rows else None
        html_text = stats.build_report_html("时效分析报表", [("节点统计", frame), ("节点明细", detail)])
        print_html(self, html_text, "时效报表")


# ---------------------------------------------------------------- ⑤ 话术
class ReplyStep(_StepPanel):
    required_permissions = (config.P_REPLY_VIEW,)

    def __init__(self, page: "WorkflowPage") -> None:
        super().__init__(page)

    def columns(self) -> list[tuple[str, str, int]]:
        return [("code", "话术编号", 100), ("title", "标题", 180),
                ("scenario", "场景", 120), ("tags", "标签", 110),
                ("usage_count", "使用次数", 80), ("last_used_at", "最近使用", 150),
                ("template", "内容", 560)]

    def _build(self) -> None:
        super()._build()
        self.desc.setText(STEPS[4][1])
        self.waybill = QLineEdit()
        self.waybill.setPlaceholderText("运单号（生成话术时必填）")
        self.action_bar.addWidget(self.waybill)
        self.action_bar.addWidget(make_button("刷新话术库", self.refresh, primary=True))
        self.action_bar.addWidget(make_button("生成话术", self.on_generate))
        self.action_bar.addWidget(make_button("导出", self.on_export))
        self.action_bar.addStretch(1)

    def refresh(self) -> None:
        self.rows = services.list_replies()
        super().refresh()

    def on_generate(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条话术。")
            return
        no = self.waybill.text().strip()
        if not no:
            show_info(self, "请先在左上角输入运单号。")
            return
        self.page.guard(lambda: self._generate(row, no))

    def _generate(self, row: dict, no: str) -> None:
        text = services.render_reply(row["id"], no)
        dlg = FormDialog("生成的话术", [{"name": "text", "label": "话术内容", "type": "multiline"}], self)
        dlg.widgets["text"].setPlainText(text)
        dlg.widgets["text"].setReadOnly(True)
        dlg.exec()
        self.refresh()

    def on_export(self) -> None:
        export_rows(self, self.rows, "话术库.xlsx", "话术")


# ---------------------------------------------------------------- 流程主页面
class WorkflowPage(BasePage):
    """业务办理主流程页面（五个节点）。"""

    title = "业务流程办理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)

        intro = QLabel("主流程：运单导入 → 多源轨迹合并 → 异常规则 → 时效分析 → 客服话术"
                       "（每个节点均支持新增、修改、撤回、查询、状态变更记录操作人/时间/意见）")
        intro.setWordWrap(True)
        intro.setStyleSheet("background:#f1f8e9;border-left:4px solid #7cb342;padding:8px;")
        layout.addWidget(intro)

        self.tabs = QTabWidget()
        # 按当前角色的权限动态装配流程节点（缺权限的节点不出现，避免越权崩溃）
        session = security.get_session()
        self.steps: list[_StepPanel] = []
        step_classes = [ImportStep, MergeStep, RuleStep, TimelinessStep, ReplyStep]
        for (tab_name, _desc), cls in zip(STEPS, step_classes):
            if cls.required_permissions and not any(
                    session.can(perm) for perm in cls.required_permissions):
                continue
            panel = cls(self)
            self.steps.append(panel)
            self.tabs.addTab(panel, tab_name)
        if not self.steps:
            hint = QLabel("当前角色没有可访问的业务流程节点。")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(hint)
        else:
            layout.addWidget(self.tabs, 1)

    def refresh(self) -> None:
        for panel in self.steps:
            panel.refresh()


# ================================================================ 异常处理页
class ExceptionPage(BasePage):
    title = "异常处理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("waybill_no", "运单号", 140), ("rule_code", "规则", 80),
            ("exception_type", "异常类型", 140), ("title", "标题", 200),
            ("level", "级别", 60), ("status", "状态", 90),
            ("detected_at", "发现时间", 150), ("last_seen_at", "最近发现", 150),
            ("owner", "责任人", 80), ("sort_center", "分拣中心", 100),
            ("description", "描述", 380), ("handle_note", "处理意见", 240),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("运单号/描述")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)

        self.status = QComboBox()
        self.status.addItems(["全部"] + config.EXCEPTION_STATUS)
        self.filter_bar.add("状态", self.status)

        self.level = QComboBox()
        self.level.addItems(["全部"] + config.EXCEPTION_LEVELS)
        self.filter_bar.add("级别", self.level)

        self.only_open = QComboBox()
        self.only_open.addItem("全部", "")
        self.only_open.addItem("仅未处理", "1")
        self.only_open.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("范围", self.only_open)

        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_button("重置", self._reset)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("标记处理中", lambda: self.on_handle("处理中"), primary=True))
        bar.addWidget(make_button("标记已解决", lambda: self.on_handle("已解决"), primary=True))
        bar.addWidget(make_button("忽略异常", lambda: self.on_handle("已忽略")))
        bar.addWidget(make_button("新增异常", self.on_add))
        bar.addWidget(make_button("批量导入异常", self.on_import))
        bar.addWidget(make_button("生成话术", self.on_reply))
        bar.addWidget(make_button("上传附件", self.on_attachment))
        bar.addWidget(make_button("查看运单轨迹", self.on_tracks))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addWidget(make_button("打印", self.on_print))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def _reset(self) -> None:
        self.keyword.clear()
        self.status.setCurrentIndex(0)
        self.level.setCurrentIndex(0)
        self.only_open.setCurrentIndex(0)
        self.refresh()

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        self._rows = services.list_exceptions(
            keyword=self.keyword.text().strip(),
            status=self.status.currentData() or "",
            level=self.level.currentData() or "",
            only_open=bool(self.only_open.currentData()))
        self.table.load(self._rows)

    def on_handle(self, action: str) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择异常记录。")
            return
        dlg = FormDialog(f"异常处理 · {action}", [
            {"name": "note", "label": "处理意见", "type": "multiline"},
            {"name": "owner", "label": "责任人", "value": row.get("owner") or ""},
        ], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        self.guard(lambda: services.handle_exception(row["id"], action, data["note"], data["owner"]))
        self.refresh()

    def on_add(self) -> None:
        dlg = FormDialog("新增异常", [
            {"name": "waybill_no", "label": "运单号 *"},
            {"name": "exception_type", "label": "异常类型", "value": "人工登记异常"},
            {"name": "title", "label": "标题", "value": "人工登记异常"},
            {"name": "level", "label": "级别", "type": "combo", "items": config.EXCEPTION_LEVELS,
             "value": "中"},
            {"name": "description", "label": "描述", "type": "multiline"},
            {"name": "suggestion", "label": "处理建议", "type": "multiline"},
        ], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.create_exception(dlg.values()))
        self.refresh()

    def on_import(self) -> None:
        """批量导入异常（Excel/CSV）。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择异常导入文件", str(config.EXPORT_DIR), "Excel/CSV (*.xlsx *.csv)")
        if not path:
            return
        self.guard(lambda: self._do_import(path))

    def _do_import(self, path: str) -> None:
        import os

        import pandas as pd
        if path.lower().endswith(".csv"):
            frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        else:
            frame = pd.read_excel(path, dtype=str)
        result = services.import_exceptions(frame.to_dict("records"), os.path.basename(path))
        msg = f"成功 {result['success']} 条，失败 {result['failed']} 条"
        if result["details"]:
            msg += "\n\n失败明细：\n" + "\n".join(result["details"][:15])
        show_info(self, msg)
        self.refresh()

    def on_reply(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择异常记录。")
            return
        self.guard(lambda: self._reply(row))
    def _reply(self, row: dict) -> None:
        candidates = services.match_replies(row.get("exception_type") or "",
                                             row.get("title") or "")
        if not candidates:
            show_info(self, "没有可用话术。")
            return
        dlg = FormDialog("选择话术", [
            {"name": "reply", "label": "话术", "type": "combo",
             "items": [f"{c['code']} {c['title']}" for c in candidates]},
        ], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        index = dlg.values()["reply"].split()[0]
        reply = next(c for c in candidates if c["code"] == index)
        text = services.render_reply(reply["id"], row["waybill_no"], row["id"])
        dlg2 = FormDialog("生成的话术", [{"name": "text", "label": "话术内容", "type": "multiline"}], self)
        dlg2.widgets["text"].setPlainText(text)
        dlg2.widgets["text"].setReadOnly(True)
        dlg2.exec()

    def on_attachment(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择异常记录。")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择附件", str(config.ATTACH_DIR))
        if not path:
            return
        self.guard(lambda: services.add_attachment(
            "exception", row["id"], row["waybill_no"], path, "异常处理材料"))
        show_info(self, "附件已上传。")

    def on_tracks(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择异常记录。")
            return
        if self.main is not None:
            self.main.open_track_page(row["waybill_no"])

    def on_export(self) -> None:
        export_rows(self, self._rows, "异常清单.xlsx", "异常")

    def on_print(self) -> None:
        frame = stats.pd.DataFrame(self._rows) if self.rows else None
        html_text = stats.build_report_html("异常处理报表", [("异常明细", frame)])
        print_html(self, html_text, "异常报表")


# ================================================================ 时效分析页
class TimelinessPage(BasePage):
    title = "时效分析"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("waybill_no", "运单号", 140), ("node", "节点", 100), ("seq", "序号", 60),
            ("plan_at", "计划到达", 150), ("actual_at", "实际到达", 150),
            ("duration_hours", "耗时(h)", 80), ("plan_hours", "计划(h)", 80),
            ("delay_hours", "延误(h)", 80), ("node_status", "状态", 80),
            ("customer_name", "客户", 90), ("destination", "目的地", 120),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.waybill = QLineEdit()
        self.waybill.setPlaceholderText("运单号")
        self.waybill.returnPressed.connect(self.refresh)
        self.filter_bar.add("运单号", self.waybill)
        self.only_timeout = QComboBox()
        self.only_timeout.addItem("全部", "")
        self.only_timeout.addItem("仅超时", "1")
        self.only_timeout.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("筛选", self.only_timeout)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("导出时效报表", self.on_export, primary=True))
        bar.addWidget(make_button("打印", self.on_print))
        bar.addWidget(make_button("节点耗时图", self.on_chart))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        self._rows = services.list_timeliness(
            waybill_no=self.waybill.text().strip(),
            only_timeout=bool(self.only_timeout.currentData()))
        self.table.load(self._rows)

    def on_export(self) -> None:
        self.guard(self._export)

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出时效报表", str(config.EXPORT_DIR / "时效报表.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        stats.export_excel(path, extra={"时效节点明细": stats.pd.DataFrame(self._rows)})
        show_info(self, f"已导出：\n{path}")

    def on_print(self) -> None:
        self.guard(self._print)

    def _print(self) -> None:
        frame = stats.node_duration_report()
        html_text = stats.build_report_html("时效分析报表", [("节点统计", frame)])
        print_html(self, html_text, "时效报表")

    def on_chart(self) -> None:
        dlg = QWidget()
        lay = QVBoxLayout(dlg)
        canvas = ChartCanvas()
        lay.addWidget(canvas)
        frame = stats.node_duration_report()
        canvas.draw_from_frame("各节点平均耗时（小时）", frame, "节点", "实际平均(小时)")
        dlg.resize(700, 460)
        dlg.setWindowTitle("时效节点耗时")
        dlg.show()


# ================================================================ 提醒（超时处理）
class ReminderPage(BasePage):
    title = "提醒与超时处理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("remind_at", "提醒时间", 150), ("biz_no", "关联单号", 140),
            ("title", "标题", 240), ("level", "级别", 60), ("status", "状态", 90),
            ("content", "内容", 420), ("created_by", "创建人", 80),
            ("handled_by", "处理人", 80), ("handled_at", "处理时间", 150),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.status = QComboBox()
        self.status.addItems(["全部", "待处理", "已确认", "已忽略"])
        self.status.currentIndexChanged.connect(self.refresh)
        self.filter_bar.add("状态", self.status)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("确认处理", lambda: self.on_handle("已确认"), primary=True))
        bar.addWidget(make_button("忽略提醒", lambda: self.on_handle("已忽略")))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        status = self.status.currentText()
        self._rows = services.list_reminders("" if status == "全部" else status)
        self.table.load(self._rows)

    def on_handle(self, status: str) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择提醒。")
            return
        dlg = FormDialog(f"提醒处理 · {status}", [
            {"name": "opinion", "label": "处理意见", "type": "multiline"}], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.handle_reminder(row["id"], status, dlg.values()["opinion"]))
        self.refresh()

    def on_export(self) -> None:
        export_rows(self, self._rows, "提醒列表.xlsx", "提醒")
