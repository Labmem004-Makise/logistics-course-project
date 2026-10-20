# -*- coding: utf-8 -*-
"""统计分析与导出：pandas 聚合、看板指标、Excel 导出、打印报表。

统计口径与业务规则保持一致：
- 异常率 = 出现异常的运单数 / 运单总数（同一运单多次异常只计 1 单）；
- 妥投率 = 轨迹中含"已妥投"节点的运单数 / 运单总数；
- 平均时效 = (最后一条轨迹时间 - 发货时间) 的平均值（小时）；
- 时效统计按节点计算（timeliness 表）。
"""
from __future__ import annotations

import html
import os
from datetime import datetime, timedelta
from typing import Any

from . import config, db, security

try:
    import pandas as pd
except Exception:  # pragma: no cover - 依赖缺失时的兜底
    pd = None  # type: ignore


# ---------------------------------------------------------------- 基础查询
def _waybill_frame(date_from: str = "", date_to: str = "", tenant: str = "") -> Any:
    sql = ("SELECT w.*, c.name AS channel_name, c.code AS channel_code "
           "FROM waybill w LEFT JOIN channel c ON w.channel_id=c.id WHERE 1=1")
    params: list[Any] = []
    if date_from:
        sql += " AND w.created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND w.created_at <= ?"
        params.append(date_to + " 23:59:59")
    if tenant:
        sql += " AND w.tenant = ?"
        params.append(tenant)
    session = security.get_session()
    scope = session.tenant_scope
    if scope != "*":
        sql += " AND w.tenant = ?"
        params.append(scope)
    sql += " ORDER BY w.id"
    return pd.DataFrame([dict(r) for r in db.query(sql, params)])


def _exception_frame(date_from: str = "", date_to: str = "", tenant: str = "") -> Any:
    sql = "SELECT * FROM exception WHERE 1=1"
    params: list[Any] = []
    if date_from:
        sql += " AND detected_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND detected_at <= ?"
        params.append(date_to + " 23:59:59")
    if tenant:
        sql += " AND tenant = ?"
        params.append(tenant)
    session = security.get_session()
    scope = session.tenant_scope
    if scope != "*":
        sql += " AND tenant = ?"
        params.append(scope)
    return pd.DataFrame([dict(r) for r in db.query(sql, params)])


def _timeliness_frame(tenant: str = "") -> Any:
    sql = ("SELECT t.*, w.tenant FROM timeliness t "
           "LEFT JOIN waybill w ON w.waybill_no=t.waybill_no WHERE 1=1")
    params: list[Any] = []
    if tenant:
        sql += " AND w.tenant = ?"
        params.append(tenant)
    session = security.get_session()
    scope = session.tenant_scope
    if scope != "*":
        sql += " AND w.tenant = ?"
        params.append(scope)
    return pd.DataFrame([dict(r) for r in db.query(sql, params)])


