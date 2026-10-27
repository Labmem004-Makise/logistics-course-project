# -*- coding: utf-8 -*-
"""业务服务层：6 张核心表（运单/轨迹/异常/时效/客服话术/渠道）的 CRUD 与流程动作。

所有写操作统一经过：权限校验 -> 数据校验 -> 乐观锁 -> 状态变更记录 -> 审计日志。
异常（重复提交/并发冲突/超时/越权/数据不存在）统一抛出 security.BusinessError。
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timedelta
from typing import Any, Iterable

from . import config, db, rules, security
from .adapters import AdapterError, TrackEvent, get_registry, merge_events
from .security import (BusinessError, audit, check_permission, conflict,
                       dependency, duplicate, ensure_tenant, log_status_change,
                       not_found, validation)

# ---------------------------------------------------------------- 通用


def _now() -> str:
    return db.now_str()


def _tenant_filter(session: security.UserSession, sql: str,
                   params: list[Any], column: str = "tenant") -> tuple[str, list[Any]]:
    """按角色数据范围追加租户过滤条件。"""
    scope = session.tenant_scope
    if scope == "*":
        return sql, params
    sql += f" AND {column} = ?"
    params.append(scope)
    return sql, params


def _like(value: str) -> str:
    return f"%{value.strip()}%"


# ================================================================ 运单
WAYBILL_FIELDS = [
    "waybill_no", "order_no", "tenant", "channel_id", "sort_center",
    "customer_id", "customer_name", "origin", "destination", "status",
    "priority", "promised_hours", "weight", "fee", "ship_time",
    "expect_arrive_time", "actual_arrive_time", "status_reason",
]


def list_waybills(keyword: str = "", status: str = "", tenant: str = "",
                  sort_center: str = "", priority: str = "", channel: str = "",
                  date_from: str = "", date_to: str = "",
                  keyword_field: str = "waybill_no") -> list[dict]:
    """条件查询运单（含角色数据范围过滤）。"""
    session = security.get_session()
    check_permission(config.P_WB_VIEW, "查询运单")
    sql = "SELECT w.*, c.name AS channel_name FROM waybill w LEFT JOIN channel c ON w.channel_id=c.id WHERE 1=1"
    params: list[Any] = []
    if keyword:
        field = keyword_field if keyword_field in (
            "waybill_no", "order_no", "customer_name", "customer_id", "destination") else "waybill_no"
        sql += f" AND w.{field} LIKE ?"
        params.append(_like(keyword))
    if status:
        sql += " AND w.status = ?"
        params.append(status)
    if tenant:
        sql += " AND w.tenant = ?"
        params.append(tenant)
    if sort_center:
        sql += " AND w.sort_center = ?"
        params.append(sort_center)
    if priority:
        sql += " AND w.priority = ?"
        params.append(priority)
    if channel:
        sql += " AND c.code = ?"
        params.append(channel)
    if date_from:
        sql += " AND w.created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND w.created_at <= ?"
        params.append(date_to + " 23:59:59")
    sql, params = _tenant_filter(session, sql, params, "w.tenant")
    sql += " ORDER BY w.id DESC"
    return [dict(r) for r in db.query(sql, params)]


def list_tenants() -> list[str]:
    """当前会话可见的租户列表（商家仅本租户，避免筛选框泄露其它租户）。"""
    session = security.get_session()
    sql = "SELECT DISTINCT tenant FROM waybill WHERE tenant IS NOT NULL AND tenant<>''"
    params: list[Any] = []
    scope = session.tenant_scope
    if scope != "*":
        sql += " AND tenant=?"
        params.append(scope)
    sql += " ORDER BY tenant"
    return [r["tenant"] for r in db.query(sql, params)]


def get_waybill(waybill_no: str) -> dict:
    row = db.query_one("SELECT * FROM waybill WHERE waybill_no=?", (waybill_no,))
    if row is None:
        audit("查询运单", "waybill", 0, f"运单不存在: {waybill_no}", result="失败")
        raise not_found(f"运单不存在或已被删除：{waybill_no}")
    data = dict(row)
    ensure_tenant(data.get("tenant"))
    return data


def get_waybill_by_id(waybill_id: int) -> dict:
    row = db.query_one("SELECT * FROM waybill WHERE id=?", (waybill_id,))
    if row is None:
        raise not_found(f"运单不存在：ID={waybill_id}")
    data = dict(row)
    ensure_tenant(data.get("tenant"))
    return data


def _validate_waybill(data: dict, partial: bool = False) -> None:
    no = (data.get("waybill_no") or "").strip()
    if not partial or "waybill_no" in data:
        if not no:
            raise validation("运单号不能为空")
        if len(no) > 64:
            raise validation("运单号长度不能超过 64 个字符")
    tenant = (data.get("tenant") or "").strip()
    if not partial or "tenant" in data:
        if not tenant:
            raise validation("租户不能为空")
    promised = data.get("promised_hours")
    if promised not in (None, ""):
        try:
            if float(promised) <= 0:
                raise validation("承诺时效必须大于 0")
        except (TypeError, ValueError):
            raise validation("承诺时效必须是数字")
    if data.get("status") and data["status"] not in config.WAYBILL_STATUS:
        raise validation(f"运单状态非法：{data['status']}")
    if data.get("priority") and data["priority"] not in config.PRIORITIES:
        raise validation(f"优先级非法：{data['priority']}")
    for field in ("ship_time", "expect_arrive_time", "actual_arrive_time"):
        value = data.get(field)
        if value:
            if rules.parse_dt(value) is None:
                raise validation(f"{field} 时间格式非法：{value}（应为 YYYY-MM-DD HH:MM:SS）")


def create_waybill(data: dict, request_id: str | None = None) -> int:
    """新增运单：重复校验 + 幂等 + 审计。"""
    check_permission(config.P_WB_CREATE, "新增运单")
    _validate_waybill(data)
    ensure_tenant(data.get("tenant"))
    idem_key = security.idempotent("create_waybill", request_id) if request_id else None
    no = data["waybill_no"].strip()
    if db.query_one("SELECT id FROM waybill WHERE waybill_no=?", (no,)):
        if idem_key:
            security.release_idempotent(idem_key)
        audit("新增运单", "waybill", 0, f"运单号重复：{no}", result="失败")
        raise duplicate(f"重复提交：运单号 {no} 已存在，请勿重复导入")
    session = security.get_session()
    payload = {k: data.get(k) for k in WAYBILL_FIELDS if k in data}
    payload.setdefault("status", "待跟踪")
    payload.setdefault("priority", "普通")
    payload.setdefault("promised_hours", 120)
    payload.setdefault("tenant", "默认租户")
    payload.update({
        "created_by": session.username, "created_at": _now(),
        "updated_by": session.username, "updated_at": _now(),
    })
    try:
        new_id = db.insert("waybill", payload)
    except Exception as exc:
        if idem_key:
            security.release_idempotent(idem_key)
        if "UNIQUE" in str(exc):
            raise duplicate(f"重复提交：运单号 {no} 已存在")
        raise
    log_status_change("waybill", new_id, no, "新增", None, payload.get("status"), "手工新增运单")
    audit("新增运单", "waybill", new_id, f"新增运单 {no}")
    if idem_key:
        security.finish_idempotent(idem_key, f"waybill_id={new_id}")
    return new_id


def update_waybill(waybill_id: int, data: dict, version: int | None = None) -> None:
    """修改运单（乐观锁 -> 并发冲突提示）。"""
    check_permission(config.P_WB_EDIT, "修改运单")
    current = get_waybill_by_id(waybill_id)
    _validate_waybill(data, partial=True)
    if "tenant" in data:
        ensure_tenant(data["tenant"])
    version = current["version"] if version is None else int(version)
    payload = {k: v for k, v in data.items() if k in WAYBILL_FIELDS}
    if not payload:
        raise validation("没有需要更新的字段")
    payload.update({"updated_by": security.get_session().username,
                    "updated_at": _now(), "version": version + 1})
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE waybill SET " + ", ".join(f"{k}=?" for k in payload) +
            " WHERE id=? AND version=?", list(payload.values()) + [waybill_id, version])
        if cur.rowcount == 0:
            audit("修改运单", "waybill", waybill_id, "版本冲突，修改被拒绝", result="失败")
            raise conflict(
                f"并发冲突：运单 {current['waybill_no']} 已被其他用户修改（当前版本 {current['version']}），"
                f"请刷新后重试")
    audit("修改运单", "waybill", waybill_id,
          f"修改运单 {current['waybill_no']}：{', '.join(payload.keys())}")
    if "status" in payload and payload["status"] != current["status"]:
        log_status_change("waybill", waybill_id, current["waybill_no"], "状态变更",
                          current["status"], payload["status"], data.get("opinion", ""))


def withdraw_waybill(waybill_id: int, opinion: str = "") -> None:
    """撤回运单（仅未结案状态，且记录操作人/时间/意见）。"""
    check_permission(config.P_WB_WITHDRAW, "撤回运单")
    current = get_waybill_by_id(waybill_id)
    if current["status"] == config.WAYBILL_WITHDRAWN:
        raise duplicate(f"重复提交：运单 {current['waybill_no']} 已经是撤回状态")
    if current["status"] == config.WAYBILL_CLOSED:
        raise dependency(f"运单 {current['waybill_no']} 已结案，不能撤回")
    version = current["version"]
    payload = {"status": config.WAYBILL_WITHDRAWN, "status_reason": opinion,
               "updated_by": security.get_session().username, "updated_at": _now(),
               "version": version + 1}
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE waybill SET status=?, status_reason=?, updated_by=?, updated_at=?, version=? "
            "WHERE id=? AND version=?",
            (config.WAYBILL_WITHDRAWN, opinion, payload["updated_by"], payload["updated_at"],
             version + 1, waybill_id, version))
        if cur.rowcount == 0:
            raise conflict(f"并发冲突：运单 {current['waybill_no']} 已被修改，请刷新后重试")
    log_status_change("waybill", waybill_id, current["waybill_no"], "撤回",
                      current["status"], config.WAYBILL_WITHDRAWN, opinion)
    audit("撤回运单", "waybill", waybill_id, f"撤回运单 {current['waybill_no']}：{opinion}")


def close_waybill(waybill_id: int, opinion: str = "") -> None:
    """结案：规则校验 —— 存在未处理异常时不允许结案。"""
    check_permission(config.P_WB_CLOSE, "结案")
    current = get_waybill_by_id(waybill_id)
    if current["status"] == config.WAYBILL_CLOSED:
        raise duplicate(f"重复提交：运单 {current['waybill_no']} 已结案")
    if current["status"] == config.WAYBILL_WITHDRAWN:
        raise dependency(f"运单 {current['waybill_no']} 已撤回，不能结案")
    open_ex = db.query(
        "SELECT id, rule_code, status FROM exception WHERE waybill_no=? AND status IN (?,?) AND enabled=1",
        (current["waybill_no"], *config.EXCEPTION_OPEN_STATUS))
    if open_ex:
        detail = "、".join(f"{r['rule_code']}({r['status']})" for r in open_ex[:5])
        audit("结案运单", "waybill", waybill_id,
              f"存在 {len(open_ex)} 条未处理异常，结案被拦截", result="失败")
        raise dependency(
            f"无法结案：运单 {current['waybill_no']} 仍有 {len(open_ex)} 条未处理异常（{detail}），"
            f"请先处理或忽略异常")
    version = current["version"]
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE waybill SET status=?, status_reason=?, actual_arrive_time=COALESCE(actual_arrive_time, ?),"
            " updated_by=?, updated_at=?, version=? WHERE id=? AND version=?",
            (config.WAYBILL_CLOSED, opinion, _now(), security.get_session().username,
             _now(), version + 1, waybill_id, version))
        if cur.rowcount == 0:
            raise conflict(f"并发冲突：运单 {current['waybill_no']} 已被修改，请刷新后重试")
    log_status_change("waybill", waybill_id, current["waybill_no"], "结案",
                      current["status"], config.WAYBILL_CLOSED, opinion)
    audit("结案运单", "waybill", waybill_id, f"结案 {current['waybill_no']}：{opinion}")


# ---------------------------------------------------------------- 批量导入
IMPORT_ALIASES = {
    "运单号": "waybill_no", "运单编号": "waybill_no", "waybill_no": "waybill_no", "单号": "waybill_no",
    "订单号": "order_no", "order_no": "order_no",
    "租户": "tenant", "tenant": "tenant", "店铺": "tenant",
    "分拣中心": "sort_center", "sort_center": "sort_center",
    "客户名称": "customer_name", "customer_name": "customer_name", "客户": "customer_name",
    "客户ID": "customer_id", "customer_id": "customer_id",
    "起运地": "origin", "origin": "origin", "发货地": "origin",
    "目的地": "destination", "destination": "destination", "收货地": "destination",
    "优先级": "priority", "priority": "priority",
    "承诺时效": "promised_hours", "承诺时效(小时)": "promised_hours", "promised_hours": "promised_hours",
    "重量": "weight", "weight": "weight",
    "运费": "fee", "fee": "fee",
    "渠道": "channel_code", "channel": "channel_code", "渠道编码": "channel_code",
    "发货时间": "ship_time", "ship_time": "ship_time",
    "预计到达": "expect_arrive_time", "expect_arrive_time": "expect_arrive_time",
    "状态": "status", "status": "status",
}


def _normalize_import_row(row: dict) -> dict:
    out: dict[str, Any] = {}
    for key, value in row.items():
        name = IMPORT_ALIASES.get(str(key).strip())
        if not name:
            continue
        if value is None:
            continue
        if isinstance(value, float) and pd_isna(value):
            continue
        out[name] = value
    return out


def pd_isna(value: Any) -> bool:
    try:
        import pandas as pd
        return bool(pd.isna(value))
    except Exception:
        return False


def import_waybills(rows: list[dict], filename: str = "",
                    request_id: str | None = None) -> dict:
    """运单导入：批量新增 + 重复校验 + 批次记录（支持回滚）。"""
    check_permission(config.P_WB_IMPORT, "批量导入运单")
    idem_key = security.idempotent("import_waybill", request_id) if request_id else None
    session = security.get_session()
    batch_no = security.new_no("IMP")
    ts = _now()
    batch_id = db.insert("import_batch", {
        "batch_no": batch_no, "filename": filename, "total": len(rows),
        "success": 0, "failed": 0, "status": "导入中", "operator": session.username,
        "created_at": ts,
    })
    success, failed, details = 0, 0, []
    created_ids: list[int] = []
    for idx, raw in enumerate(rows, start=1):
        try:
            data = _normalize_import_row(raw)
            if not data.get("waybill_no"):
                raise validation("运单号为空")
            data.setdefault("tenant", "默认租户")
            data.setdefault("ship_time", _now())
            if data.get("channel_code"):
                ch = db.query_one("SELECT id FROM channel WHERE code=?", (data["channel_code"],))
                data["channel_id"] = ch["id"] if ch else None
                data.pop("channel_code", None)
            for key in ("promised_hours", "weight", "fee"):
                if data.get(key) not in (None, ""):
                    try:
                        data[key] = float(data[key])
                    except (TypeError, ValueError):
                        raise validation(f"{key} 不是数字")
            _validate_waybill(data)
            ensure_tenant(data.get("tenant"))
            if db.query_one("SELECT id FROM waybill WHERE waybill_no=?", (data["waybill_no"].strip(),)):
                raise duplicate(f"运单号 {data['waybill_no']} 已存在")
            payload = {k: data.get(k) for k in WAYBILL_FIELDS if k in data}
            payload.update({"batch_id": batch_id, "created_by": session.username,
                            "created_at": ts, "updated_by": session.username, "updated_at": ts})
            new_id = db.insert("waybill", payload)
            created_ids.append(new_id)
            log_status_change("waybill", new_id, payload["waybill_no"], "新增", None,
                              payload.get("status", "待跟踪"), f"批量导入 {batch_no}")
            success += 1
        except BusinessError as exc:
            failed += 1
            details.append(f"第 {idx} 行：{exc.message}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            details.append(f"第 {idx} 行：系统异常 {exc}")
    status = "成功" if failed == 0 else ("部分成功" if success else "失败")
    db.update("import_batch", {"success": success, "failed": failed, "status": status,
                                "remark": "; ".join(details[:20])},
              "id=?", (batch_id,))
    audit("批量导入运单", "import_batch", batch_id,
          f"批次 {batch_no}：共 {len(rows)} 条，成功 {success}，失败 {failed}")
    if idem_key:
        security.finish_idempotent(idem_key, f"batch_no={batch_no}")
    return {"batch_id": batch_id, "batch_no": batch_no, "success": success,
            "failed": failed, "details": details}


def rollback_batch(batch_id: int) -> None:
    """回滚导入批次：删除该批次导入的运单及其轨迹/异常/时效。"""
    check_permission(config.P_TASK_ROLLBACK, "回滚导入批次")
    batch = db.query_one("SELECT * FROM import_batch WHERE id=?", (batch_id,))
    if batch is None:
        raise not_found(f"导入批次不存在：ID={batch_id}")
    if batch["status"] == "已回滚":
        raise duplicate(f"重复提交：批次 {batch['batch_no']} 已回滚")
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM track WHERE waybill_no IN (SELECT waybill_no FROM waybill WHERE batch_id=?)",
            (batch_id,))
        conn.execute(
            "DELETE FROM exception WHERE waybill_no IN (SELECT waybill_no FROM waybill WHERE batch_id=?)",
            (batch_id,))
        conn.execute(
            "DELETE FROM timeliness WHERE waybill_no IN (SELECT waybill_no FROM waybill WHERE batch_id=?)",
            (batch_id,))
        conn.execute("DELETE FROM waybill WHERE batch_id=?", (batch_id,))
        conn.execute("UPDATE import_batch SET status='已回滚', rolled_back_at=? WHERE id=?",
                     (_now(), batch_id))
    log_status_change("import_batch", batch_id, batch["batch_no"], "回滚",
                      batch["status"], "已回滚", "批次回滚")
    audit("回滚导入批次", "import_batch", batch_id, f"回滚批次 {batch['batch_no']}")


def list_batches(limit: int = 100) -> list[dict]:
    return [dict(r) for r in db.query(
        "SELECT * FROM import_batch ORDER BY id DESC LIMIT ?", (limit,))]


# ================================================================ 轨迹
def list_tracks(waybill_no: str = "", source: str = "", keyword: str = "",
                date_from: str = "", date_to: str = "", limit: int = 5000) -> list[dict]:
    """按规则：同一运单轨迹按时间排序。"""
    check_permission(config.P_TRACK_VIEW, "查询轨迹")
    sql = ("SELECT t.*, w.tenant FROM track t LEFT JOIN waybill w ON w.waybill_no=t.waybill_no "
           "WHERE 1=1")
    params: list[Any] = []
    if waybill_no:
        sql += " AND t.waybill_no=?"
        params.append(waybill_no)
    if source:
        sql += " AND t.source=?"
        params.append(source)
    if keyword:
        sql += " AND (t.description LIKE ? OR t.location LIKE ? OR t.waybill_no LIKE ?)"
        params.extend([_like(keyword)] * 3)
    if date_from:
        sql += " AND t.event_time >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND t.event_time <= ?"
        params.append(date_to + " 23:59:59")
    sql, params = _tenant_filter(security.get_session(), sql, params, "w.tenant")
    sql += " ORDER BY t.waybill_no, t.event_time, t.source LIMIT ?"
    params.append(limit)
    return [dict(r) for r in db.query(sql, params)]


def save_tracks(events: Iterable[TrackEvent]) -> tuple[int, int]:
    """幂等写入轨迹：返回 (新增数, 重复跳过数)。"""
    merged = merge_events(events)
    rows = []
    for ev in merged:
        rows.append((
            ev.waybill_no, ev.source, ev.event_time, ev.status_code, ev.node,
            ev.location, ev.description, ev.operator, ev.raw, _now()))
    if not rows:
        return 0, 0
    inserted = skipped = 0
    with db.transaction() as conn:
        for i in range(0, len(rows), config.BATCH_COMMIT_SIZE):
            chunk = rows[i:i + config.BATCH_COMMIT_SIZE]
            cur = conn.executemany(
                "INSERT OR IGNORE INTO track "
                "(waybill_no, source, event_time, status_code, node, location, description,"
                " operator, raw, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", chunk)
            inserted += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            skipped += len(chunk) - (cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)
    return inserted, skipped


def refresh_waybill_track_meta(waybill_no: str) -> None:
    """更新运单的轨迹摘要（最后轨迹时间、异常数量、状态）。"""
    row = db.query_one("SELECT MAX(event_time) AS t FROM track WHERE waybill_no=?", (waybill_no,))
    last_time = row["t"] if row else None
    cnt = db.scalar("SELECT COUNT(*) FROM exception WHERE waybill_no=? AND status IN (?,?) AND enabled=1",
                    (waybill_no, *config.EXCEPTION_OPEN_STATUS)) or 0
    wb = db.query_one("SELECT status FROM waybill WHERE waybill_no=?", (waybill_no,))
    status = wb["status"] if wb else None
    new_status = status
    if status in ("待跟踪", "跟踪中"):
        new_status = "异常处理中" if cnt else "跟踪中"
    db.update("waybill", {"last_track_time": last_time, "exception_count": cnt,
                           "status": new_status, "updated_at": _now()},
              "waybill_no=?", (waybill_no,))


# ================================================================ 异常
def list_exceptions(keyword: str = "", status: str = "", level: str = "",
                    tenant: str = "", date_from: str = "", date_to: str = "",
                    only_open: bool = False) -> list[dict]:
    check_permission(config.P_EXC_VIEW, "查询异常")
    sql = ("SELECT e.*, w.customer_name, w.sort_center FROM exception e "
           "LEFT JOIN waybill w ON w.waybill_no=e.waybill_no WHERE 1=1")
    params: list[Any] = []
    if keyword:
        sql += (" AND (e.waybill_no LIKE ? OR e.description LIKE ? OR e.title LIKE ? "
                "OR e.exception_type LIKE ?)")
        params.extend([_like(keyword)] * 4)
    if status:
        sql += " AND e.status=?"
        params.append(status)
    if level:
        sql += " AND e.level=?"
        params.append(level)
    if tenant:
        sql += " AND e.tenant=?"
        params.append(tenant)
    if date_from:
        sql += " AND e.detected_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND e.detected_at <= ?"
        params.append(date_to + " 23:59:59")
    if only_open:
        sql += " AND e.status IN (?,?)"
        params.extend(config.EXCEPTION_OPEN_STATUS)
    sql, params = _tenant_filter(security.get_session(), sql, params, "e.tenant")
    sql += " ORDER BY CASE e.level WHEN '高' THEN 0 WHEN '中' THEN 1 ELSE 2 END, e.id DESC"
    return [dict(r) for r in db.query(sql, params)]


def create_exception(data: dict) -> int:
    """手工新增异常（重复校验：同一运单同一规则只允许一条未处理异常）。"""
    check_permission(config.P_EXC_HANDLE, "新增异常")
    session = security.get_session()
    wno = (data.get("waybill_no") or "").strip()
    if not wno:
        raise validation("异常必须关联运单")
    wb = get_waybill(wno)
    rule_code = data.get("rule_code") or "MANUAL"
    dedup = f"{wno}:{rule_code}"
    exists = db.query_one(
        "SELECT id FROM exception WHERE dedup_key=? AND status IN (?,?)", (dedup, *config.EXCEPTION_OPEN_STATUS))
    if exists:
        raise duplicate(f"重复提交：运单 {wno} 已存在未处理的同类异常（{rule_code}）")
    payload = {
        "waybill_id": wb["id"], "waybill_no": wno, "rule_code": rule_code,
        "dedup_key": dedup, "exception_type": data.get("exception_type") or "人工登记异常",
        "title": data.get("title") or "人工登记异常", "level": data.get("level") or "中",
        "status": "待处理", "description": data.get("description") or "",
        "suggestion": data.get("suggestion") or "", "detected_at": _now(),
        "first_seen_at": _now(), "last_seen_at": _now(),
        "owner": data.get("owner") or session.username,
        "tenant": wb.get("tenant"), "sort_center": wb.get("sort_center"),
        "channel": _channel_code(wb.get("channel_id")),
        "created_at": _now(), "updated_at": _now(),
    }
    new_id = db.insert("exception", payload)
    refresh_waybill_track_meta(wno)
    log_status_change("exception", new_id, wno, "新增", None, "待处理", "人工新增异常")
    audit("新增异常", "exception", new_id, f"运单 {wno} 新增异常 {rule_code}")
    return new_id


EXCEPTION_IMPORT_ALIASES = {
    "运单号": "waybill_no", "waybill_no": "waybill_no", "单号": "waybill_no",
    "异常类型": "exception_type", "exception_type": "exception_type",
    "标题": "title", "title": "title",
    "级别": "level", "level": "level",
    "描述": "description", "description": "description",
    "处理建议": "suggestion", "suggestion": "suggestion",
    "责任人": "owner", "owner": "owner",
    "规则": "rule_code", "rule_code": "rule_code",
}


def import_exceptions(rows: list[dict], filename: str = "") -> dict:
    """批量导入异常：运单存在性校验 + 重复校验（同一运单同一规则只保留一条未处理异常）。"""
    check_permission(config.P_EXC_HANDLE, "批量导入异常")
    session = security.get_session()
    ts = _now()
    success, failed, details = 0, 0, []
    for idx, raw in enumerate(rows, start=1):
        try:
            data = {}
            for key, value in raw.items():
                name = EXCEPTION_IMPORT_ALIASES.get(str(key).strip())
                if name and value is not None and str(value).strip() != "":
                    data[name] = str(value).strip()
            wno = data.get("waybill_no", "")
            if not wno:
                raise validation("运单号为空")
            wb = db.query_one("SELECT * FROM waybill WHERE waybill_no=?", (wno,))
            if wb is None:
                raise not_found(f"运单 {wno} 不存在")
            ensure_tenant(wb["tenant"])
            rule_code = data.get("rule_code") or "IMP"
            dedup = f"{wno}:{rule_code}"
            if db.query_one("SELECT id FROM exception WHERE dedup_key=? AND status IN (?,?)",
                            (dedup, *config.EXCEPTION_OPEN_STATUS)):
                raise duplicate(f"运单 {wno} 已存在未处理的同类异常（{rule_code}）")
            level = data.get("level") or "中"
            if level not in config.EXCEPTION_LEVELS:
                raise validation(f"级别非法：{level}")
            new_id = db.insert("exception", {
                "waybill_id": wb["id"], "waybill_no": wno, "rule_code": rule_code,
                "dedup_key": dedup, "exception_type": data.get("exception_type") or "批量导入异常",
                "title": data.get("title") or data.get("exception_type") or "批量导入异常",
                "level": level, "status": "待处理",
                "description": data.get("description") or "",
                "suggestion": data.get("suggestion") or "",
                "detected_at": ts, "first_seen_at": ts, "last_seen_at": ts,
                "owner": data.get("owner") or session.username,
                "tenant": wb["tenant"], "sort_center": wb["sort_center"],
                "created_at": ts, "updated_at": ts,
            })
            refresh_waybill_track_meta(wno)
            log_status_change("exception", new_id, wno, "新增", None, "待处理",
                              f"批量导入 {filename}")
            success += 1
        except BusinessError as exc:
            failed += 1
            details.append(f"第 {idx} 行：{exc.message}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            details.append(f"第 {idx} 行：系统异常 {exc}")
    audit("批量导入异常", "exception", 0,
          f"文件 {filename or '-'}：成功 {success}，失败 {failed}")
    return {"success": success, "failed": failed, "details": details}


def apply_exception_candidates(waybill: dict, candidates: list[dict]) -> tuple[int, int]:
    """写入规则命中的异常（幂等：dedup_key 唯一，重复扫描只更新 last_seen）。"""
    created = updated = 0
    for cand in candidates:
        dedup = f"{waybill['waybill_no']}:{cand.get('rule_code')}"
        exists = db.query_one("SELECT * FROM exception WHERE dedup_key=?", (dedup,))
        if exists:
            if exists["status"] in config.EXCEPTION_OPEN_STATUS:
                db.update("exception", {"last_seen_at": _now(), "description": cand.get("description"),
                                        "updated_at": _now()}, "id=?", (exists["id"],))
                updated += 1
            continue
        db.insert("exception", {
            "waybill_id": waybill["id"], "waybill_no": waybill["waybill_no"],
            "rule_code": cand.get("rule_code"), "dedup_key": dedup,
            "exception_type": cand.get("exception_type"), "title": cand.get("title"),
            "level": cand.get("level") or "中", "status": "待处理",
            "description": cand.get("description"), "suggestion": cand.get("suggestion"),
            "detected_at": cand.get("detected_at") or _now(),
            "first_seen_at": _now(), "last_seen_at": _now(),
            "owner": security.get_session().username,
            "tenant": waybill.get("tenant"), "sort_center": waybill.get("sort_center"),
            "channel": _channel_code(waybill.get("channel_id")),
            "created_at": _now(), "updated_at": _now(),
        })
        created += 1
        # 关键节点提醒
        if cand.get("auto_action") in ("自动建异常", "自动提醒"):
            add_reminder("exception", 0, waybill["waybill_no"],
                         f"异常待处理：{cand.get('title')}", cand.get("description") or "",
                         cand.get("level") or "中")
    return created, updated


def handle_exception(exception_id: int, action: str, note: str = "",
                     owner: str = "") -> None:
    """处理异常：处理中 / 已解决 / 已忽略（乐观锁 + 审计）。"""
    check_permission(config.P_EXC_HANDLE, "处理异常")
    row = db.query_one("SELECT * FROM exception WHERE id=?", (exception_id,))
    if row is None:
        raise not_found(f"异常记录不存在：ID={exception_id}")
    ensure_tenant(row["tenant"])
    if action not in ("处理中", "已解决", "已忽略"):
        raise validation(f"非法的异常处理动作：{action}")
    if row["status"] == action:
        raise duplicate(f"重复提交：异常 {row['waybill_no']} 当前已是「{action}」")
    if row["status"] in ("已解决", "已忽略"):
        raise dependency(f"异常 {row['waybill_no']} 已结案（{row['status']}），不能重复处理")
    version = row["version"]
    session = security.get_session()
    payload = {"status": action, "handle_note": note or row["handle_note"],
               "owner": owner or row["owner"] or session.username,
               "updated_at": _now(), "version": version + 1}
    if action in ("已解决", "已忽略"):
        payload.update({"handled_at": _now(), "handled_by": session.username})
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE exception SET " + ", ".join(f"{k}=?" for k in payload) +
            " WHERE id=? AND version=?", list(payload.values()) + [exception_id, version])
        if cur.rowcount == 0:
            raise conflict(f"并发冲突：异常 {row['waybill_no']} 已被其他用户处理，请刷新后重试")
    refresh_waybill_track_meta(row["waybill_no"])
    log_status_change("exception", exception_id, row["waybill_no"], action,
                      row["status"], action, note)
    audit(f"处理异常/{action}", "exception", exception_id,
          f"异常 {row['waybill_no']} {row['status']} -> {action}：{note}")


def _channel_code(channel_id: Any) -> str:
    if not channel_id:
        return ""
    row = db.query_one("SELECT code FROM channel WHERE id=?", (channel_id,))
    return row["code"] if row else ""


# ================================================================ 时效
def list_timeliness(waybill_no: str = "", only_timeout: bool = False,
                    tenant: str = "", limit: int = 5000) -> list[dict]:
    check_permission(config.P_TIME_VIEW, "查询时效")
    sql = ("SELECT t.*, w.customer_name, w.tenant, w.destination FROM timeliness t "
           "LEFT JOIN waybill w ON w.waybill_no=t.waybill_no WHERE 1=1")
    params: list[Any] = []
    if waybill_no:
        sql += " AND t.waybill_no=?"
        params.append(waybill_no)
    if only_timeout:
        sql += " AND t.is_timeout=1"
    if tenant:
        sql += " AND w.tenant=?"
        params.append(tenant)
    sql, params = _tenant_filter(security.get_session(), sql, params, "w.tenant")
    sql += " ORDER BY t.waybill_no, t.seq LIMIT ?"
    params.append(limit)
    return [dict(r) for r in db.query(sql, params)]


def save_timeliness(waybill_no: str, rows: list[dict]) -> None:
    """幂等写入时效节点数据。"""
    if not rows:
        return
    payload = []
    for r in rows:
        payload.append((
            waybill_no, r["node"], r["seq"], r.get("plan_at"), r.get("actual_at"),
            r.get("duration_hours", 0), r.get("plan_hours", 0), r.get("delay_hours", 0),
            r.get("node_status", "正常"), r.get("is_timeout", 0), _now()))
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO timeliness (waybill_no, node, seq, plan_at, actual_at, duration_hours,"
            " plan_hours, delay_hours, node_status, is_timeout, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(waybill_no, node) DO UPDATE SET seq=excluded.seq, plan_at=excluded.plan_at,"
            " actual_at=excluded.actual_at, duration_hours=excluded.duration_hours,"
            " plan_hours=excluded.plan_hours, delay_hours=excluded.delay_hours,"
            " node_status=excluded.node_status, is_timeout=excluded.is_timeout,"
            " updated_at=excluded.updated_at", payload)


def timeliness_summary(waybill_no: str) -> dict:
    rows = [dict(r) for r in db.query(
        "SELECT * FROM timeliness WHERE waybill_no=? ORDER BY seq", (waybill_no,))]
    return rules.waybill_timeliness_summary(rows)


# ================================================================ 客服话术
REPLY_FIELDS = ["code", "title", "scenario", "channel", "template", "variables",
                "tags", "enabled", "remark"]


def list_replies(keyword: str = "", scenario: str = "", enabled_only: bool = False) -> list[dict]:
    check_permission(config.P_REPLY_VIEW, "查询话术")
    sql = "SELECT * FROM service_reply WHERE 1=1"
    params: list[Any] = []
    if keyword:
        sql += " AND (title LIKE ? OR code LIKE ? OR scenario LIKE ? OR template LIKE ?)"
        params.extend([_like(keyword)] * 4)
    if scenario:
        sql += " AND scenario=?"
        params.append(scenario)
    if enabled_only:
        sql += " AND enabled=1"
    sql += " ORDER BY id DESC"
    return [dict(r) for r in db.query(sql, params)]


def save_reply(data: dict, reply_id: int | None = None) -> int:
    check_permission(config.P_REPLY_EDIT, "维护话术")
    session = security.get_session()
    if not (data.get("template") or "").strip():
        raise validation("话术内容不能为空")
    if not (data.get("title") or "").strip():
        raise validation("话术标题不能为空")
    payload = {k: data.get(k) for k in REPLY_FIELDS if k in data}
    payload.setdefault("enabled", 1)
    payload.update({"updated_at": _now()})
    if reply_id:
        row = db.query_one("SELECT * FROM service_reply WHERE id=?", (reply_id,))
        if row is None:
            raise not_found(f"话术不存在：ID={reply_id}")
        version = row["version"]
        payload.update({"version": version + 1})
        with db.transaction() as conn:
            cur = conn.execute(
                "UPDATE service_reply SET " + ", ".join(f"{k}=?" for k in payload) +
                " WHERE id=? AND version=?", list(payload.values()) + [reply_id, version])
            if cur.rowcount == 0:
                raise conflict(f"并发冲突：话术「{row['title']}」已被他人修改，请刷新后重试")
        audit("修改话术", "service_reply", reply_id, f"修改话术 {data.get('title')}")
        return reply_id
    code = (data.get("code") or "").strip() or security.new_no("SP")
    if db.query_one("SELECT id FROM service_reply WHERE code=?", (code,)):
        raise duplicate(f"重复提交：话术编号 {code} 已存在")
    payload.update({"code": code, "usage_count": 0, "created_by": session.username,
                    "created_at": _now(), "version": 0})
    new_id = db.insert("service_reply", payload)
    audit("新增话术", "service_reply", new_id, f"新增话术 {code}")
    return new_id


def delete_reply(reply_id: int) -> None:
    check_permission(config.P_REPLY_EDIT, "删除话术")
    row = db.query_one("SELECT * FROM service_reply WHERE id=?", (reply_id,))
    if row is None:
        raise not_found(f"话术不存在：ID={reply_id}")
    db.execute("DELETE FROM service_reply WHERE id=?", (reply_id,))
    audit("删除话术", "service_reply", reply_id, f"删除话术 {row['code']}")


def build_reply_context(waybill_no: str, exception_id: int | None = None) -> dict:
    """组装话术变量上下文。"""
    wb = get_waybill(waybill_no)
    tracks = [dict(r) for r in db.query(
        "SELECT * FROM track WHERE waybill_no=? ORDER BY event_time", (waybill_no,))]
    exc = None
    if exception_id:
        row = db.query_one("SELECT * FROM exception WHERE id=?", (exception_id,))
        exc = dict(row) if row else None
    last = tracks[-1] if tracks else {}
    ship = rules.parse_dt(wb.get("ship_time"))
    now_dt = datetime.now()
    stagnation = 0.0
    if last:
        lt = rules.parse_dt(last.get("event_time"))
        if lt:
            stagnation = max(0.0, (now_dt - lt).total_seconds() / 3600)
    tl = timeliness_summary(waybill_no)
    promise_time = (ship + timedelta(hours=float(wb.get("promised_hours") or 120))).strftime(
        "%Y-%m-%d %H:%M") if ship else ""
    ctx = {
        "waybill_no": wb["waybill_no"],
        "order_no": wb.get("order_no") or "-",
        "customer_name": wb.get("customer_name") or "-",
        "tenant": wb.get("tenant") or "-",
        "channel": _channel_code(wb.get("channel_id")) or "-",
        "destination": wb.get("destination") or "-",
        "status": wb.get("status") or "-",
        "last_track_time": last.get("event_time") or "-",
        "last_node": last.get("node") or "-",
        "last_desc": last.get("description") or "-",
        "location": last.get("location") or "-",
        "event_time": (exc or {}).get("detected_at") or last.get("event_time") or "-",
        "description": (exc or {}).get("description") or (exc or {}).get("title") or "-",
        "suggestion": (exc or {}).get("suggestion") or "-",
        "stagnation_hours": f"{stagnation:.1f}",
        "delay_hours": f"{tl['total_delay']:.1f}",
        "total_hours": f"{tl['total_hours']:.1f}",
        "reason": (exc or {}).get("exception_type") or "承运链路节点延误",
        "promise_time": promise_time or "-",
        "expect_arrive_time": wb.get("expect_arrive_time") or "-",
        "ship_time": wb.get("ship_time") or "-",
    }
    return ctx


def render_reply(reply_id: int, waybill_no: str, exception_id: int | None = None) -> str:
    """生成话术文本并记录使用次数。"""
    check_permission(config.P_REPLY_VIEW, "生成话术")
    row = db.query_one("SELECT * FROM service_reply WHERE id=?", (reply_id,))
    if row is None:
        raise not_found(f"话术不存在：ID={reply_id}")
    if not row["enabled"]:
        raise validation(f"话术「{row['title']}」已停用，无法使用")
    ctx = build_reply_context(waybill_no, exception_id)
    text = rules.render_template(row["template"], ctx)
    db.execute("UPDATE service_reply SET usage_count=usage_count+1, last_used_at=? WHERE id=?",
               (_now(), reply_id))
    audit("生成话术", "service_reply", reply_id, f"为运单 {waybill_no} 生成话术「{row['title']}」")
    return text


def match_replies(exception_type: str = "", keyword: str = "") -> list[dict]:
    """按异常场景/关键词推荐话术。"""
    check_permission(config.P_REPLY_VIEW, "匹配话术")
    rows = [dict(r) for r in db.query("SELECT * FROM service_reply WHERE enabled=1 ORDER BY id")]
    result = []
    for r in rows:
        score = 0
        if exception_type and r["scenario"] and exception_type in r["scenario"]:
            score += 5
        if exception_type and r["title"] and exception_type in r["title"]:
            score += 3
        if keyword:
            if keyword in (r["template"] or "") or keyword in (r["title"] or ""):
                score += 2
            if keyword in (r["tags"] or ""):
                score += 2
        result.append((score, r))
    result.sort(key=lambda x: -x[0])
    return [r for _, r in result]


# ================================================================ 渠道
CHANNEL_FIELDS = ["code", "name", "provider", "api_base", "track_path", "priority",
                  "weight", "timeout", "retry", "enabled", "remark"]


def list_channels(enabled_only: bool = False) -> list[dict]:
    check_permission(config.P_CH_VIEW, "查询渠道")
    sql = "SELECT * FROM channel WHERE 1=1"
    if enabled_only:
        sql += " AND enabled=1"
    sql += " ORDER BY priority, id"
    return [dict(r) for r in db.query(sql)]


def save_channel(data: dict, channel_id: int | None = None) -> int:
    check_permission(config.P_CH_EDIT, "维护渠道")
    code = (data.get("code") or "").strip()
    if not code:
        raise validation("渠道编码不能为空")
    if not (data.get("name") or "").strip():
        raise validation("渠道名称不能为空")
    payload = {k: data.get(k) for k in CHANNEL_FIELDS if k in data}
    for key in ("priority", "retry", "enabled"):
        if key in payload and payload[key] not in (None, ""):
            payload[key] = int(payload[key])
    for key in ("weight", "timeout"):
        if key in payload and payload[key] not in (None, ""):
            payload[key] = float(payload[key])
    if channel_id:
        row = db.query_one("SELECT * FROM channel WHERE id=?", (channel_id,))
        if row is None:
            raise not_found(f"渠道不存在：ID={channel_id}")
        version = row["version"]
        payload.update({"updated_at": _now(), "version": version + 1})
        with db.transaction() as conn:
            cur = conn.execute(
                "UPDATE channel SET " + ", ".join(f"{k}=?" for k in payload) +
                " WHERE id=? AND version=?", list(payload.values()) + [channel_id, version])
            if cur.rowcount == 0:
                raise conflict(f"并发冲突：渠道「{row['name']}」已被他人修改，请刷新后重试")
        get_registry().clear()
        audit("修改渠道", "channel", channel_id, f"修改渠道 {code}")
        return channel_id
    if db.query_one("SELECT id FROM channel WHERE code=?", (code,)):
        raise duplicate(f"重复提交：渠道编码 {code} 已存在")
    payload.update({"code": code, "created_at": _now(), "updated_at": _now(), "version": 0,
                    "avg_latency_ms": 0, "success_rate": 100})
    new_id = db.insert("channel", payload)
    get_registry().clear()
    audit("新增渠道", "channel", new_id, f"新增渠道 {code}")
    return new_id


def toggle_channel(channel_id: int, enabled: bool) -> None:
    check_permission(config.P_CH_EDIT, "启停渠道")
    row = db.query_one("SELECT * FROM channel WHERE id=?", (channel_id,))
    if row is None:
        raise not_found(f"渠道不存在：ID={channel_id}")
    db.update("channel", {"enabled": 1 if enabled else 0, "updated_at": _now()}, "id=?", (channel_id,))
    get_registry().clear()
    audit("启停渠道", "channel", channel_id,
          f"渠道 {row['code']} {'启用' if enabled else '停用'}")


# ================================================================ 规则
RULE_FIELDS = ["code", "name", "rule_type", "threshold_minutes", "keywords", "level",
               "auto_action", "enabled", "description"]


def list_rules(enabled_only: bool = False) -> list[dict]:
    check_permission(config.P_RULE_VIEW, "查询规则")
    sql = "SELECT * FROM rule WHERE 1=1"
    if enabled_only:
        sql += " AND enabled=1"
    sql += " ORDER BY id"
    return [dict(r) for r in db.query(sql)]


def save_rule(data: dict, rule_id: int | None = None) -> int:
    check_permission(config.P_RULE_EDIT, "维护规则")
    if not (data.get("name") or "").strip():
        raise validation("规则名称不能为空")
    rtype = data.get("rule_type")
    if rtype not in config.RULE_TYPES:
        raise validation(f"规则类型非法：{rtype}")
    payload = {k: data.get(k) for k in RULE_FIELDS if k in data}
    if "threshold_minutes" in payload and payload["threshold_minutes"] not in (None, ""):
        payload["threshold_minutes"] = float(payload["threshold_minutes"])
    if "enabled" in payload:
        payload["enabled"] = 1 if payload["enabled"] in (1, "1", True, "true") else 0
    session = security.get_session()
    if rule_id:
        row = db.query_one("SELECT * FROM rule WHERE id=?", (rule_id,))
        if row is None:
            raise not_found(f"规则不存在：ID={rule_id}")
        version = row["version"]
        payload.update({"updated_at": _now(), "version": version + 1})
        with db.transaction() as conn:
            cur = conn.execute(
                "UPDATE rule SET " + ", ".join(f"{k}=?" for k in payload) +
                " WHERE id=? AND version=?", list(payload.values()) + [rule_id, version])
            if cur.rowcount == 0:
                raise conflict(f"并发冲突：规则「{row['name']}」已被他人修改，请刷新后重试")
        audit("修改规则", "rule", rule_id, f"修改规则 {data.get('name')}")
        return rule_id
    code = (data.get("code") or "").strip() or security.new_no("R")
    if db.query_one("SELECT id FROM rule WHERE code=?", (code,)):
        raise duplicate(f"重复提交：规则编号 {code} 已存在")
    payload.update({"code": code, "created_by": session.username, "created_at": _now(),
                    "updated_at": _now(), "version": 0})
    new_id = db.insert("rule", payload)
    audit("新增规则", "rule", new_id, f"新增规则 {code}")
    return new_id


def toggle_rule(rule_id: int, enabled: bool) -> None:
    check_permission(config.P_RULE_EDIT, "启停规则")
    row = db.query_one("SELECT * FROM rule WHERE id=?", (rule_id,))
    if row is None:
        raise not_found(f"规则不存在：ID={rule_id}")
    db.update("rule", {"enabled": 1 if enabled else 0, "updated_at": _now()}, "id=?", (rule_id,))
    audit("启停规则", "rule", rule_id, f"规则 {row['code']} {'启用' if enabled else '停用'}")


# ================================================================ 提醒 / 附件 / 任务
def add_reminder(biz_type: str, biz_id: int, biz_no: str, title: str,
                 content: str = "", level: str = "中") -> int:
    """关键节点提醒（超时处理入口）。"""
    return db.insert("reminder", {
        "biz_type": biz_type, "biz_id": biz_id, "biz_no": biz_no, "title": title,
        "content": content, "level": level, "remind_at": _now(), "status": "待处理",
        "created_by": security.get_session().username,
    })


def list_reminders(status: str = "") -> list[dict]:
    sql = "SELECT * FROM reminder WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY id DESC LIMIT 500"
    return [dict(r) for r in db.query(sql, params)]


def handle_reminder(reminder_id: int, status: str = "已确认", opinion: str = "") -> None:
    row = db.query_one("SELECT * FROM reminder WHERE id=?", (reminder_id,))
    if row is None:
        raise not_found(f"提醒不存在：ID={reminder_id}")
    if row["status"] == status:
        raise duplicate(f"重复提交：该提醒已是「{status}」")
    db.update("reminder", {"status": status, "handled_by": security.get_session().username,
                           "handled_at": _now(), "opinion": opinion}, "id=?", (reminder_id,))
    log_status_change("reminder", reminder_id, row["biz_no"] or "", "提醒处理",
                      row["status"], status, opinion)
    audit("处理提醒", "reminder", reminder_id, f"提醒「{row['title']}」-> {status}")


def add_attachment(biz_type: str, biz_id: int, biz_no: str, src_path: str,
                   remark: str = "") -> int:
    """上传附件（复制到数据目录，便于打包与审计）。"""
    if not os.path.isfile(src_path):
        raise not_found(f"附件文件不存在：{src_path}")
    folder = config.ATTACH_DIR / f"{biz_type}_{biz_id or 0}"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / os.path.basename(src_path)
    i = 1
    while target.exists():
        target = folder / f"{_stem(os.path.basename(src_path))}_{i}{os.path.splitext(src_path)[1]}"
        i += 1
    shutil.copy2(src_path, target)
    size = target.stat().st_size
    new_id = db.insert("attachment", {
        "biz_type": biz_type, "biz_id": biz_id, "biz_no": biz_no,
        "filename": os.path.basename(src_path), "stored_path": str(target),
        "size": size, "content_type": "application/octet-stream", "remark": remark,
        "uploader": security.get_session().username, "uploaded_at": _now(),
    })
    audit("上传附件", "attachment", new_id, f"运单 {biz_no} 上传附件 {os.path.basename(src_path)}")
    return new_id


def _stem(name: str) -> str:
    """去掉扩展名的文件名。"""
    return os.path.splitext(name)[0]


def list_attachments(biz_type: str = "", biz_id: int | None = None,
                     biz_no: str = "") -> list[dict]:
    sql = "SELECT * FROM attachment WHERE 1=1"
    params: list[Any] = []
    if biz_type:
        sql += " AND biz_type=?"
        params.append(biz_type)
    if biz_id is not None:
        sql += " AND biz_id=?"
        params.append(biz_id)
    if biz_no:
        sql += " AND biz_no=?"
        params.append(biz_no)
    sql += " ORDER BY id DESC"
    return [dict(r) for r in db.query(sql, params)]


def create_task(task_type: str, payload: dict, total: int = 0) -> int:
    task_no = security.new_no("TASK")
    return db.insert("task", {
        "task_no": task_no, "task_type": task_type, "payload": json.dumps(payload, ensure_ascii=False),
        "status": "待执行", "total": total, "done": 0, "retry_count": 0,
        "operator": security.get_session().username, "created_at": _now(), "updated_at": _now(),
    })


def update_task(task_id: int, **fields) -> None:
    fields["updated_at"] = _now()
    db.update("task", fields, "id=?", (task_id,))


def list_tasks(limit: int = 200) -> list[dict]:
    return [dict(r) for r in db.query("SELECT * FROM task ORDER BY id DESC LIMIT ?", (limit,))]


def get_task(task_id: int) -> dict:
    row = db.query_one("SELECT * FROM task WHERE id=?", (task_id,))
    if row is None:
        raise not_found(f"任务不存在：ID={task_id}")
    return dict(row)


def list_status_changes(entity: str = "", entity_no: str = "", limit: int = 200) -> list[dict]:
    sql = "SELECT * FROM status_change WHERE 1=1"
    params: list[Any] = []
    if entity:
        sql += " AND entity=?"
        params.append(entity)
    if entity_no:
        sql += " AND entity_no=?"
        params.append(entity_no)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in db.query(sql, params)]


def list_audit_logs(keyword: str = "", result: str = "", user: str = "",
                    limit: int = 500) -> list[dict]:
    check_permission(config.P_AUDIT_VIEW, "查询审计日志")
    sql = "SELECT * FROM audit_log WHERE 1=1"
    params: list[Any] = []
    if keyword:
        sql += " AND (action LIKE ? OR detail LIKE ? OR entity LIKE ?)"
        params.extend([_like(keyword)] * 3)
    if result:
        sql += " AND result=?"
        params.append(result)
    if user:
        sql += " AND user=?"
        params.append(user)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in db.query(sql, params)]


# ================================================================ 演示数据
def seed_sample_waybills(ts: str) -> None:
    """写入一批演示运单（覆盖多种状态与租户）。"""
    samples = [
        ("CB20260001", "SO10001", "A轮电商", "深圳分拣中心", "张女士", "德国慕尼黑", "普通", 168),
        ("CB20260002", "SO10002", "A轮电商", "深圳分拣中心", "李先生", "美国洛杉矶", "加急", 120),
        ("CB20260003", "SO10003", "B轮电商", "义乌分拣中心", "王女士", "英国伦敦", "普通", 168),
        ("CB20260004", "SO10004", "B轮电商", "义乌分拣中心", "赵先生", "法国巴黎", "紧急", 96),
        ("CB20260005", "SO10005", "C轮跨境", "宁波分拣中心", "陈女士", "日本大阪", "普通", 120),
        ("CB20260006", "SO10006", "C轮跨境", "宁波分拣中心", "孙先生", "加拿大温哥华", "普通", 168),
        ("CB20260007", "SO10007", "A轮电商", "深圳分拣中心", "周女士", "意大利米兰", "加急", 120),
        ("CB20260008", "SO10008", "B轮电商", "义乌分拣中心", "吴先生", "澳大利亚悉尼", "普通", 192),
        ("CB20260009", "SO10009", "C轮跨境", "宁波分拣中心", "郑女士", "西班牙马德里", "普通", 168),
        ("CB20260010", "SO10010", "A轮电商", "深圳分拣中心", "冯先生", "新加坡", "紧急", 96),
    ]
    session = security.get_session()
    # 发件时间分布在过去 12~260 小时，保证演示数据覆盖"在途/清关/停滞/超期"多种形态
    offsets = [18, 40, 66, 92, 120, 150, 176, 205, 232, 258]
    for idx, (no, order_no, tenant, center, customer, dest, priority, promised) in enumerate(samples):
        ship = datetime.now() - timedelta(hours=offsets[idx % len(offsets)])
        db.insert("waybill", {
            "waybill_no": no, "order_no": order_no, "tenant": tenant,
            "sort_center": center, "customer_name": customer,
            "customer_id": f"CUS{no[-3:]}", "origin": "中国深圳", "destination": dest,
            "status": "待跟踪", "priority": priority, "promised_hours": promised,
            "weight": round(0.5 + (len(no) % 7) * 0.6, 2), "fee": round(30 + len(no) % 9 * 8, 2),
            "ship_time": ship.strftime("%Y-%m-%d %H:%M:%S"),
            "expect_arrive_time": (ship + timedelta(hours=promised)).strftime("%Y-%m-%d %H:%M:%S"),
            "created_by": "system", "created_at": ts, "updated_by": "system", "updated_at": ts,
        })
