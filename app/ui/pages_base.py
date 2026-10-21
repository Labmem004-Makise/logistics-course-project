# -*- coding: utf-8 -*-
"""基础数据页面：运单管理、轨迹查询、渠道管理、客服话术、异常规则。"""
from __future__ import annotations

import os
from typing import Any

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (QComboBox, QDateEdit, QFileDialog, QHBoxLayout, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QTextEdit,
                             QVBoxLayout, QWidget)

from .. import config, db, security, services, stats
from ..security import BusinessError
from .widgets import (BasePage, DataTable, FilterBar, FormDialog, confirm,
                      export_rows, make_button, print_html, show_error,
                      show_info)

# ================================================================ 运单管理
class WaybillPage(BasePage):
    title = "运单管理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("waybill_no", "运单号", 140), ("order_no", "订单号", 110),
            ("tenant", "租户", 90), ("sort_center", "分拣中心", 100),
            ("customer_name", "客户", 80), ("destination", "目的地", 110),
            ("status", "状态", 90), ("priority", "优先级", 70),
            ("promised_hours", "承诺时效(h)", 90), ("fee", "运费", 70),
            ("exception_count", "异常数", 60), ("last_track_time", "最后轨迹", 140),
            ("ship_time", "发货时间", 140), ("created_by", "创建人", 70),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)

        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("输入关键字后回车查询")
        self.keyword.setClearButtonEnabled(True)
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)

        self.kw_field = QComboBox()
        self.kw_field.addItems(["运单号", "订单号", "客户名称", "客户ID", "目的地"])
        self.filter_bar.add("查询字段", self.kw_field)

        self.status = QComboBox()
        self.status.addItems(["全部"] + config.WAYBILL_STATUS)
        self.filter_bar.add("状态", self.status)

        self.priority = QComboBox()
        self.priority.addItems(["全部"] + config.PRIORITIES)
        self.filter_bar.add("优先级", self.priority)

        self.tenant = QComboBox()
        self.tenant.addItem("全部", "")
        for t in services.db.query("SELECT DISTINCT tenant FROM waybill ORDER BY tenant"):
            self.tenant.addItem(t["tenant"], t["tenant"])
        self.filter_bar.add("租户", self.tenant)

        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(QDate.currentDate().addMonths(-3))
        self.filter_bar.add("创建起", self.date_from)

        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(QDate.currentDate())
        self.filter_bar.add("创建止", self.date_to)

        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_button("重置", self._reset)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("新增运单", self.on_add, primary=True))
        bar.addWidget(make_button("编辑", self.on_edit))
        bar.addWidget(make_button("撤回", self.on_withdraw))
        bar.addWidget(make_button("结案", self.on_close))
        bar.addWidget(make_button("查看轨迹", self.on_view_tracks))
        bar.addWidget(make_button("操作流水", self.on_history))
        bar.addWidget(make_button("刷新轨迹", self.on_fetch, primary=True))
        bar.addWidget(make_button("批量导入", self.on_import))
        bar.addWidget(make_button("导入模板", self.on_template))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addWidget(make_button("打印", self.on_print))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def _reset(self) -> None:
        self.keyword.clear()
        self.status.setCurrentIndex(0)
        self.priority.setCurrentIndex(0)
        self.tenant.setCurrentIndex(0)
        self.refresh()

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        field_map = {"运单号": "waybill_no", "订单号": "order_no", "客户名称": "customer_name",
                     "客户ID": "customer_id", "目的地": "destination"}
        rows = services.list_waybills(
            keyword=self.keyword.text().strip(),
            keyword_field=field_map.get(self.kw_field.currentText(), "waybill_no"),
            status=self.status.currentData() or "",
            tenant=self.tenant.currentData() or "",
            priority=self.priority.currentData() or "",
            date_from=self.date_from.date().toString("yyyy-MM-dd"),
            date_to=self.date_to.date().toString("yyyy-MM-dd"),
        )
        self._rows = rows
        self.table.load(rows)

    # -- 操作 ----------------------------------------------------------
    def _fields(self, row: dict | None = None) -> list[dict]:
        row = row or {}
        return [
            {"name": "waybill_no", "label": "运单号 *", "value": row.get("waybill_no", "")},
            {"name": "order_no", "label": "订单号", "value": row.get("order_no", "")},
            {"name": "tenant", "label": "租户 *", "value": row.get("tenant", "默认租户")},
            {"name": "sort_center", "label": "分拣中心", "value": row.get("sort_center", "")},
            {"name": "customer_id", "label": "客户ID", "value": row.get("customer_id", "")},
            {"name": "customer_name", "label": "客户名称", "value": row.get("customer_name", "")},
            {"name": "origin", "label": "起运地", "value": row.get("origin", "")},
            {"name": "destination", "label": "目的地", "value": row.get("destination", "")},
            {"name": "priority", "label": "优先级", "type": "combo",
             "items": config.PRIORITIES, "value": row.get("priority", "普通")},
            {"name": "promised_hours", "label": "承诺时效(小时)", "type": "float",
             "value": row.get("promised_hours", 120)},
            {"name": "weight", "label": "重量(kg)", "type": "float", "value": row.get("weight", 0)},
            {"name": "fee", "label": "运费", "type": "float", "value": row.get("fee", 0)},
            {"name": "ship_time", "label": "发货时间", "value": row.get("ship_time", "")},
            {"name": "expect_arrive_time", "label": "预计到达", "value": row.get("expect_arrive_time", "")},
            {"name": "status", "label": "状态", "type": "combo",
             "items": config.WAYBILL_STATUS, "value": row.get("status", "待跟踪")},
        ]

    def on_add(self) -> None:
        dlg = FormDialog("新增运单", self._fields(), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.create_waybill(dlg.values()))
        self.refresh()

    def on_edit(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条运单。")
            return
        dlg = FormDialog(f"编辑运单 {row['waybill_no']}", self._fields(row), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        data.pop("waybill_no", None)  # 运单号不允许修改
        self.guard(lambda: services.update_waybill(row["id"], data, row.get("version")))
        self.refresh()

    def on_withdraw(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条运单。")
            return
        if not confirm(self, f"确认撤回运单 {row['waybill_no']}？\n撤回后不可继续跟踪。", "撤回确认"):
            return
        dlg = FormDialog("撤回运单", [{"name": "opinion", "label": "撤回意见", "type": "multiline"}], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.withdraw_waybill(row["id"], dlg.values()["opinion"]))
        self.refresh()

    def on_close(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条运单。")
            return
        dlg = FormDialog("结案", [{"name": "opinion", "label": "结案意见", "type": "multiline"}], self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.close_waybill(row["id"], dlg.values()["opinion"]))
        self.refresh()

    def on_view_tracks(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条运单。")
            return
        if self.main is not None:
            self.main.open_track_page(row["waybill_no"])

    def on_history(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择一条运单。")
            return
        changes = services.list_status_changes("waybill", row["waybill_no"])
        if not changes:
            show_info(self, "该运单暂无操作流水。")
            return
        html_rows = "<table border='1' cellspacing='0' cellpadding='4'><tr>" \
                    "<th>时间</th><th>动作</th><th>原状态</th><th>新状态</th><th>操作人</th><th>角色</th><th>意见</th></tr>"
        for c in changes:
            html_rows += (f"<tr><td>{c['created_at']}</td><td>{c['action']}</td>"
                          f"<td>{c['from_status'] or '-'}</td><td>{c['to_status'] or '-'}</td>"
                          f"<td>{c['operator']}</td><td>{c['role']}</td><td>{c['opinion'] or '-'}</td></tr>")
        html_rows += "</table>"
        page_html = (f"<h3>运单 {row['waybill_no']} 操作流水</h3>" + html_rows)
        print_html(self, page_html, "操作流水")

    def on_fetch(self) -> None:
        rows = self.table.selected_rows() or ([self.table.current_row()] if self.table.current_row() else [])
        if not rows:
            show_info(self, "请先选择需要刷新轨迹的运单（可多选）。")
            return
        nos = [r["waybill_no"] for r in rows]
        if self.main is not None:
            self.main.run_tracking(nos)

    def on_import(self) -> None:
        if not security.get_session().can(config.P_WB_IMPORT):
            show_error(self, security.permission_denied("越权操作：当前角色没有批量导入权限"))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择运单导入文件", str(config.EXPORT_DIR), "Excel/CSV (*.xlsx *.csv)")
        if not path:
            return
        self.guard(lambda: self._do_import(path))

    def _do_import(self, path: str) -> None:
        import pandas as pd
        if path.lower().endswith(".csv"):
            frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        else:
            frame = pd.read_excel(path, dtype=str)
        rows = frame.to_dict("records")
        result = services.import_waybills(rows, os.path.basename(path))
        msg = (f"批次号：{result['batch_no']}\n成功 {result['success']} 条，失败 {result['failed']} 条")
        if result["details"]:
            msg += "\n\n失败明细：\n" + "\n".join(result["details"][:15])
        QMessageBox.information(self, "导入结果", msg)
        self.refresh()

    def on_template(self) -> None:
        import pandas as pd
        path = str(config.EXPORT_DIR / "运单导入模板.xlsx")
        template = pd.DataFrame([{
            "运单号": "CB20260011", "订单号": "SO10011", "租户": "A轮电商",
            "分拣中心": "深圳分拣中心", "客户名称": "示例客户", "客户ID": "CUS011",
            "起运地": "中国深圳", "目的地": "德国柏林", "优先级": "普通",
            "承诺时效": 168, "重量": 1.2, "运费": 68, "渠道": "MOCK_4PX",
            "发货时间": "2026-11-01 10:00:00",
        }])
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            template.to_excel(writer, sheet_name="运单导入模板", index=False)
        show_info(self, f"模板已生成：\n{path}")

    def on_export(self) -> None:
        export_rows(self, self._rows, "运单列表.xlsx", "运单")

    def on_print(self) -> None:
        frame = stats.pd.DataFrame(self._rows) if stats.pd else None
        html_text = stats.build_report_html("运单列表", [("运单明细", frame)],
                                            self.date_from.date().toString("yyyy-MM-dd"),
                                            self.date_to.date().toString("yyyy-MM-dd"))
        print_html(self, html_text, "运单列表")


# ================================================================ 轨迹查询
class TrackPage(BasePage):
    title = "轨迹查询"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("waybill_no", "运单号", 140), ("event_time", "轨迹时间", 150),
            ("source", "来源渠道", 120), ("node", "节点", 90),
            ("status_code", "状态码", 120), ("location", "地点", 180),
            ("description", "轨迹描述", 320), ("operator", "操作员", 90),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

        self.waybill_no = QLineEdit()
        self.waybill_no.setPlaceholderText("运单号")
        self.waybill_no.returnPressed.connect(self.refresh)
        self.filter_bar.add("运单号", self.waybill_no)

        self.source = QComboBox()
        self.source.addItem("全部", "")
        for c in db.query("SELECT code, name FROM channel ORDER BY priority"):
            self.source.addItem(f"{c['name']}({c['code']})", c["code"])
        self.filter_bar.add("来源", self.source)

        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("描述/地点关键字")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)

        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(QDate.currentDate().addMonths(-1))
        self.filter_bar.add("时间起", self.date_from)

        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(QDate.currentDate())
        self.filter_bar.add("时间止", self.date_to)

        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_button("重置", self._reset)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("合并视图", self.on_merge_view))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addWidget(make_button("打印", self.on_print))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def _reset(self) -> None:
        self.waybill_no.clear()
        self.keyword.clear()
        self.source.setCurrentIndex(0)
        self.refresh()

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        rows = services.list_tracks(
            waybill_no=self.waybill_no.text().strip(),
            source=self.source.currentData() or "",
            keyword=self.keyword.text().strip(),
            date_from=self.date_from.date().toString("yyyy-MM-dd"),
            date_to=self.date_to.date().toString("yyyy-MM-dd"))
        self._rows = rows
        self.table.load(rows)

    def on_merge_view(self) -> None:
        """按运单展示多源合并后的时间线（同一运单轨迹按时间排序）。"""
        rows = self._rows
        if not rows:
            show_info(self, "暂无轨迹数据。")
            return
        by_wb: dict[str, list[dict]] = {}
        for r in rows:
            by_wb.setdefault(r["waybill_no"], []).append(r)
        html = "<h3>多源轨迹合并视图（同一运单按时间排序）</h3>"
        for wb, items in list(by_wb.items())[:20]:
            items.sort(key=lambda x: x["event_time"])
            html += f"<h4>运单 {wb}（{len(items)} 条轨迹 / {len({i['source'] for i in items})} 个来源）</h4>"
            html += ("<table border='1' cellspacing='0' cellpadding='3'>"
                     "<tr><th>时间</th><th>来源</th><th>节点</th><th>描述</th></tr>")
            for i in items:
                html += (f"<tr><td>{i['event_time']}</td><td>{i['source']}</td>"
                         f"<td>{i['node'] or '-'}</td><td>{i['description'] or '-'}</td></tr>")
            html += "</table>"
        print_html(self, html, "轨迹合并视图")

    def on_export(self) -> None:
        export_rows(self, self._rows, "轨迹数据.xlsx", "轨迹")

    def on_print(self) -> None:
        frame = stats.pd.DataFrame(self._rows) if stats.pd else None
        html_text = stats.build_report_html("轨迹数据报表", [("轨迹明细", frame)])
        print_html(self, html_text, "轨迹报表")


# ================================================================ 渠道管理
class ChannelPage(BasePage):
    title = "渠道管理"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("code", "渠道编码", 130), ("name", "渠道名称", 160),
            ("provider", "类型", 80), ("api_base", "接口地址", 240),
            ("priority", "优先级", 70), ("weight", "权重", 60),
            ("timeout", "超时(s)", 70), ("retry", "重试", 60),
            ("enabled_text", "状态", 70), ("success_rate", "成功率", 80),
            ("remark", "备注", 200),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("渠道编码/名称")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("新增渠道", self.on_add, primary=True))
        bar.addWidget(make_button("编辑", self.on_edit))
        bar.addWidget(make_button("启用/停用", self.on_toggle))
        bar.addWidget(make_button("测试连通性", self.on_test))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        rows = services.list_channels()
        kw = self.keyword.text().strip()
        if kw:
            rows = [r for r in rows if kw in (r["code"] or "") or kw in (r["name"] or "")]
        for r in rows:
            r["enabled_text"] = "启用" if r.get("enabled") else "停用"
        self._rows = rows
        self.table.load(rows)

    def _fields(self, row: dict | None = None) -> list[dict]:
        row = row or {}
        return [
            {"name": "code", "label": "渠道编码 *", "value": row.get("code", "")},
            {"name": "name", "label": "渠道名称 *", "value": row.get("name", "")},
            {"name": "provider", "label": "类型", "type": "combo", "items": ["mock", "http"],
             "value": row.get("provider", "mock"), "tip": "mock=本地模拟源；http=真实接口源"},
            {"name": "api_base", "label": "接口地址", "value": row.get("api_base", "")},
            {"name": "track_path", "label": "接口路径", "value": row.get("track_path", "")},
            {"name": "priority", "label": "优先级", "type": "int", "value": row.get("priority", 9)},
            {"name": "weight", "label": "权重", "type": "float", "value": row.get("weight", 1.0)},
            {"name": "timeout", "label": "超时(秒)", "type": "float", "value": row.get("timeout", 5)},
            {"name": "retry", "label": "重试次数", "type": "int", "value": row.get("retry", 2)},
            {"name": "enabled", "label": "启用", "type": "check", "value": bool(row.get("enabled", 1))},
            {"name": "remark", "label": "备注", "type": "multiline", "value": row.get("remark", "")},
        ]

    def on_add(self) -> None:
        dlg = FormDialog("新增渠道", self._fields(), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.save_channel(dlg.values()))
        self.refresh()

    def on_edit(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择渠道。")
            return
        dlg = FormDialog(f"编辑渠道 {row['code']}", self._fields(row), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        data.pop("code", None)
        self.guard(lambda: services.save_channel(data, row["id"]))
        self.refresh()

    def on_toggle(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择渠道。")
            return
        self.guard(lambda: services.toggle_channel(row["id"], not row.get("enabled")))
        self.refresh()

    def on_test(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择渠道。")
            return
        self.guard(self._test)

    def _test(self) -> None:
        from ..adapters import get_registry
        row = self.table.current_row()
        adapter = get_registry().build(row)
        sample = {"waybill_no": "TEST0001", "ship_time": db.now_str()}
        events = adapter.fetch(sample)
        show_info(self, f"渠道 {row['code']} 连通正常，返回 {len(events)} 条轨迹样本。")

    def on_export(self) -> None:
        export_rows(self, self._rows, "渠道列表.xlsx", "渠道")


# ================================================================ 客服话术
class ReplyPage(BasePage):
    title = "客服话术"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("code", "话术编号", 100), ("title", "标题", 170),
            ("scenario", "适用场景", 120), ("channel", "适用渠道", 90),
            ("tags", "标签", 110), ("usage_count", "使用次数", 80),
            ("last_used_at", "最近使用", 140), ("enabled_text", "状态", 70),
            ("template", "话术内容", 520),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("标题/编号/内容")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)
        self.scenario = QComboBox()
        self.scenario.addItems(["全部"] + config.REPLY_SCENES)
        self.filter_bar.add("场景", self.scenario)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("新增话术", self.on_add, primary=True))
        bar.addWidget(make_button("编辑", self.on_edit))
        bar.addWidget(make_button("启用/停用", self.on_toggle))
        bar.addWidget(make_button("删除", self.on_delete))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        rows = services.list_replies(keyword=self.keyword.text().strip(),
                                      scenario=self.scenario.currentText()
                                      if self.scenario.currentIndex() else "")
        for r in rows:
            r["enabled_text"] = "启用" if r.get("enabled") else "停用"
        self._rows = rows
        self.table.load(rows)

    def _fields(self, row: dict | None = None) -> list[dict]:
        row = row or {}
        return [
            {"name": "code", "label": "话术编号", "value": row.get("code", "")},
            {"name": "title", "label": "标题 *", "value": row.get("title", "")},
            {"name": "scenario", "label": "适用场景", "type": "combo", "editable": True,
             "items": config.REPLY_SCENES, "value": row.get("scenario", "")},
            {"name": "channel", "label": "适用渠道", "value": row.get("channel", "*")},
            {"name": "tags", "label": "标签", "value": row.get("tags", "")},
            {"name": "variables", "label": "变量说明", "value": row.get("variables", "")},
            {"name": "template", "label": "话术内容 *", "type": "multiline",
             "value": row.get("template", ""), "tip": "使用 {waybill_no} 等占位符"},
            {"name": "remark", "label": "备注", "value": row.get("remark", "")},
            {"name": "enabled", "label": "启用", "type": "check", "value": bool(row.get("enabled", 1))},
        ]

    def on_add(self) -> None:
        dlg = FormDialog("新增话术", self._fields(), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.guard(lambda: services.save_reply(dlg.values()))
        self.refresh()

    def on_edit(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择话术。")
            return
        dlg = FormDialog(f"编辑话术 {row['code']}", self._fields(row), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        data.pop("code", None)
        self.guard(lambda: services.save_reply(data, row["id"]))
        self.refresh()

    def on_toggle(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择话术。")
            return
        data = dict(row)
        data["enabled"] = 0 if row.get("enabled") else 1
        self.guard(lambda: services.save_reply(data, row["id"]))
        self.refresh()

    def on_delete(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择话术。")
            return
        if not confirm(self, f"确认删除话术「{row['title']}」？", "删除确认"):
            return
        self.guard(lambda: services.delete_reply(row["id"]))
        self.refresh()

    def on_export(self) -> None:
        export_rows(self, self._rows, "客服话术.xlsx", "话术")


# ================================================================ 异常规则
class RulePage(BasePage):
    title = "异常规则"

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        self.columns = [
            ("code", "规则编号", 90), ("name", "规则名称", 150),
            ("rule_type_text", "规则类型", 130), ("threshold_minutes", "阈值(分钟)", 100),
            ("keywords", "关键词", 200), ("level", "级别", 60),
            ("auto_action", "处理动作", 110), ("enabled_text", "状态", 60),
            ("description", "说明", 320),
        ]
        super().__init__(main_window, parent)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("规则名称/编号")
        self.keyword.returnPressed.connect(self.refresh)
        self.filter_bar.add("关键字", self.keyword)
        self.filter_bar.add_button("查询", self.refresh)
        self.filter_bar.add_spacer()

        self.table = DataTable(self.columns)
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.addWidget(make_button("新增规则", self.on_add, primary=True))
        bar.addWidget(make_button("编辑", self.on_edit))
        bar.addWidget(make_button("启用/停用", self.on_toggle))
        bar.addWidget(make_button("导出Excel", self.on_export))
        bar.addStretch(1)
        layout.addLayout(bar)
        self._rows: list[dict] = []

    def refresh(self) -> None:
        self.guard(self._load)

    def _load(self) -> None:
        rows = services.list_rules()
        kw = self.keyword.text().strip()
        if kw:
            rows = [r for r in rows if kw in (r["name"] or "") or kw in (r["code"] or "")]
        for r in rows:
            r["rule_type_text"] = config.RULE_TYPES.get(r["rule_type"], r["rule_type"])
            r["enabled_text"] = "启用" if r.get("enabled") else "停用"
        self._rows = rows
        self.table.load(rows)

    def _fields(self, row: dict | None = None) -> list[dict]:
        row = row or {}
        return [
            {"name": "code", "label": "规则编号", "value": row.get("code", "")},
            {"name": "name", "label": "规则名称 *", "value": row.get("name", "")},
            {"name": "rule_type", "label": "规则类型 *", "type": "combo",
             "items": list(config.RULE_TYPES.values()), "value": row.get("name", "")
             if row.get("rule_type") in config.RULE_TYPES else "轨迹停滞超时"},
            {"name": "threshold_minutes", "label": "阈值(分钟)", "type": "float",
             "value": row.get("threshold_minutes", 60)},
            {"name": "keywords", "label": "关键词(逗号分隔)", "value": row.get("keywords", "")},
            {"name": "level", "label": "异常级别", "type": "combo",
             "items": config.EXCEPTION_LEVELS, "value": row.get("level", "中")},
            {"name": "auto_action", "label": "处理动作", "type": "combo",
             "items": ["仅提醒", "自动提醒", "自动建异常"], "value": row.get("auto_action", "仅提醒")},
            {"name": "description", "label": "规则说明", "type": "multiline",
             "value": row.get("description", "")},
            {"name": "enabled", "label": "启用", "type": "check", "value": bool(row.get("enabled", 1))},
        ]

    def on_add(self) -> None:
        dlg = FormDialog("新增异常规则", self._fields(), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        data["rule_type"] = config.RULE_TYPES_REVERSE.get(data["rule_type"], "stagnation")
        self.guard(lambda: services.save_rule(data))
        self.refresh()

    def on_edit(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择规则。")
            return
        dlg = FormDialog(f"编辑规则 {row['code']}", self._fields(row), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.values()
        data.pop("code", None)
        data["rule_type"] = config.RULE_TYPES_REVERSE.get(data["rule_type"], row["rule_type"])
        self.guard(lambda: services.save_rule(data, row["id"]))
        self.refresh()

    def on_toggle(self) -> None:
        row = self.table.current_row()
        if not row:
            show_info(self, "请先选择规则。")
            return
        self.guard(lambda: services.toggle_rule(row["id"], not row.get("enabled")))
        self.refresh()

    def on_export(self) -> None:
        export_rows(self, self._rows, "异常规则.xlsx", "规则")
