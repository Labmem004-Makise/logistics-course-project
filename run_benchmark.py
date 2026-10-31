# -*- coding: utf-8 -*-
"""独立运行性能压测：python run_benchmark.py [订单数]"""
from __future__ import annotations

import sys

from app import config, db, performance


def main() -> int:
    db.init_db()
    count = int(sys.argv[1]) if len(sys.argv) > 1 else config.PERF_TARGET_ORDERS
    result = performance.run_benchmark(count)
    print()
    print(f"pass_update = {result['pass_update']}")
    print(f"pass_mark   = {result['pass_mark']}")
    return 0 if (result["pass_update"] and result["pass_mark"]) else 1


if __name__ == "__main__":
    sys.exit(main())
