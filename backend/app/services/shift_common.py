"""班次归并共享规则：报文按实际观测时刻落入班段归组，与上传发生的日期无关。

海气观测、班次签收单、模型模拟三处共用这一套时刻解析、槽位去重和缺项判断，
保证同站同观测时刻的修订只占一格，跨零点班次不按上传日期拆散。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Iterable

MOMENT_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")
MOMENT_DISPLAY = "%Y-%m-%d %H:%M"
SIGNED_STATUSES = ("已签收", "已交模型")


def parse_moment(raw: Any) -> datetime | None:
    """把 '2026-11-28 23:50' 一类文本解析为时刻；解析不了返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    text = text.replace("T", " ").replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "")
    text = re.sub(r"\s+", " ", text)
    for fmt in MOMENT_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def normalize_moment(raw: Any) -> str | None:
    """统一成 'YYYY-MM-DD HH:MM'，无法解析时返回 None。"""
    moment = parse_moment(raw)
    return moment.strftime(MOMENT_DISPLAY) if moment else None


def in_segment(moment: datetime, start: datetime, end: datetime) -> bool:
    """观测时刻落入班段 [start, end)，跨零点班段同样按此判断。"""
    return start <= moment < end


def revision_of(row: dict[str, Any]) -> int:
    try:
        return int(str(row.get("修订序号") or "1").strip())
    except ValueError:
        return 1


def slot_key(station: Any, moment_text: Any) -> str:
    """班次清单的格子键：站点 + 规范化观测时刻。"""
    return f"{str(station or '').strip()}@{str(moment_text or '').strip()}"


def latest_revision_rows(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """同站同观测时刻只留修订序号最大的一行，修订不重复占格。"""
    slots: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = slot_key(row.get("观测站点"), row.get("观测时间"))
        current = slots.get(key)
        if current is None or revision_of(row) >= revision_of(current):
            slots[key] = row
    return slots


def missing_items(row: dict[str, Any], fields: tuple[str, ...] = ("风速读数", "风向数据")) -> list[str]:
    """报文当前缺项：必填观测要素里仍为空的字段。"""
    return [field for field in fields if not str(row.get(field) or "").strip()]


def split_items(raw: Any) -> list[str]:
    """把 'A，B、C;D' 一类文本拆成条目列表。

    只按标点分隔、不按空白拆分：缺项时段条目（如 '2027-03-01 23:50（无报文）'）
    自身含日期与时间之间的空格，靠 '、' 连接。
    """
    text = str(raw or "").strip()
    if not text:
        return []
    return [part for part in (piece.strip() for piece in re.split(r"[，,、;；]+", text)) if part]


def parse_clock(raw: Any) -> tuple[int, int] | None:
    """解析 'HH:MM' 时次。"""
    text = str(raw or "").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def expected_moments(start: datetime, end: datetime, clock_items: Iterable[str]) -> list[datetime]:
    """把规定时次（HH:MM）展开到班段覆盖的每一天，只保留落入班段的时刻。

    跨零点班段（如 20:00–次日08:00）会覆盖两个日历日，23:50 归前一日、
    02:00 归后一日，与报文按观测时刻归并的规则一致。
    """
    clocks = [clock for clock in (parse_clock(item) for item in clock_items) if clock]
    moments: list[datetime] = []
    day = start.date()
    while day <= end.date():
        for hour, minute in clocks:
            candidate = datetime(day.year, day.month, day.day, hour, minute)
            if in_segment(candidate, start, end):
                moments.append(candidate)
        day += timedelta(days=1)
    return sorted(set(moments))
