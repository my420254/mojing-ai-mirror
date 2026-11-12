// Package agent calls mojing_agent's internal HTTP API.
package agent

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

var (
	// ErrRetryNotReady means the Agent has not marked the task failed or
	// cancelled yet (409 TASK_NOT_RETRYABLE).
	ErrRetryNotReady = errors.New("agent task is not retryable yet")
	// ErrAlreadyCompleted means the Agent finished the task (409 TASK_ALREADY_COMPLETED).
	ErrAlreadyCompleted = errors.New("agent task already completed")
	// ErrNotConfigured means the base URL or the projection token is missing.
	ErrNotConfigured = errors.New("agent task actions are not configured")
	// ErrUnreachable wraps transport failures: the Agent may or may not
	// have acted.
	ErrUnreachable = errors.New("agent unreachable")
	// ErrInvalidResponse means a 200 without a task_id.
	ErrInvalidResponse = errors.New("agent returned an invalid task action response")
)

// RejectedError is any non-200 answer. Detail is the Agent's {"detail": ...}.
type RejectedError struct {
	Status int
	Detail string
}

func (e *RejectedError) Error() string {
	return fmt.Sprintf("agent task action status %d %s", e.Status, e.Detail)
}

// Outcome is the Agent's answer to a task action. For retry, TaskID is the
// follow-up task.
type Outcome struct {
	TaskID string `json:"task_id"`
	Status string `json:"status"`
}

type Client struct {
	BaseURL string
	Token   string
	HTTP    *http.Client
}

func NewClient(baseURL, token string) *Client {
	return &Client{BaseURL: strings.TrimRight(strings.TrimSpace(baseURL), "/"), Token: token, HTTP: &http.Client{Timeout: 30 * time.Second}}
}

// RetrySilent asks the Agent to retry a failed or cancelled task without
// pushing a new card. The next requested event creates the follow-up task.
func (c *Client) RetrySilent(ctx context.Context, userID, taskID, idempotencyKey string) error {
	_, err := c.Act(ctx, "retry", userID, taskID, idempotencyKey)
	return conflict(err)
}

// Cancel stops a task in the Agent. Cancelling a failed or cancelled task is
// a no-op there, so it is safe to repeat.
func (c *Client) Cancel(ctx context.Context, userID, taskID, idempotencyKey string) error {
	_, err := c.Act(ctx, "cancel", userID, taskID, idempotencyKey)
	return conflict(err)
}

// conflict maps the Agent's 409 details the worker reacts to.
func conflict(err error) error {
	var rejected *RejectedError
	if !errors.As(err, &rejected) || rejected.Status != http.StatusConflict {
		return err
	}
	switch rejected.Detail {
	case "TASK_NOT_RETRYABLE":
		return ErrRetryNotReady
	case "TASK_ALREADY_COMPLETED":
		return ErrAlreadyCompleted
	}
	return err
}

// Act posts /internal/tasks/{taskID}/{action} (retry or cancel).
func (c *Client) Act(ctx context.Context, action, userID, taskID, idempotencyKey string) (Outcome, error) {
	start := time.Now()
	out, err := c.act(ctx, action, userID, taskID, idempotencyKey)
	observe(action, err, time.Since(start))
	return out, err
}

func (c *Client) act(ctx context.Context, action, userID, taskID, idempotencyKey string) (Outcome, error) {
	userID, taskID, idempotencyKey = strings.TrimSpace(userID), strings.TrimSpace(taskID), strings.TrimSpace(idempotencyKey)
	if userID == "" || taskID == "" || idempotencyKey == "" || len(idempotencyKey) > 200 {
		return Outcome{}, fmt.Errorf("task %s arguments are invalid", action)
	}
	if c == nil || c.BaseURL == "" || c.Token == "" {
		return Outcome{}, ErrNotConfigured
	}
	body, _ := json.Marshal(map[string]string{"user_id": userID, "idempotency_key": idempotencyKey})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost,
		c.BaseURL+"/internal/tasks/"+url.PathEscape(taskID)+"/"+action, bytes.NewReader(body))
	if err != nil {
		return Outcome{}, err
	}
	req.Header.Set("Authorization", "Bearer "+c.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return Outcome{}, fmt.Errorf("%w: %w", ErrUnreachable, err)
	}
	defer resp.Body.Close()
	limited := io.LimitReader(resp.Body, 8192)
	if resp.StatusCode != http.StatusOK {
		var reply struct {
			Detail string `json:"detail"`
		}
		_ = json.NewDecoder(limited).Decode(&reply)
		return Outcome{}, &RejectedError{Status: resp.StatusCode, Detail: reply.Detail}
	}
	var out Outcome
	if json.NewDecoder(limited).Decode(&out) != nil || out.TaskID == "" {
		return Outcome{}, ErrInvalidResponse
	}
	return out, nil
}
