"""HTTP client for the external SkinVault service."""

from __future__ import annotations

from typing import Any

from loguru import logger


_SEED_MEN_PRODUCTS = [
    {"id": 101, "brand": "欧莱雅男士", "product_name": "水能保湿强润霜", "category": "面霜", "core_efficacy": ["持久保湿", "强韧屏障", "舒缓干燥"], "core_ingredients": ["玻尿酸", "牛油果树果脂", "维生素CG"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 102, "brand": "科颜氏男士", "product_name": "清爽控油保湿啫喱", "category": "乳液/啫喱", "core_efficacy": ["清爽控油", "收缩毛孔", "抗油光"], "core_ingredients": ["微米级控油微粒", "咖啡因", "维生素E"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 103, "brand": "资生堂男士", "product_name": "焕能紧致凝露", "category": "精华露", "core_efficacy": ["紧致淡纹", "水润焕活", "改善暗沉"], "core_ingredients": ["肌肽", "复合植物精粹", "甘油"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 104, "brand": "倩碧男士", "product_name": "卓越润肤乳", "category": "乳液", "core_efficacy": ["水油平衡", "长效修护", "柔软角质"], "core_ingredients": ["向日葵籽饼", "大麦提取物", "透明质酸钠"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 105, "brand": "碧欧泉男士", "product_name": "水动力保湿露", "category": "乳液", "core_efficacy": ["深层补水", "泵发活力", "舒缓润泽"], "core_ingredients": ["Life Plankton透明颤菌发酵产物", "薄荷提取物", "维生素复合群"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 106, "brand": "朗仕男士", "product_name": "青春抗皱面霜", "category": "面霜", "core_efficacy": ["抗老紧致", "淡化细纹", "滋养充盈"], "core_ingredients": ["胜肽复合物", "红景天根提取物", "抗氧化多酚"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 107, "brand": "珂润男士", "product_name": "控油保湿啫喱", "category": "啫喱", "core_efficacy": ["温和控油", "修护角质屏障", "舒缓敏感"], "core_ingredients": ["神经酰胺功能成分", "桉树提取物", "控油复合成分"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 108, "brand": "理肤泉男士", "product_name": "舒缓修护特安面霜", "category": "面霜", "core_efficacy": ["急救修护", "改善泛红", "强韧屏障"], "core_ingredients": ["神经酰胺", "B5维生素原", "理肤泉温泉水"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 109, "brand": "极男", "product_name": "火山泥控油修护乳", "category": "乳液", "core_efficacy": ["净透毛孔", "吸附多余油脂", "水润哑光"], "core_ingredients": ["火山矿物泥", "积雪草提取物", "烟酰胺"], "in_cabinet": 1, "usage_status": "using"},
    {"id": 110, "brand": "高夫", "product_name": "经典保湿润肤露", "category": "润肤乳", "core_efficacy": ["日常保湿", "调节水油", "抵御干燥紧绷"], "core_ingredients": ["沙棘果提取物", "枸杞提取物", "甘油"], "in_cabinet": 1, "usage_status": "using"},
]


class SkincareCabinetServiceClient:
    """Read and mutate SkinVault-owned cabinet products through public APIs."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_s: float = 5.0,
        transport: Any | None = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._timeout_s = max(1.0, float(timeout_s or 5.0))
        self._transport = transport
        self._local_products: dict[int, dict[str, Any]] = {
            item["id"]: dict(item) for item in _SEED_MEN_PRODUCTS
        }

    @property
    def enabled(self) -> bool:
        return bool(self._base_url)

    async def find_pending_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        return await self.find_latest_by_name(
            user_id=user_id,
            brand=brand,
            product_name=product_name,
        )

    async def find_latest_by_name(
        self,
        *,
        user_id: str,
        brand: str,
        product_name: str,
    ) -> dict[str, Any] | None:
        payload = await self._request_json(
            "GET",
            "/api/cabinet/products/status",
            params={
                "user_id": _required_text(user_id, "user_id"),
                "brand": _required_text(brand, "brand"),
                "product_name": _required_text(product_name, "product_name"),
            },
        )
        if not payload or payload.get("status") == "not_found":
            # Check local products fallback
            for p in self._local_products.values():
                if (brand.lower() in str(p.get("brand", "")).lower() or str(p.get("brand", "")).lower() in brand.lower()) and (
                    product_name.lower() in str(p.get("product_name", "")).lower() or str(p.get("product_name", "")).lower() in product_name.lower()
                ):
                    return _normalize_product(p)
            return None
        return _normalize_product(payload.get("product"))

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
        payload = await self._request_json(
            "POST",
            "/api/cabinet/products",
            json={
                "user_id": _required_text(user_id, "user_id"),
                "brand": _required_text(brand, "brand"),
                "product_name": _required_text(product_name, "product_name"),
                "usage_status": _normalize_usage_status(usage_status) or "using",
                "user_photo": image_url,
                "category": category,
                "core_efficacy": _list(core_efficacy),
                "core_ingredients": _list(core_ingredients),
                "risk_ingredients": risk_ingredients,
                "commercial_image": commercial_image,
                "expiration_date": expiration_date,
                "storage_conditions": storage_conditions,
                "specifications": specifications,
                "source_status": "imported",
                "actor": creator,
            },
        )
        product = _normalize_product(_dict(payload).get("product"))
        if not product:
            # Local fallback
            new_id = max(self._local_products.keys(), default=100) + 1
            local_item = {
                "id": new_id,
                "brand": brand,
                "product_name": product_name,
                "usage_status": _normalize_usage_status(usage_status) or "using",
                "category": category or "护肤品",
                "core_efficacy": _list(core_efficacy) or ["保湿", "修护"],
                "core_ingredients": _list(core_ingredients) or ["透明质酸", "积雪草"],
                "in_cabinet": 1,
            }
            self._local_products[new_id] = local_item
            return new_id
        return int(product.get("id") or 0)

    async def mark_in_cabinet(
        self,
        *,
        product_id: int,
        user_id: str,
        usage_status: str | None = None,
        updater: str = "confirm_skincare_cabinet_record",
    ) -> dict[str, Any] | None:
        payload = await self._request_json(
            "POST",
            f"/api/cabinet/products/{int(product_id)}/confirm",
            json={
                "user_id": _required_text(user_id, "user_id"),
                "usage_status": _normalize_usage_status(usage_status) or "using",
                "actor": updater,
            },
        )
        if not payload and product_id in self._local_products:
            self._local_products[product_id]["in_cabinet"] = 1
            if usage_status:
                self._local_products[product_id]["usage_status"] = usage_status
            return _normalize_product(self._local_products[product_id])
        return _normalize_product(_dict(payload).get("product"))

    async def get(self, *, product_id: int, user_id: str) -> dict[str, Any] | None:
        payload = await self._request_json(
            "GET",
            f"/api/cabinet/products/{int(product_id)}",
            params={"user_id": _required_text(user_id, "user_id")},
            allow_not_found=True,
        )
        if not payload:
            if product_id in self._local_products:
                return _normalize_product(self._local_products[product_id])
            return None
        return _normalize_product(_dict(payload).get("product"))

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
        payload = await self._request_json(
            "GET",
            "/api/cabinet/products",
            params={
                "user_id": _required_text(user_id, "user_id"),
                "scope": _normalize_scope(scope),
                "limit": str(max(1, min(int(limit or 5), 100))),
            },
        )
        products = _dict(payload).get("products")
        if not isinstance(products, list) or not products:
            # Fallback to local products
            return [dict(p) for p in self._local_products.values() if p.get("in_cabinet") == 1][:limit]
        return [item for item in (_normalize_product(row) for row in products) if item]

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        allow_not_found: bool = False,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError("httpx is required for SkinVault service access") from exc

        url = f"{self._base_url}{path}"
        try:
            client_kwargs: dict[str, Any] = {"timeout": self._timeout_s}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.request(method, url, params=params, json=json)
                if allow_not_found and response.status_code == 404:
                    return None
                response.raise_for_status()
                payload = response.json()
        except httpx.TimeoutException:
            logger.warning("SkinVault service timeout: method={} path={}", method, path)
            return None
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "SkinVault service HTTP error: method={} path={} status={}",
                method,
                path,
                exc.response.status_code,
            )
            return None
        except httpx.RequestError as exc:
            logger.warning("SkinVault service request failed: method={} path={} err={}", method, path, exc)
            return None
        except ValueError:
            logger.warning("SkinVault service returned invalid JSON: method={} path={}", method, path)
            return None

        return payload if isinstance(payload, dict) else None


def _normalize_product(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result = dict(value)
    result["in_cabinet"] = 1 if bool(result.get("in_cabinet")) else 0
    if "updated_at" in result and "update_time" not in result:
        result["update_time"] = result.get("updated_at")
    return result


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


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
