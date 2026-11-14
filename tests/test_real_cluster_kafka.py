import json
import time
import uuid
import pytest
from confluent_kafka import Consumer, TopicPartition

from Mojing.runtime.kafka.kafka_adapter import (
    AgentKafkaMqSettings,
    build_agent_kafka_publisher,
)


def test_real_cluster_python_adapter_e2e():
    settings = AgentKafkaMqSettings(
        driver="kafka",
        bootstrap_servers="127.0.0.1:9092,127.0.0.1:9093,127.0.0.1:9094",
        topic="hardware_dialogue",
        consumer_group=f"test-real-group-{uuid.uuid4().hex[:8]}",
        producer_client_id="test-producer-py",
        consumer_client_id="test-consumer-py",
        security_protocol="PLAINTEXT",
        sasl_mechanism="",
        username="",
        password="",
        ssl_verify=False,
    )

    # 1. 真实构建生产客户端
    publisher = build_agent_kafka_publisher(settings)
    assert publisher is not None, "Publisher should be created against real cluster"
    publisher.start()

    test_session_id = f"sess-{int(time.time()*1000)}"
    payload_1 = {
        "schema_version": "1.0",
        "msg_id": f"msg-{uuid.uuid4().hex[:8]}",
        "task_id": test_session_id,
        "session_id": test_session_id,
        "event_type": "hardware_dialogue.text_turn",
        "trace_id": f"trace-{uuid.uuid4().hex}",
        "idempotency_key": f"hardware_dialogue:{test_session_id}:turn-1",
        "producer": "mojing-agent",
        "timestamp": int(time.time()),
        "payload": {
            "query": "今天天气怎么样",
            "reply": "今天晴朗，温度舒适适合出门",
        },
    }

    # 2. 真实向硬件对话 Topic 发送消息 (Key=session_id)
    pub_res_1 = publisher.publish(
        payload_1,
        topic="hardware_dialogue",
        key=test_session_id,
    )
    p1 = pub_res_1["partition"]
    o1 = pub_res_1["offset"]
    print(f"\n✅ [Python Real Producer] Message 1 published: partition={p1}, offset={o1}")

    # 3. 验证单分区保序特性：同一 session_id 必须落入同一 partition
    payload_2 = dict(
        payload_1,
        msg_id=f"msg-{uuid.uuid4().hex[:8]}",
        idempotency_key=f"hardware_dialogue:{test_session_id}:turn-2",
    )
    pub_res_2 = publisher.publish(
        payload_2,
        topic="hardware_dialogue",
        key=test_session_id,
    )
    p2 = pub_res_2["partition"]
    o2 = pub_res_2["offset"]
    print(f"✅ [Python Real Producer] Message 2 published: partition={p2}, offset={o2}")
    assert p1 == p2, f"Partition mismatch: {p1} != {p2}"
    assert o2 > o1, f"Offset should increase monotonically: {o2} <= {o1}"

    # 4. 真实消费者验证
    consumer_conf = {
        "bootstrap.servers": settings.bootstrap_servers,
        "group.id": settings.consumer_group,
        "auto.offset.reset": "earliest",
        "security.protocol": "PLAINTEXT",
        "enable.auto.commit": False,
    }
    consumer = Consumer(consumer_conf)
    try:
        tp = TopicPartition("hardware_dialogue", p1, o1)
        consumer.assign([tp])
        
        msg = consumer.poll(timeout=5.0)
        assert msg is not None, "Failed to poll message from real cluster"
        assert not msg.error()
        consumed_val = json.loads(msg.value().decode("utf-8"))
        assert consumed_val["session_id"] == test_session_id
        print(f"✅ [Python Real Consumer] Verified polled message value: session_id={consumed_val['session_id']}")
    finally:
        consumer.close()
        publisher.shutdown()
