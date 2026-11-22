"""主动消息触达（Proactive Delivery）及其网关回调依赖装配。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.config import (
    make_backend_agent_message_base_url,
    make_backend_agent_message_enabled,
    make_backend_agent_message_max_attempts,
    make_backend_agent_message_timeout_s,
    make_backend_agent_projection_token,
)
from Mojing.delivery import ActivationDeliveryService
from Mojing.delivery.backend import BackendAgentMessageClient


@dataclass(slots=True)
class DeliveryBundle:
    activation_service: ActivationDeliveryService
    backend_client: BackendAgentMessageClient
    projection_enabled: bool


async def build_delivery(*, session_repo: Any) -> DeliveryBundle:
    backend_client = BackendAgentMessageClient(
        base_url=make_backend_agent_message_base_url(),
        token=make_backend_agent_projection_token(),
        timeout_s=make_backend_agent_message_timeout_s(),
    )
    requested = make_backend_agent_message_enabled()
    projection_enabled = requested and backend_client.enabled
    if requested and not projection_enabled:
        logger.warning(
            "Backend proactive message projection requested but URL/token configuration is incomplete"
        )

    activation_service = ActivationDeliveryService(
        session_repo=session_repo,
        backend_client=backend_client,
        projection_enabled=projection_enabled,
        max_attempts=make_backend_agent_message_max_attempts(),
    )
    return DeliveryBundle(
        activation_service=activation_service,
        backend_client=backend_client,
        projection_enabled=projection_enabled,
    )


__all__ = ["DeliveryBundle", "build_delivery"]
