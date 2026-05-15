"""Mojing context and attention providers."""

from Mojing.context.providers import (
    CurrentTimeContextProvider,
    DeepReportGateAttentionProvider,
    DocumentContextProvider,
    DocumentContextSpec,
    EvidenceAttentionProvider,
    ImageUploadAttentionProvider,
    SelfieAgeContextProvider,
    TopicAttentionProvider,
    main_agent_document_specs,
)

__all__ = [
    "CurrentTimeContextProvider",
    "DeepReportGateAttentionProvider",
    "DocumentContextProvider",
    "DocumentContextSpec",
    "EvidenceAttentionProvider",
    "ImageUploadAttentionProvider",
    "SelfieAgeContextProvider",
    "TopicAttentionProvider",
    "main_agent_document_specs",
]
