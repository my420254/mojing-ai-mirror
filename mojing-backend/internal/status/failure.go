package status

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"mojing-backend/internal/dbutil"
	"net"
	"net/http"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/google/uuid"
	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/platform"
)

// The four external services share one failure state machine.
//
//	running + failed/timeout → retry_1, hide the card and retry
//	retry_1 + failed/timeout → retry_2, hide the card and retry
//	retry_2 + failed/timeout → shown, show the fixed sentence
//
// When the user closes the card and types again, that is a new task starting
// from running.
type serviceState string
type serviceEvent string
type serviceAction string

const (
	stateRunning serviceState = "running"
	stateRetry1  serviceState = "retry_1"
	stateRetry2  serviceState = "retry_2"
	stateShown   serviceState = "shown"

	eventFailed  serviceEvent = "failed"
	eventTimeout serviceEvent = "timeout"

	actionRetry serviceAction = "retry"
	actionShow  serviceAction = "show"

	stuckScanEvery = time.Minute
)

func parseServiceState(raw string) serviceState {
	switch s := serviceState(strings.TrimSpace(raw)); s {
	case stateRetry1, stateRetry2, stateShown:
		return s
	}
	return stateRunning
}

func stepService(state serviceState, event serviceEvent) (serviceState, serviceAction) {
	if event != eventFailed && event != eventTimeout {
		return state, actionShow
	}
	switch state {
	case stateRunning:
		return stateRetry1, actionRetry
	case stateRetry1:
		return stateRetry2, actionRetry
	}
	return stateShown, actionShow
}

func retryAttemptOf(state serviceState) int {
	switch state {
	case stateRetry1:
		return 2
	case stateRetry2, stateShown:
		return 3
	}
	return 1
}

func retryKey(taskID string, state serviceState) string {
	return fmt.Sprintf("auto-retry:%s:%d", taskID, retryAttemptOf(state))
}

func eventFromErrorCode(code string) serviceEvent {
	if strings.HasSuffix(strings.TrimSpace(code), "_TIMEOUT") {
		return eventTimeout
	}
	return eventFailed
}

// nextRetryTaskID must stay equal to the Agent's derivation of the follow-up
// task id.
func nextRetryTaskID(userID, taskID, idempotencyKey string) string {
	name := "mojing:" + strings.TrimSpace(userID) + ":" + strings.TrimSpace(taskID) + ":" + strings.TrimSpace(idempotencyKey)
	return strings.ReplaceAll(uuid.NewSHA1(uuid.NameSpaceURL, []byte(name)).String(), "-", "")
}

// failureStore is the part of Store the failure path uses; tests fake it.
type failureStore interface {
	ServiceState(ctx context.Context, taskID string) (serviceState, bool, error)
	RememberNextState(ctx context.Context, userID, taskID string, current, next serviceState) error
	DeviceID(ctx context.Context, userID, sessionID string) string
	SilenceFailure(ctx context.Context, taskID, errorCode, message string) error
	ListStuckTasks(ctx context.Context, olderThan time.Duration) ([]stuckTask, error)
	LatestRequested(ctx context.Context, taskID string) ([]byte, error)
}

type producer interface {
	Write(ctx context.Context, message kafka.Message) error
}

// TaskAgent is the part of the Agent API the failure path uses.
type TaskAgent interface {
	RetrySilent(ctx context.Context, userID, taskID, key string) error
	Cancel(ctx context.Context, userID, taskID, key string) error
}

// watch drives timeouts and silent retries for one service. endpoint is the
// optional health probe; without it no "service down" failure is produced,
// but timeouts still are.
type watch struct {
	producer        producer
	agent           TaskAgent
	client          *http.Client
	endpoint        string
	requestedEvent  string
	failedEvent     string
	unavailableCode string
	userMessage     string
	stuckAfter      time.Duration
	notReadyBackoff []time.Duration
	passive         bool
}

type failure struct {
	TaskID    string
	UserID    string
	SessionID string
	ErrorCode string
	Message   string
}

func failureFrom(body []byte) failure {
	var env struct {
		TaskID    string `json:"task_id"`
		UserID    string `json:"user_id"`
		SessionID string `json:"session_id"`
		Payload   struct {
			TaskID    string `json:"task_id"`
			ErrorCode string `json:"error_code"`
			Message   string `json:"message"`
		} `json:"payload"`
	}
	if json.Unmarshal(body, &env) != nil {
		return failure{}
	}
	return failure{
		TaskID:    strings.TrimSpace(dbutil.FirstText(env.TaskID, env.Payload.TaskID)),
		UserID:    strings.TrimSpace(env.UserID),
		SessionID: strings.TrimSpace(env.SessionID),
		ErrorCode: strings.TrimSpace(env.Payload.ErrorCode),
		Message:   strings.TrimSpace(env.Payload.Message),
	}
}

