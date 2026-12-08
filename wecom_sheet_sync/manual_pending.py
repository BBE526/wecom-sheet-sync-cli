"""Read a customer sheet and count its outstanding feedback by local calendar day."""
from datetime import datetime, timedelta, timezone

from .constants import DEFAULT_STATUS_TEXT, FEEDBACK_DATE_TITLE, STATUS_TITLE
from .date_values import normalize_date
from .manual_engine import _empty, _has_customer_input, _index, _kind, _source_rows


CHINA_TIME = timezone(timedelta(hours=8))


def _feedback_day(value):
    if _empty(value):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if not value.isdigit():
            parsed = datetime.fromisoformat(value.replace("/", "-"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=CHINA_TIME)
            return parsed.astimezone(CHINA_TIME).date().isoformat()
    # Epoch values from system-generated dates may be seconds or milliseconds.
    if type(value) not in (str, int, float):
        raise ValueError("需要日期或时间戳")
    milliseconds = int(normalize_date(value))
    return datetime.fromtimestamp(milliseconds / 1000, CHINA_TIME).date().isoformat()


def read_pending_table(transport, client, excluded_ids, seed_matcher):
    ref = client["a"]
    fields = _index(transport.fields(ref))
    status_field, date_field = fields.get(STATUS_TITLE), fields.get(FEEDBACK_DATE_TITLE)
    if not status_field:
        raise ValueError(f"A 表缺少「{STATUS_TITLE}」列。")
    if _kind(status_field) not in ("single_select", "text"):
        raise ValueError(f"A 表的「{STATUS_TITLE}」列类型无法用于统计。")
    if date_field and _kind(date_field) not in ("date_time", "created_time", "text"):
        raise ValueError(f"A 表的「{FEEDBACK_DATE_TITLE}」列类型无法用于统计。")
    buckets = {}
    for rid, row in _source_rows(transport, ref, fields).items():
        if rid in excluded_ids or seed_matcher(row):
            continue
        # A row with only an automatic date, creator and default options is a placeholder.
        if not _has_customer_input({k:v for k,v in row.items() if k != STATUS_TITLE}, fields):
            continue
        raw = row.get(STATUS_TITLE)
        try:
            status = "" if _empty(raw) else transport.signature(status_field, raw).strip()
        except (TypeError, AttributeError, ValueError) as exc:
            raise ValueError(f"A 行 {rid} 的「状态」无法识别，请核对选项。") from exc
        if status not in ("", DEFAULT_STATUS_TEXT):
            continue
        value = row.get(FEEDBACK_DATE_TITLE) if date_field else None
        try:
            if date_field and _kind(date_field) == "text" and not _empty(value):
                value = transport.signature(date_field, value)
            day = _feedback_day(value)
        except (ValueError, TypeError, OSError, OverflowError) as exc:
            raise ValueError(f"A 行 {rid} 的「反馈日期」无法识别，请核对日期。") from exc
        counts = buckets.setdefault(day, {"date":day, "unhandled":0, "blank":0})
        counts["unhandled" if status else "blank"] += 1
    return [buckets[day] for day in sorted(buckets, key=lambda day: day or "", reverse=True)]
