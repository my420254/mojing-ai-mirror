package status

import (
	"strings"
	"testing"
)

func seq(n int64) *int64 { return &n }

func TestDecideKeepsTasksFromMovingBackwards(t *testing.T) {
	cases := []struct {
		name     string
		record   Record
		existing *existingTask
		want     decision
	}{
		{"new terminal notifies", Record{Status: "completed"}, nil, decision{Project: true, Notify: true}},
		{"new progress", Record{Status: "progress"}, nil, decision{Project: true}},
		{"terminal stays", Record{Status: "progress"}, &existingTask{Status: "failed"}, decision{IgnoreReason: "existing_task_terminal"}},
		{"no downgrade to requested", Record{Status: "requested"}, &existingTask{Status: "accepted"}, decision{IgnoreReason: "requested_would_downgrade_task"}},
		{"no downgrade to accepted", Record{Status: "accepted"}, &existingTask{Status: "progress"}, decision{IgnoreReason: "accepted_would_downgrade_task"}},
		{"stale progress", Record{Status: "progress", Sequence: 3}, &existingTask{Status: "progress", Sequence: seq(3)}, decision{IgnoreReason: "progress_sequence_not_newer"}},
		{"newer progress", Record{Status: "progress", Sequence: 4}, &existingTask{Status: "progress", Sequence: seq(3)}, decision{Project: true}},
		{"progress without sequence", Record{Status: "progress"}, &existingTask{Status: "progress", Sequence: seq(3)}, decision{Project: true}},
		{"accepted after requested", Record{Status: "accepted"}, &existingTask{Status: "requested"}, decision{Project: true}},
	}
	for _, c := range cases {
		if got := decide(c.record, c.existing); got != c.want {
			t.Errorf("%s: got %+v want %+v", c.name, got, c.want)
		}
	}
}

func skinVaultStore() *Store {
	return &Store{ConsumerName: "hotgo-skinvault-status-consumer", ServiceDomain: "skinvault", TaskType: "skincare_cabinet", DisplayName: "SkinVault"}
}

func TestNormalizeBuildsResultCardForKnownDomain(t *testing.T) {
	s := skinVaultStore()
	r, err := s.normalize(Record{
		MsgID: "msg-skinvault-1", IdempotencyKey: "k", TraceID: "t", EventType: "skincare_cabinet.completed",
		UserID: "u-1", TaskID: "skinvault-task-1", Status: "completed", CompletedAt: "2026-07-03T00:03:00Z",
		ContentID: "service_content:skinvault-task-1:product", ResultSummary: "护肤柜产品导入完成",
		EnvelopeSnapshot: []byte(`{"msg_id":"msg-skinvault-1"}`),
	})
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(r.ActionParams, `"service_domain":"skinvault"`) {
		t.Fatalf("action params = %s", r.ActionParams)
	}
	if s.title(r.Record) != "SkinVault task" {
		t.Fatalf("title = %s", s.title(r.Record))
	}
	if _, _, title, _ := s.notificationFields(r.Record); title != "SkinVault completed" {
		t.Fatalf("notification title = %s", title)
	}
	cardJSON, _ := r.CardJSON.(string)
	for _, want := range []string{`"card_kind":"result"`, `"source_kind":"skincare_cabinet"`, `"revision":1`, `"content_id":"service_content:skinvault-task-1:product"`} {
		if !strings.Contains(cardJSON, want) {
			t.Fatalf("card %s lacks %s", cardJSON, want)
		}
	}
	if r.ProgressPercent != 100 || r.EventTime.Format("2006-01-02T15:04:05Z") != "2026-07-03T00:03:00Z" {
		t.Fatalf("progress=%v time=%s", r.ProgressPercent, r.EventTime)
	}
}

func TestCompletedWithoutResultReferenceIsStoredAsFailed(t *testing.T) {
	s := &Store{ServiceDomain: "skin_analysis", DisplayName: "Skin analysis"}
	r, err := s.normalize(Record{MsgID: "m", UserID: "u", TaskID: "t", Status: "completed"})
	if err != nil {
		t.Fatal(err)
	}
	status, code, msg, retryable := persistedStatus(r)
	if status != "failed" || code != "RESULT_REF_MISSING" || msg != "completed event missing result reference" || !retryable {
		t.Fatalf("status=%s code=%v msg=%v retryable=%v", status, code, msg, retryable)
	}
	if r.CardJSON != nil {
		t.Fatalf("skin_analysis has no fallback card, got %v", r.CardJSON)
	}
}

func TestRetryableOnlyForFailed(t *testing.T) {
	s := &Store{}
	for status, want := range map[string]bool{"failed": true, "progress": false, "cancelled": false} {
		r, err := s.normalize(Record{MsgID: "m", UserID: "u", TaskID: "t", Status: status, Retryable: true, Stage: "x"})
		if err != nil {
			t.Fatal(err)
		}
		if _, _, _, got := persistedStatus(r); got != want {
			t.Errorf("%s: retryable=%v", status, got)
		}
	}
}

func TestFailedCardHonoursUserRetryFlag(t *testing.T) {
	s := &Store{ServiceDomain: "deep_research", DisplayName: "DeepResearch"}
	r, err := s.normalize(Record{MsgID: "m", UserID: "u", TaskID: "t", Status: "failed",
		Extra: map[string]any{"user_retry": false}})
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(r.CardJSON.(string), `"retryable":false`) {
		t.Fatalf("card = %s", r.CardJSON)
	}
}

func TestNormalizeRequiresIDs(t *testing.T) {
	for _, r := range []Record{{UserID: "u", TaskID: "t"}, {MsgID: "m", TaskID: "t"}, {MsgID: "m", UserID: "u"}} {
		if _, err := (&Store{}).normalize(r); err == nil {
			t.Errorf("accepted %+v", r)
		}
	}
}
