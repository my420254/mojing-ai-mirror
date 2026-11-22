"""护肤品名称实体对齐子包：将用户的口语缩写、别名或指代映射为目录中的标准产品。

处理流水线：（可选）查询改写 -> BM25 字面召回 + 稠密向量召回 -> RRF 倒数排名融合 -> （可选）重排 -> 拒识门控（Abstain Gate）。
成分详情与安全事实刻意不由本模块承担，必须由下游结构化商品服务提供。
"""
from Mojing.product_resolver.resolver import ProductResolver, ResolveResult, ResolverConfig, Candidate
from Mojing.product_resolver.catalog import Product, load_catalog

__all__ = ["ProductResolver", "ResolveResult", "ResolverConfig", "Candidate", "Product", "load_catalog"]
