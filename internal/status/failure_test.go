package status

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/config"
	"mojing-backend/internal/push"
)

func TestStateMachineHidesTwiceThenShows(t *testing.T) {
	state := stateRunning
	var actions []serviceAction
	for i := 0; i < 4; i++ {
		var action serviceAction
		state, action = stepService(state, eventFailed)
		actions = append(actions, action)
	}
	want := []serviceAction{actionRetry, actionRetry, actionShow, actionShow}
	for i := range want {
		if actions[i] != want[i] {
			t.Fatalf("actions = %v", actions)
		}
	}
	if eventFromErrorCode("DEEP_RESEARCH_TIMEOUT") != eventTimeout || eventFromErrorCode("X") != eventFailed {
		t.Fatal("event mapping")
	}
	if parseServiceState("garbage") != stateRunning || parseServiceState("retry_2") != stateRetry2 {
		t.Fatal("parse")
	}
}

func TestNextRetryTaskIDIsStable(t *testing.T) {
	a := nextRetryTaskID("u", "t", "auto-retry:t:1")
	if a != nextRetryTaskID(" u ", "t", "auto-retry:t:1") || len(a) != 32 || strings.Contains(a, "-") {
		t.Fatalf("id = %s", a)
	}
}

type fakeFailures struct {
	state      serviceState
	found      bool
	stateErr   error
	remembered []serviceState
	silenced   []string
	stuck      []stuckTask
	requested  []byte
}

func (f *fakeFailures) ServiceState(context.Context, string) (serviceState, bool, error) {
	return f.state, f.found, f.stateErr
}
func (f *fakeFailures) RememberNextState(_ context.Context, _, _ string, _, next serviceState) error {
	f.remembered = append(f.remembered, next)
	return nil
}
func (f *fakeFailures) DeviceID(context.Context, string, string) string { return "dev-1" }
func (f *fakeFailures) SilenceFailure(_ context.Context, taskID, _, _ string) error {
	f.silenced = append(f.silenced, taskID)
	return nil
}
func (f *fakeFailures) ListStuckTasks(context.Context, time.Duration) ([]stuckTask, error) {
	return f.stuck, nil
}
func (f *fakeFailures) LatestRequested(context.Context, string) ([]byte, error) {
	return f.requested, nil
}

type fakeRecorder struct{ records []Record }

func (f *fakeRecorder) Record(_ context.Context, r Record) error {
	f.records = append(f.records, r)
	return nil
}

type fakeProducer struct{ messages []kafka.Message }

func (f *fakeProducer) Write(_ context.Context, m kafka.Message) error {
	f.messages = append(f.messages, m)
	return nil
}

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

func deepResearchSpec(baseURL string) config.StatusConsumer {
	return config.StatusConsumer{
		Topic: "deep_research", EventPrefix: "deep_research.", ConsumerName: "hotgo-deepresearch-status-consumer",
		ServiceDomain: "deep_research", TaskType: "deep_report", DisplayName: "DeepResearch",
		Events: []string{"deep_research.accepted", "deep_research.progress", "deep_research.completed", "deep_research.failed", "deep_research.cancelled"},
		Watch:  config.FailureWatch{BaseURL: baseURL, Timeout: time.Second, UnavailableCode: "DEEP_RESEARCH_UNAVAILABLE", UserMessage: "深度报告失败"},
	}
}

type fakeAgent struct {
	retry     func(context.Context, string, string, string) error
	cancelErr error
	cancels   []string
	retries   int
}

func (f *fakeAgent) RetrySilent(ctx context.Context, userID, taskID, key string) error {
	f.retries++
	if f.retry == nil {
		return nil
	}
	return f.retry(ctx, userID, taskID, key)
}

func (f *fakeAgent) Cancel(_ context.Context, _, taskID, _ string) error {
	f.cancels = append(f.cancels, taskID)
	return f.cancelErr
}

func testWorker(spec config.StatusConsumer, retry func(context.Context, string, string, string) error) (*Worker, *fakeRecorder, *fakeFailures, *fakeProducer, *push.LogPublisher) {
	producer := &fakeProducer{}
	pub := &push.LogPublisher{}
	w := NewWorker(spec, Deps{Publisher: pub, Logger: quiet, Producer: producer, Agent: &fakeAgent{retry: retry}})
	w.watch.notReadyBackoff = []time.Duration{0, 0}
	rec, fails := &fakeRecorder{}, &fakeFailures{}
	w.recorder, w.failures = rec, fails
	return w, rec, fails, producer, pub
}

func agentOf(w *Worker) *fakeAgent { return w.watch.agent.(*fakeAgent) }

const failedEvent = `{"schema_version":"1.0","msg_id":"m-f","idempotency_key":"k-f","trace_id":"t",
	"event_type":"deep_research.failed","user_id":"u-1","session_id":"s-1","task_id":"task-9",
	"payload":{"task_id":"task-9","status":"failed","error_code":"UPSTREAM","message":"boom","retryable":true}}`

