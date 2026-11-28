"""Unit tests for the <18 minor consent gate in readiness checks."""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock

from Mojing.harness.readiness.image_analysis import (
    ImageAnalysisReadiness,
    MINOR_CONSENT_REQUIRED_MSG,
    is_minor_unauthorized,
)
from Mojing.harness.readiness.deep_report import DeepReportReadiness


def test_is_minor_unauthorized_detection():
    # Minor without consent
    unauthorized_md = (
        "# User Profile\n"
        "- **年龄**：16岁\n"
        "- **特殊生理/年龄阶段**：minor_adolescent_16yo（未满18周岁未成年人：`True`；监护人授权同意：`False`）\n"
    )
    assert is_minor_unauthorized(unauthorized_md) is True

    # Minor with guardian consent
    authorized_md = (
        "# User Profile\n"
        "- **年龄**：16岁\n"
        "- **特殊生理/年龄阶段**：minor_adolescent_16yo（未满18周岁未成年人：`True`；监护人授权同意：`True`）\n"
    )
    assert is_minor_unauthorized(authorized_md) is False

    # Adult
    adult_md = (
        "# User Profile\n"
        "- **年龄**：25岁\n"
        "- **特殊生理/年龄阶段**：normal_adult（未满18周岁未成年人：`False`；监护人授权同意：`True`）\n"
    )
    assert is_minor_unauthorized(adult_md) is False


@pytest.mark.asyncio
async def test_image_analysis_readiness_blocks_unauthorized_minor():
    doc_repo = AsyncMock()
    doc_repo.get.return_value = (
        "## Basic Identity\n- 未满18周岁未成年人：True\n- 监护人授权同意：False\n"
    )
    readiness = ImageAnalysisReadiness(document_repo=doc_repo)
    decision = await readiness.check_analyze_image_submission("u-minor-1")
    assert decision.allowed is False
    assert decision.reason == "minor_consent_required"
    assert decision.message_focus == MINOR_CONSENT_REQUIRED_MSG


@pytest.mark.asyncio
async def test_deep_report_readiness_blocks_unauthorized_minor():
    doc_repo = AsyncMock()
    doc_repo.get.return_value = (
        "## Basic Identity\n- 未满18周岁未成年人：True\n- 监护人授权同意：False\n"
    )
    readiness = DeepReportReadiness(document_repo=doc_repo)
    decision = await readiness.check_deep_research_generation("u-minor-1")
    assert decision.allowed is False
    assert decision.reason == "minor_consent_required"
    assert decision.message_focus == MINOR_CONSENT_REQUIRED_MSG
