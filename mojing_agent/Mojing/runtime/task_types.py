from __future__ import annotations

from enum import StrEnum


class MojingTaskType(StrEnum):
    SKIN_PROFILE_SYNC = "skin_profile_sync"
    IMAGE_ANALYSIS = "image_analysis"
    CABINET_PRODUCT_RESEARCH = "cabinet_product_research"
    CABINET_PRODUCT_RECORD = "cabinet_product_record"
    SKIN_DIARY_GENERATION = "skin_diary_generation"
    DEEP_RESEARCH = "deep_research"
    MEMORY_EXTRACT = "memory_extract"
