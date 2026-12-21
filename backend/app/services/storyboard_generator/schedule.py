"""DeepSeek off-peak (half-price) schedule rules in Beijing time (UTC+8).

Official DeepSeek pricing rule:
- Peak hours: Beijing time (UTC+8) Monday–Friday (excluding Chinese statutory holidays)
  09:00–12:00 and 14:00–18:00.
- Off-peak hours (50% price): all other times, including weekends and Chinese statutory
  holidays all day.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal


DeepSeekExecutionMode = Literal["off_peak", "immediate"]
DEFAULT_DEEPSEEK_EXECUTION_MODE: DeepSeekExecutionMode = "off_peak"

BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

# Peak windows on non-holiday weekdays in Beijing time: [start, end)
PEAK_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(9, 0), time(12, 0)),
    (time(14, 0), time(18, 0)),
)


def _date_range(start: date, end: date) -> list[date]:
    days = (end - start).days
    return [start + timedelta(days=offset) for offset in range(days + 1)]


# Official State Council statutory holiday dates (放假日期).
# Weekends are already off-peak all day; listing full holiday ranges covers all weekday holidays.
CN_STATUTORY_HOLIDAYS: frozenset[date] = frozenset(
    [
        # 2025
        date(2025, 1, 1),
        *_date_range(date(2025, 1, 28), date(2025, 2, 4)),
        *_date_range(date(2025, 4, 4), date(2025, 4, 6)),
        *_date_range(date(2025, 5, 1), date(2025, 5, 5)),
        *_date_range(date(2025, 5, 31), date(2025, 6, 2)),
        *_date_range(date(2025, 10, 1), date(2025, 10, 8)),
        # 2026 (国办发明电〔2025〕7号)
        *_date_range(date(2026, 1, 1), date(2026, 1, 3)),
        *_date_range(date(2026, 2, 15), date(2026, 2, 23)),
        *_date_range(date(2026, 4, 4), date(2026, 4, 6)),
        *_date_range(date(2026, 5, 1), date(2026, 5, 5)),
        *_date_range(date(2026, 6, 19), date(2026, 6, 21)),
        *_date_range(date(2026, 9, 25), date(2026, 9, 27)),
        *_date_range(date(2026, 10, 1), date(2026, 10, 7)),
        # 2027 (国务院办公厅 2027 年部分节假日安排)
        *_date_range(date(2027, 1, 1), date(2027, 1, 3)),
        *_date_range(date(2027, 2, 5), date(2027, 2, 13)),
        *_date_range(date(2027, 4, 3), date(2027, 4, 5)),
        *_date_range(date(2027, 5, 1), date(2027, 5, 5)),
        date(2027, 6, 9),
        date(2027, 9, 15),
        *_date_range(date(2027, 10, 1), date(2027, 10, 7)),
    ]
)


def normalize_execution_mode(
    value: str | None,
    *,
    default: DeepSeekExecutionMode = DEFAULT_DEEPSEEK_EXECUTION_MODE,
) -> DeepSeekExecutionMode:
    mode = str(value or "").strip().lower()
    if mode == "immediate":
        return "immediate"
    if mode == "off_peak":
        return "off_peak"
    return default


def to_beijing_time(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(BEIJING_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=BEIJING_TZ)
    return now.astimezone(BEIJING_TZ)


def is_peak_day(day: date) -> bool:
    """Return True if the Beijing calendar date has DeepSeek peak-hour windows."""
    if day.weekday() >= 5:
        return False
    return day not in CN_STATUTORY_HOLIDAYS


def is_deepseek_off_peak(now: datetime | None = None) -> bool:
    """Return True if the given instant falls in DeepSeek's half-price off-peak window."""
    bj = to_beijing_time(now)
    if not is_peak_day(bj.date()):
        return True
    current_time = bj.timetz().replace(tzinfo=None)
    for start, end in PEAK_WINDOWS:
        if start <= current_time < end:
            return False
    return True


def next_off_peak_start(now: datetime | None = None) -> datetime | None:
    """If currently in peak hours, return the Beijing datetime when the next off-peak window starts."""
    bj = to_beijing_time(now)
    if is_deepseek_off_peak(bj):
        return None
    current_time = bj.timetz().replace(tzinfo=None)
    for start, end in PEAK_WINDOWS:
        if start <= current_time < end:
            return datetime.combine(bj.date(), end, tzinfo=BEIJING_TZ)
    return None


def next_peak_start(now: datetime | None = None) -> datetime | None:
    """If currently in off-peak hours, return the Beijing datetime when the next peak window begins."""
    bj = to_beijing_time(now)
    if not is_deepseek_off_peak(bj):
        return None
    current_time = bj.timetz().replace(tzinfo=None)
    if is_peak_day(bj.date()):
        for start, _ in PEAK_WINDOWS:
            if current_time < start:
                return datetime.combine(bj.date(), start, tzinfo=BEIJING_TZ)
    cursor = bj.date() + timedelta(days=1)
    for _ in range(30):
        if is_peak_day(cursor):
            return datetime.combine(cursor, PEAK_WINDOWS[0][0], tzinfo=BEIJING_TZ)
        cursor += timedelta(days=1)
    return None


@dataclass(slots=True)
class DeepSeekWindowStatus:
    is_off_peak: bool
    beijing_time: str
    next_off_peak_at: str | None
    next_peak_at: str | None
    label: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_off_peak": self.is_off_peak,
            "beijing_time": self.beijing_time,
            "next_off_peak_at": self.next_off_peak_at,
            "next_peak_at": self.next_peak_at,
            "label": self.label,
        }


def get_deepseek_window_status(now: datetime | None = None) -> DeepSeekWindowStatus:
    bj = to_beijing_time(now)
    off_peak = is_deepseek_off_peak(bj)
    next_off = next_off_peak_start(bj)
    next_peak = next_peak_start(bj)
    if off_peak:
        label = "当前为空闲时段（半价）"
    else:
        resume_clock = next_off.strftime("%H:%M") if next_off else ""
        label = f"当前为高峰时段（预计 {resume_clock} 进入空闲时段）" if resume_clock else "当前为高峰时段"
    return DeepSeekWindowStatus(
        is_off_peak=off_peak,
        beijing_time=bj.strftime("%Y-%m-%d %H:%M"),
        next_off_peak_at=next_off.isoformat() if next_off else None,
        next_peak_at=next_peak.isoformat() if next_peak else None,
        label=label,
    )
