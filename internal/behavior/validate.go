package behavior

import (
	"encoding/json"
	"math"
	"regexp"
	"strings"
	"time"
)

const (
	maxBatchSize                 = 100
	maxIdentifierBytes           = 128
	maxValueTextBytes            = 256
	maxAppVersionBytes           = 64
	maxEventPayloadBytes         = 4 * 1024
	maxRejectedIDExtractionBytes = 8 * 1024
)

var (
	clientIDPattern  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`)
	pageIDPattern    = regexp.MustCompile(`^(app|page\.[a-z0-9_]+(?:\.[a-z0-9_]+)*)$`)
	triggerIDPattern = regexp.MustCompile(`^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$`)
)

type Event struct {
	SchemaVersion int         `json:"schema_version"`
	EventID       string      `json:"event_id"`
	MiniSessionID string      `json:"mini_session_id"`
	PageViewID    string      `json:"page_view_id"`
	PageID        string      `json:"page_id"`
	EventType     string      `json:"event_type"`
	TriggerID     string      `json:"trigger_id"`
	SourcePageID  string      `json:"source_page_id"`
	OccurredAt    int64       `json:"occurred_at"`
	DeviceID      string      `json:"device_id"`
	Value         interface{} `json:"value"`
	AppVersion    string      `json:"app_version"`
}

type Rejected struct {
	EventID string `json:"event_id,omitempty"`
	Reason  string `json:"reason"`
}

type BatchResult struct {
	AcceptedCount  int        `json:"accepted_count"`
	DuplicateCount int        `json:"duplicate_count"`
	Rejected       []Rejected `json:"rejected,omitempty"`
}

func normalizeEvent(event Event) Event {
	event.EventID = strings.TrimSpace(event.EventID)
	event.MiniSessionID = strings.TrimSpace(event.MiniSessionID)
	event.PageViewID = strings.TrimSpace(event.PageViewID)
	event.PageID = strings.TrimSpace(event.PageID)
	event.EventType = strings.TrimSpace(event.EventType)
	event.TriggerID = strings.TrimSpace(event.TriggerID)
	event.SourcePageID = strings.TrimSpace(event.SourcePageID)
	event.DeviceID = strings.TrimSpace(event.DeviceID)
	event.AppVersion = strings.TrimSpace(event.AppVersion)
	return event
}

func decodeEvent(raw json.RawMessage) (Event, error) {
	var event Event
	err := json.Unmarshal(raw, &event)
	return event, err
}

func eventIDFromRaw(raw json.RawMessage) string {
	var envelope struct {
		EventID interface{} `json:"event_id"`
	}
	if err := json.Unmarshal(raw, &envelope); err != nil {
		return ""
	}
	eventID, ok := envelope.EventID.(string)
	if !ok {
		return ""
	}
	eventID = strings.TrimSpace(eventID)
	if !validPostgresText(eventID, maxIdentifierBytes) {
		return ""
	}
	return eventID
}

func safeEventIDFromRaw(raw json.RawMessage) string {
	if len(raw) > maxRejectedIDExtractionBytes {
		return ""
	}
	return eventIDFromRaw(raw)
}

func validateEvent(event Event, now time.Time) string {
	if event.SchemaVersion != 1 {
		return "schema_version_invalid"
	}
	if !validClientID(event.EventID) {
		return "event_id_invalid"
	}
	if !validClientID(event.MiniSessionID) {
		return "mini_session_id_invalid"
	}
	if !validPageID(event.PageID) {
		return "page_id_invalid"
	}
	if event.EventType != "enter" && event.EventType != "leave" && event.EventType != "action" {
		return "event_type_invalid"
	}
	if !triggerIDPattern.MatchString(event.TriggerID) || len(event.TriggerID) > maxIdentifierBytes {
		return "trigger_id_invalid"
	}
	if event.PageID == "app" {
		if event.PageViewID != "" && !validClientID(event.PageViewID) {
			return "page_view_id_invalid"
		}
	} else if !validClientID(event.PageViewID) {
		return "page_view_id_required"
	}
	if event.SourcePageID != "" && !validPageID(event.SourcePageID) {
		return "source_page_id_invalid"
	}
	if event.OccurredAt < time.Date(2020, 1, 1, 0, 0, 0, 0, time.UTC).UnixMilli() || event.OccurredAt > now.Add(24*time.Hour).UnixMilli() {
		return "occurred_at_invalid"
	}
	if event.DeviceID != "" && !validPostgresText(event.DeviceID, maxIdentifierBytes) {
		return "device_id_invalid"
	}
	if !validPostgresText(event.AppVersion, maxAppVersionBytes) {
		return "app_version_invalid"
	}
	if !validBehaviorValue(event.Value) {
		return "value_invalid"
	}
	if reason := validateKnownAction(event); reason != "" {
		return reason
	}
	return ""
}

func validateKnownAction(event Event) string {
	switch event.TriggerID {
	case "device_detail.light_brightness_change", "device_detail.volume_change":
		if event.DeviceID == "" {
			return "device_id_required"
		}
		value, ok := numberValue(event.Value)
		if !ok || value < 0 || value > 100 {
			return "value_out_of_range"
		}
	case "device_detail.light_temperature_change":
		if event.DeviceID == "" {
			return "device_id_required"
		}
		value, ok := numberValue(event.Value)
		if !ok || value < 2700 || value > 6500 {
			return "value_out_of_range"
		}
	case "profile.notification_change":
		if _, ok := event.Value.(bool); !ok {
			return "value_type_invalid"
		}
	}
	return ""
}

func validClientID(value string) bool {
	return len(value) <= maxIdentifierBytes && clientIDPattern.MatchString(value)
}

func validPageID(value string) bool {
	return len(value) <= maxIdentifierBytes && pageIDPattern.MatchString(value)
}

func validPostgresText(value string, maxBytes int) bool {
	return value != "" && len(value) <= maxBytes && !strings.ContainsRune(value, '\x00')
}

func validOptionalPostgresText(value string, maxBytes int) bool {
	return value == "" || validPostgresText(value, maxBytes)
}

func validBehaviorValue(value interface{}) bool {
	switch typed := value.(type) {
	case nil, bool:
		return true
	case string:
		return len(typed) <= maxValueTextBytes && !strings.ContainsRune(typed, '\x00')
	case json.Number:
		parsed, err := typed.Float64()
		return err == nil && !math.IsNaN(parsed) && !math.IsInf(parsed, 0)
	case float64:
		return !math.IsNaN(typed) && !math.IsInf(typed, 0)
	case float32:
		return !math.IsNaN(float64(typed)) && !math.IsInf(float64(typed), 0)
	case int, int8, int16, int32, int64, uint, uint8, uint16, uint32, uint64:
		return true
	default:
		return false
	}
}

func numberValue(value interface{}) (float64, bool) {
	switch typed := value.(type) {
	case json.Number:
		parsed, err := typed.Float64()
		return parsed, err == nil
	case float64:
		return typed, true
	case float32:
		return float64(typed), true
	case int:
		return float64(typed), true
	case int8:
		return float64(typed), true
	case int16:
		return float64(typed), true
	case int32:
		return float64(typed), true
	case int64:
		return float64(typed), true
	case uint:
		return float64(typed), true
	case uint8:
		return float64(typed), true
	case uint16:
		return float64(typed), true
	case uint32:
		return float64(typed), true
	case uint64:
		return float64(typed), true
	default:
		return 0, false
	}
}

func marshalValue(value interface{}) (any, error) {
	if value == nil {
		return nil, nil
	}
	encoded, err := json.Marshal(value)
	if err != nil {
		return nil, err
	}
	return string(encoded), nil
}
