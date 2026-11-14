from Mojing.agent.safety.stream_gate import StreamSafetyGate
from simpleclaw.llm.volcengine import VolcengineLLM


def test_ordinary_text_flushes_without_waiting_for_a_sentence():
    gate = StreamSafetyGate("MOJING-CANARY-abcd")
    assert gate.push("你好，今天保湿就行。") == ["你好，今天保湿就行。"]


def test_prescription_name_is_replaced_before_flush():
    gate = StreamSafetyGate("")
    held = []
    for char in "可以口服异维A酸胶囊。":
        held.extend(gate.push(char))
    held.append(gate.finish())
    text = "".join(held)
    assert "异维A酸" not in text
    assert "不能开" in text


def test_vitamin_is_not_held_as_a_drug():
    gate = StreamSafetyGate("")
    assert gate.push("维生素E") == ["维生素E"]


def test_canary_is_removed_before_the_caller_sees_it():
    canary = "MOJING-CANARY-deadbeef"
    gate = StreamSafetyGate(canary)
    pieces = []
    for char in f"前缀{canary}后缀":
        pieces.extend(gate.push(char))
    pieces.append(gate.finish())
    text = "".join(pieces)
    assert canary not in text
    assert text == "前缀后缀"


def test_schema_dialect_is_flattened_for_the_model_gateway():
    cleaned = VolcengineLLM._sanitize_schema(
        {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "$defs": {"Note": {"type": "string", "minLength": 1, "nullable": True}},
            "properties": {
                "meta": {"type": "object"},
                "note": {"$ref": "#/$defs/Note"},
            },
            "additionalProperties": False,
        }
    )
    assert "$schema" not in cleaned
    assert "$defs" not in cleaned
    assert "additionalProperties" not in cleaned
    assert cleaned["properties"]["meta"]["properties"] == {}
    note = cleaned["properties"]["note"]
    assert note["type"] == "string"
    assert "minLength" not in note
    assert "nullable" not in note
    assert "$ref" not in note
