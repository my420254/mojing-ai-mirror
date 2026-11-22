package status

import (
	"strings"
	"testing"
)

const progressEnvelope = `{
	"schema_version": "1.0",
	"msg_id": "msg-1",
	"idempotency_key": "skin_analysis:task-1:progress:image_analysis",
	"trace_id": "trace-1",
	"timestamp": "2026-06-29T00:00:00Z",
	"producer": "skinprocessor",
	"event_type": "skin_analysis.progress",
	"user_id": "10086",
	"payload": {
		"task_id": "task-1",
		"external_task_id": "skinprocessor-task-1",
		"status": "progress",
		"stage": "image_analysis",
		"message": "image quality checked",
		"sequence": 3,
		"updated_at": "2026-06-29T00:01:00Z",
		"extra": {"unknown_future_field": {"kept": true}}
	}
}`

func TestParseRecordKeepsEnvelopeFieldsAndExtra(t *testing.T) {
	r, err := ParseRecord([]byte(progressEnvelope), "skin_analysis.", "kafka:skin_analysis:0:7")
	if err != nil {
		t.Fatal(err)
	}
	if r.MsgID != "msg-1" || r.TraceID != "trace-1" || r.TaskID != "task-1" || r.Status != "progress" ||
		r.Sequence != 3 || r.ExternalTaskID != "skinprocessor-task-1" || r.BrokerMessageID != "kafka:skin_analysis:0:7" {
		t.Fatalf("record = %+v", r)
	}
	if r.Extra["unknown_future_field"] == nil {
		t.Fatal("extra lost unknown_future_field")
	}
	if string(r.EnvelopeSnapshot) != progressEnvelope {
		t.Fatal("snapshot is not the original body")
	}
}

func TestParseRecordRejectsBadEnvelopes(t *testing.T) {
	cases := map[string]string{
		"msg_id is required":          `{"trace_id":"t","idempotency_key":"k","event_type":"skin_analysis.accepted"}`,
		"trace_id is required":        `{"msg_id":"m","idempotency_key":"k","event_type":"skin_analysis.accepted"}`,
		"idempotency_key is required": `{"msg_id":"m","trace_id":"t","event_type":"skin_analysis.accepted"}`,
		"unsupported event_type":      `{"msg_id":"m","trace_id":"t","idempotency_key":"k","event_type":"deep_research.accepted"}`,
		"does not match":              `{"msg_id":"m","trace_id":"t","idempotency_key":"k","event_type":"skin_analysis.accepted","payload":{"status":"failed"}}`,
		"stage is required":           `{"msg_id":"m","trace_id":"t","idempotency_key":"k","event_type":"skin_analysis.progress","payload":{}}`,
		"progress_percent":            `{"msg_id":"m","trace_id":"t","idempotency_key":"k","event_type":"skin_analysis.accepted","payload":{"progress_percent":101}}`,
		"invalid card":                `{"msg_id":"m","trace_id":"t","idempotency_key":"k","event_type":"skin_analysis.accepted","payload":{"card":{"schema_version":"9"}}}`,
	}
	for want, body := range cases {
		if _, err := ParseRecord([]byte(body), "skin_analysis.", ""); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: err = %v", want, err)
		}
	}
}

func TestParseRecordFallsBackToEnvelopeIDsAndEventStatus(t *testing.T) {
	r, err := ParseRecord([]byte(`{"msg_id":"m","trace_id":"t","idempotency_key":"k",
		"event_type":"deep_research.accepted","task_id":"env-task","message_id":"env-msg","user_id":"u","payload":{}}`),
		"deep_research.", "")
	if err != nil {
		t.Fatal(err)
	}
	if r.Status != "accepted" || r.TaskID != "env-task" || r.MessageID != "env-msg" {
		t.Fatalf("record = %+v", r)
	}
}
