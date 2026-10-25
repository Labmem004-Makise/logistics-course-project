# -*- coding: utf-8 -*-
"""核心业务测试：规则引擎、幂等、权限、乐观锁、结案校验、时效计算。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app import config, db, rules, security, services


# ---------------------------------------------------------------- 规则引擎
def test_sort_tracks_by_time():
    tracks = [
        {"event_time": "2026-01-03 10:00:00", "source": "B"},
        {"event_time": "2026-01-01 10:00:00", "source": "A"},
        {"event_time": "2026-01-02 10:00:00", "source": "C"},
    ]
    ordered = rules.sort_tracks(tracks)
    assert [t["event_time"] for t in ordered] == [
        "2026-01-01 10:00:00", "2026-01-02 10:00:00", "2026-01-03 10:00:00"]


def test_stagnation_rule_hit():
    wb = {"waybill_no": "T001", "status": "跟踪中", "ship_time": "2026-01-01 00:00:00"}
    tracks = [{"event_time": "2026-01-02 00:00:00", "source": "A", "node": "干线运输",
               "description": "运输中"}]
    rule = {"code": "R001", "name": "轨迹停滞超时", "rule_type": "stagnation",
            "threshold_minutes": 60, "level": "高", "auto_action": "自动建异常"}
    now = datetime(2026, 1, 4, 0, 0, 0)
    result = rules.evaluate_rules(wb, tracks, [rule], now)
    assert result and result[0]["rule_code"] == "R001"
    assert "停滞" in result[0]["title"]


def test_keyword_rule_hit():
    wb = {"waybill_no": "T002", "status": "跟踪中"}
    tracks = [{"event_time": "2026-01-02 00:00:00", "source": "A", "node": "进口清关",
               "description": "目的地海关扣货查验"}]
    rule = {"code": "R003", "name": "清关关键词", "rule_type": "keyword",
            "keywords": "扣货,查验", "level": "高", "auto_action": "自动建异常"}
    result = rules.evaluate_rules(wb, tracks, [rule], datetime(2026, 1, 3))
    assert result and result[0]["rule_code"] == "R003"


def test_timeliness_by_node():
    ship = datetime(2026, 1, 1, 0, 0, 0)
    tracks = [
        {"event_time": "2026-01-01 02:00:00", "node": "已揽收"},
        {"event_time": "2026-01-02 16:00:00", "node": "出口清关"},   # 40 小时 > 计划 24h
        {"event_time": "2026-01-05 10:00:00", "node": "干线运输"},
    ]
    wb = {"ship_time": ship.strftime("%Y-%m-%d %H:%M:%S")}
    rows = rules.build_timeliness(wb, tracks)
    assert [r["node"] for r in rows] == ["已揽收", "出口清关", "干线运输"]
    assert rows[1]["is_timeout"] == 1
    assert rows[1]["delay_hours"] > 0


def test_render_template():
    text = rules.render_template("包裹 {waybill_no} 状态 {status}，占位 {unknown}",
                                 {"waybill_no": "CB001", "status": "在途"})
    assert "CB001" in text and "在途" in text and "待补充" in text


# ---------------------------------------------------------------- 服务层
def test_create_duplicate_waybill(operator):
    no = "DUP-TEST-001"
    services.create_waybill({"waybill_no": no, "tenant": "A轮电商", "promised_hours": 120})
    with pytest.raises(security.BusinessError) as exc:
        services.create_waybill({"waybill_no": no, "tenant": "A轮电商"})
    assert exc.value.code == security.E_DUPLICATE


def test_close_blocked_by_open_exception(operator):
    no = "CLOSE-TEST-001"
    services.create_waybill({"waybill_no": no, "tenant": "A轮电商"})
    services.create_exception({"waybill_no": no, "title": "人工异常", "rule_code": "MANUAL1"})
    wb = services.get_waybill(no)
    with pytest.raises(security.BusinessError) as exc:
        services.close_waybill(wb["id"], "尝试结案")
    assert exc.value.code == security.E_DEPENDENCY
    # 处理异常后可以结案
    exc_row = db.query_one("SELECT * FROM exception WHERE waybill_no=?", (no,))
    services.handle_exception(exc_row["id"], "已解决", "已联系客户")
    services.close_waybill(wb["id"], "已处理")
    assert services.get_waybill(no)["status"] == config.WAYBILL_CLOSED


def test_optimistic_lock_conflict(operator):
    no = "LOCK-TEST-001"
    wid = services.create_waybill({"waybill_no": no, "tenant": "A轮电商"})
    services.update_waybill(wid, {"customer_name": "A"}, version=0)
    with pytest.raises(security.BusinessError) as exc:
        services.update_waybill(wid, {"customer_name": "B"}, version=0)
    assert exc.value.code == security.E_CONFLICT


def test_withdraw_then_cannot_close(operator):
    no = "WITHDRAW-TEST-001"
    wid = services.create_waybill({"waybill_no": no, "tenant": "A轮电商"})
    services.withdraw_waybill(wid, "客户取消")
    with pytest.raises(security.BusinessError):
        services.close_waybill(wid, "再结案")


def test_permission_denied_for_merchant(merchant):
    with pytest.raises(security.BusinessError) as exc:
        services.save_rule({"name": "越权规则", "rule_type": "stagnation"})
    assert exc.value.code == security.E_PERMISSION


def test_merchant_tenant_scope(operator):
    services.create_waybill({"waybill_no": "SCOPE-TEST-001", "tenant": "A轮电商"})
    services.create_waybill({"waybill_no": "SCOPE-TEST-002", "tenant": "B轮电商"})
    security.login("mch001", "123456")          # 切换为商家角色
    visible = services.list_waybills()
    assert all(r["tenant"] == "A轮电商" for r in visible)
    with pytest.raises(security.BusinessError):
        services.get_waybill("SCOPE-TEST-002")
    security.login("op001", "123456")           # 切回运营角色


def test_not_found(operator):
    with pytest.raises(security.BusinessError) as exc:
        services.get_waybill("NOT-EXIST-999")
    assert exc.value.code == security.E_NOT_FOUND


def test_idempotent_import(operator):
    rows = [{"运单号": "IMP-TEST-001", "租户": "A轮电商", "承诺时效": 100}]
    first = services.import_waybills(rows, "t.csv", request_id="REQ-1")
    assert first["success"] == 1
    with pytest.raises(security.BusinessError) as exc:
        services.import_waybills(rows, "t.csv", request_id="REQ-1")
    assert exc.value.code == security.E_IDEMPOTENT


def test_import_rollback(operator):
    rows = [{"运单号": "ROLLBACK-TEST-001", "租户": "A轮电商"}]
    result = services.import_waybills(rows, "t.csv")
    services.rollback_batch(result["batch_id"])
    assert db.query_one("SELECT id FROM waybill WHERE waybill_no=?",
                        ("ROLLBACK-TEST-001",)) is None


def test_audit_log_written(operator):
    before = db.scalar("SELECT COUNT(*) FROM audit_log") or 0
    services.create_waybill({"waybill_no": "AUDIT-TEST-001", "tenant": "A轮电商"})
    after = db.scalar("SELECT COUNT(*) FROM audit_log") or 0
    assert after > before


def test_import_exceptions_with_duplicate_and_missing(operator):
    services.create_waybill({"waybill_no": "EXC-IMP-001", "tenant": "A轮电商"})
    rows = [{"运单号": "EXC-IMP-001", "异常类型": "人工登记", "级别": "高", "描述": "测试"}]
    first = services.import_exceptions(rows, "exc.csv")
    assert first["success"] == 1
    # 同一运单同一规则重复导入 -> 重复校验拦截
    second = services.import_exceptions(rows, "exc.csv")
    assert second["success"] == 0 and second["failed"] == 1
    # 运单不存在 -> 明确提示
    third = services.import_exceptions([{"运单号": "NOT-EXIST-999", "异常类型": "x"}], "exc.csv")
    assert third["failed"] == 1
    assert "不存在" in third["details"][0]
