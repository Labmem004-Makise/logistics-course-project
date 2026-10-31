# -*- coding: utf-8 -*-
"""演示数据预热：为内置运单拉取多源轨迹、生成异常与时效数据。

用法：python seed_demo_data.py
"""
from __future__ import annotations

import sys

from app import db, security
from app.workers import PipelineEngine


def main() -> int:
    db.init_db()
    security.login("op001", "123456")
    rows = db.query("SELECT * FROM waybill WHERE status != '已撤回'")
    print(f"待跟踪运单：{len(rows)} 个")
    engine = PipelineEngine(on_progress=lambda d, t, m: None, on_message=print)
    summary = engine.run([dict(r) for r in rows])
    print(f"完成：{summary['done']} 单，轨迹 {summary['merged_tracks']} 条，"
          f"异常 {summary['exceptions']} 条，用时 {summary['elapsed']} 秒")
    print(f"异常标记最大时延 {summary['exception_mark_max_seconds']} 秒")
    return 0


if __name__ == "__main__":
    sys.exit(main())