// prepareFailure handles a failed event. The first two failures are hidden
// and retried silently (skip=true, nothing is projected). The third, or a
// retry that cannot be started, is delivered with the fixed user sentence.
//
// The Agent retries only a failed or cancelled task. A timed-out task is
// still running there, so it is cancelled first. The card is hidden only
// after the retry is accepted; otherwise the user would be left with a hidden
// task that nothing retries.
func (w *Worker) prepareFailure(ctx context.Context, body []byte, headerTaskID string) (out []byte, skip bool, err error) {
	info := failureFrom(body)
	if info.TaskID == "" {
		info.TaskID = headerTaskID
	}
	state, found, err := w.failures.ServiceState(ctx, info.TaskID)
	if err != nil {
		return nil, false, fmt.Errorf("read service state: %w", err)
	}
	if !found {
		state = stateRunning
	}
	event := eventFromErrorCode(info.ErrorCode)
	next, action := stepService(state, event)
	w.logger.WarnContext(ctx, "service failure",
		"task_id", info.TaskID, "user_id", info.UserID, "session_id", info.SessionID,
		"device_id", w.failures.DeviceID(ctx, info.UserID, info.SessionID),
		"error_code", info.ErrorCode, "message", info.Message,
		"state", state, "event", event, "next", next, "action", action)
	show := func() ([]byte, bool, error) {
		out, err := rewriteFailedUserMessage(body, w.watch.userMessage)
		return out, false, err
	}
	if action == actionShow {
		return show()
	}
	if event == eventTimeout {
		if err := w.watch.agent.Cancel(ctx, info.UserID, info.TaskID, "auto-cancel:"+info.TaskID); err != nil {
			w.logger.WarnContext(ctx, "cannot cancel timed-out task, showing the failure", "task_id", info.TaskID, "err", err)
			return show()
		}
	}
	// Stored before the retry: the follow-up task may fail before this
	// handler returns, and its failure must continue the count.
	if err := w.failures.RememberNextState(ctx, info.UserID, info.TaskID, state, next); err != nil {
		return nil, false, err
	}
	if err := w.retryWhenReady(ctx, info, retryKey(info.TaskID, state)); err != nil {
		w.logger.WarnContext(ctx, "silent retry failed, showing the failure", "task_id", info.TaskID, "err", err)
		return show()
	}
	if err := w.failures.SilenceFailure(ctx, info.TaskID, info.ErrorCode, info.Message); err != nil {
		return nil, false, err
	}
	return nil, true, nil
}

// retryWhenReady covers the short window in which the service's failed event
// has reached this worker before the Agent marked its own task failed.
func (w *Worker) retryWhenReady(ctx context.Context, info failure, key string) error {
	err := w.watch.agent.RetrySilent(ctx, info.UserID, info.TaskID, key)
	for _, wait := range w.watch.notReadyBackoff {
		if !errors.Is(err, agent.ErrRetryNotReady) {
			break
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(wait):
		}
		err = w.watch.agent.RetrySilent(ctx, info.UserID, info.TaskID, key)
	}
	return err
}

func rewriteFailedUserMessage(body []byte, userMessage string) ([]byte, error) {
	var env map[string]any
	if err := json.Unmarshal(body, &env); err != nil {
		return nil, err
	}
	payload, _ := env["payload"].(map[string]any)
	if payload == nil {
		payload = map[string]any{}
		env["payload"] = payload
	}
	payload["message"] = userMessage
	payload["retryable"] = false
	extra, _ := payload["extra"].(map[string]any)
	if extra == nil {
		extra = map[string]any{}
		payload["extra"] = extra
	}
	extra["user_retry"] = false
	return json.Marshal(env)
}

// publishIfServiceDown probes the service when its requested event arrives
// and produces a failed event when it is unreachable.
func (w *Worker) publishIfServiceDown(ctx context.Context, body []byte) error {
	if w.watch.endpoint == "" || w.watch.passive {
		return nil
	}
	down, err := serviceDown(ctx, w.watch.client, w.watch.endpoint)
	if err != nil || !down {
		return err
	}
	failed, taskID, err := buildFailedMessage(body, w.watch, time.Now().UTC(), w.watch.unavailableCode, "外部服务不可用", "")
	if err != nil {
		w.logger.WarnContext(ctx, "failure event skipped", "err", err)
		return nil
	}
	return w.sendFailed(ctx, taskID, failed)
}

func (w *Worker) sendFailed(ctx context.Context, taskID string, body []byte) error {
	headers := []kafka.Header{
		{Key: "event_type", Value: []byte(w.watch.failedEvent)},
		{Key: "task_id", Value: []byte(taskID)},
	}
	traceID := strings.TrimSpace(platform.TraceID(ctx))
	if traceID == "" {
		var env struct {
			TraceID string `json:"trace_id"`
		}
		if json.Unmarshal(body, &env) == nil {
			traceID = strings.TrimSpace(env.TraceID)
		}
	}
	if traceID != "" {
		headers = append(headers,
			kafka.Header{Key: "trace_id", Value: []byte(traceID)},
			kafka.Header{Key: "X-Trace-Id", Value: []byte(traceID)},
		)
	}
	err := w.watch.producer.Write(ctx, kafka.Message{
		Key:     []byte(taskID),
		Value:   body,
		Headers: headers,
	})
	if err != nil {
		return fmt.Errorf("publish %s for task %s: %w", w.watch.failedEvent, taskID, err)
	}
	return nil
}

