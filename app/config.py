# -*- coding: utf-8 -*-
"""全局配置：路径、业务常量、角色与权限矩阵。

本模块不依赖任何第三方库，可在数据层、界面层中安全导入。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# ---------------------------------------------------------------- 应用信息
APP_NAME = "跨境电商物流轨迹跟踪与异常诊断桌面端"
APP_VERSION = "1.0.0"
APP_SUBTITLE = "多源轨迹合并 · 异常规则诊断 · 时效统计分析"

# ---------------------------------------------------------------- 路径配置
# 源码运行：BASE_DIR = 工程根目录；打包成 EXE 后：BASE_DIR = EXE 所在目录，
# 这样数据文件放在 EXE 旁边（而不是 PyInstaller 的临时解包目录里），
# 重新打包不会丢数据，用户也能直接找到/备份 logistics.db。
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LOGI_DATA_DIR", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "logistics.db"
EXPORT_DIR = DATA_DIR / "exports"
ATTACH_DIR = DATA_DIR / "attachments"
LOG_DIR = DATA_DIR / "logs"
TEMPLATE_DIR = BASE_DIR / "templates"

for _d in (DATA_DIR, EXPORT_DIR, ATTACH_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- 角色定义
ROLE_CS = "客服"
ROLE_OPS = "物流运营"
ROLE_MERCHANT = "商家"
ROLE_FINANCE = "财务"
ALL_ROLES = (ROLE_CS, ROLE_OPS, ROLE_MERCHANT, ROLE_FINANCE)

# 权限点
P_WB_VIEW = "waybill.view"
P_WB_CREATE = "waybill.create"
P_WB_EDIT = "waybill.edit"
P_WB_WITHDRAW = "waybill.withdraw"
P_WB_CLOSE = "waybill.close"
P_WB_IMPORT = "waybill.import"
P_TRACK_VIEW = "track.view"
P_TRACK_FETCH = "track.fetch"
P_EXC_VIEW = "exception.view"
P_EXC_HANDLE = "exception.handle"
P_TIME_VIEW = "timeliness.view"
P_REPLY_VIEW = "reply.view"
P_REPLY_EDIT = "reply.edit"
P_CH_VIEW = "channel.view"
P_CH_EDIT = "channel.edit"
P_RULE_VIEW = "rule.view"
P_RULE_EDIT = "rule.edit"
P_STATS_VIEW = "stats.view"
P_STATS_EXPORT = "stats.export"
P_AUDIT_VIEW = "audit.view"
P_TASK_VIEW = "task.view"
P_TASK_RETRY = "task.retry"
P_TASK_ROLLBACK = "task.rollback"
P_USER_VIEW = "user.view"

ALL_PERMISSIONS = [
    P_WB_VIEW, P_WB_CREATE, P_WB_EDIT, P_WB_WITHDRAW, P_WB_CLOSE, P_WB_IMPORT,
    P_TRACK_VIEW, P_TRACK_FETCH, P_EXC_VIEW, P_EXC_HANDLE, P_TIME_VIEW,
    P_REPLY_VIEW, P_REPLY_EDIT, P_CH_VIEW, P_CH_EDIT, P_RULE_VIEW, P_RULE_EDIT,
    P_STATS_VIEW, P_STATS_EXPORT, P_AUDIT_VIEW, P_TASK_VIEW, P_TASK_RETRY,
    P_TASK_ROLLBACK, P_USER_VIEW,
]

# 角色 -> 权限矩阵（RBAC）
ROLE_PERMISSIONS: dict[str, set[str]] = {
    ROLE_CS: {
        P_WB_VIEW, P_WB_EDIT, P_TRACK_VIEW, P_TRACK_FETCH, P_EXC_VIEW,
        P_EXC_HANDLE, P_TIME_VIEW, P_REPLY_VIEW, P_REPLY_EDIT,
        P_STATS_VIEW, P_STATS_EXPORT, P_TASK_VIEW,
    },
    ROLE_OPS: set(ALL_PERMISSIONS),
    ROLE_MERCHANT: {
        P_WB_VIEW, P_TRACK_VIEW, P_EXC_VIEW, P_TIME_VIEW, P_STATS_VIEW,
        P_STATS_EXPORT, P_REPLY_VIEW,
    },
    ROLE_FINANCE: {
        P_WB_VIEW, P_TIME_VIEW, P_STATS_VIEW, P_STATS_EXPORT, P_CH_VIEW,
    },
}

# 数据范围：角色可见的租户。 "*" 表示全部
ROLE_TENANT_SCOPE: dict[str, str] = {
    ROLE_CS: "*",
    ROLE_OPS: "*",
    ROLE_MERCHANT: "own",   # 仅本租户
    ROLE_FINANCE: "*",
}

# ---------------------------------------------------------------- 业务常量
WAYBILL_STATUS = ["待跟踪", "跟踪中", "异常处理中", "已结案", "已撤回"]
WAYBILL_CLOSED = "已结案"
WAYBILL_WITHDRAWN = "已撤回"
TRACK_STAGE = ["待揽收", "已揽收", "出口清关", "干线运输", "进口清关", "派送中", "已妥投", "运输异常"]

EXCEPTION_STATUS = ["待处理", "处理中", "已解决", "已忽略"]
EXCEPTION_OPEN_STATUS = ("待处理", "处理中")

RULE_TYPES = {
    "stagnation": "轨迹停滞超时",
    "node_timeout": "节点时效超时",
    "keyword": "关键词命中",
    "delivery_failed": "妥投失败",
    "overdue": "整单时效超期",
}
RULE_TYPES_REVERSE = {v: k for k, v in RULE_TYPES.items()}

EXCEPTION_LEVELS = ["高", "中", "低"]
PRIORITIES = ["普通", "加急", "紧急"]

# 客服话术场景
REPLY_SCENES = [
    "轨迹停滞超时", "清关异常", "派送失败", "地址不详",
    "时效超期", "客户催单", "正常查件", "丢件理赔",
]

# 时效节点计划耗时（小时），用于"时效统计按节点计算"
NODE_PLAN_HOURS: dict[str, float] = {
    "已揽收": 6,
    "出口清关": 24,
    "干线运输": 96,
    "进口清关": 48,
    "派送中": 24,
    "已妥投": 24,
}
NODE_SEQUENCE = ["已揽收", "出口清关", "干线运输", "进口清关", "派送中", "已妥投"]

# 非功能指标
PERF_TARGET_ORDERS = 1000          # 1000 单
PERF_TARGET_MINUTES = 2            # 2 分钟内更新
PERF_TARGET_EXCEPTION_SECONDS = 10  # 异常 10 秒内标记

# 并发参数
FETCH_THREADS = 16       # ThreadPoolExecutor 拉取轨迹线程数
ANALYZE_PROCESSES = 4    # ProcessPoolExecutor 批量分析进程数
BATCH_COMMIT_SIZE = 200  # 批量写库提交粒度
QUEUE_MAX = 5000         # 队列缓存上限

# 默认登录提示
DEMO_USERS_HINT = "演示账号：op001(物流运营) / cs001(客服) / mch001(商家) / fin001(财务)，密码均为 123456"
