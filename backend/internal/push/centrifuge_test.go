package push

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestNewUserEventBuildsTheRealtimePayload(t *testing.T) {
	m := NewUserEvent(" u-1 ", "tasks", Event{EventID: "e", EventType: "task.changed", SourceType: "task", SourceID: "task-1",
		Data: map[string]any{"status": "progress"}})
	if m.Channel != "user:u-1:tasks" || m.TaskID != "task-1" || m.Status != "progress" || m.Data["user_id"] != "u-1" {
		t.Fatalf("message = %+v", m)
	}
	for _, key := range []string{"event_id", "event_type", "user_id", "source_type", "source_id", "trace_id", "occurred_at", "data"} {
		if _, ok := m.Data[key]; !ok {
			t.Fatalf("payload lacks %s", key)
		}
	}
}

func TestHTTPPublisherSendsPublishCommandAndRetries(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("Authorization") != "apikey k" {
			t.Errorf("auth = %s", r.Header.Get("Authorization"))
		}
		var body struct {
			Method string `json:"method"`
			Params struct {
				Channel string         `json:"channel"`
				Data    map[string]any `json:"data"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body.Method != "publish" || body.Params.Channel != "user:u:tasks" {
			t.Errorf("body = %+v", body)
		}
		if calls == 1 {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	p := NewHTTPPublisher(server.URL, "k", time.Second, 3)
	if err := p.Publish(context.Background(), Message{Channel: "user:u:tasks", Data: map[string]any{"x": 1}}); err != nil {
		t.Fatal(err)
	}
	if calls != 2 {
		t.Fatalf("calls = %d", calls)
	}
}

func TestHTTPPublisherReportsAPIError(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"error":{"code":102,"message":"unknown channel"}}`))
	}))
	defer server.Close()
	if err := NewHTTPPublisher(server.URL, "k", time.Second, 2).Publish(context.Background(), Message{}); err == nil {
		t.Fatal("api error ignored")
	}
}
