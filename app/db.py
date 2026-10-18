# -*- coding: utf-8 -*-
"""SQLite 数据访问层：连接管理、建表、索引、种子数据。

设计要点：
1. 线程安全：每线程一个连接（threading.local），开启 WAL 提升并发读写能力；
2. 幂等：track / timeliness / exception 使用唯一键 + INSERT OR IGNORE / UPSERT；
3. 一致性：所有写操作走事务，失败回滚；关键表带 version 字段做乐观锁。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterable, Iterator, Sequence

from . import config

_local = threading.local()
_write_lock = threading.RLock()


# ---------------------------------------------------------------- 工具函数
def now_str() -> str:
    """统一的当前时间字符串（可排序，秒精度）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_connection() -> sqlite3.Connection:
    """获取当前线程的数据库连接（不存在则创建）。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(
            config.DB_PATH,
            timeout=30.0,
            isolation_level=None,          # 自动提交模式，事务由本模块显式控制
            detect_types=0,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    return conn


def close_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _local.conn = None


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """显式事务：异常时回滚，保证并发场景下的数据一致性。"""
    conn = get_connection()
    with _write_lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")


def query(sql: str, params: Sequence[Any] | dict = ()) -> list[sqlite3.Row]:
    """查询多行。"""
    return list(get_connection().execute(sql, params))


def query_one(sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Row | None:
    """查询单行。"""
    cur = get_connection().execute(sql, params)
    return cur.fetchone()


def scalar(sql: str, params: Sequence[Any] | dict = ()) -> Any:
    row = query_one(sql, params)
    return None if row is None else row[0]


def execute(sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Cursor:
    with _write_lock:
        return get_connection().execute(sql, params)


def executemany(sql: str, seq: Iterable[Sequence[Any]]) -> sqlite3.Cursor:
    with _write_lock:
        return get_connection().executemany(sql, seq)


def insert(table: str, data: dict[str, Any]) -> int:
    """插入一行并返回自增主键。"""
    cols = ", ".join(data.keys())
    marks = ", ".join("?" for _ in data)
    cur = execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(data.values()))
    return int(cur.lastrowid or 0)


def update(table: str, data: dict[str, Any], where: str, params: Sequence[Any]) -> int:
    """按条件更新，返回受影响行数（0 表示乐观锁冲突 / 数据不存在）。"""
    sets = ", ".join(f"{k}=?" for k in data)
    cur = execute(f"UPDATE {table} SET {sets} WHERE {where}",
                  list(data.values()) + list(params))
    return cur.rowcount


def upsert(table: str, data: dict[str, Any], conflict: str, update_cols: Sequence[str]) -> None:
    """UPSERT（幂等写入）。"""
    cols = ", ".join(data.keys())
    marks = ", ".join("?" for _ in data)
    upd = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
    sql = (f"INSERT INTO {table} ({cols}) VALUES ({marks}) "
           f"ON CONFLICT({conflict}) DO UPDATE SET {upd}")
    execute(sql, list(data.values()))


# ---------------------------------------------------------------- 表结构
SCHEMA = """
-- ============ 1 运单 ============
CREATE TABLE IF NOT EXISTS waybill (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_no        TEXT NOT NULL UNIQUE,
    order_no          TEXT,
    tenant            TEXT NOT NULL DEFAULT '默认租户',
    channel_id        INTEGER REFERENCES channel(id),
    sort_center       TEXT DEFAULT '未分拣',
    customer_id       TEXT,
    customer_name     TEXT,
    origin            TEXT,
    destination       TEXT,
    status            TEXT NOT NULL DEFAULT '待跟踪',
    priority          TEXT DEFAULT '普通',
    promised_hours    REAL DEFAULT 120,
    weight            REAL DEFAULT 0,
    fee               REAL DEFAULT 0,
    ship_time         TEXT,
    expect_arrive_time TEXT,
    actual_arrive_time TEXT,
    exception_count   INTEGER DEFAULT 0,
    last_track_time   TEXT,
    status_reason     TEXT,
    batch_id          INTEGER,
    created_by        TEXT,
    created_at        TEXT,
    updated_by        TEXT,
    updated_at        TEXT,
    version           INTEGER DEFAULT 0,
    enabled           INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_wb_status   ON waybill(status);
CREATE INDEX IF NOT EXISTS idx_wb_tenant  ON waybill(tenant);
CREATE INDEX IF NOT EXISTS idx_wb_sort    ON waybill(sort_center);
CREATE INDEX IF NOT EXISTS idx_wb_created ON waybill(created_at);

-- ============ 2 轨迹 ============
CREATE TABLE IF NOT EXISTS track (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_id   INTEGER,
    waybill_no   TEXT NOT NULL,
    source       TEXT NOT NULL,
    event_time   TEXT NOT NULL,
    status_code  TEXT,
    node         TEXT,
    location     TEXT,
    description  TEXT,
    operator     TEXT,
    raw          TEXT,
    created_at   TEXT,
    UNIQUE(waybill_no, source, event_time, status_code)
);
CREATE INDEX IF NOT EXISTS idx_tr_wb      ON track(waybill_no, event_time);
CREATE INDEX IF NOT EXISTS idx_tr_source  ON track(source);
CREATE INDEX IF NOT EXISTS idx_tr_time    ON track(event_time);

-- ============ 3 异常 ============
CREATE TABLE IF NOT EXISTS exception (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_id    INTEGER,
    waybill_no    TEXT NOT NULL,
    rule_code     TEXT,
    dedup_key     TEXT UNIQUE,
    exception_type TEXT,
    title         TEXT,
    level         TEXT DEFAULT '中',
    status        TEXT DEFAULT '待处理',
    description   TEXT,
    suggestion    TEXT,
    detected_at   TEXT,
    first_seen_at TEXT,
    last_seen_at  TEXT,
    owner         TEXT,
    handle_note   TEXT,
    handled_at    TEXT,
    handled_by    TEXT,
    tenant        TEXT,
    sort_center   TEXT,
    channel       TEXT,
    created_at    TEXT,
    updated_at    TEXT,
    version       INTEGER DEFAULT 0,
    enabled       INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_exc_wb     ON exception(waybill_no);
CREATE INDEX IF NOT EXISTS idx_exc_status ON exception(status);
CREATE INDEX IF NOT EXISTS idx_exc_level  ON exception(level);

-- ============ 4 时效 ============
CREATE TABLE IF NOT EXISTS timeliness (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_id     INTEGER,
    waybill_no     TEXT NOT NULL,
    node           TEXT NOT NULL,
    seq            INTEGER DEFAULT 0,
    plan_at        TEXT,
    actual_at      TEXT,
    duration_hours REAL DEFAULT 0,
    plan_hours     REAL DEFAULT 0,
    delay_hours    REAL DEFAULT 0,
    node_status    TEXT DEFAULT '正常',
    is_timeout     INTEGER DEFAULT 0,
    updated_at     TEXT,
    UNIQUE(waybill_no, node)
);
CREATE INDEX IF NOT EXISTS idx_tl_wb ON timeliness(waybill_no);

-- ============ 5 客服话术 ============
CREATE TABLE IF NOT EXISTS service_reply (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    scenario    TEXT,
    channel     TEXT,
    template    TEXT NOT NULL,
    variables   TEXT,
    tags        TEXT,
    enabled     INTEGER DEFAULT 1,
    usage_count INTEGER DEFAULT 0,
    last_used_at TEXT,
    remark      TEXT,
    created_by  TEXT,
    created_at  TEXT,
    updated_at  TEXT,
    version     INTEGER DEFAULT 0
);

-- ============ 6 渠道 ============
CREATE TABLE IF NOT EXISTS channel (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    provider        TEXT DEFAULT 'mock',
    api_base        TEXT,
    track_path      TEXT,
    priority        INTEGER DEFAULT 1,
    weight          REAL DEFAULT 1.0,
    timeout         REAL DEFAULT 5,
    retry           INTEGER DEFAULT 2,
    enabled         INTEGER DEFAULT 1,
    avg_latency_ms  INTEGER DEFAULT 0,
    success_rate    REAL DEFAULT 100,
    last_sync_at    TEXT,
    remark          TEXT,
    created_at      TEXT,
    updated_at      TEXT,
    version         INTEGER DEFAULT 0
);

-- ============ 支撑表：异常规则 ============
CREATE TABLE IF NOT EXISTS rule (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    code               TEXT NOT NULL UNIQUE,
    name               TEXT NOT NULL,
    rule_type          TEXT NOT NULL,
    threshold_minutes  REAL DEFAULT 60,
    keywords           TEXT,
    level              TEXT DEFAULT '中',
    auto_action        TEXT DEFAULT '仅提醒',
    enabled            INTEGER DEFAULT 1,
    description        TEXT,
    created_by         TEXT,
    created_at         TEXT,
    updated_at         TEXT,
    version            INTEGER DEFAULT 0
);

-- ============ 支撑表：用户 ============
CREATE TABLE IF NOT EXISTS app_user (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password      TEXT NOT NULL,
    real_name     TEXT,
    role          TEXT NOT NULL,
    tenant        TEXT DEFAULT '*',
    enabled       INTEGER DEFAULT 1,
    created_at    TEXT,
    last_login_at TEXT
);

-- ============ 支撑表：审计日志 ============
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT,
    user      TEXT,
    role      TEXT,
    action    TEXT,
    entity    TEXT,
    entity_id INTEGER,
    detail    TEXT,
    result    TEXT,
    thread    TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

-- ============ 支撑表：状态变更 / 操作流水 ============
CREATE TABLE IF NOT EXISTS status_change (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entity      TEXT NOT NULL,
    entity_id   INTEGER,
    entity_no   TEXT,
    action      TEXT,
    from_status TEXT,
    to_status   TEXT,
    operator    TEXT,
    role        TEXT,
    opinion     TEXT,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_sc_entity ON status_change(entity, entity_id);

-- ============ 支撑表：任务队列 ============
CREATE TABLE IF NOT EXISTS task (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_no      TEXT NOT NULL UNIQUE,
    task_type    TEXT,
    payload      TEXT,
    status       TEXT DEFAULT '待执行',
    total        INTEGER DEFAULT 0,
    done         INTEGER DEFAULT 0,
    retry_count  INTEGER DEFAULT 0,
    error        TEXT,
    result       TEXT,
    operator     TEXT,
    created_at   TEXT,
    updated_at   TEXT
);

-- ============ 支撑表：附件 ============
CREATE TABLE IF NOT EXISTS attachment (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    biz_type     TEXT,
    biz_id       INTEGER,
    biz_no       TEXT,
    filename     TEXT,
    stored_path  TEXT,
    size         INTEGER DEFAULT 0,
    content_type TEXT,
    remark       TEXT,
    uploader     TEXT,
    uploaded_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_att_biz ON attachment(biz_type, biz_id);

-- ============ 支撑表：提醒 ============
CREATE TABLE IF NOT EXISTS reminder (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    biz_type    TEXT,
    biz_id      INTEGER,
    biz_no      TEXT,
    title       TEXT,
    content     TEXT,
    level       TEXT DEFAULT '中',
    remind_at   TEXT,
    status      TEXT DEFAULT '待处理',
    created_by  TEXT,
    handled_by  TEXT,
    handled_at  TEXT,
    opinion     TEXT
);
CREATE INDEX IF NOT EXISTS idx_rem_status ON reminder(status);

-- ============ 支撑表：导入批次 ============
CREATE TABLE IF NOT EXISTS import_batch (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_no       TEXT NOT NULL UNIQUE,
    filename       TEXT,
    total          INTEGER DEFAULT 0,
    success        INTEGER DEFAULT 0,
    failed         INTEGER DEFAULT 0,
    status         TEXT DEFAULT '导入中',
    operator       TEXT,
    created_at     TEXT,
    rolled_back_at TEXT,
    remark         TEXT
);

-- ============ 支撑表：幂等键 ============
CREATE TABLE IF NOT EXISTS idem_key (
    key        TEXT PRIMARY KEY,
    scope      TEXT,
    result     TEXT,
    created_at TEXT
);
"""


def init_db(seed: bool = True) -> None:
    """建表（幂等）并写入种子数据。"""
    conn = get_connection()
    conn.executescript(SCHEMA)
    if seed:
        seed_data()


def _table_count(table: str) -> int:
    return int(scalar(f"SELECT COUNT(*) FROM {table}") or 0)


def seed_data() -> None:
    """初始化演示数据（已存在则跳过）。"""
    from .security import hash_password

    ts = now_str()

    # ---- 用户 ----
    if _table_count("app_user") == 0:
        users = [
            ("op001", "张运营", "物流运营", "*"),
            ("cs001", "李客服", "客服", "*"),
            ("mch001", "王商家", "商家", "A轮电商"),
            ("fin001", "陈财务", "财务", "*"),
        ]
        for uname, real, role, tenant in users:
            insert("app_user", {
                "username": uname, "password": hash_password("123456"),
                "real_name": real, "role": role, "tenant": tenant,
                "enabled": 1, "created_at": ts,
            })

    # ---- 渠道（多源）----
    if _table_count("channel") == 0:
        channels = [
            dict(code="MOCK_CAINIAO", name="菜鸟国际（模拟）", provider="mock",
                 priority=1, weight=1.0, timeout=5, retry=2,
                 remark="国内揽收与出口段轨迹源"),
            dict(code="MOCK_4PX", name="递四方（模拟）", provider="mock",
                 priority=2, weight=1.1, timeout=5, retry=2,
                 remark="跨境专线与清关段轨迹源"),
            dict(code="MOCK_YUNTONG", name="云途物流（模拟）", provider="mock",
                 priority=3, weight=1.0, timeout=5, retry=2,
                 remark="海外尾程派送轨迹源"),
            dict(code="MOCK_YUNDA", name="韵达速递（模拟）", provider="mock",
                 priority=4, weight=0.9, timeout=5, retry=2,
                 remark="国内转运与退件轨迹源"),
            dict(code="HTTP_17TRACK", name="17TRACK 开放接口", provider="http",
                 api_base="https://api.17track.net/track", track_path="/query",
                 priority=9, weight=1.2, timeout=8, retry=2, enabled=0,
                 remark="真实 HTTP 轨迹源示例，需在渠道管理中填写地址与鉴权后启用"),
        ]
        for c in channels:
            c.setdefault("enabled", 1)
            c.setdefault("avg_latency_ms", 0)
            c.setdefault("success_rate", 100.0)
            c.setdefault("last_sync_at", None)
            c.setdefault("remark", "")
            c["created_at"] = ts
            c["updated_at"] = ts
            insert("channel", c)

    # ---- 异常规则（可配置）----
    if _table_count("rule") == 0:
        rules = [
            dict(code="R001", name="轨迹停滞超时", rule_type="stagnation",
                 threshold_minutes=2880, level="高", auto_action="自动建异常",
                 description="距离最近一条轨迹超过阈值（分钟）且运单未妥投，判定为停滞"),
            dict(code="R002", name="关键节点超时", rule_type="node_timeout",
                 threshold_minutes=1440, level="高", auto_action="自动建异常",
                 description="节点实际耗时超过计划耗时 + 阈值"),
            dict(code="R003", name="清关 / 海关异常关键词", rule_type="keyword",
                 keywords="清关异常,海关查验,扣货,申报不清,滞留",
                 threshold_minutes=0, level="高", auto_action="自动建异常",
                 description="轨迹描述命中关键词即判定异常"),
            dict(code="R004", name="妥投失败 / 退回", rule_type="delivery_failed",
                 keywords="派送失败,妥投失败,退回,拒收,地址不详",
                 threshold_minutes=0, level="中", auto_action="自动建异常",
                 description="末端派送失败或被退回"),
            dict(code="R005", name="整单时效超期", rule_type="overdue",
                 threshold_minutes=0, level="中", auto_action="仅提醒",
                 description="发货至今超过承诺时效（promised_hours）"),
            dict(code="R006", name="运输途中轨迹停滞（短时）", rule_type="stagnation",
                 threshold_minutes=720, level="中", auto_action="仅提醒",
                 description="12 小时无新轨迹，生成提醒并观察"),
        ]
        for r in rules:
            r.setdefault("keywords", "")
            r.setdefault("enabled", 1)
            r["created_by"] = "system"
            r["created_at"] = ts
            r["updated_at"] = ts
            insert("rule", r)

    # ---- 客服话术 ----
    if _table_count("service_reply") == 0:
        replies = [
            dict(code="SP001", title="轨迹停滞安抚话术", scenario="轨迹停滞超时",
                 template="您好，您的包裹 {waybill_no}（渠道 {channel}）于 {last_track_time} 最后更新为"
                          "「{last_node} - {last_desc}」，目前在 {location}，已超过 {stagnation_hours} 小时无新轨迹。"
                          "我们已同步承运商加急核查，预计 {promise_time} 前给您答复，请耐心等待。",
                 variables="waybill_no,channel,last_track_time,last_node,last_desc,location,stagnation_hours,promise_time",
                 tags="安抚,停滞"),
            dict(code="SP002", title="清关异常说明", scenario="清关异常",
                 template="您好，包裹 {waybill_no} 在目的地国清关环节被查验（{description}）。"
                          "此类查验通常需要 1-3 个工作日，期间不影响货物安全。"
                          "我们已提交清关资料加急处理，预计 {promise_time} 完成放行。",
                 variables="waybill_no,description,promise_time",
                 tags="清关,解释"),
            dict(code="SP003", title="派送失败处理", scenario="派送失败",
                 template="您好，包裹 {waybill_no} 于 {event_time} 在 {location} 派送未成功，"
                          "原因：{description}。我们将安排二次派送并联系收件人核实地址，"
                          "请在 24 小时内确认收件地址是否正确。",
                 variables="waybill_no,event_time,location,description",
                 tags="派送,待确认"),
            dict(code="SP004", title="时效超期致歉", scenario="时效超期",
                 template="非常抱歉，包裹 {waybill_no} 当前已超出预计时效 {delay_hours} 小时。"
                          "主要原因为 {reason}。我们已为该单升级处理并补偿运费/优惠券，预计 {promise_time} 前送达。",
                 variables="waybill_no,delay_hours,reason,promise_time",
                 tags="时效,投诉"),
            dict(code="SP005", title="日常查件回复", scenario="正常查件",
                 template="您好，已为您查询包裹 {waybill_no}：最新轨迹为 {last_track_time} {last_desc}，"
                          "当前状态 {status}，目的地 {destination}，预计送达 {expect_arrive_time}。",
                 variables="waybill_no,last_track_time,last_desc,status,destination,expect_arrive_time",
                 tags="常规"),
            dict(code="SP006", title="地址不详核实", scenario="地址不详",
                 template="您好，包裹 {waybill_no} 在派送环节因 {description} 未能投递。"
                          "请提供收件人的详细地址、电话及邮编，我们将立即联系承运商重新派送。",
                 variables="waybill_no,description",
                 tags="派送,补件"),
        ]
        for r in replies:
            r.setdefault("channel", "*")
            r.setdefault("tags", "")
            r.setdefault("enabled", 1)
            r.setdefault("usage_count", 0)
            r.setdefault("last_used_at", None)
            r.setdefault("remark", "")
            r["created_by"] = "system"
            r["created_at"] = ts
            r["updated_at"] = ts
            insert("service_reply", r)

    # ---- 演示运单 ----
    if _table_count("waybill") == 0:
        from .services import seed_sample_waybills
        seed_sample_waybills(ts)


def reset_database() -> None:
    """清空业务数据（保留结构与规则配置），用于演示重置。"""
    for table in ("track", "exception", "timeliness", "status_change",
                  "audit_log", "task", "reminder", "attachment", "idem_key",
                  "import_batch", "waybill"):
        execute(f"DELETE FROM {table}")
