package agent

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestTaskActionsCallAgentAndMapConflicts(t *testing.T) {
	status, detail, lastPath := http.StatusOK, "", ""
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		lastPath = r.URL.EscapedPath()
		if r.Header.Get("Authorization") != "Bearer tok" {
			t.Errorf("auth = %s", r.Header.Get("Authorization"))
		}
		w.WriteHeader(status)
		if status == http.StatusOK {
			_, _ = w.Write([]byte(`{"task_id":"next-1","status":"queued","replay":false}`))
			return
		}
		_, _ = w.Write([]byte(`{"detail":"` + detail + `"}`))
	}))
	defer server.Close()
	c := NewClient(server.URL+"/", "tok")
	ctx := context.Background()

	if err := c.RetrySilent(ctx, "u", "task/1", "auto-retry:task/1:1"); err != nil || lastPath != "/internal/tasks/task%2F1/retry" {
		t.Fatalf("retry err=%v path=%s", err, lastPath)
	}
	if err := c.Cancel(ctx, "u", "task-1", "auto-cancel:task-1"); err != nil || lastPath != "/internal/tasks/task-1/cancel" {
		t.Fatalf("cancel err=%v path=%s", err, lastPath)
	}
	status = http.StatusConflict
	detail = "TASK_NOT_RETRYABLE"
	if err := c.RetrySilent(ctx, "u", "t", "k"); !errors.Is(err, ErrRetryNotReady) {
		t.Fatalf("not retryable err = %v", err)
	}
	detail = "TASK_ALREADY_COMPLETED"
	if err := c.Cancel(ctx, "u", "t", "k"); !errors.Is(err, ErrAlreadyCompleted) {
		t.Fatalf("completed err = %v", err)
	}
	detail = "TASK_ACTION_UNSUPPORTED"
	if err := c.RetrySilent(ctx, "u", "t", "k"); err == nil || errors.Is(err, ErrRetryNotReady) {
		t.Fatalf("unsupported err = %v", err)
	}
	var rejected *RejectedError
	if _, err := c.Act(ctx, "retry", "u", "t", "k"); !errors.As(err, &rejected) || rejected.Detail != "TASK_ACTION_UNSUPPORTED" {
		t.Fatalf("act rejected err = %v", err)
	}
	status = http.StatusOK
	if out, err := c.Act(ctx, "retry", "u", "t", "k"); err != nil || out.TaskID != "next-1" || out.Status != "queued" {
		t.Fatalf("act out=%+v err=%v", out, err)
	}
	if err := NewClient("", "").RetrySilent(ctx, "u", "t", "k"); !errors.Is(err, ErrNotConfigured) {
		t.Fatalf("unconfigured err = %v", err)
	}
	closed := httptest.NewServer(http.NotFoundHandler())
	closed.Close()
	if _, err := NewClient(closed.URL, "tok").Act(ctx, "cancel", "u", "t", "k"); !errors.Is(err, ErrUnreachable) {
		t.Fatalf("unreachable err = %v", err)
	}
}

func TestObserveLabelsOutcome(t *testing.T) {
	cases := []struct {
		err             error
		outcome, status string
	}{
		{nil, "ok", ""},
		{&RejectedError{Status: 409, Detail: "TASK_NOT_RETRYABLE"}, "rejected", "409"},
		{fmt.Errorf("%w: dial", ErrUnreachable), "unreachable", ""},
		{ErrInvalidResponse, "invalid_response", ""},
		{ErrNotConfigured, "not_configured", ""},
		{errors.New("task probe arguments are invalid"), "invalid_request", ""},
	}
	for _, tc := range cases {
		metric := calls.WithLabelValues("probe", tc.outcome, tc.status)
		before := testutil.ToFloat64(metric)
		observe("probe", tc.err, time.Millisecond)
		if got := testutil.ToFloat64(metric) - before; got != 1 {
			t.Errorf("%v: calls{%s,%s} delta = %v, want 1", tc.err, tc.outcome, tc.status, got)
		}
	}
}

func TestActRejectsResponseWithoutTaskID(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	if _, err := NewClient(server.URL, "tok").Act(context.Background(), "cancel", "u", "t", "k"); !errors.Is(err, ErrInvalidResponse) {
		t.Fatalf("err = %v", err)
	}
}

func TestRecordJourneyEvent(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/internal/agent/journey/event" || r.Header.Get("Authorization") != "Bearer tok" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte(`{"event":"skin_diary_generated","stage_before":"novice","stage_after":"explore","promoted":true}`))
	}))
	defer server.Close()

	c := NewClient(server.URL, "tok")
	out, err := c.RecordJourneyEvent(context.Background(), "user-1", "skin_diary_generated")
	if err != nil {
		t.Fatalf("RecordJourneyEvent failed: %v", err)
	}
	if out.StageBefore != "novice" || out.StageAfter != "explore" || !out.Promoted {
		t.Fatalf("unexpected journey outcome: %+v", out)
	}
}