# ---------------------------------------------------------------- 指标
def overview_metrics(date_from: str = "", date_to: str = "", tenant: str = "") -> dict:
    """看板核心指标。"""
    security.check_permission(config.P_STATS_VIEW, "统计指标")
    wb = _waybill_frame(date_from, date_to, tenant)
    exc = _exception_frame(date_from, date_to, tenant)
    tl = _timeliness_frame(tenant)

    total = int(len(wb))
    abnormal_waybills = int(exc["waybill_no"].nunique()) if len(exc) else 0
    closed = int((wb["status"] == "已结案").sum()) if total else 0
    open_exc = int(exc["status"].isin(["待处理", "处理中"]).sum()) if len(exc) else 0

    delivered = 0
    avg_hours = 0.0
    if total:
        delivered = int(db.scalar(
            "SELECT COUNT(DISTINCT waybill_no) FROM track WHERE node='已妥投'") or 0)
        rows = db.query(
            "SELECT w.waybill_no, w.ship_time, MAX(t.event_time) AS last_time "
            "FROM waybill w JOIN track t ON t.waybill_no=w.waybill_no "
            "WHERE w.ship_time IS NOT NULL GROUP BY w.waybill_no")
        deltas = []
        for r in rows:
            ship = _parse(r["ship_time"])
            last = _parse(r["last_time"])
            if ship and last:
                deltas.append((last - ship).total_seconds() / 3600.0)
        avg_hours = round(sum(deltas) / len(deltas), 1) if deltas else 0.0

    timeout_nodes = int(tl["is_timeout"].sum()) if len(tl) else 0
    # 平均延误口径：只统计发生延误（delay > 0）的节点平均延误小时
    positive_delay = tl[tl["delay_hours"] > 0]["delay_hours"] if len(tl) else []
    avg_delay = round(float(positive_delay.mean()), 1) if len(positive_delay) else 0.0

    return {
        "运单总量": total,
        "跟踪中": int((wb["status"] == "跟踪中").sum()) if total else 0,
        "异常处理中": int((wb["status"] == "异常处理中").sum()) if total else 0,
        "已结案": closed,
        "已撤回": int((wb["status"] == "已撤回").sum()) if total else 0,
        "异常运单数": abnormal_waybills,
        "异常记录数": int(len(exc)),
        "未处理异常": open_exc,
        "异常率": round(abnormal_waybills / total * 100, 2) if total else 0.0,
        "妥投率": round(delivered / total * 100, 2) if total else 0.0,
        "平均时效(小时)": avg_hours,
        "超时节点数": timeout_nodes,
        "平均节点延误(小时)": avg_delay,
    }


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- 维度统计
DIMENSIONS = {
    "时间(日)": "date",
    "时间(月)": "month",
    "运单状态": "status",
    "租户": "tenant",
    "分拣中心": "sort_center",
    "渠道": "channel_name",
    "优先级": "priority",
    "客户": "customer_name",
}


def dimension_report(dim: str = "时间(日)", date_from: str = "", date_to: str = "",
                      tenant: str = "") -> Any:
    """按维度统计（运单量/异常量/异常率/妥投率/平均时效）。"""
    security.check_permission(config.P_STATS_VIEW, "维度统计")
    key = DIMENSIONS.get(dim, "date")
    wb = _waybill_frame(date_from, date_to, tenant)
    exc = _exception_frame(date_from, date_to, tenant)
    tl = _timeliness_frame(tenant)

    if key == "date":
        wb["_dim"] = wb["created_at"].astype(str).str.slice(0, 10)
    elif key == "month":
        wb["_dim"] = wb["created_at"].astype(str).str.slice(0, 7)
    elif key == "channel_name":
        wb["_dim"] = wb["channel_name"].fillna("未分配")
    else:
        wb["_dim"] = wb[key].fillna("未分类") if key in wb.columns else "未分类"

    grouped = wb.groupby("_dim")
    result = pd.DataFrame({
        "运单量": grouped.size(),
    })
    if "exception_count" in wb.columns:
        result["异常运单数"] = grouped["exception_count"].apply(lambda s: int((s > 0).sum()))
    else:
        result["异常运单数"] = 0
    result["异常率(%)"] = (result["异常运单数"] / result["运单量"] * 100).round(2)
    result["已结案"] = grouped["status"].apply(lambda s: int((s == "已结案").sum()))

    if len(exc):
        exc_dim_map = dict(zip(wb["waybill_no"], wb["_dim"]))
        exc["_dim"] = exc["waybill_no"].map(exc_dim_map)
        exc_counts = exc.dropna(subset=["_dim"]).groupby("_dim").size()
        result["异常记录数"] = exc_counts.reindex(result.index).fillna(0).astype(int)
    else:
        result["异常记录数"] = 0

    if len(tl):
        tl_dim_map = dict(zip(wb["waybill_no"], wb["_dim"]))
        tl["_dim"] = tl["waybill_no"].map(tl_dim_map)
        tl_valid = tl.dropna(subset=["_dim"])
        result["超时节点数"] = (tl_valid.groupby("_dim")["is_timeout"].sum()
                                .reindex(result.index).fillna(0).astype(int))
        result["平均节点延误(小时)"] = (tl_valid[tl_valid["delay_hours"] > 0]
                                       .groupby("_dim")["delay_hours"].mean()
                                       .reindex(result.index).fillna(0).round(1))
    else:
        result["超时节点数"] = 0
        result["平均节点延误(小时)"] = 0.0

    result = result.reset_index().rename(columns={"_dim": dim})
    result = result.sort_values("运单量", ascending=False).reset_index(drop=True)
    return result


