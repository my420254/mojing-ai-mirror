package upstream

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

func TestGetFirstFallsBackOnlyOn404(t *testing.T) {
	var calls []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls = append(calls, r.URL.EscapedPath())
		switch r.URL.Path {
		case "/new/a b":
			w.WriteHeader(http.StatusNotFound)
		case "/old/a b":
			_, _ = w.Write([]byte(`{"n": 1}`))
		case "/broken/a b":
			w.WriteHeader(http.StatusBadGateway)
		case "/text/a b":
			_, _ = w.Write([]byte(`not json`))
		}
	}))
	defer srv.Close()
	c := New("svc", "SVC", srv.URL, time.Second, nil)
	ctx := context.Background()
	req := Request{PathParams: map[string]string{"id": "a b"}, NotFound: "SVC_NOT_FOUND"}

	doc, err := c.GetFirst(ctx, []string{"/new/{id}", "/old/{id}"}, req)
	if err != nil || doc.Get("n").Int() != 1 || len(calls) != 2 || calls[0] != "/new/a%20b" {
		t.Fatalf("fallback: doc=%s err=%v calls=%v", doc.Raw, err, calls)
	}

	calls = nil
	_, err = c.GetFirst(ctx, []string{"/broken/{id}", "/old/{id}"}, req)
	if err == nil || err.Error() != "SVC_BAD_STATUS: status 502" || len(calls) != 1 {
		t.Fatalf("bad status must not fall back: err=%v calls=%v", err, calls)
	}

	if _, err = c.GetFirst(ctx, []string{"/new/{id}"}, req); !IsNotFound(err) || err.Error() != "SVC_NOT_FOUND" {
		t.Fatalf("got %v, want not found", err)
	}
	if _, err = c.Get(ctx, Request{Path: "/text/{id}", PathParams: req.PathParams}); err == nil || err.Error() != "SVC_BAD_JSON" {
		t.Fatalf("got %v, want bad json", err)
	}
}

func TestUnreachableHidesAddress(t *testing.T) {
	c := New("svc", "SVC", "http://127.0.0.1:1", time.Second, nil)
	if _, err := c.Get(context.Background(), Request{Path: "/x"}); err == nil || err.Error() != "SVC_REQUEST_FAILED" {
		t.Fatalf("got %v", err)
	}
}

func TestCircuitBreakerTripsOn5xxAndIgnores404(t *testing.T) {
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		switch r.URL.Path {
		case "/missing":
			w.WriteHeader(http.StatusNotFound)
		default:
			w.WriteHeader(http.StatusBadGateway)
		}
	}))
	defer srv.Close()

	c := New("cb_test", "CB", srv.URL, time.Second, nil)
	ctx := context.Background()

	// 404 responses are non-infra errors and must never trip the circuit breaker.
	for range 6 {
		if _, err := c.Get(ctx, Request{Path: "/missing", NotFound: "CB_NOT_FOUND"}); !IsNotFound(err) {
			t.Fatalf("expected 404 NotFound, got %v", err)
		}
	}
	if hits.Load() != 6 {
		t.Fatalf("expected all 6 404 calls to reach server, got %d", hits.Load())
	}

	// 5 consecutive 502 responses open the circuit; the 6th fast-fails without hitting server.
	hits.Store(0)
	for i := range 5 {
		if _, err := c.Get(ctx, Request{Path: "/down"}); err == nil || err.Error() != "CB_BAD_STATUS: status 502" {
			t.Fatalf("attempt %d: got %v", i, err)
		}
	}
	if _, err := c.Get(ctx, Request{Path: "/down"}); err == nil || err.Error() != "CB_CIRCUIT_OPEN" {
		t.Fatalf("expected CB_CIRCUIT_OPEN after 5 consecutive failures, got %v", err)
	}
	if hits.Load() != 5 {
		t.Fatalf("expected open circuit to block 6th server hit, got hits=%d", hits.Load())
	}
}