func TestFirstFailureIsSilentlyRetried(t *testing.T) {
	var key string
	w, rec, fails, _, _ := testWorker(deepResearchSpec("http://unused"), func(_ context.Context, _, _, k string) error { key = k; return nil })
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 0 {
		t.Fatal("silent retry must not project the failure")
	}
	if key != "auto-retry:task-9:1" || len(fails.silenced) != 1 || fails.remembered[0] != stateRetry1 {
		t.Fatalf("key=%s silenced=%v remembered=%v", key, fails.silenced, fails.remembered)
	}
}

func TestThirdFailureIsShownWithFixedSentence(t *testing.T) {
	w, rec, fails, _, pub := testWorker(deepResearchSpec("http://unused"), func(context.Context, string, string, string) error {
		t.Fatal("must not retry")
		return nil
	})
	fails.state, fails.found = stateRetry2, true
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 1 {
		t.Fatalf("records = %d", len(rec.records))
	}
	r := rec.records[0]
	if r.Message != "深度报告失败" || r.Retryable || r.Extra["user_retry"] != false {
		t.Fatalf("record = %+v", r)
	}
	published := pub.Published()
	if len(published) != 2 || published[0].EventType != "task.changed" || published[1].EventType != "notification.created" {
		t.Fatalf("published = %+v", published)
	}
	if published[0].Channel != "user:u-1:tasks" || published[1].Channel != "user:u-1:notifications" {
		t.Fatalf("channels = %s %s", published[0].Channel, published[1].Channel)
	}
}

func TestRetryNotReadyIsRetriedThenShown(t *testing.T) {
	w, rec, fails, _, _ := testWorker(deepResearchSpec("http://unused"), func(context.Context, string, string, string) error { return agent.ErrRetryNotReady })
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if agentOf(w).retries != 3 || len(fails.silenced) != 0 || len(rec.records) != 1 || rec.records[0].Message != "深度报告失败" {
		t.Fatalf("retries=%d silenced=%v records=%+v", agentOf(w).retries, fails.silenced, rec.records)
	}
}

func TestNotReadyThenAcceptedIsSilent(t *testing.T) {
	calls := 0
	w, rec, fails, _, _ := testWorker(deepResearchSpec("http://unused"), func(context.Context, string, string, string) error {
		if calls++; calls == 1 {
			return agent.ErrRetryNotReady
		}
		return nil
	})
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 0 || len(fails.silenced) != 1 {
		t.Fatalf("records=%d silenced=%v", len(rec.records), fails.silenced)
	}
}

func TestRetryFailureShowsTheCardAndKeepsItVisible(t *testing.T) {
	w, rec, fails, _, _ := testWorker(deepResearchSpec("http://unused"), func(context.Context, string, string, string) error { return errors.New("agent down") })
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 1 || rec.records[0].Message != "深度报告失败" || len(fails.silenced) != 0 {
		t.Fatalf("records=%+v silenced=%v", rec.records, fails.silenced)
	}
}

func TestShadowProjectsFailureAsReceivedWithoutActing(t *testing.T) {
	pub := &push.LogPublisher{}
	w := NewWorker(deepResearchSpec("http://127.0.0.1:1"), Deps{Publisher: pub, Logger: quiet, Shadow: true})
	rec, fails := &fakeRecorder{}, &fakeFailures{}
	w.recorder, w.failures = rec, fails
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 1 || rec.records[0].Message != "boom" || len(fails.remembered) != 0 || len(fails.silenced) != 0 {
		t.Fatalf("records=%+v remembered=%v silenced=%v", rec.records, fails.remembered, fails.silenced)
	}
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(requestedEvent)}); err != nil {
		t.Fatalf("shadow probed the service or produced: %v", err)
	}
	fails.stuck = []stuckTask{{TaskID: "task-7", UserID: "u-1"}}
	// Live non-canceled context must still return immediately in passive shadow mode without publishing stuck timeouts.
	done := make(chan struct{})
	go func() {
		w.ScanStuck(context.Background())
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("shadow ScanStuck did not return immediately on live context")
	}
}

var timeoutEvent = strings.Replace(failedEvent, `"error_code":"UPSTREAM"`, `"error_code":"DEEP_RESEARCH_TIMEOUT"`, 1)

func TestTimeoutCancelsTheAgentTaskBeforeRetrying(t *testing.T) {
	w, rec, fails, _, _ := testWorker(deepResearchSpec(""), nil)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(timeoutEvent)}); err != nil {
		t.Fatal(err)
	}
	a := agentOf(w)
	if len(a.cancels) != 1 || a.cancels[0] != "task-9" || a.retries != 1 || len(rec.records) != 0 || len(fails.silenced) != 1 {
		t.Fatalf("cancels=%v retries=%d records=%d silenced=%v", a.cancels, a.retries, len(rec.records), fails.silenced)
	}
}

func TestTimeoutWhoseAgentTaskFinishedIsShown(t *testing.T) {
	w, rec, _, _, _ := testWorker(deepResearchSpec(""), nil)
	agentOf(w).cancelErr = agent.ErrAlreadyCompleted
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(timeoutEvent)}); err != nil {
		t.Fatal(err)
	}
	if agentOf(w).retries != 0 || len(rec.records) != 1 || rec.records[0].Status != "failed" {
		t.Fatalf("retries=%d records=%+v", agentOf(w).retries, rec.records)
	}
}

