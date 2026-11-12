package tasks

import (
	"errors"
	"fmt"
	"testing"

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
