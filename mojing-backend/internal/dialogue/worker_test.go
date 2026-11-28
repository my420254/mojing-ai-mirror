package dialogue

import (
	"context"
	"io"
	"log/slog"
	"testing"

	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/push"
)

type owners struct {
	owner *Owner
	seen  []string
}

func (o *owners) CurrentOwner(_ context.Context, deviceID, sessionID string) (*Owner, error) {
	o.seen = append(o.seen, deviceID+"|"+sessionID)
	return o.owner, nil
}

func newWorker(owner *Owner) (*Worker, *push.LogPublisher, *owners) {
	pub := &push.LogPublisher{}
	o := &owners{owner: owner}
	return &Worker{Owners: o, Publisher: pub, Logger: slog.New(slog.NewTextHandler(io.Discard, nil))}, pub, o
}

var current = &Owner{DeviceID: "dev-1", UserID: "user-1", BindingID: "bind-1"}

func TestChangedEventGoesToCurrentOwner(t *testing.T) {
	w, pub, _ := newWorker(current)
	err := w.Handle(context.Background(), kafka.Message{Value: []byte(`{"msg_id":"m1","trace_id":"t1","event_type":"hardware_dialogue.changed",
		"user_id":"user-1","session_id":"main:dev-1","message_id":"msg-9","payload":{"device_id":"dev-1","updated_at":"2026-11-12T08:00:00Z"}}`)})
	if err != nil {
		t.Fatal(err)
	}
	got := pub.Published()
	if len(got) != 1 || got[0].Channel != "user:user-1:messages" || got[0].EventType != "messages.changed" {
		t.Fatalf("published = %+v", got)
	}
	data := got[0].Data["data"].(map[string]any)
	if data["action"] != "hardware_dialogue_changed" || data["message_id"] != "msg-9" || data["assistant_message_id"] != "msg-9" || data["sync_path"] != syncPath {
		t.Fatalf("data = %v", data)
	}
}

func TestChunkCarriesTextAndPersisted(t *testing.T) {
	w, pub, _ := newWorker(current)
	err := w.Handle(context.Background(), kafka.Message{Value: []byte(`{"msg_id":"m2","event_type":"hardware_dialogue.chunk",
		"session_id":"main:dev-1","owner_user_id":"user-1","binding_id":"bind-1",
		"payload":{"device_id":"dev-1","text":"你好","final":true,"persisted":false,"seq":4,"ingress_id":"in-1"}}`)})
	if err != nil {
		t.Fatal(err)
	}
	got := pub.Published()
	data := got[0].Data["data"].(map[string]any)
	if got[0].EventType != "messages.chunk" || data["text"] != "你好" || data["final"] != true || data["persisted"] != false || data["seq"] != int64(4) {
		t.Fatalf("published = %+v", got)
	}
}

func TestUnownedAndStaleEventsAreDropped(t *testing.T) {
	w, pub, _ := newWorker(nil)
	if err := w.Handle(context.Background(), kafka.Message{Value: []byte(`{"msg_id":"m","event_type":"hardware_dialogue.changed","session_id":"main:dev-1","user_id":"user-1"}`)}); err != nil {
		t.Fatal(err)
	}
	w, pub2, _ := newWorker(current)
	for _, body := range []string{
		`{"msg_id":"m","event_type":"hardware_dialogue.changed","session_id":"main:dev-1","user_id":"old-owner"}`,
		`{"msg_id":"m","event_type":"hardware_dialogue.changed","session_id":"main:dev-1","user_id":"user-1","binding_id":"old-binding"}`,
	} {
		if err := w.Handle(context.Background(), kafka.Message{Value: []byte(body)}); err != nil {
			t.Fatal(err)
		}
	}
	if len(pub.Published())+len(pub2.Published()) != 0 {
		t.Fatal("dropped events were published")
	}
}

func TestMalformedEventsGoToDLQ(t *testing.T) {
	w, _, _ := newWorker(current)
	for _, body := range []string{`not json`, `{"event_type":"other"}`, `{"event_type":"hardware_dialogue.changed","session_id":"main:dev-1"}`} {
		if err := w.Handle(context.Background(), kafka.Message{Value: []byte(body)}); err == nil {
			t.Errorf("accepted %s", body)
		}
	}
}

func TestPostgresOwnersRejectsMismatchedSessionAndNilDB(t *testing.T) {
	owner, err := PostgresOwners{}.CurrentOwner(context.Background(), "dev-1", "main:dev-2")
	if err != nil || owner != nil {
		t.Fatalf("owner=%v err=%v", owner, err)
	}
	owner, err = PostgresOwners{}.CurrentOwner(context.Background(), "", "chat:abc")
	if err != nil || owner != nil {
		t.Fatalf("owner=%v err=%v", owner, err)
	}
	if _, err := (PostgresOwners{}).CurrentOwner(context.Background(), "dev-1", "main:dev-1"); err == nil {
		t.Fatal("expected explicit error when PostgresOwners.DB is nil")
	}
	// Worker with nil Logger must not panic when dropping unowned or stale events.
	wNilLogger := &Worker{Owners: &owners{owner: nil}, Publisher: &push.LogPublisher{}}
	if err := wNilLogger.Handle(context.Background(), kafka.Message{Value: []byte(`{"msg_id":"m","event_type":"hardware_dialogue.changed","session_id":"main:dev-1","user_id":"u1"}`)}); err != nil {
		t.Fatalf("nil Logger Handle failed: %v", err)
	}
}
