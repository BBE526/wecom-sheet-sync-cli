"""Validate outbound dates before calling the smart-sheet API."""
from datetime import datetime
import math


def normalize_date(value):
    """Return a millisecond timestamp string, or None for an empty cell."""
    if value is None or value == "" or value == [] or value == {}:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if value.isdigit():
            value = int(value)
        else:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace("/", "-"))
                return str(int(parsed.timestamp() * 1000))
            except (ValueError, OverflowError, OSError):
                raise ValueError("日期不存在或格式无法识别，请使用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS") from None
    if isinstance(value, bool):
        raise ValueError("日期不能是布尔值")
    if isinstance(value, (int, float)):
        try:
            if not math.isfinite(value) or value <= 0:
                raise ValueError
            milliseconds = int(value if value > 10_000_000_000 else value * 1000)
            datetime.fromtimestamp(milliseconds / 1000)
            return str(milliseconds)
        except (ValueError, OverflowError, OSError):
            raise ValueError("时间戳超出有效范围，请核对秒或毫秒单位") from None
    if isinstance(value, list) and len(value) == 1:
        return normalize_date(value[0])
    if isinstance(value, dict):
        entries = [value[key] for key in ("timestamp", "time", "datetime", "date", "value", "text") if key in value]
        if len(entries) == 1:
            return normalize_date(entries[0])
    raise ValueError("日期结构无法识别，单个日期字段只能包含一个日期值")
