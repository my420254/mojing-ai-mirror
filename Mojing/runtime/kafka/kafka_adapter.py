"""Mojing 业务异步消息队列(MQ)信封的 Kafka 生产者与状态消费者适配器。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from Mojing.infra.llm_obs import observe_kafka_consume_retry, observe_kafka_dlq
from Mojing.runtime.kafka.deep_research_contract import DeepResearchStatusConsumer
from Mojing.runtime.kafka.skin_analysis_contract import SkinAnalysisStatusConsumer
from Mojing.runtime.kafka.skin_diary_contract import SkinDiaryStatusConsumer
from Mojing.runtime.kafka.skincare_cabinet_contract import SkincareCabinetStatusConsumer

try:
    from confluent_kafka import Consumer, KafkaException, Producer
except ImportError:  # pragma: no cover - exercised through dependency checks.
    Consumer = None  # type: ignore[assignment]
    Producer = None  # type: ignore[assignment]

    class KafkaException(Exception):
        pass


@dataclass(frozen=True)
class AgentKafkaMqSettings:
    """强类型配置参数数据模型。

    配置管理: 封装环境参数与功能开关阈值，集中校验参数有效性防止配置错误引发灾难性事故。
    """

    driver: str
    bootstrap_servers: str
    topic: str
    consumer_group: str
    producer_client_id: str = "mojing-agent-producer"
    consumer_client_id: str = "mojing-agent-consumer"
    security_protocol: str = "SASL_SSL"
    sasl_mechanism: str = "SCRAM-SHA-256"
    username: str = ""
    password: str = ""
    ssl_ca_location: str = ""
    ssl_verify: bool = True
    request_timeout_s: float = 30.0
    poll_timeout_s: float = 1.0
    batch_max_messages: int = 8
    auto_offset_reset: str = "latest"
    enable_dlq: bool = True


@dataclass(frozen=True)
class ConsumeResult:
    """业务上下文与交互状态传递载体。

    数据规范: 统一跨层通信数据结构，明确字段边界与默认值，便于序列化与全链路排查追踪。
    """

    received: int
    handled: int
    committed: int
    rejected: int
    dlq_diverted: int = 0
    message_ids: tuple[str, ...] = ()
    rejected_message_ids: tuple[str, ...] = ()


class KafkaEnvelopePublisher:
    """长生命周期 JSON 业务消息信封 Kafka 生产者(支持同步底层非阻塞包装与批量冲刷)。"""

    def __init__(
        self,
        *,
        topic: str,
        producer_config: dict[str, Any],
        flush_timeout_s: float = 10.0,
        producer_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.topic = str(topic or "").strip()
        self.producer_config = dict(producer_config)
        self.flush_timeout_s = max(0.1, float(flush_timeout_s))
        self._producer_factory = producer_factory
        self._producer: Any | None = None
        if not self.topic:
            raise ValueError("Kafka topic is required")

    def start(self) -> None:
        if self._producer is not None:
            return
        if self._producer_factory is None:
            if Producer is None:
                raise RuntimeError(
                    "confluent-kafka is required when AGENT_MQ_DRIVER=kafka"
                )
            self._producer_factory = Producer
        self._producer = self._producer_factory(self.producer_config)

    def publish(
        self,
        envelope: dict[str, Any],
        *,
        topic: str | None = None,
        tag: str | None = None,
        key: str | None = None,
        extra_headers: dict[str, str] | None = None,
        flush: bool = True,
    ) -> dict[str, Any]:
        del tag
        if self._producer is None:
            raise RuntimeError("Kafka producer is not started")
        topic_text = str(topic or self.topic).strip()
        key_text = str(key or envelope.get("task_id") or "").strip()
        if not topic_text:
            raise ValueError("Kafka topic is required")
        if not key_text:
            raise ValueError("Kafka message key requires top-level task_id")

        delivered: dict[str, Any] = {}

        def _delivery_callback(error: Any, message: Any) -> None:
            delivered["error"] = error
            delivered["message"] = message

        all_headers = _headers(envelope)
        if extra_headers:
            all_headers.update({str(k): str(v) for k, v in extra_headers.items()})

        self._producer.produce(
            topic=topic_text,
            key=key_text.encode("utf-8"),
            value=json.dumps(
                envelope, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8"),
            headers=[
                (header_key, header_value.encode("utf-8"))
                for header_key, header_value in all_headers.items()
            ],
            callback=_delivery_callback,
        )
        if flush:
            remaining = self._producer.flush(self.flush_timeout_s)
            if remaining:
                raise TimeoutError(
                    f"Kafka produce timed out with {remaining} message(s) still queued"
                )
            if delivered.get("error") is not None:
                raise KafkaException(delivered["error"])
        else:
            # 增量流式分片：非阻塞触发回调，杜绝在 asyncio 事件循环中同步 flush 导致线程被动挂起
            self._producer.poll(0)

        message = delivered.get("message")
        return {
            "topic": topic_text,
            "key": key_text,
            "partition": _call_or_none(message, "partition"),
            "offset": _call_or_none(message, "offset"),
        }

    async def publish_async(
        self,
        envelope: dict[str, Any],
        *,
        topic: str | None = None,
        tag: str | None = None,
        key: str | None = None,
        extra_headers: dict[str, str] | None = None,
        flush: bool = True,
    ) -> dict[str, Any]:
        """异步线程池包装：防止同步阻塞的 ''confluent_kafka.flush()'' 卡死主 asyncio 事件循环。"""
        return await asyncio.to_thread(
            self.publish,
            envelope,
            topic=topic,
            tag=tag,
            key=key,
            extra_headers=extra_headers,
            flush=flush,
        )

    def shutdown(self) -> None:
        producer = self._producer
        self._producer = None
        if producer is not None:
            producer.flush(self.flush_timeout_s)


class KafkaStatusConsumerWorker:
    """面向 Agent ''RuntimeTask'' 状态回传更新的常驻 Kafka 状态消费者(含死信队列分流与手动提交位移)。"""

    def __init__(
        self,
        *,
        consumer: Any,
        status_consumer_repo: Any,
        status_handler: Any | None,
        topic: str,
        status_consumer: Any | None = None,
        poll_timeout_s: float = 1.0,
        batch_max_messages: int = 8,
        subscribe_on_start: bool = True,
        enable_dlq: bool = True,
        dlq_producer: Any | None = None,
    ) -> None:
        self.consumer = consumer
        self.status_consumer = status_consumer or SkinAnalysisStatusConsumer(
            status_consumer_repo, status_handler=status_handler
        )
        self.topic = str(topic or "").strip()
        self.poll_timeout_s = max(0.0, float(poll_timeout_s))
        self.batch_max_messages = max(1, int(batch_max_messages))
        self.subscribe_on_start = subscribe_on_start
        self.enable_dlq = bool(enable_dlq)
        self.dlq_producer = dlq_producer
        self._started = False
        self._running = False
        self._stopping = False
        self._closed = False

    def start(self) -> None:
        if self._started:
            return
        if self._closed:
            raise RuntimeError("Agent Kafka status consumer is already closed")
        try:
            if self.subscribe_on_start:
                self.consumer.subscribe([self.topic])
            if (
                self.enable_dlq
                and self.dlq_producer is not None
                and hasattr(self.dlq_producer, "start")
            ):
                self.dlq_producer.start()
        except Exception:
            self._close_clients()
            raise
        self._started = True

    async def poll_once(self) -> ConsumeResult:
        if not self._started:
            raise RuntimeError("Agent Kafka status consumer is not started")
        received = 0
        handled = 0
        committed = 0
        rejected = 0
        dlq_diverted = 0
        message_ids: list[str] = []
        rejected_message_ids: list[str] = []

        for _ in range(self.batch_max_messages):
            if self._stopping:
                break
            message = await _await_native_call(self.consumer.poll, self.poll_timeout_s)
            if message is None:
                break
            error = message.error() if hasattr(message, "error") else None
            if error is not None:
                raise KafkaException(error)

            received += 1
            message_id = ""
            try:
                message_id = _message_header(
                    message, "msg_id"
                ) or _decode_optional_bytes(message.key())
                if message_id:
                    message_ids.append(message_id)
                envelope = decode_message_value(message)
                try:
                    await self.status_consumer.handle_envelope(envelope)
                except Exception as first_exc:
                    if not _is_transient_consumer_error(first_exc):
                        raise
                    observe_kafka_consume_retry(self.topic)
                    logger.warning(
                        "Kafka status consumer transient failure, retrying once: topic={} message_id={} err={}",
                        self.topic,
                        message_id,
                        first_exc,
                    )
                    await asyncio.sleep(0.05)
                    await self.status_consumer.handle_envelope(envelope)
                handled += 1
                await _await_native_call(
                    self.consumer.commit, message=message, asynchronous=False
                )
                committed += 1
            except Exception as msg_exc:
                rejected += 1
                if message_id:
                    rejected_message_ids.append(message_id)
                logger.exception(
                    "Kafka status message rejected: topic={} message_id={}",
                    self.topic,
                    message_id,
                )
                if self.enable_dlq:
                    try:
                        raw_bytes = (
                            message.value() if hasattr(message, "value") else None
                        )
                        raw_payload: Any = None
                        if raw_bytes is not None:
                            try:
                                raw_payload = json.loads(raw_bytes.decode("utf-8"))
                            except Exception:
                                raw_payload = raw_bytes.decode(
                                    "utf-8", errors="replace"
                                )

                        msg_partition = (
                            message.partition() if hasattr(message, "partition") else 0
                        )
                        msg_offset = (
                            message.offset() if hasattr(message, "offset") else 0
                        )
                        raw_key = (
                            message.key().decode("utf-8", errors="replace")
                            if hasattr(message, "key") and message.key()
                            else ""
                        )

                        dlq_idemp_key = (
                            f"dlq:{message_id}"
                            if message_id
                            else (
                                f"dlq:{raw_key}"
                                if raw_key
                                else f"dlq:{self.topic}:{msg_partition}:{msg_offset}"
                            )
                        )
                        dlq_key = raw_key or message_id or dlq_idemp_key
                        dlq_task_id = (
                            _message_header(message, "task_id")
                            or f"task-dlq-{msg_partition}-{msg_offset}"
                        )
                        now_utc_iso = datetime.now(UTC).isoformat()

                        dlq_topic = f"{self.topic}.dlq"
                        dlq_payload = {
                            "event_type": "dead_letter",
                            "schema_version": "1.0",
                            "trace_id": _message_header(message, "trace_id")
                            or "trace-dlq",
                            "idempotency_key": dlq_idemp_key,
                            "producer": "mojing-agent-dlq",
                            "task_id": dlq_task_id,
                            "original_topic": self.topic,
                            "original_partition": msg_partition,
                            "original_offset": msg_offset,
                            "original_message_id": message_id,
                            "original_key": raw_key,
                            "original_payload": raw_payload,
                            "death_reason": str(msg_exc),
                            "death_timestamp": now_utc_iso,
                        }
                        reserved_death_headers = {
                            "x-original-topic",
                            "x-original-partition",
                            "x-original-offset",
                            "x-death-reason",
                            "x-death-timestamp",
                            "x-idempotency-key",
                        }
                        dlq_headers: dict[str, str] = {}
                        if hasattr(message, "headers") and message.headers():
                            for h_k, h_v in message.headers():
                                if h_k and str(h_k) not in reserved_death_headers:
                                    dlq_headers[str(h_k)] = _decode_optional_bytes(
                                        h_v, errors="replace"
                                    )
                        dlq_headers.update(
                            {
                                "x-original-topic": str(self.topic),
                                "x-original-partition": str(msg_partition),
                                "x-original-offset": str(msg_offset),
                                "x-death-reason": str(msg_exc),
                                "x-death-timestamp": now_utc_iso,
                                "x-idempotency-key": dlq_idemp_key,
                            }
                        )
                        if self.dlq_producer is None:
                            logger.error(
                                "Kafka poison pill could NOT be routed to DLQ because dlq_producer is not configured: topic={} msg_id={}",
                                self.topic,
                                message_id,
                            )
                            break
                        self.dlq_producer.publish(
                            dlq_payload,
                            topic=dlq_topic,
                            key=dlq_key,
                            extra_headers=dlq_headers,
                        )
                        observe_kafka_dlq(self.topic, source="status_consumer")
                        logger.warning(
                            "Kafka poison pill successfully routed to DLQ topic={}: msg_id={}",
                            dlq_topic,
                            message_id,
                        )
                        # 必须等待死信队列(DLQ)生产者可靠落盘确认后，再手动提交消费位移 Offset，防止丢消息
                        await _await_native_call(
                            self.consumer.commit, message=message, asynchronous=False
                        )
                        committed += 1
                        dlq_diverted += 1
                        continue
                    except Exception as dlq_err:
                        logger.exception(
                            "Failed to divert Kafka message to DLQ: {}", dlq_err
                        )
                break
        return ConsumeResult(
            received=received,
            handled=handled,
            committed=committed,
            rejected=rejected,
            dlq_diverted=dlq_diverted,
            message_ids=tuple(message_ids),
            rejected_message_ids=tuple(rejected_message_ids),
        )

    async def run_forever(self) -> None:
        if self._running:
            raise RuntimeError("Agent Kafka status consumer is already running")
        self.start()
        self._running = True
        logger.info("Kafka status consumer started: topic={}", self.topic)
        try:
            while not self._stopping:
                try:
                    await self.poll_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception(
                        "Kafka status consumer poll failed: topic={} err={}",
                        self.topic,
                        exc,
                    )
                    if not self._stopping:
                        await asyncio.sleep(max(self.poll_timeout_s, 0.2))
        finally:
            self._running = False
            logger.info("Kafka status consumer loop exited: topic={}", self.topic)

    def stop(self) -> None:
        self._stopping = True

    def shutdown(self) -> None:
        self.stop()
        if self._running:
            raise RuntimeError("Agent Kafka status consumer must exit before shutdown")
        if self._closed:
            return
        self._close_clients()
        logger.info("Kafka status consumer closed: topic={}", self.topic)

    def _close_clients(self) -> None:
        if self._closed:
            return
        try:
            self.consumer.close()
        except Exception:
            logger.exception("Kafka consumer close failed: topic={}", self.topic)
        producer = self.dlq_producer
        self.dlq_producer = None
        if producer is not None and hasattr(producer, "shutdown"):
            try:
                producer.shutdown()
            except Exception:
                logger.exception(
                    "Kafka DLQ producer close failed: topic={}", self.topic
                )
        self._closed = True
        self._started = False


async def _await_native_call(
    call: Callable[..., Any], /, *args: Any, **kwargs: Any
) -> Any:
    """防止外层协程取消(Cancellation)过早分离尚未执行完的底层 C 扩展原生 Kafka 调用。"""
    task = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def kafka_client_config(
    settings: AgentKafkaMqSettings, *, client_id: str, consumer: bool
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "bootstrap.servers": settings.bootstrap_servers,
        "client.id": client_id,
        "security.protocol": settings.security_protocol,
    }
    if settings.username.strip():
        config["sasl.username"] = settings.username.strip()
        config["sasl.password"] = settings.password
        config["sasl.mechanisms"] = settings.sasl_mechanism
    if settings.ssl_ca_location.strip():
        config["ssl.ca.location"] = settings.ssl_ca_location.strip()
    if not settings.ssl_verify:
        config["enable.ssl.certificate.verification"] = False
        config["ssl.endpoint.identification.algorithm"] = "none"
    if consumer:
        config.update(
            {
                "group.id": settings.consumer_group,
                "enable.auto.commit": False,
                "auto.offset.reset": settings.auto_offset_reset,
            }
        )
    else:
        config["request.timeout.ms"] = int(settings.request_timeout_s * 1000)
        config["enable.idempotence"] = False
    return config


def build_agent_kafka_publisher(
    settings: AgentKafkaMqSettings,
) -> KafkaEnvelopePublisher | None:
    driver = settings.driver.strip().lower()
    if driver in {"", "disabled", "none", "off", "false"}:
        return None
    if driver != "kafka":
        raise ValueError(f"unsupported AGENT_MQ_DRIVER: {settings.driver}")
    if not settings.bootstrap_servers.strip():
        raise ValueError(
            "AGENT_KAFKA_BOOTSTRAP_SERVERS is required when AGENT_MQ_DRIVER=kafka"
        )
    publisher = KafkaEnvelopePublisher(
        topic=settings.topic,
        producer_config=kafka_client_config(
            settings, client_id=settings.producer_client_id, consumer=False
        ),
        flush_timeout_s=settings.request_timeout_s,
    )
    return publisher


def build_agent_status_consumer(
    settings: AgentKafkaMqSettings,
    *,
    runtime_task_repo: Any,
    status_handler: Any | None = None,
    status_consumer_factory: Callable[[Any, Any | None], Any] | None = None,
    consumer_group_error: str = "AGENT_KAFKA_CONSUMER_GROUP is required when AGENT_MQ_DRIVER=kafka",
) -> KafkaStatusConsumerWorker | None:
    driver = settings.driver.strip().lower()
    if driver in {"", "disabled", "none", "off", "false"}:
        return None
    if driver != "kafka":
        raise ValueError(f"unsupported AGENT_MQ_DRIVER: {settings.driver}")
    if Consumer is None:
        raise RuntimeError("confluent-kafka is required when AGENT_MQ_DRIVER=kafka")
    if not settings.bootstrap_servers.strip():
        raise ValueError(
            "AGENT_KAFKA_BOOTSTRAP_SERVERS is required when AGENT_MQ_DRIVER=kafka"
        )
    if not settings.consumer_group.strip():
        raise ValueError(consumer_group_error)
    status_consumer = (
        status_consumer_factory(runtime_task_repo, status_handler)
        if status_consumer_factory is not None
        else None
    )
    dlq_producer = (
        build_agent_kafka_publisher(settings)
        if (settings.enable_dlq and Producer is not None)
        else None
    )
    return KafkaStatusConsumerWorker(
        consumer=Consumer(
            kafka_client_config(
                settings, client_id=settings.consumer_client_id, consumer=True
            )
        ),
        status_consumer_repo=runtime_task_repo,
        status_handler=status_handler if status_consumer is None else None,
        status_consumer=status_consumer,
        topic=settings.topic,
        poll_timeout_s=settings.poll_timeout_s,
        batch_max_messages=settings.batch_max_messages,
        enable_dlq=settings.enable_dlq,
        dlq_producer=dlq_producer,
    )


def build_agent_skin_analysis_status_consumer(
    settings: AgentKafkaMqSettings,
    *,
    runtime_task_repo: Any,
    status_handler: Any | None = None,
) -> KafkaStatusConsumerWorker | None:
    return build_agent_status_consumer(
        settings,
        runtime_task_repo=runtime_task_repo,
        status_handler=status_handler,
    )


def build_agent_skin_diary_status_consumer(
    settings: AgentKafkaMqSettings,
    *,
    runtime_task_repo: Any,
    status_handler: Any | None = None,
) -> KafkaStatusConsumerWorker | None:
    return build_agent_status_consumer(
        settings,
        runtime_task_repo=runtime_task_repo,
        status_handler=status_handler,
        status_consumer_factory=lambda repo, handler: SkinDiaryStatusConsumer(
            repo, status_handler=handler
        ),
        consumer_group_error="AGENT_SKIN_DIARY_KAFKA_CONSUMER_GROUP or AGENT_KAFKA_CONSUMER_GROUP is required",
    )


def build_agent_deep_research_status_consumer(
    settings: AgentKafkaMqSettings,
    *,
    runtime_task_repo: Any,
    status_handler: Any | None = None,
) -> KafkaStatusConsumerWorker | None:
    return build_agent_status_consumer(
        settings,
        runtime_task_repo=runtime_task_repo,
        status_handler=status_handler,
        status_consumer_factory=lambda repo, handler: DeepResearchStatusConsumer(
            repo, status_handler=handler
        ),
        consumer_group_error="AGENT_DEEP_RESEARCH_KAFKA_CONSUMER_GROUP or AGENT_KAFKA_CONSUMER_GROUP is required",
    )


def build_agent_skincare_cabinet_status_consumer(
    settings: AgentKafkaMqSettings,
    *,
    runtime_task_repo: Any,
    status_handler: Any | None = None,
) -> KafkaStatusConsumerWorker | None:
    return build_agent_status_consumer(
        settings,
        runtime_task_repo=runtime_task_repo,
        status_handler=status_handler,
        status_consumer_factory=lambda repo, handler: SkincareCabinetStatusConsumer(
            repo, status_handler=handler
        ),
        consumer_group_error="AGENT_SKINCARE_CABINET_KAFKA_CONSUMER_GROUP or AGENT_KAFKA_CONSUMER_GROUP is required",
    )


def decode_message_value(message: Any) -> dict[str, Any]:
    value = json.loads(_decode_optional_bytes(message.value()) or "{}")
    if not isinstance(value, dict):
        raise ValueError("Kafka message value must be a JSON object")
    return value


def _headers(envelope: dict[str, Any]) -> dict[str, str]:
    trace_val = _required_text(envelope.get("trace_id"), "trace_id")
    return {
        "event_type": _required_text(envelope.get("event_type"), "event_type"),
        "schema_version": _required_text(
            envelope.get("schema_version"), "schema_version"
        ),
        "trace_id": trace_val,
        "X-Trace-Id": trace_val,
        "idempotency_key": _required_text(
            envelope.get("idempotency_key"), "idempotency_key"
        ),
        "producer": _required_text(envelope.get("producer"), "producer"),
        "task_id": _required_text(envelope.get("task_id"), "task_id"),
    }


def _message_header(message: Any, key: str) -> str:
    for header_key, header_value in message.headers() or []:
        if header_key == key:
            return _decode_optional_bytes(header_value)
    return ""


def _decode_optional_bytes(value: Any, *, errors: str = "strict") -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors=errors)
    return str(value)


def _required_text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} is required")
    return text


def _call_or_none(obj: Any, method_name: str) -> Any:
    if obj is None:
        return None
    method = getattr(obj, method_name, None)
    return method() if callable(method) else None


def _is_transient_consumer_error(exc: Exception) -> bool:
    if isinstance(exc, (ValueError, KeyError, TypeError, json.JSONDecodeError)):
        return False
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in (
            "timeout",
            "timed out",
            "connection",
            "deadlock",
            "pool",
            "temporarily unavailable",
        )
    )
