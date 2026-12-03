from __future__ import annotations

import json
from typing import Any

from loguru import logger

from Mojing.infra.user_read_cache import (
    get_or_load_cabinet_scope,
    invalidate_cached_cabinet,
)
from Mojing.infra.uuid_utils import new_uuid7_hex
from Mojing.services._pg_helpers import is_uuid as _is_uuid
from Mojing.services._pg_helpers import parse_json_dict, parse_json_list


class CabinetQueryError(RuntimeError):
    pass


class SkincareCabinetServiceClient:
    """护肤柜纯 PostgreSQL 单轨读写服务。"""

    def __init__(
        self,
        *,
        db: Any,
        redis_client: Any | None = None,
    ) -> None:
        if db is None or not hasattr(db, "acquire"):
            raise CabinetQueryError("SkincareCabinetServiceClient requires a valid PostgresDatabase")
        self._db = db
        self._redis = redis_client

    def set_redis_client(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    @property
    def enabled(self) -> bool:
        return self._db is not None

    async def find_latest_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        clean_user_id = _required_text(user_id, "user_id")
        clean_brand = _required_text(brand, "brand")
        clean_name = _required_text(product_name, "product_name")
        if not _is_uuid(clean_user_id):
            return None
        return await self._pg_find_by_name(
            user_id=clean_user_id,
            brand=clean_brand,
            product_name=clean_name,
        )

    async def save_researched_product(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
        usage_status: str | None = None,
        image_url: str = "",
        category: str = "",
        core_efficacy: Any = None,
        core_ingredients: Any = None,
        risk_ingredients: Any = None,
        commercial_image: str = "",
        expiration_date: str | None = None,
        storage_conditions: str = "",
        specifications: str = "",
        creator: str = "research_skincare_product",
    ) -> int | str:
        clean_user_id = _required_text(user_id, "user_id")
        clean_brand = _required_text(brand, "brand")
        clean_name = _required_text(product_name, "product_name")
        normalized_status = _normalize_usage_status(usage_status) or "using"
        if not _is_uuid(clean_user_id):
            return 0
        saved_id = (
            await self._pg_save_researched_product(
                user_id=clean_user_id,
                brand=clean_brand,
                product_name=clean_name,
                usage_status=normalized_status,
                image_url=image_url,
                category=category,
                core_efficacy=_list(core_efficacy),
                core_ingredients=_list(core_ingredients),
                risk_ingredients=risk_ingredients,
                commercial_image=commercial_image,
                expiration_date=expiration_date,
                storage_conditions=storage_conditions,
                specifications=specifications,
                creator=creator,
            )
            or 0
        )
        await invalidate_cached_cabinet(self._redis, clean_user_id)
        return saved_id

    async def mark_in_cabinet(
        self,
        *,
        product_id: int | str,
        user_id: str,
        usage_status: str | None = None,
        updater: str = "mutate_skincare_cabinet",
    ) -> dict[str, Any] | None:
        del updater
        clean_user_id = _required_text(user_id, "user_id")
        clean_product_id = str(product_id).strip()
        normalized_status = _normalize_usage_status(usage_status) or "using"
        if not _is_uuid(clean_user_id) or not clean_product_id:
            return None
        updated = await self._pg_mark_in_cabinet(
            product_id=clean_product_id,
            user_id=clean_user_id,
            usage_status=normalized_status,
        )
        await invalidate_cached_cabinet(self._redis, clean_user_id)
        return updated

    async def get(
        self, *, product_id: int | str, user_id: str
    ) -> dict[str, Any] | None:
        clean_user_id = _required_text(user_id, "user_id")
        clean_product_id = str(product_id).strip()
        if not _is_uuid(clean_user_id) or not clean_product_id:
            return None
        return await self._pg_get(product_id=clean_product_id, user_id=clean_user_id)

    async def replace_product(
        self,
        *,
        user_id: str,
        old_product_id: int | str,
        brand: str,
        product_name: str,
        spec: str = "",
        category: str = "护肤品",
        core_efficacy: list[str] | None = None,
        core_ingredients: list[str] | None = None,
        risk_ingredients: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        clean_user_id = _required_text(user_id, "user_id")
        clean_old_id = str(old_product_id).strip()
        clean_brand = str(brand or "").strip()
        clean_name = str(product_name or "").strip()
        if not clean_old_id or not clean_name or not _is_uuid(clean_user_id):
            return None
        replaced = await self._pg_replace_product(
            user_id=clean_user_id,
            old_product_id=clean_old_id,
            brand=clean_brand,
            product_name=clean_name,
            spec=str(spec or "").strip(),
            category=str(category or "护肤品").strip() or "护肤品",
            core_efficacy=list(core_efficacy or []),
            core_ingredients=list(core_ingredients or []),
            risk_ingredients=list(risk_ingredients or []),
        )
        await invalidate_cached_cabinet(self._redis, clean_user_id)
        return replaced

    async def delete_product(
        self, *, user_id: str, product_id: int | str
    ) -> bool:
        clean_user_id = _required_text(user_id, "user_id")
        clean_product_id = str(product_id).strip()
        if not clean_product_id or not _is_uuid(clean_user_id):
            return False
        deleted = await self._pg_delete_product(
            user_id=clean_user_id, product_id=clean_product_id
        )
        await invalidate_cached_cabinet(self._redis, clean_user_id)
        return deleted

    async def list_by_cabinet_scope(
        self,
        *,
        user_id: str,
        scope: str = "in_cabinet",
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        clean_user_id = _required_text(user_id, "user_id")
        clean_scope = _normalize_scope(scope)
        safe_limit = max(1, min(int(limit or 5), 100))
        fetch_limit = max(safe_limit, 100) if self._redis is not None else safe_limit
        if not _is_uuid(clean_user_id):
            return []
        items = await get_or_load_cabinet_scope(
            self._redis,
            clean_user_id,
            clean_scope,
            lambda: self._pg_list_by_scope(
                user_id=clean_user_id,
                scope=clean_scope,
                limit=fetch_limit,
            ),
        )
        return items[:safe_limit]

    def _acquire_readonly(self, user_id: str) -> Any:
        if hasattr(self._db, "acquire_readonly"):
            return self._db.acquire_readonly(tenant_key=user_id)
        return self._db.acquire()

    def _acquire_for_tenant(self, user_id: str) -> Any:
        if hasattr(self._db, "acquire_for_tenant"):
            return self._db.acquire_for_tenant(user_id, readonly=False)
        return self._db.acquire()

    async def _pg_list_by_scope(
        self,
        *,
        user_id: str,
        scope: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        where_in_cabinet = ""
        if scope == "in_cabinet":
            where_in_cabinet = "AND in_cabinet = TRUE"
        elif scope == "researched_not_recorded":
            where_in_cabinet = "AND in_cabinet = FALSE"
        sql = f"""
            SELECT product_id, brand, product_name, spec, category, usage_status,
                   in_cabinet, efficacy_tags_json, core_ingredients_json,
                   commercial_img, user_photo, payload_json, updated_at
            FROM backend.skincare_cabinet_products
            WHERE user_id = $1::uuid
              AND deleted = FALSE
              {where_in_cabinet}
            ORDER BY updated_at DESC, created_at DESC
            LIMIT $2
        """
        try:
            async with self._acquire_readonly(user_id) as conn:
                rows = await conn.fetch(sql, user_id, limit)
            return [item for item in (_row_to_product(row) for row in rows) if item]
        except Exception as exc:
            logger.warning("PG skincare_cabinet list failed: {}", exc)
            raise CabinetQueryError("skincare cabinet query failed") from exc

    async def _pg_find_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        sql = """
            SELECT product_id, brand, product_name, spec, category, usage_status,
                   in_cabinet, efficacy_tags_json, core_ingredients_json,
                   commercial_img, user_photo, payload_json, updated_at
            FROM backend.skincare_cabinet_products
            WHERE user_id = $1::uuid
              AND deleted = FALSE
              AND (LOWER(brand) = LOWER($2) OR LOWER(brand) LIKE '%' || LOWER($2) || '%' OR LOWER($2) LIKE '%' || LOWER(brand) || '%')
              AND (LOWER(product_name) = LOWER($3) OR LOWER(product_name) LIKE '%' || LOWER($3) || '%' OR LOWER($3) LIKE '%' || LOWER(product_name) || '%')
            ORDER BY updated_at DESC, created_at DESC
            LIMIT 1
        """
        try:
            async with self._acquire_readonly(user_id) as conn:
                row = await conn.fetchrow(sql, user_id, brand, product_name)
            return _row_to_product(row)
        except Exception as exc:
            logger.warning("PG skincare_cabinet find_by_name failed: {}", exc)
            raise CabinetQueryError("skincare cabinet query failed") from exc

    async def _pg_get(self, *, product_id: str, user_id: str) -> dict[str, Any] | None:
        sql = """
            SELECT product_id, brand, product_name, spec, category, usage_status,
                   in_cabinet, efficacy_tags_json, core_ingredients_json,
                   commercial_img, user_photo, payload_json, updated_at
            FROM backend.skincare_cabinet_products
            WHERE product_id = $1
              AND user_id = $2::uuid
              AND deleted = FALSE
            LIMIT 1
        """
        try:
            async with self._acquire_readonly(user_id) as conn:
                row = await conn.fetchrow(sql, product_id, user_id)
            return _row_to_product(row)
        except Exception as exc:
            logger.warning("PG skincare_cabinet get failed: {}", exc)
            raise CabinetQueryError("skincare cabinet query failed") from exc

    async def _pg_mark_in_cabinet(
        self,
        *,
        product_id: str,
        user_id: str,
        usage_status: str,
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE backend.skincare_cabinet_products
            SET in_cabinet = TRUE,
                usage_status = COALESCE(NULLIF($3, ''), usage_status),
                usage_status_source = 'user_confirmed',
                updated_at = NOW(),
                version = version + 1
            WHERE product_id = $1
              AND user_id = $2::uuid
              AND deleted = FALSE
            RETURNING product_id, brand, product_name, spec, category, usage_status,
                      in_cabinet, efficacy_tags_json, core_ingredients_json,
                      commercial_img, user_photo, payload_json, updated_at
        """
        try:
            async with self._acquire_for_tenant(user_id) as conn:
                row = await conn.fetchrow(sql, product_id, user_id, usage_status)
            return _row_to_product(row)
        except Exception as exc:
            logger.warning("PG skincare_cabinet mark_in_cabinet failed: {}", exc)
            raise CabinetQueryError("skincare cabinet query failed") from exc

    async def _pg_delete_product(
        self, *, user_id: str, product_id: str
    ) -> bool:
        sql = """
            UPDATE backend.skincare_cabinet_products
            SET deleted = TRUE,
                updated_at = NOW()
            WHERE product_id = $1
              AND user_id = $2::uuid
              AND deleted = FALSE
            RETURNING product_id
        """
        try:
            async with self._acquire_for_tenant(user_id) as conn:
                row = await conn.fetchrow(sql, product_id, user_id)
            return row is not None
        except Exception as exc:
            logger.warning("PG skincare_cabinet delete_product failed: {}", exc)
            raise CabinetQueryError("skincare cabinet delete failed") from exc

    async def _pg_replace_product(
        self,
        *,
        user_id: str,
        old_product_id: str,
        brand: str,
        product_name: str,
        spec: str,
        category: str,
        core_efficacy: list[str],
        core_ingredients: list[str],
        risk_ingredients: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        new_product_id = f"prod_{new_uuid7_hex()}"
        delete_sql = """
            UPDATE backend.skincare_cabinet_products
            SET deleted = TRUE,
                updated_at = NOW()
            WHERE product_id = $1
              AND user_id = $2::uuid
              AND deleted = FALSE
            RETURNING product_id
        """
        insert_sql = """
            INSERT INTO backend.skincare_cabinet_products (
                product_id, user_id, brand, product_name, spec, category,
                usage_status, usage_status_source, identity_status, in_cabinet,
                efficacy_tags_json, core_ingredients_json, commercial_img,
                user_photo, payload_json, updated_at
            )
            VALUES (
                $1, $2::uuid, $3, $4, $5, $6,
                'using', 'user_confirmed', 'confirmed', TRUE,
                $7::jsonb, $8::jsonb, '', '', $9::jsonb, NOW()
            )
            RETURNING product_id, brand, product_name, spec, category, usage_status,
                      in_cabinet, efficacy_tags_json, core_ingredients_json,
                      commercial_img, user_photo, payload_json, updated_at
        """
        payload_json = json.dumps(
            {
                "risk_ingredients": risk_ingredients,
                "replaced_product_id": old_product_id,
            },
            ensure_ascii=False,
        )
        try:
            async with self._acquire_for_tenant(user_id) as conn:
                async with conn.transaction():
                    deleted = await conn.fetchrow(delete_sql, old_product_id, user_id)
                    if deleted is None:
                        return None
                    inserted = await conn.fetchrow(
                        insert_sql,
                        new_product_id,
                        user_id,
                        brand,
                        product_name,
                        spec,
                        category or "护肤品",
                        json.dumps(core_efficacy, ensure_ascii=False),
                        json.dumps(core_ingredients, ensure_ascii=False),
                        payload_json,
                    )
            return _row_to_product(inserted)
        except Exception as exc:
            logger.warning("PG skincare_cabinet replace_product failed: {}", exc)
            raise CabinetQueryError("skincare cabinet replace failed") from exc

    async def _pg_save_researched_product(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
        usage_status: str,
        image_url: str,
        category: str,
        core_efficacy: list[Any],
        core_ingredients: list[Any],
        risk_ingredients: Any,
        commercial_image: str,
        expiration_date: str | None,
        storage_conditions: str,
        specifications: str,
        creator: str,
    ) -> str:
        existing = await self._pg_find_by_name(
            user_id=user_id, brand=brand, product_name=product_name
        )
        product_id = (
            str(existing["id"])
            if existing and existing.get("id")
            else f"prod_{new_uuid7_hex()}"
        )
        extra_payload = {
            "risk_ingredients": _list(risk_ingredients),
            "expiration_date": expiration_date or "",
            "storage_conditions": storage_conditions or "",
            "source_status": "imported",
            "creator": creator,
        }
        sql = """
            INSERT INTO backend.skincare_cabinet_products (
                product_id, user_id, brand, product_name, spec, category,
                usage_status, usage_status_source, identity_status, in_cabinet,
                efficacy_tags_json, core_ingredients_json, commercial_img,
                user_photo, payload_json, updated_at
            )
            VALUES (
                $1, $2::uuid, $3, $4, $5, $6,
                $7, 'user_confirmed', 'confirmed', TRUE,
                $8::jsonb, $9::jsonb, $10,
                $11, $12::jsonb, NOW()
            )
            ON CONFLICT (product_id) DO UPDATE SET
                brand = EXCLUDED.brand,
                product_name = EXCLUDED.product_name,
                spec = COALESCE(NULLIF(EXCLUDED.spec, ''), backend.skincare_cabinet_products.spec),
                category = COALESCE(NULLIF(EXCLUDED.category, ''), backend.skincare_cabinet_products.category),
                usage_status = EXCLUDED.usage_status,
                in_cabinet = TRUE,
                efficacy_tags_json = CASE
                    WHEN jsonb_array_length(EXCLUDED.efficacy_tags_json) > 0 THEN EXCLUDED.efficacy_tags_json
                    ELSE backend.skincare_cabinet_products.efficacy_tags_json
                END,
                core_ingredients_json = CASE
                    WHEN jsonb_array_length(EXCLUDED.core_ingredients_json) > 0 THEN EXCLUDED.core_ingredients_json
                    ELSE backend.skincare_cabinet_products.core_ingredients_json
                END,
                commercial_img = COALESCE(NULLIF(EXCLUDED.commercial_img, ''), backend.skincare_cabinet_products.commercial_img),
                user_photo = COALESCE(NULLIF(EXCLUDED.user_photo, ''), backend.skincare_cabinet_products.user_photo),
                payload_json = backend.skincare_cabinet_products.payload_json || EXCLUDED.payload_json,
                updated_at = NOW(),
                deleted = FALSE
            RETURNING product_id
        """
        try:
            async with self._db.acquire() as conn:
                row = await conn.fetchrow(
                    sql,
                    product_id,
                    user_id,
                    brand,
                    product_name,
                    specifications or "",
                    category or "护肤品",
                    usage_status,
                    json.dumps(core_efficacy, ensure_ascii=False),
                    json.dumps(core_ingredients, ensure_ascii=False),
                    commercial_image or "",
                    image_url or "",
                    json.dumps(extra_payload, ensure_ascii=False),
                )
            return str(row["product_id"]) if row else ""
        except Exception as exc:
            logger.warning(
                "PG skincare_cabinet save_researched_product failed: {}", exc
            )
            return ""


def _row_to_product(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    payload = parse_json_dict(row.get("payload_json"))
    updated_at = row.get("updated_at")
    updated_str = (
        updated_at.isoformat()
        if hasattr(updated_at, "isoformat")
        else str(updated_at or "")
    )
    return {
        "id": str(row.get("product_id") or ""),
        "product_id": str(row.get("product_id") or ""),
        "brand": str(row.get("brand") or ""),
        "product_name": str(row.get("product_name") or ""),
        "spec": str(row.get("spec") or ""),
        "category": str(row.get("category") or ""),
        "usage_status": str(row.get("usage_status") or "using"),
        "in_cabinet": 1 if bool(row.get("in_cabinet")) else 0,
        "core_efficacy": parse_json_list(row.get("efficacy_tags_json")),
        "core_ingredients": parse_json_list(row.get("core_ingredients_json")),
        "risk_ingredients": parse_json_list(payload.get("risk_ingredients")),
        "commercial_image": str(row.get("commercial_img") or ""),
        "user_photo": str(row.get("user_photo") or ""),
        "update_time": updated_str,
        "updated_at": updated_str,
    }


def _normalize_usage_status(value: str | None) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"using", "unopened", "finished"}:
        return text
    return None


def _normalize_scope(value: str) -> str:
    text = str(value or "").strip()
    if text in {"in_cabinet", "researched_not_recorded", "all_researched"}:
        return text
    return "in_cabinet"


def _required_text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} is required")
    return text


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
