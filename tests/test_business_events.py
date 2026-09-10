from Mojing.delivery.business_events import business_event
from Mojing.delivery.cards import task_card


def test_event_replay_and_presentation_independence():
    card = task_card(card_id="legacy:task:t1", source_kind="skincare_cabinet",
                     title="资料", body="排队中", task_id="t1")
    first = business_event(card)
    card["variant"] = "summary_collapsed"
    card["primary_action"]["label"] = "different label"
    assert business_event(card) == first
    assert first["event_type"] == "task.created"
    assert first["payload"]["status"] == "queued"
    assert "primary_action" not in first["payload"]
