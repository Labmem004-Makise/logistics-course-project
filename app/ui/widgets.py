# -*- coding: utf-8 -*-
"""界面通用组件：表格、筛选栏、表单对话框、消息提示、图表画布、导出/打印。"""
from __future__ import annotations

import os
from typing import Any, Callable, Iterable

from PyQt6.QtCore import QDate, Qt, QTimer
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtPrintSupport import QPrintDialog, QPrinter
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QDialog,
                             QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                             QMessageBox, QPushButton, QTableWidget,
                             QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from .. import config, security
from ..security import BusinessError

# ---------------------------------------------------------------- 消息提示
_ERROR_TITLE = {
    security.E_DUPLICATE: "重复提交",
    security.E_CONFLICT: "并发冲突",
    security.E_TIMEOUT: "操作超时",
    security.E_PERMISSION: "越权操作",
    security.E_NOT_FOUND: "数据不存在",
    security.E_VALIDATION: "数据校验未通过",
    security.E_IDEMPOTENT: "重复请求已拦截",
    security.E_DEPENDENCY: "业务规则限制",
}


def show_error(parent: QWidget | None, exc: Exception, title: str = "操作失败") -> None:
    """统一错误提示：把业务异常翻译成明确的中文提示。"""
    if isinstance(exc, BusinessError):
        name = _ERROR_TITLE.get(exc.code, "业务异常")
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"{name} · {title}")
        box.setText(exc.message)
        if exc.detail:
            box.setInformativeText(exc.detail)
        box.exec()
    else:
        QMessageBox.critical(parent, title, f"{exc}")


def show_info(parent: QWidget | None, text: str, title: str = "提示") -> None:
    QMessageBox.information(parent, title, text)


