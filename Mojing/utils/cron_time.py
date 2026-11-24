"""Cron 定时调度与北京时间解析归一化工具模块。

在生产环境中，分布式调度器(如 cron_scheduler)与数据库交互时容易出现
由于时区不一致导致的跳周期或漏跑问题。
本模块提供统一的北京时间(BEIJING_TZ，UTC+8)基准计算，
将外部输入的各种 ISO 8601 字符串统一安全解析为 naive datetime，
并计算标准 5 字段 Cron 表达式的下一次触发时间，确保调度完全确定可预测。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

BEIJING_TZ = timezone(timedelta(hours=8))


def now_local() -> datetime:
    """返回当前统一北京时间的 naive datetime 对象。

    返回值:
        不带时区信息的当前北京时间 datetime，方便直接写入数据库对应字段。
    """
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def dt_str(dt: datetime) -> str:
    """把 naive datetime 对象序列化为标准数据库时间格式字符串。

    入参说明:
        dt: 待序列化的 datetime 对象。

    返回值:
        格式为 'YYYY-MM-DD HH:MM:SS' 的时间字符串。
    """
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse_datetime(s: str) -> datetime | None:
    """尝试解析 ISO 8601 风格的日期时间字符串，统一归一化为北京时间 naive datetime。

    入参说明:
        s: 待解析的日期时间字符串，支持标准 ISO 8601 或空格分隔格式。

    返回值:
        解析成功则返回归一化后的北京时间 naive datetime；若格式不合法或空串则返回 None。
    """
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
    """计算标准 5 字段 cron 表达式对应的下一次执行时间。

    入参说明:
        cron_expr: 5 字段标准的 Cron 表达式字符串，例如 '0 8 * * *'。

    返回值:
        下一次执行的北京时间 datetime 对象；若表达式非法则返回 None。
    """
    expr = " ".join(str(cron_expr or "").strip().split())
    if len(expr.split(" ")) != 5:
        return None
    try:
        from croniter import croniter

        if not croniter.is_valid(expr):
            return None
        return croniter(expr, now_local()).get_next(datetime)
    except Exception:
        return None
