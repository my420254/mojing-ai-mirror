// Package contract records HotGo's responses for a fixed set of requests and
// replays the same requests against mojing-backend, so a route is switched over
// only when both servers answer identically on identical data.
//
// scripts/contract/record.sh seeds a throwaway database, starts HotGo on it
// and writes testdata/<module>.json; the replay test seeds the same data and
// compares mojing-backend's answers with that file.
package contract

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Case is one request. Token names a fixture user ("a", "b") or is empty.
type Case struct {
	Name   string `json:"name"`
	Method string `json:"method"`
	Path   string `json:"path"`
	Token  string `json:"token,omitempty"`
	Body   string `json:"body,omitempty"`
	// Ignore names response keys, at any depth, whose values are set by the
	// server clock during the run (rows written by an earlier action case).
	Ignore []string `json:"ignore,omitempty"`
}

// Recorded is a case with the response HotGo gave.
type Recorded struct {
	Case
	Status   int             `json:"status"`
	Response json.RawMessage `json:"response"`
}

// Module is a group of cases run in order on freshly seeded data. Cases may
// change the data; later cases see those changes on both servers alike.
type Module struct {
	Name  string
	Seed  func(ctx context.Context, db *pgxpool.Pool) error
	Cases []Case
}

// Do sends c to baseURL and returns the status and normalized body.
func Do(ctx context.Context, client *http.Client, baseURL string, c Case) (int, json.RawMessage, error) {
	var body io.Reader
	if c.Body != "" {
		body = strings.NewReader(c.Body)
	}
	req, err := http.NewRequestWithContext(ctx, c.Method, strings.TrimRight(baseURL, "/")+c.Path, body)
	if err != nil {
		return 0, nil, err
	}
	if c.Body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	if token := TokenOf(c.Token); token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return 0, nil, err
	}
	norm, err := Normalize(raw, c.Ignore...)
	return resp.StatusCode, norm, err
}

// Serve starts h on a loopback port for in-process replay.
func Serve(h http.Handler) (baseURL string, closeFn func()) {
	srv := httptest.NewServer(h)
	return srv.URL, srv.Close
}

var volatileKeys = map[string]bool{"timestamp": true, "traceID": true, "trace_id": true}

var hexTrace = regexp.MustCompile(`^[0-9a-f-]{16,}$`)

// Normalize re-encodes a JSON body with sorted keys and replaces values that
// differ on every request (server time, generated trace IDs) with markers.
// Trace IDs stored in fixtures are kept: they are data, not request noise.
func Normalize(raw []byte, ignore ...string) (json.RawMessage, error) {
	var v any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if err := dec.Decode(&v); err != nil {
		return nil, fmt.Errorf("response is not JSON: %q", truncate(raw))
	}
	skip := map[string]bool{}
	for _, k := range ignore {
		skip[k] = true
	}
	scrub(v, 0, skip)
	out, err := json.MarshalIndent(v, "", "  ")
	return out, err
}

func scrub(v any, depth int, skip map[string]bool) {
	m, ok := v.(map[string]any)
	if !ok {
		if list, ok := v.([]any); ok {
			for _, item := range list {
				scrub(item, depth+1, skip)
			}
		}
		return
	}
	for k, val := range m {
		if skip[k] {
			m[k] = "<ignored>"
			continue
		}
		if depth == 0 && volatileKeys[k] {
			if s, ok := val.(string); !ok || hexTrace.MatchString(s) || k == "timestamp" {
				m[k] = "<" + k + ">"
				continue
			}
		}
		scrub(val, depth+1, skip)
	}
}

func truncate(b []byte) string {
	if len(b) > 300 {
		return string(b[:300]) + "..."
	}
	return string(b)
}

// File is testdata/<module>.json next to this package.
func File(dir, module string) string { return filepath.Join(dir, module+".json") }

func Save(path string, recs []Recorded) error {
	data, err := json.MarshalIndent(recs, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o644)
}

func Load(path string) ([]Recorded, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var recs []Recorded
	return recs, json.Unmarshal(data, &recs)
}
