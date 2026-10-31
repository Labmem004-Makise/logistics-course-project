# -*- coding: utf-8 -*-
"""重置演示数据：清空业务数据并重新写入种子数据 + 预热轨迹。

用法：python reset_demo_data.py
"""
from __future__ import annotations

import sys

from app import db, security
from app.workers import PipelineEngine


def main() -> int:
    db.init_db()
    db.reset_database()
    db.seed_data()
    security.login("op001", "123456")
    rows = db.query("SELECT * FROM waybill WHERE status != '已撤回'")
    print(f"待跟踪运单：{len(rows)} 个")
    engine = PipelineEngine(on_progress=lambda d, t, m: None, on_message=print)
    summary = engine.run([dict(r) for r in rows])
    print(f"完成：{summary['done']} 单，轨迹 {summary['merged_tracks']} 条，"
          f"异常 {summary['exceptions']} 条，用时 {summary['elapsed']} 秒")
    return 0


if __name__ == "__main__":
    sys.exit(main())