func TestStateReadErrorIsNotTreatedAsRunning(t *testing.T) {
	w, _, fails, _, _ := testWorker(deepResearchSpec("http://unused"), func(context.Context, string, string, string) error {
		t.Fatal("must not retry on unknown state")
		return nil
	})
	fails.stateErr = errors.New("db down")
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(failedEvent)}); err == nil {
		t.Fatal("db error swallowed")
	}
}

const requestedEvent = `{"schema_version":"1.0","msg_id":"m-r","idempotency_key":"k-r","trace_id":"tr",
	"event_type":"deep_research.requested","user_id":"u-1","session_id":"s-1","message_id":"msg-1",
	"payload":{"task_id":"task-7"}}`

func TestRequestedEventProbesServiceAndPublishesFailureWhenDown(t *testing.T) {
	down := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusServiceUnavailable) }))
	defer down.Close()
	w, rec, _, producer, _ := testWorker(deepResearchSpec(down.URL), nil)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(requestedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 1 || rec.records[0].Status != "requested" {
		t.Fatalf("requested not recorded: %+v", rec.records)
	}
	if len(producer.messages) != 1 {
		t.Fatalf("failed events = %d", len(producer.messages))
	}
	m := producer.messages[0]
	var body map[string]any
	_ = json.Unmarshal(m.Value, &body)
	payload := body["payload"].(map[string]any)
	if string(m.Key) != "task-7" || body["idempotency_key"] != "deep_research:task-7:deep_research.failed" ||
		payload["error_code"] != "DEEP_RESEARCH_UNAVAILABLE" || body["trace_id"] != "tr" || body["message_id"] != "msg-1" {
		t.Fatalf("failed event = %s", m.Value)
	}
}

func TestRequestedEventWithHealthyServicePublishesNothing(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {}))
	defer up.Close()
	w, _, _, producer, _ := testWorker(deepResearchSpec(up.URL), nil)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(requestedEvent)}); err != nil {
		t.Fatal(err)
	}
	if len(producer.messages) != 0 {
		t.Fatal("healthy service produced a failure")
	}
}

func TestServiceDownDetectsRefusedConnection(t *testing.T) {
	l, _ := net.Listen("tcp", "127.0.0.1:0")
	addr := l.Addr().String()
	_ = l.Close()
	down, err := serviceDown(context.Background(), &http.Client{Timeout: time.Second}, "http://"+addr)
	if err != nil || !down {
		t.Fatalf("down=%v err=%v", down, err)
	}
}

func TestStuckScanUsesLatestRequestedAndTimeoutCode(t *testing.T) {
	w, _, fails, producer, _ := testWorker(deepResearchSpec("http://unused"), nil)
	fails.stuck = []stuckTask{{TaskID: "task-7", UserID: "u-1"}}
	fails.requested = []byte(requestedEvent)
	if err := w.publishStuck(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(producer.messages) != 1 || !strings.Contains(string(producer.messages[0].Value), `"error_code":"DEEP_RESEARCH_TIMEOUT"`) ||
		!strings.Contains(string(producer.messages[0].Value), `deep_research.failed:timeout"`) {
		t.Fatalf("messages = %v", producer.messages)
	}
}

func TestEventsOutsideTheSetAreCommittedWithoutWork(t *testing.T) {
	w, rec, _, producer, _ := testWorker(deepResearchSpec(""), nil)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(requestedEvent)}); err != nil || len(rec.records) != 1 || len(producer.messages) != 0 {
		t.Fatalf("requested without probe: err=%v records=%d produced=%d", err, len(rec.records), len(producer.messages))
	}
	other := strings.Replace(requestedEvent, "deep_research.requested", "deep_research.offer_refresh", 1)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(other)}); err != nil || len(rec.records) != 1 {
		t.Fatalf("unknown event: err=%v records=%d", err, len(rec.records))
	}
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(`{}`)}); err == nil {
		t.Fatal("missing event_type accepted")
	}
	header := kafka.Message{Value: []byte(progressEnvelope), Headers: []kafka.Header{{Key: "event_type", Value: []byte("deep_research.progress")}}}
	if err := w.Handle(context.Background(), header); err == nil {
		t.Fatal("header event type should route into the deep_research parser and fail on the skin_analysis body")
	}
}

type failingPublisher struct{}

func (failingPublisher) Publish(context.Context, push.Message) error {
	return errors.New("centrifuge down")
}

func TestPushFailureDoesNotFailARecordedEvent(t *testing.T) {
	w, rec, _, _, _ := testWorker(deepResearchSpec(""), nil)
	w.publisher = failingPublisher{}
	body := strings.Replace(failedEvent, `"deep_research.failed"`, `"deep_research.completed"`, 1)
	body = strings.Replace(body, `"status":"failed"`, `"status":"completed","content_id":"c-1"`, 1)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(body)}); err != nil {
		t.Fatal(err)
	}
	if len(rec.records) != 1 {
		t.Fatal("not recorded")
	}
}
