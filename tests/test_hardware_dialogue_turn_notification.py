from __future__ import annotations

import unittest
from types import SimpleNamespace

from Mojing.api.turn_runner import _publish_hardware_dialogue_changed


class FakeHardwarePublisher:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, str]] = []

    def publish_changed(self, **fields: str) -> None:
        self.calls.append(fields)
        if self.error is not None:
            raise self.error


class HardwareDialogueTurnNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_publishes_committed_device_turn(self) -> None:
        publisher = FakeHardwarePublisher()
        container = SimpleNamespace(hardware_dialogue_mq_publisher=publisher)

        await _publish_hardware_dialogue_changed(
            container,
            user_id="user-1",
            session_id="main:device-1",
            device_id="device-1",
            device_code="MJ-1",
            message_id="message-1",
            ingress_id="ingress-1",
        )

        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(publisher.calls[0]["trace_id"], "ingress-1")
        self.assertEqual(publisher.calls[0]["session_id"], "main:device-1")

    async def test_notification_failure_does_not_fail_committed_turn(self) -> None:
        publisher = FakeHardwarePublisher(RuntimeError("kafka unavailable"))
        container = SimpleNamespace(hardware_dialogue_mq_publisher=publisher)

        await _publish_hardware_dialogue_changed(
            container,
            user_id="user-1",
            session_id="main:device-1",
            ingress_id="ingress-1",
        )

        self.assertEqual(len(publisher.calls), 1)


if __name__ == "__main__":
    unittest.main()
