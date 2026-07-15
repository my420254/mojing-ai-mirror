"""Mojing context and attention providers."""

from Mojing.context.async_outcomes import AsyncOutcomeAttentionDispatcher
from Mojing.context.device import DeviceCapturedPhotoAttentionProvider
from Mojing.context.providers import (
    CurrentTimeContextProvider,
    DeepReportGateAttentionProvider,
    DeepReportOutcomeAttentionProvider,
    DocumentContextProvider,
    DocumentContextSpec,
    EvidenceAttentionProvider,
    ImageAnalysisCompletionAttentionProvider,
    ImageAnalysisFailureAttentionProvider,
    ImageUploadAttentionProvider,
    SkinDiaryCompletionAttentionProvider,
    SelfieAgeAttentionProvider,
    main_agent_document_specs,
)
from Mojing.context.runtime_tasks import (
    ObligationRuntimeTaskAttentionProvider,
    SkincareCabinetResearchRuntimeTaskAttentionProvider,
    SkinDiaryHandoffRuntimeTaskAttentionProvider,
)

__all__ = [
    "AsyncOutcomeAttentionDispatcher",
    "CurrentTimeContextProvider",
    "DeepReportGateAttentionProvider",
    "DeepReportOutcomeAttentionProvider",
    "DeviceCapturedPhotoAttentionProvider",
    "DocumentContextProvider",
    "DocumentContextSpec",
    "EvidenceAttentionProvider",
    "ImageAnalysisCompletionAttentionProvider",
    "ImageAnalysisFailureAttentionProvider",
    "ImageUploadAttentionProvider",
    "ObligationRuntimeTaskAttentionProvider",
    "SkinDiaryCompletionAttentionProvider",
    "SkincareCabinetResearchRuntimeTaskAttentionProvider",
    "SkinDiaryHandoffRuntimeTaskAttentionProvider",
    "SelfieAgeAttentionProvider",
    "main_agent_document_specs",
]
