from __future__ import annotations

from enum import StrEnum


class MojingTaskStream(StrEnum):
    POSTPROCESS = "postprocess"
    OBLIGATION_EXTRACT = "obligation_extract"
    IMAGE_ANALYSIS = "image_analysis"
    CABINET_PRODUCT = "cabinet_product"
    SKIN_DIARY = "skin_diary"
    DEEP_RESEARCH = "deep_research"
    MEMORY_EXTRACT = "memory_extract"
    BACKGROUND = "background"
