// Package contract records HotGo's responses for a fixed set of requests and
// replays the same requests against mojing-backend, so a route is switched over
// only when both servers answer alike on identical data.
//
// scripts/contract/record.sh seeds a throwaway database, starts HotGo on it
// and writes testdata/<module>.json; the replay test seeds the same data and
// compares mojing-backend's answers with that file. Where mojing-backend
// answers differently on purpose, the module lists a Deviation with the
// reason and the expected answer.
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
	"strings"

	"github.com/google/go-cmp/cmp"
	"github.com/google/go-cmp/cmp/cmpopts"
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
	Name       string
	Seed       func(ctx context.Context, db *pgxpool.Pool) error
	Cases      []Case
	Deviations map[string]Deviation
}

// Deviation is a case where mojing-backend deliberately answers differently
// from HotGo. Response is the expected answer (HTTP status unchanged).
type Deviation struct {
	Reason   string
	Response string
}

// Want is the answer mojing-backend must give for r.
func (m Module) Want(r Recorded) json.RawMessage {
	if d, ok := m.Deviations[r.Name]; ok {
		return json.RawMessage(d.Response)
	}
	return r.Response
}

// Do sends c to baseURL and returns the status and body.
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
	return resp.StatusCode, raw, err
}

// Serve starts h on a loopback port for in-process replay.
func Serve(h http.Handler) (baseURL string, closeFn func()) {
	srv := httptest.NewServer(h)
	return srv.URL, srv.Close
}

// volatile keys differ on every request: server time and the generated trace.
var volatile = []string{"timestamp", "traceID"}

// Diff compares two JSON bodies, ignoring the volatile keys and ignore at
// any depth; it is empty when they match.
func Diff(want, got []byte, ignore ...string) (string, error) {
	var w, g any
	if err := decode(want, &w); err != nil {
		return "", fmt.Errorf("expected response: %w", err)
	}
	if err := decode(got, &g); err != nil {
		return "", fmt.Errorf("response is not JSON: %q", truncate(got))
	}
	skip := map[string]bool{}
	for _, k := range append(volatile, ignore...) {
		skip[k] = true
	}
	return cmp.Diff(w, g, cmpopts.IgnoreMapEntries(func(k string, _ any) bool { return skip[k] })), nil
}

func decode(raw []byte, v *any) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	return dec.Decode(v)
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

// Check compares answers with the recording of m; it lists every mismatch.
func Check(m Module, recorded []Recorded, answer func(Case) (int, json.RawMessage, error)) []string {
	var problems []string
	for _, want := range recorded {
		status, got, err := answer(want.Case)
		if err != nil {
			problems = append(problems, fmt.Sprintf("%s: %v", want.Name, err))
			continue
		}
		diff, err := Diff(m.Want(want), got, want.Ignore...)
		if err != nil {
			problems = append(problems, fmt.Sprintf("%s: %v", want.Name, err))
			continue
		}
		if status != want.Status || diff != "" {
			problems = append(problems, fmt.Sprintf("%s %s %s: status %d, want %d (-want +got)\n%s",
				want.Name, want.Method, want.Path, status, want.Status, diff))
		}
	}
	return problems
}
