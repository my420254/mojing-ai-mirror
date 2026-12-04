from __future__ import annotations

from datetime import datetime, timedelta, timezone

BEIJING_TZ = timezone(timedelta(hours=8))


def now_local() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def dt_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse_datetime(s: str) -> datetime | None:
    text = str(s or "").strip()
    if not text or ("T" not in text and " " not in text):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    iso_candidate = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(BEIJING_TZ).replace(tzinfo=None)
    return parsed


def next_cron_run(cron_expr: str) -> datetime | None:
    expr = " ".join(str(cron_expr or "").strip().split())
    if len(expr.split(" ")) != 5:
        return None
    try:
        from croniter import croniter

        if not croniter.is_valid(expr):
            return None
        return croniter(expr, now_local()).get_next(datetime)
    except (ValueError, TypeError, KeyError):
        return None
