# -*- coding: utf-8 -*-
"""规则引擎：异常规则判定、时效（按节点）计算、客服话术模板渲染。

本模块保持"纯函数 + 无 Qt 依赖"，可直接被 ProcessPoolExecutor 在子进程中
使用（Windows 下 spawn 启动方式要求模块级函数可被 pickle）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from . import config

TIME_FMT = "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------- 时间工具
def parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip().replace("T", " ")
    for fmt in (TIME_FMT, "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def fmt_dt(value: datetime | None) -> str | None:
    return None if value is None else value.strftime(TIME_FMT)


def hours_between(start: Any, end: Any) -> float:
    a, b = parse_dt(start), parse_dt(end)
    if a is None or b is None:
        return 0.0
    return max(0.0, (b - a).total_seconds() / 3600.0)


def now() -> datetime:
    return datetime.now()


# ---------------------------------------------------------------- 规则读取
def load_rules(enabled_only: bool = True) -> list[dict]:
    """从数据库读取异常规则（规则可配置）。"""
    from . import db
    sql = "SELECT * FROM rule"
    if enabled_only:
        sql += " WHERE enabled=1"
    sql += " ORDER BY id"
    return [dict(r) for r in db.query(sql)]


def _split_keywords(text: str | None) -> list[str]:
    if not text:
        return []
    return [k.strip() for k in str(text).replace("，", ",").split(",") if k.strip()]


# ---------------------------------------------------------------- 时效计算
def build_timeliness(waybill: dict, tracks: Iterable[dict]) -> list[dict]:
    """按节点计算时效：每个节点的实际耗时 / 计划耗时 / 延误小时。

    规则：同一运单的轨迹必须按时间排序后按节点顺序串联，
    节点耗时 = 当前节点首条轨迹时间 - 上一节点首条轨迹时间。
    """
    sorted_tracks = sort_tracks(tracks)
    base_time = parse_dt(waybill.get("ship_time")) or (
        parse_dt(sorted_tracks[0]["event_time"]) if sorted_tracks else None)
    if base_time is None:
        return []

    node_first: dict[str, datetime] = {}
    for t in sorted_tracks:
        node = t.get("node") or ""
        if not node:
            continue
        ts = parse_dt(t.get("event_time"))
        if ts is None:
            continue
        if node not in node_first or ts < node_first[node]:
            node_first[node] = ts

    rows: list[dict] = []
    prev_time = base_time
    prev_node = "发货"
    for idx, node in enumerate(config.NODE_SEQUENCE, start=1):
        if node not in node_first:
            continue
        actual = node_first[node]
        duration = max(0.0, (actual - prev_time).total_seconds() / 3600.0)
        plan = float(config.NODE_PLAN_HOURS.get(node, 24))
        delay = duration - plan
        rows.append({
            "node": node,
            "seq": idx,
            "plan_at": fmt_dt(prev_time + timedelta(hours=plan)),
            "actual_at": fmt_dt(actual),
            "duration_hours": round(duration, 2),
            "plan_hours": plan,
            "delay_hours": round(delay, 2),
            "node_status": "超时" if delay > 0 else "正常",
            "is_timeout": 1 if delay > 0 else 0,
            "from_node": prev_node,
        })
        prev_time = actual
        prev_node = node
    return rows


def sort_tracks(tracks: Iterable[dict]) -> list[dict]:
    """同一运单轨迹按事件时间排序（时间相同则按来源优先级稳定排序）。"""
    def key(t: dict) -> tuple:
        ts = parse_dt(t.get("event_time"))
        return (ts is None, ts or datetime.max, str(t.get("source") or ""))
    return sorted(tracks, key=key)


def waybill_timeliness_summary(rows: Iterable[dict]) -> dict:
    rows = list(rows)
    if not rows:
        return {"total_delay": 0.0, "timeout_nodes": 0, "total_hours": 0.0,
                "last_node": "", "last_time": None}
    return {
        "total_delay": round(sum(r["delay_hours"] for r in rows if r["delay_hours"] > 0), 2),
        "timeout_nodes": sum(1 for r in rows if r["is_timeout"]),
        "total_hours": round(sum(r["duration_hours"] for r in rows), 2),
        "last_node": rows[-1]["node"],
        "last_time": rows[-1]["actual_at"],
    }


# ---------------------------------------------------------------- 异常判定
def evaluate_rules(waybill: dict, tracks: Iterable[dict], rules: Iterable[dict],
                   current_time: datetime | None = None) -> list[dict]:
    """按可配置规则判定异常，返回异常候选列表。

    每个候选包含 rule_code / exception_type / title / level / description /
    suggestion / detected_at，可直接入库为异常记录。
    """
    now_dt = current_time or now()
    track_list = sort_tracks(tracks)
    candidates: list[dict] = []

    # 运单是否已完成（已完成不再产生新异常）
    if waybill.get("status") in (config.WAYBILL_CLOSED, config.WAYBILL_WITHDRAWN):
        return []

    for rule in rules:
        rtype = rule.get("rule_type")
        if rtype == "stagnation":
            candidates.extend(_rule_stagnation(rule, waybill, track_list, now_dt))
        elif rtype == "node_timeout":
            candidates.extend(_rule_node_timeout(rule, waybill, track_list, now_dt))
        elif rtype == "keyword":
            candidates.extend(_rule_keyword(rule, waybill, track_list, now_dt))
        elif rtype == "delivery_failed":
            candidates.extend(_rule_delivery_failed(rule, waybill, track_list, now_dt))
        elif rtype == "overdue":
            candidates.extend(_rule_overdue(rule, waybill, track_list, now_dt))
    return candidates


def _mk(rule: dict, title: str, description: str, suggestion: str,
        detected_at: datetime) -> dict:
    return {
        "rule_code": rule.get("code"),
        "exception_type": rule.get("name"),
        "title": title,
        "level": rule.get("level") or "中",
        "description": description,
        "suggestion": suggestion,
        "auto_action": rule.get("auto_action") or "仅提醒",
        "detected_at": fmt_dt(detected_at),
    }


def _rule_stagnation(rule: dict, waybill: dict, tracks: list[dict],
                     now_dt: datetime) -> list[dict]:
    threshold = float(rule.get("threshold_minutes") or 0)
    if threshold <= 0 or not tracks:
        return []
    last = parse_dt(tracks[-1].get("event_time"))
    if last is None:
        return []
    gap_h = (now_dt - last).total_seconds() / 3600.0
    if gap_h * 60 <= threshold:
        return []
    if any((t.get("node") or "") == "已妥投" for t in tracks):
        return []
    desc = (f"最后一条轨迹（{tracks[-1].get('event_time')}，{tracks[-1].get('description') or '-'}）"
            f"距今已 {gap_h:.1f} 小时，超过阈值 {threshold:.0f} 分钟。")
    return [_mk(rule, "轨迹停滞超时", desc,
                "联系承运商核实货物位置，必要时发起查件并向客户同步进展。", now_dt)]


def _rule_node_timeout(rule: dict, waybill: dict, tracks: list[dict],
                       now_dt: datetime) -> list[dict]:
    threshold_min = float(rule.get("threshold_minutes") or 0)
    rows = build_timeliness(waybill, tracks)
    out: list[dict] = []
    for r in rows:
        if r["delay_hours"] * 60 <= threshold_min:
            continue
        out.append(_mk(
            rule, f"节点[{r['node']}]时效超时",
            f"节点「{r['node']}」实际耗时 {r['duration_hours']:.1f} 小时，"
            f"计划 {r['plan_hours']:.0f} 小时，延误 {r['delay_hours']:.1f} 小时。",
            "核查该节点卡点原因（清关/干线/派送），推动承运商优先处理。", now_dt))
    return out


def _rule_keyword(rule: dict, waybill: dict, tracks: list[dict],
                  now_dt: datetime) -> list[dict]:
    keywords = _split_keywords(rule.get("keywords"))
    if not keywords:
        return []
    hits: list[tuple[dict, str]] = []
    for t in tracks:
        text = f"{t.get('description') or ''} {t.get('node') or ''} {t.get('location') or ''}"
        for kw in keywords:
            if kw and kw in text:
                hits.append((t, kw))
                break
    if not hits:
        return []
    t, kw = hits[-1]
    desc = (f"轨迹（{t.get('event_time')} {t.get('source')}）命中关键词「{kw}」："
            f"{t.get('description') or '-'}")
    return [_mk(rule, f"关键词命中：{kw}", desc,
                "按清关异常处理流程收集申报资料，必要时联系目的国清关代理。", now_dt)]


def _rule_delivery_failed(rule: dict, waybill: dict, tracks: list[dict],
                          now_dt: datetime) -> list[dict]:
    keywords = _split_keywords(rule.get("keywords")) or [
        "派送失败", "妥投失败", "退回", "拒收", "地址不详"]
    for t in reversed(tracks):
        text = f"{t.get('description') or ''} {t.get('status_code') or ''}"
        for kw in keywords:
            if kw and kw in text:
                desc = f"{t.get('event_time')} {t.get('source')}：{t.get('description') or '-'}"
                return [_mk(rule, "妥投失败 / 退回", desc,
                            "核实收件人地址与联系方式，安排二次派送或改址。", now_dt)]
    return []


def _rule_overdue(rule: dict, waybill: dict, tracks: list[dict],
                  now_dt: datetime) -> list[dict]:
    promised = float(waybill.get("promised_hours") or 0)
    ship = parse_dt(waybill.get("ship_time"))
    if promised <= 0 or ship is None:
        return []
    elapsed = (now_dt - ship).total_seconds() / 3600.0
    if elapsed <= promised:
        return []
    desc = (f"发货至今 {elapsed:.1f} 小时，承诺时效 {promised:.0f} 小时，"
            f"已超期 {elapsed - promised:.1f} 小时。")
    return [_mk(rule, "整单时效超期", desc,
                "升级至物流运营处理，视情况赔付运费或发放优惠券。", now_dt)]


# ---------------------------------------------------------------- 话术渲染
def render_template(template: str, variables: dict[str, Any]) -> str:
    """渲染客服话术模板：{key} 占位符替换，未知变量保留提示。"""
    result = template
    for key, value in variables.items():
        result = result.replace("{" + str(key) + "}", "" if value is None else str(value))
    # 清理未填充的占位符
    out = []
    buf = ""
    i = 0
    while i < len(result):
        ch = result[i]
        if ch == "{":
            end = result.find("}", i)
            if end == -1:
                buf += result[i:]
                break
            token = result[i + 1:end].strip()
            buf += f"（待补充:{token}）" if token else ""
            i = end + 1
        else:
            buf += ch
            i += 1
    return buf