def daily_trend(date_from: str = "", date_to: str = "", tenant: str = "") -> Any:
    """每日运单量与异常量趋势（看板折线图）。"""
    wb = _waybill_frame(date_from, date_to, tenant)
    exc = _exception_frame(date_from, date_to, tenant)
    days = pd.date_range(start=(date_from or (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")),
                         end=(date_to or datetime.now().strftime("%Y-%m-%d")), freq="D")
    frame = pd.DataFrame({"日期": days.strftime("%Y-%m-%d")})
    if len(wb):
        wb["_d"] = wb["created_at"].astype(str).str.slice(0, 10)
        counts = wb.groupby("_d").size()
        frame["运单量"] = frame["日期"].map(counts).fillna(0).astype(int)
    else:
        frame["运单量"] = 0
    if len(exc):
        exc["_d"] = exc["detected_at"].astype(str).str.slice(0, 10)
        ecounts = exc.groupby("_d").size()
        frame["异常量"] = frame["日期"].map(ecounts).fillna(0).astype(int)
    else:
        frame["异常量"] = 0
    return frame


def status_distribution(tenant: str = "") -> Any:
    wb = _waybill_frame(tenant=tenant)
    if not len(wb):
        return pd.DataFrame({"状态": [], "数量": []})
    data = wb.groupby("status").size().reset_index(name="数量")
    return data.rename(columns={"status": "状态"})


def tenant_distribution(tenant: str = "") -> Any:
    wb = _waybill_frame(tenant=tenant)
    if not len(wb):
        return pd.DataFrame({"租户": [], "数量": []})
    data = wb.groupby("tenant").size().reset_index(name="数量")
    return data.rename(columns={"tenant": "租户"})


def exception_type_distribution(tenant: str = "") -> Any:
    exc = _exception_frame(tenant=tenant)
    if not len(exc):
        return pd.DataFrame({"异常类型": [], "数量": []})
    data = exc.groupby("exception_type").size().reset_index(name="数量").sort_values(
        "数量", ascending=False)
    return data.rename(columns={"exception_type": "异常类型"})


def channel_distribution(tenant: str = "") -> Any:
    wb = _waybill_frame(tenant=tenant)
    if not len(wb):
        return pd.DataFrame({"渠道": [], "数量": []})
    data = wb.groupby(wb["channel_name"].fillna("未分配")).size().reset_index(name="数量")
    return data.rename(columns={"channel_name": "渠道"})


def node_duration_report(tenant: str = "") -> Any:
    """时效节点统计（按节点计算：平均耗时/计划耗时/平均延误）。"""
    tl = _timeliness_frame(tenant)
    if not len(tl):
        return pd.DataFrame({"节点": [], "实际平均(小时)": [], "计划(小时)": [],
                             "平均延误(小时)": [], "超时次数": [], "样本数": []})
    grouped = tl.groupby("node")
    out = pd.DataFrame({
        "实际平均(小时)": grouped["duration_hours"].mean().round(2),
        "计划(小时)": grouped["plan_hours"].first(),
        "平均延误(小时)": grouped["delay_hours"].mean().round(2),
        "超时次数": grouped["is_timeout"].sum(),
        "样本数": grouped.size(),
    }).reset_index().rename(columns={"node": "节点"})
    order = {n: i for i, n in enumerate(config.NODE_SEQUENCE)}
    out["_o"] = out["节点"].map(lambda x: order.get(x, 99))
    return out.sort_values("_o").drop(columns=["_o"]).reset_index(drop=True)


def waybill_timeliness_detail(tenant: str = "") -> Any:
    """整单时效明细（每个运单的总耗时与总延误）。"""
    tl = _timeliness_frame(tenant)
    if not len(tl):
        return pd.DataFrame()
    grouped = tl.groupby("waybill_no")
    out = pd.DataFrame({
        "总耗时(小时)": grouped["duration_hours"].sum().round(2),
        "总延误(小时)": grouped["delay_hours"].apply(lambda s: round(float(s[s > 0].sum()), 2)),
        "超时节点数": grouped["is_timeout"].sum(),
        "到达节点数": grouped.size(),
    }).reset_index().rename(columns={"waybill_no": "运单号"})
    return out


# ---------------------------------------------------------------- 导出
def export_excel(path: str, date_from: str = "", date_to: str = "",
                 tenant: str = "", extra: dict[str, Any] | None = None) -> str:
    """导出 Excel（多工作表）：概览 + 多维度报表 + 明细。"""
    security.check_permission(config.P_STATS_EXPORT, "导出统计报表")
    metrics = overview_metrics(date_from, date_to, tenant)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        pd.DataFrame([metrics]).T.reset_index().rename(
            columns={0: "值"}).to_excel(writer, sheet_name="关键指标", index=False)
        for dim in DIMENSIONS:
            frame = dimension_report(dim, date_from, date_to, tenant)
            frame.to_excel(writer, sheet_name=dim[:31], index=False)
        daily_trend(date_from, date_to, tenant).to_excel(writer, sheet_name="每日趋势", index=False)
        node_duration_report(tenant).to_excel(writer, sheet_name="时效节点统计", index=False)
        waybill_timeliness_detail(tenant).to_excel(writer, sheet_name="整单时效明细", index=False)
        if extra:
            for name, frame in extra.items():
                if frame is not None and len(frame):
                    frame.to_excel(writer, sheet_name=str(name)[:31], index=False)
    security.audit("导出统计报表", "stats", 0,
                   f"导出 Excel：{os.path.basename(path)}（{date_from or '全部'} ~ {date_to or '全部'}）")
    return path


def export_list_excel(path: str, rows: list[dict], sheet: str = "数据") -> str:
    """导出任意列表（运单/异常/轨迹等）。"""
    security.check_permission(config.P_STATS_EXPORT, "导出数据")
    frame = pd.DataFrame(rows)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name=sheet[:31], index=False)
    security.audit("导出数据", sheet, 0, f"导出 Excel：{os.path.basename(path)}（{len(rows)} 行）")
    return path


# ---------------------------------------------------------------- 打印
def frame_to_html(frame: Any, title: str = "") -> str:
    """DataFrame 转 HTML（用于打印报表）。"""
    if frame is None or not len(frame):
        return f"<p style='color:#888'>（无数据）</p>"
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in frame.columns)
    body = ""
    for _, row in frame.iterrows():
        body += "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in row) + "</tr>"
    caption = f"<h3>{html.escape(title)}</h3>" if title else ""
    return (f"{caption}<table border='1' cellspacing='0' cellpadding='4' "
            f"style='border-collapse:collapse;font-size:12px'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def build_report_html(title: str, sections: list[tuple[str, Any]],
                      date_from: str = "", date_to: str = "") -> str:
    """生成打印用的 HTML 报表（统计口径与业务规则一致）。"""
    metrics = overview_metrics(date_from, date_to)
    metric_html = "".join(
        f"<td style='padding:6px 14px;border:1px solid #ccc'><div style='color:#666;font-size:12px'>"
        f"{html.escape(str(k))}</div><div style='font-size:18px;font-weight:bold'>{html.escape(str(v))}"
        f"</div></td>" for k, v in metrics.items())
    body = "".join(frame_to_html(frame, name) for name, frame in sections)
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
 body{{font-family:"Microsoft YaHei",SimSun,sans-serif;font-size:12px;color:#222}}
 h1{{font-size:18px;margin:0 0 4px}} h3{{font-size:14px;margin:18px 0 6px}}
 .meta{{color:#666;font-size:12px;margin-bottom:12px}}
 table{{border-collapse:collapse;margin-bottom:12px}}
 th{{background:#eef2f7}}
 .kpi tr td{{text-align:center}}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class="meta">统计区间：{html.escape(date_from or '全部')} ~ {html.escape(date_to or '全部')}
 ｜生成时间：{generated} ｜导出人：{html.escape(security.get_session().username or '-')}
 ｜口径：异常率=异常运单数/运单总量；妥投率=含"已妥投"节点运单数/运单总量；时效按节点计算</div>
<table class="kpi"><tr>{metric_html}</tr></table>
{body}
</body></html>"""
