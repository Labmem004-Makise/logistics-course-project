# -*- coding: utf-8 -*-
"""并发层：线程池拉取轨迹、进程池批量分析、QThread 任务调度与队列缓存。

对应题目要求：
- 线程池并行拉取轨迹 -> ThreadPoolExecutor
- ProcessPool 批量分析   -> ProcessPoolExecutor（子进程只做纯计算，不碰数据库）
- QThread 更新          -> 界面在独立线程中执行，主线程只收信号
- 队列缓存             -> queue.Queue 作为线程/进程与界面之间的结果通道
"""
from __future__ import annotations

import queue
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable

from . import config, db, rules, security
from .adapters import AdapterError, TrackEvent, get_registry, merge_events

# ---------------------------------------------------------------- 进程池入口
# 注意：必须定义在模块级，且子进程可安全导入（不依赖 Qt / 不写数据库）


def analyze_chunk(payload: list[dict]) -> list[dict]:
    """进程池任务：对一批运单做规则判定 + 时效计算（纯计算，无副作用）。

    payload 中每项形如 {"waybill": {...}, "tracks": [...], "rules": [...]}
    返回每项的 {"waybill_no":..., "candidates":[...], "timeliness":[...]}
    """
    out: list[dict] = []
    for item in payload:
        waybill = item.get("waybill") or {}
        tracks = item.get("tracks") or []
        rule_list = item.get("rules") or []
        try:
            candidates = rules.evaluate_rules(waybill, tracks, rule_list)
        except Exception:  # noqa: BLE001 - 单条失败不影响整批
            candidates = []
        try:
            tl_rows = rules.build_timeliness(waybill, tracks)
        except Exception:  # noqa: BLE001
            tl_rows = []
        out.append({"waybill_no": waybill.get("waybill_no", ""),
                    "candidates": candidates, "timeliness": tl_rows})
    return out


# ---------------------------------------------------------------- 线程池任务
def _fetch_one(waybill: dict, channel: dict) -> dict:
    """线程池任务：调用单个渠道拉取轨迹（异常统一转换为结构化结果）。"""
    registry = get_registry()
    adapter = registry.build(channel)
    started = time.time()
    try:
        events = adapter.fetch(waybill)
        return {"waybill_no": waybill.get("waybill_no"), "channel": channel.get("code"),
                "ok": True, "events": [e.to_dict() for e in events],
                "latency_ms": int((time.time() - started) * 1000), "error": ""}
    except AdapterError as exc:
        return {"waybill_no": waybill.get("waybill_no"), "channel": channel.get("code"),
                "ok": False, "events": [], "latency_ms": int((time.time() - started) * 1000),
                "error": exc.message, "error_code": exc.code}
    except Exception as exc:  # noqa: BLE001
        return {"waybill_no": waybill.get("waybill_no"), "channel": channel.get("code"),
                "ok": False, "events": [], "latency_ms": int((time.time() - started) * 1000),
                "error": f"未知错误：{exc}"}


