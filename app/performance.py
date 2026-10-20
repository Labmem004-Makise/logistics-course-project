# -*- coding: utf-8 -*-
"""性能压测：验证非功能指标（1000 单 2 分钟内更新、异常 10 秒内标记）。"""
from __future__ import annotations

import random
import time
from datetime import datetime, timedelta
from typing import Callable

from . import config, db, security
from .workers import PipelineEngine

BENCH_TENANT = "性能压测租户"
BENCH_PREFIX = "PERF"


def ensure_session() -> None:
    """压测需要一个可用会话（界面内已登录则直接复用）。"""
    if security.get_session().username:
        return
    security.login("op001", "123456")


def generate_bulk_waybills(count: int = config.PERF_TARGET_ORDERS,
                           tenant: str = BENCH_TENANT) -> list[dict]:
    """批量生成测试运单（直接 executemany，模拟导入场景）。"""
    now = datetime.now()
    rows = []
    for i in range(count):
        ship = now - timedelta(hours=random.randint(4, 220))
        rows.append((
            f"{BENCH_PREFIX}{now.strftime('%Y%m%d')}{i:05d}",
            f"SO{i:06d}", tenant, "压测分拣中心", f"压测客户{i % 50}",
            f"CUS{i:06d}", "中国深圳", random.choice(
                ["德国柏林", "美国洛杉矶", "英国伦敦", "法国巴黎", "日本大阪"]),
            "待跟踪", "普通", random.choice([96, 120, 168, 192]), 1.0, 50.0,
            ship.strftime("%Y-%m-%d %H:%M:%S"),
            (ship + timedelta(hours=168)).strftime("%Y-%m-%d %H:%M:%S"),
            "system", db.now_str(), "system", db.now_str(),
        ))
    db.executemany(
        "INSERT OR IGNORE INTO waybill (waybill_no, order_no, tenant, sort_center,"
        " customer_name, customer_id, origin, destination, status, priority,"
        " promised_hours, weight, fee, ship_time, expect_arrive_time, created_by,"
        " created_at, updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows)
    return [dict(r) for r in db.query(
        "SELECT * FROM waybill WHERE tenant=? AND waybill_no LIKE ?",
        (tenant, f"{BENCH_PREFIX}%"))]


def cleanup_benchmark(tenant: str = BENCH_TENANT) -> int:
    """清理压测数据。"""
    rows = db.query("SELECT waybill_no FROM waybill WHERE tenant=?", (tenant,))
    nos = [r["waybill_no"] for r in rows]
    if not nos:
        return 0
    with db.transaction() as conn:
        conn.executemany("DELETE FROM track WHERE waybill_no=?",
                         [(n,) for n in nos])
        conn.executemany("DELETE FROM exception WHERE waybill_no=?",
                         [(n,) for n in nos])
        conn.executemany("DELETE FROM timeliness WHERE waybill_no=?",
                         [(n,) for n in nos])
        conn.executemany("DELETE FROM waybill WHERE waybill_no=?",
                         [(n,) for n in nos])
    return len(nos)


def run_benchmark(count: int = config.PERF_TARGET_ORDERS,
                  progress: Callable[[int, int, str], None] | None = None,
                  log: Callable[[str], None] | None = None,
                  cleanup: bool = True) -> dict:
    """执行性能压测并返回指标结果。"""
    ensure_session()
    log = log or (lambda m: print(m, flush=True))
    progress = progress or (lambda d, t, m: None)

    log(f"【准备】生成 {count} 条测试运单 ...")
    t0 = time.time()
    waybills = generate_bulk_waybills(count)
    log(f"【准备】生成完成，共 {len(waybills)} 单，用时 {time.time() - t0:.1f} 秒")

    engine = PipelineEngine(on_progress=progress, on_message=lambda m: log(f"【运行】{m}"))
    summary = engine.run(waybills)

    elapsed = summary.get("elapsed", 0.0)
    target_seconds = config.PERF_TARGET_MINUTES * 60
    mark_max = summary.get("exception_mark_max_seconds", 0.0)
    mark_avg = summary.get("exception_mark_avg_seconds", 0.0)

    log("")
    log("================ 压测结果 ================")
    log(f"运单数量        : {summary.get('total')}")
    log(f"处理完成        : {summary.get('done')}")
    log(f"失败数量        : {summary.get('failed')}")
    log(f"合并轨迹条数    : {summary.get('merged_tracks')}")
    log(f"新增异常数      : {summary.get('exceptions')}")
    log(f"总耗时          : {elapsed:.1f} 秒（目标 ≤ {target_seconds} 秒）")
    log(f"单均耗时        : {elapsed / max(1, summary.get('total', 1)) * 1000:.1f} 毫秒")
    log(f"异常标记最大时延: {mark_max:.2f} 秒（目标 ≤ {config.PERF_TARGET_EXCEPTION_SECONDS} 秒）")
    log(f"异常标记平均时延: {mark_avg:.2f} 秒")
    ok_time = elapsed <= target_seconds
    ok_mark = mark_max <= config.PERF_TARGET_EXCEPTION_SECONDS
    log(f"指标1 1000单2分钟内更新 : {'通过' if ok_time else '未通过'}")
    log(f"指标2 异常10秒内标记    : {'通过' if ok_mark else '未通过'}")
    log("==========================================")

    if cleanup:
        removed = cleanup_benchmark()
        log(f"【清理】已删除 {removed} 条压测运单及其轨迹/异常/时效数据")

    result = dict(summary)
    result.update({
        "target_seconds": target_seconds,
        "pass_update": ok_time,
        "pass_mark": ok_mark,
        "cleaned": cleanup,
    })
    security.audit("性能压测", "performance", 0,
                   f"{count} 单压测：耗时 {elapsed:.1f}s，异常标记最大时延 {mark_max:.2f}s")
    return result
