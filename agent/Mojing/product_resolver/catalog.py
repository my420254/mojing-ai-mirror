from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Product:
    id: str
    brand: str
    name: str
    aliases: tuple[str, ...] = field(default_factory=tuple)

    @property
    def official(self) -> str:
        return f"{self.brand}{self.name}"

    def surfaces(self) -> list[str]:
        """生成用户提及该商品时可能用到的所有别名、简称与标准化检索文本集合。"""
        out = [
            self.official,
            self.name,
            *self.aliases,
            *(f"{self.brand}{a}" for a in self.aliases),
        ]
        seen, uniq = set(), []
        for s in out:
            if s and s not in seen:
                seen.add(s)
                uniq.append(s)
        return uniq

    def rerank_doc(self) -> str:
        alias = "、".join(self.aliases)
        return f"{self.brand} {self.name}" + (f"（俗称：{alias}）" if alias else "")


def load_catalog(path: str | Path) -> list[Product]:
    items: list[Product] = []
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            items.append(
                Product(d["id"], d["brand"], d["name"], tuple(d.get("aliases") or ()))
            )
    return items