// ScanStuck runs until ctx ends, producing a timeout failure for each task
// whose status has not changed for the configured timeout.
func (w *Worker) ScanStuck(ctx context.Context) {
	if w.watch.passive || ctx.Err() != nil {
		return
	}
	ticker := time.NewTicker(stuckScanEvery)
	defer ticker.Stop()
	for {
		if ctx.Err() != nil {
			return
		}
		if err := w.publishStuck(ctx); err != nil && ctx.Err() == nil {
			w.logger.WarnContext(ctx, "stuck-task scan failed", "err", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (w *Worker) publishStuck(ctx context.Context) error {
	tasks, err := w.failures.ListStuckTasks(ctx, w.watch.stuckAfter)
	if err != nil {
		return err
	}
	for _, task := range tasks {
		source, err := w.failures.LatestRequested(ctx, task.TaskID)
		if err != nil {
			return err
		}
		if len(source) == 0 {
			source = []byte(fmt.Sprintf(`{"task_id":%q,"user_id":%q,"session_id":%q,"payload":{"task_id":%q}}`,
				task.TaskID, task.UserID, task.SessionID, task.TaskID))
		}
		body, taskID, err := buildFailedMessage(source, w.watch, time.Now().UTC(), timeoutCode(w.watch.unavailableCode), "外部服务超时", "timeout")
		if err != nil {
			w.logger.WarnContext(ctx, "timeout event skipped", "task_id", task.TaskID, "err", err)
			continue
		}
		if err := w.sendFailed(ctx, taskID, body); err != nil {
			return err
		}
		w.logger.WarnContext(ctx, "task timed out", "task_id", task.TaskID, "user_id", task.UserID, "session_id", task.SessionID)
	}
	return nil
}

var downErrors = []string{
	"connection refused", "actively refused", "connectex", "connection reset", "no such host",
	"network is unreachable", "i/o timeout", "timeout awaiting response", "context deadline exceeded",
}

func serviceDown(ctx context.Context, client *http.Client, endpoint string) (bool, error) {
	rc := platform.NewRestyClient("", 5*time.Second)
	if client != nil {
		rc = resty.NewWithClient(client)
	}
	resp, err := rc.SetResponseBodyLimit(64 << 10).R().SetContext(ctx).Get(endpoint)
	if err != nil {
		var netErr net.Error
		if errors.As(err, &netErr) && netErr.Timeout() {
			return true, nil
		}
		msg := strings.ToLower(err.Error())
		for _, needle := range downErrors {
			if strings.Contains(msg, needle) {
				return true, nil
			}
		}
		return false, err
	}
	switch resp.StatusCode() {
	case http.StatusBadGateway, http.StatusServiceUnavailable, http.StatusGatewayTimeout:
		return true, nil
	}
	return false, nil
}

func buildFailedMessage(source []byte, wt *watch, now time.Time, errorCode, message, keySuffix string) ([]byte, string, error) {
	var req struct {
		TaskID    string `json:"task_id"`
		MessageID string `json:"message_id"`
		TraceID   string `json:"trace_id"`
		UserID    string `json:"user_id"`
		SessionID string `json:"session_id"`
		Payload   struct {
			TaskID string `json:"task_id"`
		} `json:"payload"`
	}
	if err := json.Unmarshal(source, &req); err != nil {
		return nil, "", fmt.Errorf("parse %s: %w", wt.requestedEvent, err)
	}
	taskID := strings.TrimSpace(dbutil.FirstText(req.TaskID, req.Payload.TaskID))
	if taskID == "" {
		return nil, "", fmt.Errorf("task_id is required")
	}
	key := strings.TrimSuffix(wt.failedEvent, ".failed") + ":" + taskID + ":" + wt.failedEvent
	if s := strings.TrimSpace(keySuffix); s != "" {
		key += ":" + s
	}
	body, err := json.Marshal(map[string]any{
		"schema_version":  "1.0",
		"msg_id":          uuid.Must(uuid.NewV7()).String(),
		"task_id":         taskID,
		"message_id":      strings.TrimSpace(dbutil.FirstText(req.MessageID, taskID)),
		"idempotency_key": key,
		"trace_id":        strings.TrimSpace(dbutil.FirstText(req.TraceID, taskID)),
		"timestamp":       now.UTC().Format("2006-01-02T15:04:05Z"),
		"producer":        "hotgo",
		"event_type":      wt.failedEvent,
		"user_id":         strings.TrimSpace(req.UserID),
		"session_id":      strings.TrimSpace(req.SessionID),
		"payload": map[string]any{
			"task_id": taskID, "error_code": errorCode, "message": message, "retryable": true, "status": "failed",
		},
	})
	return body, taskID, err
}

func timeoutCode(unavailableCode string) string {
	return strings.Replace(unavailableCode, "_UNAVAILABLE", "_TIMEOUT", 1)
}
