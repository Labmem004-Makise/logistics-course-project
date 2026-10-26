# -*- coding: utf-8 -*-
"""流水线测试：多源合并、幂等入库、异常标记、进程池分析、统计导出。"""
from __future__ import annotations

import os

import pytest

from app import db, security, services, stats
from app.adapters import MockAdapter, merge_events
from app.adapters import TrackEvent
from app.workers import PipelineEngine, analyze_chunk


def test_mock_adapter_returns_events(operator):
    adapter = MockAdapter("MOCK_4PX")
    events = adapter.fetch({"waybill_no": "CB-TEST-001", "ship_time": "2026-01-01 00:00:00"})
    assert events
    assert all(e.waybill_no == "CB-TEST-001" for e in events)
    assert all(e.source == "MOCK_4PX" for e in events)


def test_merge_events_dedup_and_sort():
    events = [
        TrackEvent("CB1", "A", "2026-01-02 10:00:00", "S1"),
        TrackEvent("CB1", "B", "2026-01-01 10:00:00", "S2"),
        TrackEvent("CB1", "A", "2026-01-02 10:00:00", "S1"),   # 重复
    ]
    merged = merge_events(events)
    assert len(merged) == 2
    assert merged[0].event_time == "2026-01-01 10:00:00"


def test_save_tracks_is_idempotent(operator):
    events = [TrackEvent("IDEM-001", "A", "2026-01-01 10:00:00", "S1", node="已揽收")]
    ins1, _ = services.save_tracks(events)
    ins2, skip2 = services.save_tracks(events)
    assert ins1 == 1
    assert ins2 == 0 and skip2 == 1


def test_pipeline_end_to_end(operator):
    rows = services.list_waybills()
    assert rows
    engine = PipelineEngine()
    summary = engine.run(rows[:5])
    assert summary["done"] == 5
    assert summary["merged_tracks"] > 0
    # 轨迹已入库且按时间排序
    tracks = services.list_tracks(waybill_no=rows[0]["waybill_no"])
    times = [t["event_time"] for t in tracks]
    assert times == sorted(times)
    # 时效按节点计算
    tl = services.list_timeliness(waybill_no=rows[0]["waybill_no"])
    assert isinstance(tl, list)


def test_analyze_chunk_pure_function():
    payload = [{
        "waybill": {"waybill_no": "PC-001", "status": "跟踪中"},
        "tracks": [{"event_time": "2026-01-01 10:00:00", "source": "A", "node": "已揽收",
                    "description": "已揽收"}],
        "rules": [{"code": "R001", "name": "停滞", "rule_type": "stagnation",
                   "threshold_minutes": 1, "level": "高", "auto_action": "自动建异常"}],
    }]
    out = analyze_chunk(payload)
    assert out and out[0]["waybill_no"] == "PC-001"
    assert isinstance(out[0]["candidates"], list)


def test_stats_overview(operator):
    metrics = stats.overview_metrics()
    assert "运单总量" in metrics
    assert metrics["运单总量"] >= 0


def test_stats_excel_export(operator, tmp_path):
    path = str(tmp_path / "report.xlsx")
    stats.export_excel(path)
    assert os.path.exists(path)


def test_stats_dimension_report(operator):
    frame = stats.dimension_report("状态")
    assert len(frame) >= 0
    assert "运单量" in frame.columns


def test_reply_render(operator):
    services.create_waybill({"waybill_no": "REPLY-001", "tenant": "A轮电商",
                             "customer_name": "测试客户"})
    reply = services.list_replies()[0]
    text = services.render_reply(reply["id"], "REPLY-001")
    assert "REPLY-001" in text


def test_close_after_exception_resolved_flow(operator):
    no = "FLOW-001"
    services.create_waybill({"waybill_no": no, "tenant": "A轮电商"})
    engine = PipelineEngine()
    wb = services.get_waybill(no)
    engine.run([wb])
    wb = services.get_waybill(no)
    open_exc = services.list_exceptions(waybill_no=no) if False else [
        r for r in services.list_exceptions() if r["waybill_no"] == no
        and r["status"] in ("待处理", "处理中")]
    for exc in open_exc:
        services.handle_exception(exc["id"], "已解决", "压测处理")
    services.close_waybill(wb["id"], "流程闭环")
    assert services.get_waybill(no)["status"] == "已结案"
