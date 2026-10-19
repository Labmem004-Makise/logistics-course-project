# -*- coding: utf-8 -*-
"""多源轨迹适配器：抽象接口 + 本地模拟源 + 真实 HTTP 源 + 合并去重。

- BaseAdapter : 所有轨迹源的统一接口（fetch -> List[TrackEvent]）
- MockAdapter : 本地可复现的模拟源，保证离线环境可完整演示
- HttpAdapter : 基于 requests 的真实接口源（超时/重试/异常处理）
- merge_events: 多源合并 + 去重 + 按时间排序（规则：同一运单轨迹时间排序）
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import Any, Iterable

from .rules import TIME_FMT, fmt_dt, parse_dt

# 各模拟源负责的节点（体现多源互补）
MOCK_COVERAGE: dict[str, list[str]] = {
    "MOCK_CAINIAO": ["已揽收", "出口清关"],
    "MOCK_4PX": ["已揽收", "出口清关", "干线运输", "进口清关"],
    "MOCK_YUNTONG": ["干线运输", "进口清关", "派送中", "已妥投"],
    "MOCK_YUNDA": ["已揽收", "出口清关", "干线运输", "进口清关", "派送中", "已妥投"],
}

NODE_STATUS_CODE = {
    "已揽收": "PICKED_UP",
    "出口清关": "EXPORT_CUSTOMS",
    "干线运输": "IN_TRANSIT",
    "进口清关": "IMPORT_CUSTOMS",
    "派送中": "OUT_FOR_DELIVERY",
    "已妥投": "DELIVERED",
}

NODE_LOCATION = {
    "已揽收": ("深圳宝安分拣中心", "中国"),
    "出口清关": ("深圳海关", "中国"),
    "干线运输": ("中欧航线 HU2012", "途中"),
    "进口清关": ("洛杉矶海关", "美国"),
    "派送中": ("洛杉矶本地派送站", "美国"),
    "已妥投": ("洛杉矶买家地址", "美国"),
}

NODE_DESC = {
    "已揽收": "快件已揽收，等待发往分拣中心",
    "出口清关": "已申报出口，海关放行中",
    "干线运输": "货物已装上航班/干线车辆",
    "进口清关": "货物到达目的国，等待清关放行",
    "派送中": "快件已到达派送站，正在派送",
    "已妥投": "快件已妥投，感谢使用",
}


@dataclass
class TrackEvent:
    """统一轨迹事件模型（多源归一化后的结构）。"""

    waybill_no: str
    source: str
    event_time: str
    status_code: str
    node: str = ""
    location: str = ""
    description: str = ""
    operator: str = ""
    raw: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def key(self) -> tuple:
        """幂等去重键：运单 + 来源 + 时间 + 状态码。"""
        return (self.waybill_no, self.source, self.event_time, self.status_code)


class AdapterError(Exception):
    """轨迹源调用异常。"""

    def __init__(self, message: str, code: str = "SOURCE_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BaseAdapter:
    """轨迹源抽象基类。"""

    code: str = ""
    name: str = ""

    def fetch(self, waybill: dict) -> list[TrackEvent]:  # pragma: no cover - 抽象
        raise NotImplementedError

    def health(self) -> tuple[float, str]:
        return (0.0, "未调用")


class MockAdapter(BaseAdapter):
    """本地模拟轨迹源：基于运单号做确定性随机，离线可用、可复现。"""

    def __init__(self, code: str, name: str = "") -> None:
        self.code = code
        self.name = name or code

    # -- 内部：生成完整生命周期轨迹 -------------------------------------
    def _seed(self, waybill: dict) -> random.Random:
        raw = f"{waybill.get('waybill_no')}|{self.code}"
        digest = hashlib.md5(raw.encode("utf-8")).hexdigest()
        return random.Random(int(digest[:12], 16))

    def _profile(self, rnd: random.Random) -> dict:
        """生成该运单的模拟特征（正常 / 停滞 / 清关异常 / 派送失败 / 超期）。"""
        r = rnd.random()
        if r < 0.62:
            profile = "normal"
        elif r < 0.76:
            profile = "stagnation"      # 长时间无新轨迹
        elif r < 0.87:
            profile = "customs"         # 清关异常
        elif r < 0.95:
            profile = "delivery_fail"   # 派送失败
        else:
            profile = "overdue"         # 整单超期
        return {
            "profile": profile,
            "delay": rnd.choice([0, 0, 6, 12, 30, 48, 72]),
            "delay_node": rnd.choice(["出口清关", "干线运输", "进口清关"]),
            "failed": profile == "delivery_fail",
        }

    def fetch(self, waybill: dict) -> list[TrackEvent]:
        rnd = self._seed(waybill)
        prof = self._profile(rnd)
        wno = str(waybill.get("waybill_no") or "")
        ship = parse_dt(waybill.get("ship_time")) or (datetime.now() - timedelta(hours=rnd.randint(6, 200)))
        coverage = MOCK_COVERAGE.get(self.code, ["已揽收", "出口清关", "干线运输"])

        # 每个节点的基准耗时 + 随机扰动
        base_plan = {"已揽收": 4, "出口清关": 14, "干线运输": 60,
                     "进口清关": 22, "派送中": 10, "已妥投": 6}
        events: list[TrackEvent] = []
        cursor = ship
        now = datetime.now()

        for node in ["已揽收", "出口清关", "干线运输", "进口清关", "派送中", "已妥投"]:
            if node not in coverage:
                continue
            span = base_plan[node] + rnd.randint(-3, 8)
            if prof["delay_node"] == node:
                span += prof["delay"]
            cursor = cursor + timedelta(hours=span)
            if cursor > now + timedelta(hours=6):
                break  # 该节点尚未发生

            location, country = NODE_LOCATION[node]
            desc = NODE_DESC[node]
            status_code = NODE_STATUS_CODE[node]

            if node == "出口清关" and prof["profile"] == "customs":
                desc = "海关查验中，申报资料需补充，等待放行"
                status_code = "EXPORT_CUSTOMS_HOLD"
            if node == "进口清关" and prof["profile"] == "customs":
                desc = "目的地海关扣货查验，需提供商业发票"
                status_code = "IMPORT_CUSTOMS_HOLD"
            if node == "派送中" and prof["profile"] == "delivery_fail":
                desc = "派送失败：收件地址不详，电话无法接通"
                status_code = "DELIVERY_FAILED"
            if node == "已妥投" and prof["profile"] == "delivery_fail":
                continue

            events.append(TrackEvent(
                waybill_no=wno, source=self.code,
                event_time=fmt_dt(cursor), status_code=status_code, node=node,
                location=f"{location}·{country}", description=desc,
                operator=rnd.choice(["系统自动", "承运商扫描", "分拣中心操作员"]),
                raw=json.dumps({"profile": prof["profile"], "mock": True},
                               ensure_ascii=False),
            ))

        # 停滞场景：最后一条轨迹很早之前（人为回拨时间）
        if prof["profile"] == "stagnation" and events:
            last = events[-1]
            shift = timedelta(hours=rnd.randint(60, 240))
            new_time = parse_dt(last.event_time)
            if new_time is not None:
                new_time = new_time - shift
                if new_time < ship:
                    new_time = ship + timedelta(hours=2)
                last.event_time = fmt_dt(new_time)

        # 同一来源偶发重复上报（演示幂等去重：waybill+source+time+status 相同）
        if events and rnd.random() < 0.18:
            dup = events[rnd.randrange(len(events))]
            events.append(TrackEvent(
                waybill_no=dup.waybill_no, source=dup.source, event_time=dup.event_time,
                status_code=dup.status_code, node=dup.node, location=dup.location,
                description=dup.description + "（重复上报）", operator=dup.operator,
                raw=dup.raw,
            ))
        return events


class HttpAdapter(BaseAdapter):
    """真实 HTTP 轨迹源（requests）：带超时、重试与错误提示。

    期望返回 JSON：{"tracks": [{"event_time": "...", "status_code": "...",
    "node": "...", "location": "...", "description": "..."}]} 或直接的数组。
    """

    def __init__(self, code: str, name: str, api_base: str, track_path: str = "",
                 timeout: float = 8.0, retry: int = 2) -> None:
        self.code = code
        self.name = name
        self.api_base = (api_base or "").rstrip("/")
        self.track_path = track_path or ""
        self.timeout = float(timeout or 8.0)
        self.retry = int(retry or 0)

    def build_url(self) -> str:
        if not self.api_base:
            raise AdapterError("渠道未配置接口地址", "CONFIG_ERROR")
        if self.track_path.startswith("http"):
            return self.track_path
        return f"{self.api_base}{self.track_path}"

    def fetch(self, waybill: dict) -> list[TrackEvent]:
        import requests  # 延迟导入，便于无网络环境使用模拟源

        url = self.build_url()
        params = {"waybill_no": waybill.get("waybill_no"),
                  "tracking_number": waybill.get("waybill_no")}
        headers = {"User-Agent": "LogisticsTracker/1.0", "Accept": "application/json"}
        last_err: Exception | None = None
        for attempt in range(self.retry + 1):
            try:
                resp = requests.get(url, params=params, headers=headers, timeout=self.timeout)
                if resp.status_code >= 500:
                    raise AdapterError(f"HTTP {resp.status_code}", "SERVER_ERROR")
                resp.raise_for_status()
                payload = resp.json()
                return self._parse(waybill, payload)
            except AdapterError:
                raise
            except Exception as exc:  # noqa: BLE001 - 统一转为适配器异常
                last_err = exc
                if attempt < self.retry:
                    time.sleep(min(2 ** attempt, 4))
        raise AdapterError(f"接口调用失败：{last_err}", "TIMEOUT" if "timeout" in str(last_err).lower() else "SOURCE_ERROR")

    def _parse(self, waybill: dict, payload: Any) -> list[TrackEvent]:
        items = payload
        if isinstance(payload, dict):
            items = payload.get("tracks") or payload.get("data") or payload.get("items") or []
        if not isinstance(items, list):
            raise AdapterError("接口返回格式无法解析", "PARSE_ERROR")
        wno = str(waybill.get("waybill_no") or "")
        out: list[TrackEvent] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            event_time = str(it.get("event_time") or it.get("time") or it.get("timestamp") or "")
            dt = parse_dt(event_time)
            out.append(TrackEvent(
                waybill_no=wno, source=self.code,
                event_time=fmt_dt(dt) or event_time,
                status_code=str(it.get("status_code") or it.get("status") or ""),
                node=str(it.get("node") or ""),
                location=str(it.get("location") or ""),
                description=str(it.get("description") or it.get("desc") or ""),
                operator=str(it.get("operator") or ""),
                raw=json.dumps(it, ensure_ascii=False),
            ))
        return out


# ---------------------------------------------------------------- 注册表
class AdapterRegistry:
    """按数据库渠道配置构建适配器实例（带缓存）。"""

    def __init__(self) -> None:
        self._cache: dict[str, BaseAdapter] = {}

    def build(self, channel: dict) -> BaseAdapter:
        code = channel.get("code") or ""
        if code in self._cache:
            return self._cache[code]
        provider = (channel.get("provider") or "mock").lower()
        if provider == "http":
            adapter: BaseAdapter = HttpAdapter(
                code=code, name=channel.get("name") or code,
                api_base=channel.get("api_base") or "",
                track_path=channel.get("track_path") or "",
                timeout=channel.get("timeout") or 8,
                retry=channel.get("retry") or 0,
            )
        else:
            adapter = MockAdapter(code=code, name=channel.get("name") or code)
        self._cache[code] = adapter
        return adapter

    def clear(self) -> None:
        self._cache.clear()

    def enabled_channels(self) -> list[dict]:
        from . import db
        rows = db.query("SELECT * FROM channel WHERE enabled=1 ORDER BY priority, id")
        return [dict(r) for r in rows]


_registry = AdapterRegistry()


def get_registry() -> AdapterRegistry:
    return _registry


# ---------------------------------------------------------------- 合并
def merge_events(events: Iterable[TrackEvent]) -> list[TrackEvent]:
    """多源合并：去重（幂等）+ 同源时间排序。

    去重键：(运单号, 来源, 事件时间, 状态码)；同一来源内按时间升序。
    """
    seen: set[tuple] = set()
    merged: list[TrackEvent] = []
    for ev in events:
        if ev.key in seen:
            continue
        seen.add(ev.key)
        merged.append(ev)
    merged.sort(key=lambda e: (e.event_time or "", e.source))
    return merged


def merge_tracks(rows: Iterable[dict]) -> list[dict]:
    """合并数据库中的多源轨迹行（按规则：同一运单轨迹时间排序）。"""
    from .rules import sort_tracks
    return sort_tracks(list(rows))
