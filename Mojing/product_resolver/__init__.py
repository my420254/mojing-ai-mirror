"""Product-name alignment: map a user's colloquial / pronoun reference to a catalog product.

Pipeline: (optional) query rewrite -> BM25 + dense recall -> RRF fusion -> (optional) rerank -> abstain gate.
Ingredient / safety facts are intentionally NOT handled here; they must come from the structured service.
"""
from Mojing.product_resolver.resolver import ProductResolver, ResolveResult, ResolverConfig, Candidate
from Mojing.product_resolver.catalog import Product, load_catalog

__all__ = ["ProductResolver", "ResolveResult", "ResolverConfig", "Candidate", "Product", "load_catalog"]
