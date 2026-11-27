"""Mojing 上下文装配与单轮注意力提示(Attention Provider)模块。"""

from Mojing.context.async_outcomes import AsyncOutcomeAttentionDispatcher
from Mojing.context.providers import (
    AuthorizedLocationContextProvider,
    CurrentTimeContextProvider,
    DeepReportGateAttentionProvider,
    DeepReportOutcomeAttentionProvider,
    DocumentContextProvider,
    DocumentContextSpec,
    ImageAnalysisCompletionAttentionProvider,
    ImageAnalysisFailureAttentionProvider,
    ImageUploadAttentionProvider,
    LONG_TEXT_UPLOAD_HINT_CHARS,
    LONG_TEXT_UPLOAD_HINT_TOKENS,
    LongTextUploadAttentionProvider,
    SkincareCabinetContextProvider,
    SkinDiaryCompletionAttentionProvider,
    SelfieAgeAttentionProvider,
    WeatherContextProvider,
    main_agent_document_specs,
)
from Mojing.context.runtime_tasks import (
    ObligationRuntimeTaskAttentionProvider,
    SkincareCabinetResearchRuntimeTaskAttentionProvider,
    SkinDiaryHandoffRuntimeTaskAttentionProvider,
)

__all__ = [
    "AuthorizedLocationContextProvider",
    "AsyncOutcomeAttentionDispatcher",
    "CurrentTimeContextProvider",
    "DeepReportGateAttentionProvider",
    "DeepReportOutcomeAttentionProvider",
    "DocumentContextProvider",
    "DocumentContextSpec",
    "ImageAnalysisCompletionAttentionProvider",
    "ImageAnalysisFailureAttentionProvider",
    "ImageUploadAttentionProvider",
    "LONG_TEXT_UPLOAD_HINT_CHARS",
    "LONG_TEXT_UPLOAD_HINT_TOKENS",
    "LongTextUploadAttentionProvider",
    "ObligationRuntimeTaskAttentionProvider",
    "SkincareCabinetContextProvider",
    "SkinDiaryCompletionAttentionProvider",
    "SkincareCabinetResearchRuntimeTaskAttentionProvider",
    "SkinDiaryHandoffRuntimeTaskAttentionProvider",
    "SelfieAgeAttentionProvider",
    "WeatherContextProvider",
    "main_agent_document_specs",
]
