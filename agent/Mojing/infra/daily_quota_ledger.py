"""按北京时间自然日切分的每日配额门禁与可配置 Token 成本账本。"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from loguru import logger

try:
    from prometheus_client import Counter

    _QUOTA_REJECTED_COUNTER = Counter(
        "mojing_daily_quota_rejected_total",
        "Requests rejected by Beijing-calendar daily quota before entering model",
        ["kind"],
    )
    _TOKEN_LEDGER_COUNTER = Counter(
        "mojing_token_ledger_tokens_total",
        "Recorded model tokens by task_type and direction",
        ["task_type", "direction"],
    )
    _TOKEN_LEDGER_UNPRICED_COUNTER = Counter(
        "mojing_token_ledger_unpriced_total",
        "Token ledger entries recorded without configured unit price",
        ["task_type"],
    )
except Exception:  # pragma: no cover - optional prometheus in minimal envs
    _QUOTA_REJECTED_COUNTER = None
    _TOKEN_LEDGER_COUNTER = None
    _TOKEN_LEDGER_UNPRICED_COUNTER = None


BEIJING_TZ = ZoneInfo("Asia/Shanghai")
SKIN_ANALYSIS_DAILY_LIMIT_DEFAULT = 8
CABINET_RESEARCH_DAILY_LIMIT_DEFAULT = 20
_QUOTA_TTL_SECONDS = 36 * 3600


def beijing_natural_date(now: datetime | None = None) -> str:
    """返回 ``Asia/Shanghai`` 时区下的自然日字符串（格式：``YYYY-MM-DD``）。"""
    dt = now or datetime.now(BEIJING_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    else:
        dt = dt.astimezone(BEIJING_TZ)
    return dt.date().isoformat()


def _env_int(name: str, default: int) -> int:
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _env_float_or_none(name: str) -> float | None:
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val >= 0 else None
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class DailyQuotaDecision:
    allowed: bool
    kind: str
    date_key: str
    used: int
    limit: int
    reason: str = "ok"


class DailyQuotaService:
    """在进入大模型执行链路前校验并强制执行北京自然日级配额门槛。"""

    def __init__(self, redis_client: Any | None = None) -> None:
        self._redis = redis_client

    def limit_for(self, kind: str) -> int:
        if kind == "skin_analysis":
            return _env_int(
                "SKIN_ANALYSIS_DAILY_LIMIT", SKIN_ANALYSIS_DAILY_LIMIT_DEFAULT
            )
        if kind == "cabinet_research":
            return _env_int(
                "CABINET_RESEARCH_DAILY_LIMIT", CABINET_RESEARCH_DAILY_LIMIT_DEFAULT
            )
        raise ValueError(f"unsupported daily quota kind: {kind}")

    def _redis_key(self, kind: str, tenant_key: str, date_key: str) -> str:
        return f"mojing:quota:{kind}:{tenant_key}:{date_key}"

    async def get_used(
        self, *, kind: str, tenant_key: str, now: datetime | None = None
    ) -> int:
        date_key = beijing_natural_date(now)
        key = self._redis_key(kind, tenant_key, date_key)
        if self._redis is None or not hasattr(self._redis, "get"):
            return 0
        try:
            raw = await self._redis.get(key)
            return int(raw or 0)
        except Exception as exc:
            logger.warning("daily quota redis get failed: key={} err={}", key, exc)
            return 0

    async def check_and_consume(
        self,
        *,
        kind: str,
        tenant_key: str,
        now: datetime | None = None,
    ) -> DailyQuotaDecision:
        clean_tenant = str(tenant_key or "").strip() or "__default__"
        limit = self.limit_for(kind)
        date_key = beijing_natural_date(now)
        key = self._redis_key(kind, clean_tenant, date_key)

        if self._redis is None or not hasattr(self._redis, "incr"):
            if _QUOTA_REJECTED_COUNTER is not None:
                _QUOTA_REJECTED_COUNTER.labels(kind=kind).inc()
            return DailyQuotaDecision(
                allowed=False,
                kind=kind,
                date_key=date_key,
                used=0,
                limit=limit,
                reason=f"{kind}_quota_redis_unconfigured",
            )

        try:
            new_val = int(await self._redis.incr(key))
            if new_val == 1:
                await self._redis.expire(key, _QUOTA_TTL_SECONDS)
            if new_val > limit:
                await self._redis.decr(key)
                if _QUOTA_REJECTED_COUNTER is not None:
                    _QUOTA_REJECTED_COUNTER.labels(kind=kind).inc()
                return DailyQuotaDecision(
                    allowed=False,
                    kind=kind,
                    date_key=date_key,
                    used=limit,
                    limit=limit,
                    reason=f"{kind}_daily_quota_exceeded",
                )
            return DailyQuotaDecision(
                allowed=True,
                kind=kind,
                date_key=date_key,
                used=new_val,
                limit=limit,
            )
        except Exception as exc:
            logger.warning("daily quota redis incr failed, failing closed: {}", exc)
            if _QUOTA_REJECTED_COUNTER is not None:
                _QUOTA_REJECTED_COUNTER.labels(kind=kind).inc()
            return DailyQuotaDecision(
                allowed=False,
                kind=kind,
                date_key=date_key,
                used=0,
                limit=limit,
                reason=f"{kind}_quota_redis_error",
            )


def compute_token_cost(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    input_unit_price: float | None = None,
    output_unit_price: float | None = None,
) -> float | None:
    """严格依据配置的单价表计算本次调用金额；未配置价格时返回 ``None`` 而不硬编码估算。"""
    in_price = (
        input_unit_price
        if input_unit_price is not None
        else _env_float_or_none("VOLCENGINE_INPUT_PRICE_PER_TOKEN")
    )
    out_price = (
        output_unit_price
        if output_unit_price is not None
        else _env_float_or_none("VOLCENGINE_OUTPUT_PRICE_PER_TOKEN")
    )
    if in_price is None or out_price is None:
        return None
    return round(
        max(0, int(prompt_tokens)) * in_price
        + max(0, int(completion_tokens)) * out_price,
        8,
    )


class PgTokenLedger:
    """将大模型真实 Token 消耗量及可选配置成本持久化写入 PostgreSQL 账本表。"""

    def __init__(self, db: Any | None = None) -> None:
        self._db = db

    async def ensure_schema(self) -> None:
        if self._db is None or not hasattr(self._db, "acquire"):
            return
        sql = """
        CREATE SCHEMA IF NOT EXISTS agent;
        CREATE TABLE IF NOT EXISTS agent.token_ledger (
            ledger_id TEXT PRIMARY KEY,
            tenant_key TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            task_type TEXT NOT NULL,
            model_name TEXT NOT NULL DEFAULT '',
            prompt_tokens INT NOT NULL DEFAULT 0,
            completion_tokens INT NOT NULL DEFAULT 0,
            cost_amount DOUBLE PRECISION NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_token_ledger_tenant_created
            ON agent.token_ledger (tenant_key, created_at DESC);
        """
        async with self._db.acquire() as conn:
            await conn.execute(sql)

    async def record(
        self,
        *,
        tenant_key: str,
        task_type: str,
        prompt_tokens: int,
        completion_tokens: int,
        task_id: str = "",
        model_name: str = "",
        input_unit_price: float | None = None,
        output_unit_price: float | None = None,
    ) -> dict[str, Any]:
        clean_prompt = max(0, int(prompt_tokens or 0))
        clean_completion = max(0, int(completion_tokens or 0))
        resolved_in_price = (
            input_unit_price
            if input_unit_price is not None
            else _env_float_or_none("MOJING_TOKEN_INPUT_PRICE")
        )
        resolved_out_price = (
            output_unit_price
            if output_unit_price is not None
            else _env_float_or_none("MOJING_TOKEN_OUTPUT_PRICE")
        )
        cost = compute_token_cost(
            prompt_tokens=clean_prompt,
            completion_tokens=clean_completion,
            input_unit_price=resolved_in_price,
            output_unit_price=resolved_out_price,
        )
        if _TOKEN_LEDGER_COUNTER is not None:
            if clean_prompt:
                _TOKEN_LEDGER_COUNTER.labels(
                    task_type=task_type, direction="prompt"
                ).inc(clean_prompt)
            if clean_completion:
                _TOKEN_LEDGER_COUNTER.labels(
                    task_type=task_type, direction="completion"
                ).inc(clean_completion)
        if cost is None and _TOKEN_LEDGER_UNPRICED_COUNTER is not None:
            _TOKEN_LEDGER_UNPRICED_COUNTER.labels(task_type=task_type).inc()

        ledger_id = f"led_{uuid.uuid4().hex[:16]}"
        if self._db is not None and hasattr(self._db, "acquire"):
            await self.ensure_schema()
            sql = """
            INSERT INTO agent.token_ledger (
                ledger_id, tenant_key, task_id, task_type, model_name, prompt_tokens, completion_tokens, cost_amount
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """
            async with self._db.acquire() as conn:
                await conn.execute(
                    sql,
                    ledger_id,
                    str(tenant_key or ""),
                    str(task_id or ""),
                    str(task_type or ""),
                    str(model_name or ""),
                    clean_prompt,
                    clean_completion,
                    cost,
                )
        return {
            "ledger_id": ledger_id,
            "tenant_key": tenant_key,
            "task_id": task_id,
            "task_type": task_type,
            "model_name": model_name,
            "prompt_tokens": clean_prompt,
            "completion_tokens": clean_completion,
            "cost_amount": cost,
        }
