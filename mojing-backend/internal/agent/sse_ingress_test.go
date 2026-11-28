package agent

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestIngressClientStreamPreservesSplitUTF8AndProjectsEvents(t *testing.T) {
	// Include 3-byte Chinese characters and a 4-byte emoji split across arbitrary chunk sizes.
	payload1 := "data: {\"type\":\"chunk\",\"node\":\"first\",\"data\":{\"text\":\"早安🌸\",\"source\":\"first_token_llm\"}}\r\n\r\n"
	payload2 := "data: {\"type\":\"chunk\",\"node\":\"main\",\"data\":{\"text\":\"保湿\",\"source\":\"main_llm\"}}\n\n"
	payload3 := "data: {\"type\":\"card\",\"data\":{\"card\":{\"card_id\":\"c-1\",\"title\":\"v1\"}}}\n" +
		"\n" +
		"data: {\"type\":\"card\",\"data\":{\"card\":{\"card_id\":\"c-1\",\"title\":\"v2\"}}}\n\n"
	payload4 := "data: {\"type\":\"business_event\",\"data\":{\"event\":{\"schema_version\":\"1\",\"event_id\":\"ev-1\",\"entity_id\":\"t-1\",\"task_id\":\"t-1\",\"source_kind\":\"skin_diary\",\"event_type\":\"task.created\",\"payload\":{\"title\":\"今日日记\",\"summary\":\"正在生成\",\"status\":\"queued\",\"progress_percent\":10}}}}\n\n"
	trailing := "data: {\"type\":\"chunk\",\"node\":\"main\",\"data\":{\"text\":\"！\",\"source\":\"main_llm\"}}"

	wire := []byte(payload1 + payload2 + payload3 + payload4 + trailing)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/agent/ingress" {
			t.Errorf("unexpected path: %s", r.URL.Path)
		}
		if r.Header.Get("X-Mojing-Session-Key") != "sess-1" || r.Header.Get("X-Trace-Id") != "trace-1" || r.Header.Get("traceparent") == "" {
			t.Errorf("missing expected headers: %+v", r.Header)
		}
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)
		// Drip 1 byte at a time around multi-byte UTF-8 boundaries and 5 bytes elsewhere to stress UTF-8 reassembly.
		for off := 0; off < len(wire); {
			step := 2
			if off < len(payload1)+len(payload2) {
				step = 1
			}
			end := off + step
			if end > len(wire) {
				end = len(wire)
			}
			_, _ = w.Write(wire[off:end])
			if flusher != nil {
				flusher.Flush()
			}
			off = end
		}
	}))
	defer srv.Close()

	var downstream bytes.Buffer
	projectedCount := 0
	client := NewIngressClient(srv.URL, 5*time.Second)
	res, err := client.Stream(context.Background(), IngressRequest{
		SessionID: "sess-1",
		TenantKey: "user-1",
		Message:   "早上好",
		TraceID:   "trace-1",
		ProjectCard: func(card map[string]any, eventID string) (map[string]any, error) {
			projectedCount++
			if eventID != "ev-1" {
				t.Errorf("eventID = %q, want ev-1", eventID)
			}
			out := make(map[string]any, len(card)+1)
			for k, v := range card {
				out[k] = v
			}
			out["revision"] = 7
			return out, nil
		},
	}, func(b []byte) error {
		_, err := downstream.Write(b)
		return err
	})
	if err != nil {
		t.Fatalf("Stream failed: %v", err)
	}
	if res.AssistantText != "早安🌸[BREAK]保湿！" {
		t.Fatalf("AssistantText = %q, want split UTF-8 + [BREAK] preserved", res.AssistantText)
	}
	if projectedCount != 1 {
		t.Fatalf("projectedCount = %d, want 1", projectedCount)
	}
	if len(res.Cards) != 1 || res.Cards[0]["title"] != "v2" {
		t.Fatalf("Cards = %+v, want deduplicated v2 card", res.Cards)
	}
	outStr := downstream.String()
	if !strings.Contains(outStr, `"node":"segment_boundary"`) || !strings.Contains(outStr, `"node":"expert"`) || !strings.Contains(outStr, `"revision":7`) {
		t.Fatalf("downstream SSE missing expected events: %s", outStr)
	}
}

func TestDrainUTF8ChunkPreservesFourByteRunesAcross4KBBoundaries(t *testing.T) {
	prefix := strings.Repeat("a", 4094) // Leaves 2 bytes at end of 4096-byte buffer
	emoji := "🧪护肤"                      // 4-byte U+1F9EA starts at offset 4094 -> split 2 + 2 across reads
	full := []byte(prefix + emoji)

	var pending []byte
	part1 := drainUTF8Chunk(&pending, full[:4096])
	if part1 != prefix || len(pending) != 2 {
		t.Fatalf("part1 len=%d pending=%d, want %d and 2", len(part1), len(pending), len(prefix))
	}
	part2 := drainUTF8Chunk(&pending, full[4096:])
	if part2 != emoji || len(pending) != 0 {
		t.Fatalf("part2 = %q pending=%d, want %q and 0", part2, len(pending), emoji)
	}
}

func TestIngressClientStreamFailsFastOnHTTPErrorAndProjectionError(t *testing.T) {
	srv502 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadGateway)
		_, _ = w.Write([]byte(strings.Repeat("X", 2048)))
	}))
	defer srv502.Close()

	_, err := NewIngressClient(srv502.URL, time.Second).Stream(context.Background(), IngressRequest{SessionID: "s", TenantKey: "u"}, nil)
	if err == nil || !strings.Contains(err.Error(), "bad status 502") || len(err.Error()) > 1200 {
		t.Fatalf("unexpected non-2xx error: %v", err)
	}

	// Verify business_event propagates downstream projectCard error and stops cleanly.
	boom := errors.New("db persist failed")
	evBody, _ := json.Marshal(map[string]any{
		"type": "business_event",
		"data": map[string]any{
			"event": map[string]any{
				"schema_version": "1",
				"event_id":       "e1",
				"entity_id":      "t1",
				"task_id":        "t1",
				"source_kind":    "skin_diary",
				"event_type":     "task.created",
				"payload": map[string]any{
					"title":            "今日日记",
					"status":           "queued",
					"progress_percent": 10,
				},
			},
		},
	})
	c := &sseCollector{
		write:       func([]byte) error { return nil },
		projectCard: func(map[string]any, string) (map[string]any, error) { return nil, boom },
	}
	if err := c.Feed("data: " + string(evBody) + "\n\n"); !errors.Is(err, boom) {
		t.Fatalf("expected projection error, got %v", err)
	}
}
