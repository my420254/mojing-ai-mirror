package tasks

import (
	"errors"
	"fmt"
	"testing"
	"time"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/httpx"
)

func TestAgentErrorsMapToHotGoCodes(t *testing.T) {
	cases := map[error]string{
		agent.ErrNotConfigured:                               "TASK_ACTION_AUTH_UNCONFIGURED",
		fmt.Errorf("%w: dial refused", agent.ErrUnreachable): "TASK_ACTION_UNAVAILABLE",
		&agent.RejectedError{Status: 409, Detail: "TASK_X"}:  "TASK_ACTION_REJECTED",
		&agent.RejectedError{Status: 500}:                    "TASK_ACTION_REJECTED",
		agent.ErrInvalidResponse:                             "TASK_ACTION_INVALID_RESPONSE",
	}
	for in, want := range cases {
		var e *httpx.Error
		if !errors.As(agentError(in), &e) || e.Code != want || e.Kind != "Business Validation Failed" {
			t.Errorf("%v -> %v, want %s", in, agentError(in), want)
		}
	}
}

func TestCanDismiss(t *testing.T) {
	failedCard := `{"card_kind":"task","task":{"status":"failed"}}`
	cases := []struct {
		status, card string
		want         bool
	}{
		{"failed", "", true},
		{"cancelled", "", true},
		{"progress", "", false},
		{"progress", `{"dismissed":true}`, true},
		{"completed", failedCard, true},
		{"completed", `{"card_kind":"result"}`, false},
		{"completed", "not json", false},
	}
	for _, c := range cases {
		if got := canDismiss(c.status, c.card); got != c.want {
			t.Errorf("canDismiss(%s, %s) = %v", c.status, c.card, got)
		}
	}
}

func TestServiceModelSyncsStaleTaskCard(t *testing.T) {
	svc := &Service{loc: time.Local}
	staleTaskCardJSON := `{"schema_version":"1","card_id":"task:t-1","card_kind":"task","source_kind":"deep_report","variant":"default","title":"深度报告","body":"正在生成深度报告","primary_action":{"action_type":"view_progress","label":"查看进度","task_id":"t-1"},"secondary_action":{"action_type":"cancel","label":"取消","task_id":"t-1"},"task":{"task_id":"t-1","status":"active","progress_percent":0,"retryable":true},"revision":1}`

	// 1. Active progress updates card task.progress_percent & task.stage
	progressModel := svc.model(record{
		TaskID:          "t-1",
		TaskType:        "deep_research",
		Status:          "progress",
		Stage:           "deep_content",
		ProgressPercent: 55,
		Retryable:       true,
		CardJSON:        staleTaskCardJSON,
	})
	if progressModel.Card == nil || progressModel.Card["card_kind"] != "task" {
		t.Fatalf("unexpected progress card: %#v", progressModel.Card)
	}
	taskObj, _ := progressModel.Card["task"].(map[string]any)
	if taskObj == nil || taskObj["progress_percent"] != float64(55) || taskObj["stage"] != "deep_content" {
		t.Fatalf("stale progress in card: %#v", taskObj)
	}

	// 2. Completed task promotes stale task card into canonical result card
	doneModel := svc.model(record{
		TaskID:          "t-1",
		TaskType:        "deep_research",
		Status:          "completed",
		Stage:           "formatting",
		ProgressPercent: 100,
		ContentID:       "rep-done-1",
		CardJSON:        staleTaskCardJSON,
	})
	if doneModel.Card == nil || doneModel.Card["card_kind"] != "result" {
		t.Fatalf("expected result card, got %#v", doneModel.Card)
	}
	resObj, _ := doneModel.Card["result"].(map[string]any)
	if resObj == nil || resObj["content_id"] != "rep-done-1" {
		t.Fatalf("result missing content_id: %#v", resObj)
	}
	actObj, _ := doneModel.Card["primary_action"].(map[string]any)
	if actObj == nil || actObj["action_type"] != "view_result" {
		t.Fatalf("primary_action=%#v", actObj)
	}
}

func TestTaskTypeFilterAliasesIncludesSkinDiaryGeneration(t *testing.T) {
	clause, args := buildTaskTypeWhereClause("skin_diary")
	if clause != ` and task_type in ('skin_diary', 'skin_diary_generation')` || len(args) != 0 {
		t.Fatalf("skin_diary clause=%q args=%v", clause, args)
	}
	clause2, args2 := buildTaskTypeWhereClause("skin_diary_generation")
	if clause2 != ` and task_type in ('skin_diary', 'skin_diary_generation')` || len(args2) != 0 {
		t.Fatalf("skin_diary_generation clause=%q args=%v", clause2, args2)
	}
	clause3, args3 := buildTaskTypeWhereClause("deep_report")
	if clause3 != ` and task_type in ('deep_report', 'deep_research')` || len(args3) != 0 {
		t.Fatalf("deep_report clause=%q args=%v", clause3, args3)
	}
}