def confirm(parent: QWidget | None, text: str, title: str = "确认") -> bool:
    return QMessageBox.question(parent, title, text,
                                QMessageBox.StandardButton.Yes |
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


# ---------------------------------------------------------------- 表格
class DataTable(QTableWidget):
    """通用表格：支持列定义、字典数据装载、行选择与只读展示。"""

    def __init__(self, columns: list[tuple[str, str, int]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.columns = columns
        self._rows: list[dict] = []
        self.setColumnCount(len(columns))
        self.setHorizontalHeaderLabels([c[1] for c in columns])
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.setSortingEnabled(False)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.doubleClicked.connect(lambda *_: self.on_double_click())

    # -- 数据 ----------------------------------------------------------
    def load(self, rows: list[dict]) -> None:
        self._rows = rows or []
        self.setUpdatesEnabled(False)
        self.clearContents()
        self.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            for c, (key, _title, _w) in enumerate(self.columns):
                value = row.get(key)
                text = "" if value is None else str(value)
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, row)
                if key == "level" or key == "status":
                    item.setForeground(QColor(_status_color(text)))
                self.setItem(r, c, item)
        self.setUpdatesEnabled(True)

    def current_row(self) -> dict | None:
        idx = self.currentRow()
        if idx < 0 or idx >= len(self._rows):
            return None
        return self._rows[idx]

    def selected_rows(self) -> list[dict]:
        rows = []
        for idx in sorted({i.row() for i in self.selectedIndexes()}):
            if 0 <= idx < len(self._rows):
                rows.append(self._rows[idx])
        return rows

    def on_double_click(self) -> None:  # 子类可覆盖
        pass


def _status_color(text: str) -> str:
    mapping = {
        "已结案": "#2e7d32", "已解决": "#2e7d32", "已妥投": "#2e7d32", "正常": "#2e7d32",
        "已忽略": "#8e8e8e", "已撤回": "#8e8e8e",
        "异常处理中": "#c62828", "待处理": "#ef6c00", "处理中": "#ef6c00",
        "高": "#c62828", "中": "#ef6c00", "低": "#1565c0",
        "超时": "#c62828", "跟踪中": "#1565c0", "待跟踪": "#616161",
    }
    return mapping.get(text, "#212121")


# ---------------------------------------------------------------- 筛选栏
class FilterBar(QFrame):
    """条件查询栏：自动布局（标签 + 控件 + 查询/重置按钮）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(8, 6, 8, 6)
        self.layout_.setSpacing(6)
        self._actions: list[QWidget] = []

    def add(self, label: str, widget: QWidget, stretch: int = 0) -> QWidget:
        lab = QLabel(label)
        lab.setStyleSheet("color:#455a64;")
        self.layout_.addWidget(lab)
        self.layout_.addWidget(widget, stretch)
        self._actions.append(widget)
        return widget

    def add_line(self, label: str, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setClearButtonEnabled(True)
        self.add(label, edit)
        return edit

    def add_combo(self, label: str, items: Iterable[str], blank: str = "全部") -> QComboBox:
        combo = QComboBox()
        combo.addItem(blank, "")
        for item in items:
            combo.addItem(item, item)
        self.add(label, combo)
        return combo

    def add_date(self, label: str) -> QDateEdit:
        edit = QDateEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setDate(QDate.currentDate().addMonths(-1))
        self.add(label, edit)
        return edit

    def add_button(self, text: str, callback: Callable[[], None]) -> QPushButton:
        btn = QPushButton(text)
        btn.setStyleSheet("background:#1a73e8;color:white;padding:5px 14px;border-radius:4px;")
        btn.clicked.connect(callback)
        self.layout_.addWidget(btn)
        return btn

    def add_spacer(self) -> None:
        self.layout_.addStretch(1)

    def values(self) -> dict:
        out: dict[str, Any] = {}
        for w in self._actions:
            if isinstance(w, QLineEdit):
                out[w.placeholderText() or id(w)] = w.text().strip()
            elif isinstance(w, QComboBox):
                out[w.objectName() or id(w)] = w.currentData()
            elif isinstance(w, QDateEdit):
                out[w.objectName() or id(w)] = w.date().toString("yyyy-MM-dd")
        return out


# ---------------------------------------------------------------- 表单对话框
class FormDialog(QDialog):
    """通用表单对话框：按字段描述生成表单，返回 {字段: 值}。"""

    def __init__(self, title: str, fields: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self.form = QFormLayout(self)
        self.widgets: dict[str, QWidget] = {}
        self.readonly: list[str] = []

        for spec in fields:
            name = spec["name"]
            label = spec.get("label", name)
            kind = spec.get("type", "text")
            widget: QWidget
            if kind == "text":
                widget = QLineEdit(str(spec.get("value", "")))
            elif kind == "multiline":
                widget = QTextEdit()
                widget.setPlainText(str(spec.get("value", "")))
                widget.setMinimumHeight(90)
            elif kind == "combo":
                widget = QComboBox()
                widget.addItems(spec.get("items", []))
                if spec.get("value") in (spec.get("items") or []):
                    widget.setCurrentText(str(spec.get("value")))
                widget.setEditable(bool(spec.get("editable", False)))
            elif kind == "int":
                widget = QLineEdit(str(spec.get("value", "")))
            elif kind == "float":
                widget = QLineEdit(str(spec.get("value", "")))
            elif kind == "check":
                widget = QWidget()
                from PyQt6.QtWidgets import QCheckBox
                box = QCheckBox(spec.get("check_label", "启用"))
                box.setChecked(bool(spec.get("value", True)))
                lay = QHBoxLayout(widget)
                lay.setContentsMargins(0, 0, 0, 0)
                lay.addWidget(box)
                widget = box  # 直接使用 QCheckBox 本身
            elif kind == "password":
                widget = QLineEdit(str(spec.get("value", "")))
                widget.setEchoMode(QLineEdit.EchoMode.Password)
            else:
                widget = QLineEdit(str(spec.get("value", "")))
            if spec.get("readonly"):
                widget.setEnabled(False)
                self.readonly.append(name)
            if spec.get("tip"):
                widget.setToolTip(spec["tip"])
            self.widgets[name] = widget
            self.form.addRow(label, widget)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.form.addRow(buttons)

    def values(self) -> dict:
        out: dict[str, Any] = {}
        for name, widget in self.widgets.items():
            if isinstance(widget, QLineEdit):
                out[name] = widget.text().strip()
            elif isinstance(widget, QTextEdit):
                out[name] = widget.toPlainText().strip()
            elif isinstance(widget, QComboBox):
                out[name] = widget.currentText().strip()
            elif widget.__class__.__name__ == "QCheckBox":
                out[name] = widget.isChecked()
        return out


# ---------------------------------------------------------------- 导出 / 打印
def export_rows(parent: QWidget, rows: list[dict], default_name: str,
                sheet: str = "数据") -> None:
    """导出列表数据到 Excel。"""
    if not rows:
        show_info(parent, "当前没有可导出的数据。")
        return
    path, _ = QFileDialog.getSaveFileName(
        parent, "导出 Excel", str(config.EXPORT_DIR / default_name), "Excel 文件 (*.xlsx)")
    if not path:
        return
    try:
        from .. import stats
        stats.export_list_excel(path, rows, sheet)
        show_info(parent, f"已导出 {len(rows)} 条记录到：\n{path}")
    except Exception as exc:  # noqa: BLE001
        show_error(parent, exc, "导出失败")


def print_html(parent: QWidget, html_text: str, title: str = "报表") -> None:
    """打印 HTML 报表（QTextDocument + QPrinter）。"""
    if not html_text:
        show_info(parent, "没有可打印的内容。")
        return
    from PyQt6.QtGui import QTextDocument
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setDocName(title)
    dialog = QPrintDialog(printer, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    doc = QTextDocument()
    doc.setHtml(html_text)
    doc.print(printer)


# ---------------------------------------------------------------- 图表
_CJK_FONT_READY = False


def ensure_cjk_font() -> None:
    """为 matplotlib 配置中文字体（避免图表中文显示为方框）。"""
    global _CJK_FONT_READY
    if _CJK_FONT_READY:
        return
    _CJK_FONT_READY = True
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager, rcParams
        available = {f.name for f in font_manager.fontManager.ttflist}
        for name in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                     "Source Han Sans SC", "WenQuanYi Micro Hei", "SimSun"):
            if name in available:
                rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
                rcParams["axes.unicode_minus"] = False
                break
    except Exception:  # noqa: BLE001 - 字体缺失不影响主流程
        pass


class ChartCanvas(QWidget):
    """matplotlib 图表容器（Agg 后端 + FigureCanvasQTAgg）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        ensure_cjk_font()
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        from matplotlib.figure import Figure
        self.figure = Figure(figsize=(4.6, 2.6), dpi=100)
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.canvas)

    def draw(self, title: str, plotter: Callable[[Any], None]) -> None:
        """plotter 接收一个 Axes 对象，自行绘制。"""
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        try:
            plotter(ax)
        except Exception:  # noqa: BLE001 - 空数据时保持空白图
            ax.text(0.5, 0.5, "暂无数据", ha="center", va="center", color="#90a4ae")
        ax.set_title(title, fontsize=11)
        self.figure.tight_layout()
        self.canvas.draw_idle()

    def draw_from_frame(self, title: str, frame, x: str, y: str, kind: str = "bar") -> None:
        def plotter(ax):
            if frame is None or not len(frame):
                ax.text(0.5, 0.5, "暂无数据", ha="center", va="center", color="#90a4ae")
                return
            labels = [str(v) for v in frame[x].tolist()]
            values = [float(v) for v in frame[y].tolist()]
            if kind == "line":
                ax.plot(labels, values, marker="o", color="#1a73e8")
            elif kind == "pie":
                wedges, texts, autotexts = ax.pie(
                    values, labels=None, autopct="%1.0f%%", startangle=90,
                    wedgeprops={"edgecolor": "white", "linewidth": 1})
                ax.legend(wedges, [f"{l}  {v:.0f}" for l, v in zip(labels, values)],
                          loc="center left", bbox_to_anchor=(0.98, 0.5),
                          fontsize=8, frameon=False)
                for t in autotexts:
                    t.set_fontsize(8)
                return
            else:
                ax.bar(labels, values, color="#1a73e8")
            ax.tick_params(axis="x", rotation=45, labelsize=8)
            ax.grid(axis="y", alpha=0.3)
        self.draw(title, plotter)


# ---------------------------------------------------------------- 基础页面
class BasePage(QWidget):
    """所有功能页的基类：提供表格、刷新、导出、打印与统一错误处理。"""

    title = "页面"
    table_columns: list[tuple[str, str, int]] = []

    def __init__(self, main_window=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.main = main_window
        self.table: DataTable | None = None
        self._build()

    # -- 子类实现 ------------------------------------------------------
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        if self.table_columns:
            self.table = DataTable(self.table_columns)
            layout.addWidget(self.table, 1)
        else:
            layout.addStretch(1)

    def refresh(self) -> None:
        """重新加载数据（子类覆盖）。"""
        if self.table is not None:
            self.table.load([])

    def tool_buttons(self) -> list[QWidget]:
        return []

    # -- 通用工具 ------------------------------------------------------
    def guard(self, func: Callable[[], None]) -> None:
        """执行可能抛业务异常的动作并统一提示。"""
        try:
            func()
        except Exception as exc:  # noqa: BLE001
            show_error(self, exc)

    def reload(self) -> None:
        self.guard(self.refresh)


def make_button(text: str, callback: Callable[[], None], primary: bool = False) -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setStyleSheet("background:#1a73e8;color:white;padding:5px 12px;border-radius:4px;")
    btn.clicked.connect(callback)
    return btn
