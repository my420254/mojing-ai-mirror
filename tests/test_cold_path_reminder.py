from Mojing.agent.cold_path import _initial_topic_state, build_reminder


def test_novice_journey_reminder_does_not_inject_on_first_turn():
    state = _initial_topic_state("novice")

    reminder = build_reminder(state)

    assert reminder == ""


def test_novice_journey_reminder_injects_after_initial_turns():
    state = _initial_topic_state("novice")
    state["total_turns"] = 2

    reminder = build_reminder(state)

    assert "引导许愿" in reminder
    assert "引导上传自拍" not in reminder


def test_journey_reminder_is_suppressed_after_explore_promotion():
    state = _initial_topic_state("novice")
    state["total_turns"] = 3

    reminder = build_reminder(state, stage="explore")

    assert "引导许愿" not in reminder
    assert "引导上传自拍" not in reminder


def test_reminder_only_injects_one_pending_hint():
    state = {
        "topics": {
            "引导许愿": {
                "status": "pending",
                "pending_kind": "journey",
                "turns": 0,
                "last_turn": 1,
                "first_pending_turn": 0,
                "hook": "自然话题告一段落时问一句小目标。",
            },
            "引导上传自拍": {
                "status": "pending",
                "pending_kind": "journey",
                "turns": 0,
                "last_turn": 1,
                "first_pending_turn": 0,
                "hook": "她还没拍正脸自拍，自然话题告一段落时陈述式邀请一次，不施压。",
            },
        },
        "mood": None,
        "total_turns": 3,
    }

    reminder = build_reminder(state)

    assert "引导许愿" in reminder
    assert "引导上传自拍" not in reminder


def test_journey_reminder_does_not_interrupt_discussing_topic():
    state = {
        "topics": {
            "用户当前困扰": {
                "status": "discussing",
                "turns": 1,
                "last_turn": 2,
                "hook": "用户正在聊脸干的问题。",
            },
            "引导许愿": {
                "status": "pending",
                "pending_kind": "journey",
                "turns": 0,
                "last_turn": 1,
                "first_pending_turn": 0,
                "hook": "轻轻打开愿望话题。",
            },
        },
        "mood": None,
        "total_turns": 3,
    }

    reminder = build_reminder(state)

    assert "用户当前困扰" in reminder
    assert "引导许愿" not in reminder


def test_high_mood_hint_is_rendered():
    state = {
        "topics": {},
        "mood": {
            "label": "high",
            "since_turn": 1,
            "last_signal_turn": 1,
            "signals": ["你好呀"],
        },
        "total_turns": 1,
    }

    reminder = build_reminder(state)

    assert "高能 / 兴奋" in reminder


def test_low_mood_hint_is_rendered():
    state = {
        "topics": {},
        "mood": {
            "label": "low",
            "since_turn": 1,
            "last_signal_turn": 1,
            "signals": ["烦死了"],
        },
        "total_turns": 1,
    }

    reminder = build_reminder(state)

    assert "低能 / 累" in reminder
