package behavior

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/httpx"
)

type Service struct {
	pool *pgxpool.Pool
	now  func() time.Time
}

func NewService(pool *pgxpool.Pool) *Service {
	return &Service{pool: pool, now: time.Now}
}

func (s *Service) Batch(ctx context.Context, userID, traceID string, rawEvents []json.RawMessage) (*BatchResult, error) {
	if len(rawEvents) == 0 {
		return nil, httpx.InvalidParameter("BEHAVIOR_EVENT_BATCH_EMPTY")
	}
	if len(rawEvents) > maxBatchSize {
		return nil, httpx.InvalidParameter("BEHAVIOR_EVENT_BATCH_TOO_LARGE")
	}
	traceID = strings.TrimSpace(traceID)
	if !validOptionalPostgresText(traceID, maxIdentifierBytes) {
		return nil, httpx.InvalidParameter("BEHAVIOR_TRACE_ID_INVALID")
	}

	valid := make([]Event, 0, len(rawEvents))
	rejected := make([]Rejected, 0)
	now := s.now()
	for _, rawEvent := range rawEvents {
		if len(rawEvent) > maxEventPayloadBytes {
			rejected = append(rejected, Rejected{EventID: safeEventIDFromRaw(rawEvent), Reason: "event_payload_too_large"})
			continue
		}
		event, decodeErr := decodeEvent(rawEvent)
		if decodeErr != nil {
			rejected = append(rejected, Rejected{EventID: eventIDFromRaw(rawEvent), Reason: "event_payload_invalid"})
			continue
		}
		event = normalizeEvent(event)
		if reason := validateEvent(event, now); reason != "" {
			rejected = append(rejected, Rejected{EventID: event.EventID, Reason: reason})
			continue
		}
		valid = append(valid, event)
	}

	accepted := 0
	if len(valid) > 0 {
		var err error
		accepted, err = s.insertBatch(ctx, userID, traceID, valid)
		if err != nil {
			return nil, err
		}
		if accepted < 0 || accepted > len(valid) {
			return nil, httpx.Internal("BEHAVIOR_EVENT_STORE_RESULT_INVALID")
		}
	}
	out := &BatchResult{
		AcceptedCount:  accepted,
		DuplicateCount: len(valid) - accepted,
	}
	if len(rejected) > 0 {
		out.Rejected = rejected
	}
	return out, nil
}

func (s *Service) insertBatch(ctx context.Context, userID, traceID string, events []Event) (int, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(ctx)
	accepted := 0
	for _, event := range events {
		valueJSON, err := marshalValue(event.Value)
		if err != nil {
			return 0, err
		}
		tag, err := tx.Exec(ctx, `
			insert into dashboard.app_behavior_events (
			  id, schema_version, event_id, user_id, mini_session_id, page_view_id,
			  page_id, event_type, trigger_id, source_page_id, occurred_at,
			  device_id, value, app_version, trace_id
			) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb,$14,$15)
			on conflict (event_id) do nothing
		`, uuid.NewString(), event.SchemaVersion, event.EventID, userID, event.MiniSessionID,
			nullText(event.PageViewID), event.PageID, event.EventType, event.TriggerID,
			nullText(event.SourcePageID), event.OccurredAt, nullText(event.DeviceID),
			valueJSON, event.AppVersion, nullText(traceID))
		if err != nil {
			return 0, httpx.Internal("BEHAVIOR_EVENT_STORE_FAILED")
		}
		accepted += int(tag.RowsAffected())
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, httpx.Internal("BEHAVIOR_EVENT_STORE_FAILED")
	}
	return accepted, nil
}

func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}
