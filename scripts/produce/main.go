// Command produce writes a smoke-test task to deep_research: accepted, a
// malformed record, then completed, all keyed by the task id. It prints the
// task id. Brokers default to the local cluster:
//
//	go run ./scripts/produce [host:port,...]
package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/mq"
)

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	brokers := "127.0.0.1:9092,127.0.0.1:9093,127.0.0.1:9094"
	if len(os.Args) > 1 {
		brokers = os.Args[1]
	}
	w, err := mq.NewWriter(mq.Settings{Brokers: strings.Split(brokers, ",")}, "deep_research")
	if err != nil {
		fail(err)
	}
	defer w.Close()
	user, task := uuid.NewString(), "smoke-"+uuid.NewString()[:8]
	envelope := func(status, extra string) []byte {
		return []byte(fmt.Sprintf(`{"schema_version":"1.0","msg_id":%q,"idempotency_key":"smoke:%s:%s","trace_id":"smoke-%s",
			"timestamp":%q,"producer":"smoke","event_type":"deep_research.%s","user_id":%q,"session_id":"s-smoke",
			"payload":{"task_id":%q,"status":%q%s}}`,
			uuid.NewString(), task, status, task, time.Now().UTC().Format(time.RFC3339), status, user, task, status, extra))
	}
	for _, m := range []kafka.Message{
		{Value: envelope("accepted", "")},
		{Value: []byte(`{"broken":`), Headers: []kafka.Header{{Key: "event_type", Value: []byte("deep_research.progress")}}},
		{Value: envelope("completed", `,"content_id":"smoke-report"`)},
	} {
		m.Key = []byte(task)
		if err := w.Write(ctx, m); err != nil {
			fail(err)
		}
	}
	fmt.Println(task)
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, err)
	os.Exit(1)
}