# ---------------------------------------------------------------- 引擎
class PipelineEngine:
    """轨迹跟踪流水线（纯 Python，可脱离 Qt 使用）。

    流程：多源并行拉取 -> 合并去重 -> 幂等入库 -> 规则判定 -> 时效计算
    """

    def __init__(self, on_progress: Callable[[int, int, str], None] | None = None,
                 on_message: Callable[[str], None] | None = None,
                 on_waybill: Callable[[dict], None] | None = None,
                 queue_max: int = config.QUEUE_MAX) -> None:
        self.on_progress = on_progress or (lambda d, t, m: None)
        self.on_message = on_message or (lambda m: None)
        self.on_waybill = on_waybill or (lambda p: None)
        self.result_queue: "queue.Queue[dict]" = queue.Queue(maxsize=queue_max)
        self._stop = threading.Event()
        self._first_seen: dict[str, float] = {}
        self.mark_latencies: list[float] = []
        self.stats: dict[str, Any] = {}

    def stop(self) -> None:
        self._stop.set()

    # -- 主流程 ---------------------------------------------------------
    def run(self, waybills: list[dict], use_process_pool: bool = True) -> dict:
        started = time.time()
        total = len(waybills)
        self.on_message(f"开始跟踪 {total} 个运单，线程池 {config.FETCH_THREADS} 线程")
        if total == 0:
            return {"total": 0, "done": 0, "failed": 0, "elapsed": 0.0, "exceptions": 0}

        registry = get_registry()
        channels = registry.enabled_channels()
        if not channels:
            self.on_message("没有启用任何轨迹渠道，任务终止")
            return {"total": total, "done": 0, "failed": total, "elapsed": 0.0,
                    "exceptions": 0, "error": "没有可用的轨迹渠道"}

        rule_list = rules.load_rules()
        by_waybill: dict[str, list[dict]] = {w["waybill_no"]: [] for w in waybills}
        wb_map = {w["waybill_no"]: w for w in waybills}
        failures: list[dict] = []
        done = 0

        # ---------- 阶段一：线程池并行拉取 ----------
        tasks = [(wb, ch) for wb in waybills for ch in channels]
        with ThreadPoolExecutor(max_workers=config.FETCH_THREADS,
                                thread_name_prefix="fetch") as pool:
            future_map = {pool.submit(_fetch_one, wb, ch): (wb, ch) for wb, ch in tasks}
            for fut in as_completed(future_map):
                if self._stop.is_set():
                    break
                wb, ch = future_map[fut]
                try:
                    res = fut.result()
                except Exception as exc:  # noqa: BLE001
                    res = {"waybill_no": wb.get("waybill_no"), "channel": ch.get("code"),
                           "ok": False, "events": [], "latency_ms": 0,
                           "error": f"线程异常：{exc}"}
                if res.get("ok"):
                    by_waybill[res["waybill_no"]].extend(res["events"])
                else:
                    failures.append({"waybill_no": res["waybill_no"], "channel": res["channel"],
                                     "error": res.get("error", "")})
                self._first_seen.setdefault(res["waybill_no"], time.time())
                done += 1
                if done % max(1, total // 20) == 0 or done == len(tasks):
                    self.on_progress(done, len(tasks),
                                     f"拉取轨迹 {done}/{len(tasks)} 次调用（{len(waybills)} 单 × {len(channels)} 源）")

        # ---------- 阶段二：合并 + 幂等入库 + 规则判定 ----------
        merged_count = 0
        new_exceptions = 0
        processed = 0
        for waybill_no, raw_events in by_waybill.items():
            if self._stop.is_set():
                break
            waybill = wb_map[waybill_no]
            events = [TrackEvent(**e) for e in raw_events]
            merged = merge_events(events)
            merged_count += len(merged)
            if merged:
                inserted, skipped = _save_tracks(merged)
            else:
                inserted = skipped = 0
            tracks = [dict(r) for r in db.query(
                "SELECT * FROM track WHERE waybill_no=? ORDER BY event_time", (waybill_no,))]
            candidates = rules.evaluate_rules(waybill, tracks, rule_list)
            created, _updated = security_waybill_apply(waybill, candidates)
            new_exceptions += created
            if created:
                # 统计"异常标记时延"：从首个轨迹拉回到异常落库的时间
                start = self._first_seen.get(waybill_no)
                if start is not None:
                    self.mark_latencies.append(time.time() - start)
            tl_rows = rules.build_timeliness(waybill, tracks)
            _save_timeliness(waybill_no, tl_rows)
            _refresh_meta(waybill_no)
            processed += 1
            self.on_progress(processed, total, f"合并入库并诊断异常 {processed}/{total} 单")
            payload = {"waybill_no": waybill_no, "tracks": len(merged), "inserted": inserted,
                       "duplicates": skipped, "exceptions": created}
            try:
                self.result_queue.put_nowait(payload)
            except queue.Full:
                pass
            self.on_waybill(payload)

        # ---------- 阶段三：进程池批量分析（复核） ----------
        analyze_count = 0
        if use_process_pool and processed:
            try:
                analyze_count = self._process_analyze(wb_map, by_waybill, rule_list)
            except Exception as exc:  # noqa: BLE001 - 进程池不可用时降级
                self.on_message(f"进程池分析不可用，已降级为线程内分析：{exc}")

        elapsed = time.time() - started
        max_mark = max(self.mark_latencies) if self.mark_latencies else 0.0
        avg_mark = (sum(self.mark_latencies) / len(self.mark_latencies)) if self.mark_latencies else 0.0
        summary = {
            "total": total, "done": processed, "failed": len(failures),
            "elapsed": round(elapsed, 2), "exceptions": new_exceptions,
            "merged_tracks": merged_count, "analyzed": analyze_count,
            "exception_mark_max_seconds": round(max_mark, 2),
            "exception_mark_avg_seconds": round(avg_mark, 2),
            "failures": failures[:50],
        }
        self.stats = summary
        return summary

    # -- 进程池批量分析 --------------------------------------------------
    def _process_analyze(self, wb_map: dict, by_waybill: dict,
                         rule_list: list[dict]) -> int:
        items = []
        for wno, wb in wb_map.items():
            raw = by_waybill.get(wno) or []
            tracks = [TrackEvent(**e).to_dict() for e in raw]
            if not tracks:
                tracks = [dict(r) for r in db.query(
                    "SELECT * FROM track WHERE waybill_no=?", (wno,))]
            items.append({"waybill": wb, "tracks": tracks, "rules": rule_list})
        if not items:
            return 0
        chunk_size = max(50, len(items) // (config.ANALYZE_PROCESSES * 2) or 50)
        chunks = [items[i:i + chunk_size] for i in range(0, len(items), chunk_size)]
        self.on_message(f"启动进程池批量分析（{config.ANALYZE_PROCESSES} 进程 / {len(chunks)} 批次）")
        count = 0
        try:
            with ProcessPoolExecutor(max_workers=config.ANALYZE_PROCESSES) as pool:
                for result in pool.map(analyze_chunk, chunks):
                    for row in result:
                        wb = wb_map.get(row["waybill_no"])
                        if not wb:
                            continue
                        created, _ = security_waybill_apply(wb, row["candidates"])
                        if created:
                            count += created
                        if row["timeliness"]:
                            _save_timeliness(row["waybill_no"], row["timeliness"])
        except Exception:
            # 进程池不可用（例如受限环境）时退回线程池
            self.on_message("进程池执行失败，改用线程池完成批量分析")
            with ThreadPoolExecutor(max_workers=config.FETCH_THREADS) as pool:
                for result in pool.map(analyze_chunk, chunks):
                    for row in result:
                        wb = wb_map.get(row["waybill_no"])
                        if not wb:
                            continue
                        created, _ = security_waybill_apply(wb, row["candidates"])
                        count += created
                        if row["timeliness"]:
                            _save_timeliness(row["waybill_no"], row["timeliness"])
        return count


# ---------------------------------------------------------------- DB 辅助
def _save_tracks(events: list[TrackEvent]) -> tuple[int, int]:
    from . import services
    return services.save_tracks(events)


def _save_timeliness(waybill_no: str, rows: list[dict]) -> None:
    from . import services
    services.save_timeliness(waybill_no, rows)


def _refresh_meta(waybill_no: str) -> None:
    from . import services
    services.refresh_waybill_track_meta(waybill_no)


def security_waybill_apply(waybill: dict, candidates: list[dict]) -> tuple[int, int]:
    from . import services
    if not candidates:
        return 0, 0
    return services.apply_exception_candidates(waybill, candidates)
