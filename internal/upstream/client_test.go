package upstream

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestGetJSONFallback(t *testing.T) {
	var calls []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls = append(calls, r.URL.Path)
		switch r.URL.Path {
		case "/new":
			w.WriteHeader(http.StatusNotFound)
		case "/old":
			_, _ = w.Write([]byte(`{"n": 1}`))
		case "/broken":
			w.WriteHeader(http.StatusBadGateway)
		}
	}))
	defer srv.Close()
	c := New("svc", "SVC", srv.URL, time.Second, nil)
	ctx := context.Background()

	raw, err := c.GetJSONFallback(ctx, []string{"/new", "/old"}, nil, "SVC_NOT_FOUND")
	if err != nil || raw["n"] == nil || len(calls) != 2 {
		t.Fatalf("fallback: raw=%v err=%v calls=%v", raw, err, calls)
	}

	calls = nil
	_, err = c.GetJSONFallback(ctx, []string{"/broken", "/old"}, nil, "SVC_NOT_FOUND")
	if err == nil || err.Error() != "SVC_BAD_STATUS: status 502" || len(calls) != 1 {
		t.Fatalf("bad status must not fall back: err=%v calls=%v", err, calls)
	}

	_, err = c.GetJSONFallback(ctx, []string{"/new", "/new"}, nil, "SVC_NOT_FOUND")
	if !IsNotFound(err) {
		t.Fatalf("got %v, want not found", err)
	}
}
