"""Skincare cabinet repository boundary.

Skincare cabinet product research/records are tool-domain data. The Agent
backend should keep only orchestration state and messages; product content
belongs to the skincare cabinet service storage.
"""

from __future__ import annotations

from typing import Any

from Mojing.storage.database import Database


class SkincareCabinetRepository:
    """Compatibility boundary for externally-owned skincare cabinet content."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def find_pending_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        del user_id, brand, product_name
        return None

    async def find_latest_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        del user_id, brand, product_name
        return None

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
    ) -> int:
        del (
            user_id,
            brand,
            product_name,
            usage_status,
            image_url,
            category,
            core_efficacy,
            core_ingredients,
            risk_ingredients,
            commercial_image,
            expiration_date,
            storage_conditions,
            specifications,
            creator,
        )
        raise RuntimeError(
            "skincare cabinet products are owned by the external cabinet service storage"
        )

    async def mark_in_cabinet(
        self,
        *,
        product_id: int,
        user_id: str,
        usage_status: str | None = None,
        updater: str = "confirm_skincare_cabinet_record",
    ) -> dict[str, Any] | None:
        del product_id, user_id, usage_status, updater
        raise RuntimeError(
            "skincare cabinet products are owned by the external cabinet service storage"
        )

    async def get(self, *, product_id: int, user_id: str) -> dict[str, Any] | None:
        del product_id, user_id
        return None

    async def list_in_cabinet(
        self,
        *,
        user_id: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        return await self.list_by_cabinet_scope(user_id=user_id, scope="in_cabinet", limit=limit)

    async def list_by_cabinet_scope(
        self,
        *,
        user_id: str,
        scope: str = "in_cabinet",
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        del user_id, scope, limit
        return []
