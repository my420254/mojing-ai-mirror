package card

import "testing"

func decisionCard() map[string]any {
	return map[string]any{
		"schema_version": "1", "card_id": "c1", "card_kind": "decision", "source_kind": "system", "title": "选一个",
		"options": []any{
			map[string]any{"option_id": "a", "label": "A", "send_text": "选A"},
			map[string]any{"option_id": "b", "label": "B"},
		},
	}
}

func TestNormalizeValidatesContract(t *testing.T) {
	if _, err := Normalize(map[string]any{"schema_version": "1", "card_id": "c", "card_kind": "task", "source_kind": "system", "title": "t"}); err == nil {
		t.Fatal("task card without task accepted")
	}
	if _, err := Normalize(map[string]any{"schema_version": "1", "card_id": "c", "card_kind": "info", "source_kind": "nope", "title": "t"}); err == nil {
		t.Fatal("unknown source kind accepted")
	}
	c, err := Normalize(map[string]any{"schema_version": "1", "card_id": "c", "card_kind": "info", "source_kind": "system", "title": "t"})
	if err != nil || c["variant"] != "default" {
		t.Fatalf("card=%v err=%v", c, err)
	}
	if c, err := Normalize(nil); c != nil || err != nil {
		t.Fatal("nil card")
	}
}

func TestTaskCardActionsFollowStatus(t *testing.T) {
	active, _ := TaskCard("c", "deep_report", "t", "b", "task-1", "", 150, false)
	if active["primary_action"].(map[string]any)["action_type"] != "view_progress" ||
		active["secondary_action"].(map[string]any)["action_type"] != "cancel" ||
		active["task"].(map[string]any)["progress_percent"] != float64(100) {
		t.Fatalf("active = %v", active)
	}
	failed, _ := TaskCard("c", "deep_report", "t", "b", "task-1", "failed", 0, true)
	if failed["primary_action"].(map[string]any)["action_type"] != "retry" ||
		failed["secondary_action"].(map[string]any)["action_type"] != "dismiss" {
		t.Fatalf("failed = %v", failed)
	}
}

func TestApplySelectionIsIdempotent(t *testing.T) {
	sel, err := ApplySelection(decisionCard(), "a")
	if err != nil || sel.Replay || sel.SendText != "选A" || sel.Card["decision_status"] != "done" {
		t.Fatalf("first = %+v err=%v", sel, err)
	}
	again, err := ApplySelection(sel.Card, "a")
	if err != nil || !again.Replay {
		t.Fatalf("replay = %+v err=%v", again, err)
	}
	if _, err := ApplySelection(sel.Card, "b"); err == nil || err.Error() != "CARD_DECISION_ALREADY_CONFIRMED" {
		t.Fatalf("switch err = %v", err)
	}
	if _, err := ApplySelection(decisionCard(), "zzz"); err == nil {
		t.Fatal("unknown option accepted")
	}
}

func TestDismissed(t *testing.T) {
	if !Dismissed(`{"dismissed": true}`) || Dismissed(`{"card_kind":"task"}`) || Dismissed("") {
		t.Fatal("dismissed marker")
	}
}
