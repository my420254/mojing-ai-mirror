package mq

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
	"github.com/segmentio/kafka-go"
	"github.com/segmentio/kafka-go/sasl/plain"
)

var local = Settings{Brokers: []string{"127.0.0.1:9092"}}

func TestWriterKeepsAKeyOnOnePartition(t *testing.T) {
	writer, err := NewWriter(local, "skin_analysis.dlq")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = writer.Close() })
	if writer.writer.Async {
		t.Fatal("writer is async")
	}
	if writer.writer.RequiredAcks != kafka.RequireAll {
		t.Fatalf("acks = %v", writer.writer.RequiredAcks)
	}
	if _, ok := writer.writer.Balancer.(*kafka.Hash); !ok {
		t.Fatalf("balancer = %T", writer.writer.Balancer)
	}
	if err := writer.Write(context.Background(), kafka.Message{Value: []byte("x")}); err == nil {
		t.Fatal("empty key was accepted")
	}

	partitions := []int{0, 1, 2, 3, 4, 5}
	key := []byte("task-17")
	first := writer.writer.Balancer.Balance(kafka.Message{Key: key}, partitions...)
	for i := 0; i < 20; i++ {
		if got := writer.writer.Balancer.Balance(kafka.Message{Key: key}, partitions...); got != first {
			t.Fatalf("partition changed from %d to %d", first, got)
		}
	}
}

func TestReaderConfigDoesNotAutoCommit(t *testing.T) {
	cfg, err := ReaderConfig(local, "hotgo-consumer-local", "skin_analysis")
	if err != nil {
		t.Fatal(err)
	}
	if cfg.CommitInterval != 0 {
		t.Fatalf("commit interval = %s", cfg.CommitInterval)
	}
	if cfg.GroupID == "" || cfg.StartOffset != kafka.LastOffset {
		t.Fatalf("config = %+v", cfg)
	}
}

func TestSecurityFollowsSaramaRules(t *testing.T) {
	tlsConfig, mechanism, err := Settings{UserName: "u", Password: "p"}.security()
	if err != nil || tlsConfig != nil {
		t.Fatalf("user only: tls=%v err=%v", tlsConfig, err)
	}
	if _, ok := mechanism.(plain.Mechanism); !ok {
		t.Fatalf("user only should default to PLAIN, got %T", mechanism)
	}
	tlsConfig, mechanism, err = Settings{SecurityProtocol: "SASL_SSL", SASLMechanism: "SCRAM-SHA-512", UserName: "u", Password: "p", SSLVerify: true}.security()
	if err != nil || tlsConfig == nil || tlsConfig.InsecureSkipVerify || mechanism == nil || mechanism.Name() != "SCRAM-SHA-512" {
		t.Fatalf("sasl_ssl: tls=%+v mech=%v err=%v", tlsConfig, mechanism, err)
	}
	tlsConfig, mechanism, err = Settings{}.security()
	if err != nil || tlsConfig != nil || mechanism != nil {
		t.Fatalf("plaintext: tls=%v mech=%v err=%v", tlsConfig, mechanism, err)
	}
	if _, _, err = (Settings{SASLMechanism: "GSSAPI"}).security(); err == nil {
		t.Fatal("unsupported mechanism was accepted")
	}
}

type fakeGroup struct {
	messages []kafka.Message
	commits  []int64
	closed   bool
}

func (f *fakeGroup) FetchMessage(ctx context.Context) (kafka.Message, error) {
	if len(f.messages) == 0 {
		<-ctx.Done()
		return kafka.Message{}, ctx.Err()
	}
	m := f.messages[0]
	f.messages = f.messages[1:]
	return m, nil
}

func (f *fakeGroup) CommitMessages(_ context.Context, msgs ...kafka.Message) error {
	for _, m := range msgs {
		f.commits = append(f.commits, m.Offset)
	}
	return nil
}

func (f *fakeGroup) Close() error { f.closed = true; return nil }

func ok(context.Context, kafka.Message) error { return nil }

func TestProcessCommitsAfterSuccessOrDLQOnly(t *testing.T) {
	message := kafka.Message{Topic: "skin_analysis", Partition: 1, Offset: 8, Key: []byte("task-17")}
	bad := func(context.Context, kafka.Message) error { return errors.New("bad payload") }

	group := &fakeGroup{messages: []kafka.Message{message}}
	if err := Process(context.Background(), group, ok, nil); err != nil || len(group.commits) != 1 {
		t.Fatalf("success commits=%v err=%v", group.commits, err)
	}

	group = &fakeGroup{messages: []kafka.Message{message}}
	err := Process(context.Background(), group, bad, func(context.Context, kafka.Message, error) error { return nil })
	if err != nil || len(group.commits) != 1 {
		t.Fatalf("dlq success commits=%v err=%v", group.commits, err)
	}

	group = &fakeGroup{messages: []kafka.Message{message}}
	err = Process(context.Background(), group, bad, func(context.Context, kafka.Message, error) error { return errors.New("dlq down") })
	if err == nil || len(group.commits) != 0 {
		t.Fatalf("dlq failure commits=%v err=%v", group.commits, err)
	}
}

// After a failure whose DLQ write also fails, Run must not commit the next
// offset on the old reader; it rebuilds and re-reads the failed one.
func TestRunRebuildsReaderInsteadOfSkippingAFailedOffset(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	first := &fakeGroup{messages: []kafka.Message{{Offset: 1, Key: []byte("a")}, {Offset: 2, Key: []byte("b")}}}
	second := &fakeGroup{messages: []kafka.Message{{Offset: 1, Key: []byte("a")}, {Offset: 2, Key: []byte("b"), HighWaterMark: 7}}}
	readers := []*fakeGroup{first, second}
	attempts := 0
	consumer := &Consumer{
		Config: kafka.ReaderConfig{Topic: "t-rebuild", GroupID: "g-rebuild"},
		Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Handle: func(_ context.Context, m kafka.Message) error {
			if m.Offset == 1 {
				attempts++
				if attempts == 1 {
					return errors.New("db down")
				}
			}
			if m.Offset == 2 && len(second.commits) == 1 {
				cancel()
			}
			return nil
		},
		DLQ: func(context.Context, kafka.Message, error) error { return errors.New("dlq down") },
		NewReader: func(kafka.ReaderConfig) ReadCloser {
			r := readers[0]
			readers = readers[1:]
			return r
		},
	}
	beforeMsgs := map[string]float64{}
	for _, result := range []string{resultOK, resultError, resultDLQ} {
		beforeMsgs[result] = testutil.ToFloat64(consumedMessages.WithLabelValues("t-rebuild", "g-rebuild", result))
	}
	beforeRebuilds := testutil.ToFloat64(readerRebuilds.WithLabelValues("t-rebuild", "g-rebuild"))

	done := make(chan struct{})
	go func() { _ = consumer.Run(ctx); close(done) }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not stop")
	}
	if len(first.commits) != 0 || !first.closed {
		t.Fatalf("first reader commits=%v closed=%v", first.commits, first.closed)
	}
	if len(second.commits) < 1 || second.commits[0] != 1 {
		t.Fatalf("second reader commits=%v", second.commits)
	}

	for result, want := range map[string]float64{resultOK: 2, resultError: 1, resultDLQ: 0} {
		if got := testutil.ToFloat64(consumedMessages.WithLabelValues("t-rebuild", "g-rebuild", result)) - beforeMsgs[result]; got != want {
			t.Errorf("messages{result=%s} delta = %v, want %v", result, got, want)
		}
	}
	if got := testutil.ToFloat64(readerRebuilds.WithLabelValues("t-rebuild", "g-rebuild")) - beforeRebuilds; got != 1 {
		t.Errorf("rebuilds delta = %v, want 1", got)
	}
	if got := testutil.ToFloat64(consumerLag.WithLabelValues("t-rebuild", "g-rebuild", "0")); got != 4 {
		t.Errorf("lag = %v, want 7-2-1", got)
	}
}

func TestRunCountsDLQ(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	reader := &fakeGroup{messages: []kafka.Message{{Offset: 1, Key: []byte("a")}}}
	beforeDLQ := testutil.ToFloat64(consumedMessages.WithLabelValues("t-dlq", "g-dlq", resultDLQ))
	consumer := &Consumer{
		Config: kafka.ReaderConfig{Topic: "t-dlq", GroupID: "g-dlq"},
		Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Handle: func(context.Context, kafka.Message) error { return errors.New("bad payload") },
		DLQ: func(context.Context, kafka.Message, error) error {
			cancel()
			return nil
		},
		NewReader: func(kafka.ReaderConfig) ReadCloser { return reader },
	}
	_ = consumer.Run(ctx)
	if got := testutil.ToFloat64(consumedMessages.WithLabelValues("t-dlq", "g-dlq", resultDLQ)) - beforeDLQ; got != 1 {
		t.Fatalf("dlq delta = %v, want 1", got)
	}
	if len(reader.commits) != 1 {
		t.Fatalf("commits = %v", reader.commits)
	}
}

func TestDLQMessageKeepsHotGoHeaders(t *testing.T) {
	now := time.Date(2026, 11, 12, 8, 0, 0, 0, time.UTC)
	in := kafka.Message{Topic: "skin_analysis", Partition: 2, Offset: 41, Headers: []kafka.Header{
		{Key: "msg_id", Value: []byte("m-1")},
		{Key: "x-death-reason", Value: []byte("forged")},
	}, Value: []byte(`{}`)}
	out := DLQMessage(in, errors.New("bad"), now)
	if string(out.Key) != "dlq:m-1" || Header(out, "x-idempotency-key") != "dlq:m-1" {
		t.Fatalf("key=%s header=%s", out.Key, Header(out, "x-idempotency-key"))
	}
	if Header(out, "x-death-reason") != "bad" || Header(out, "x-original-offset") != "41" || Header(out, "x-original-partition") != "2" {
		t.Fatalf("headers=%v", out.Headers)
	}
	if got := DLQKey(kafka.Message{Topic: "t", Partition: 1, Offset: 3}); got != "dlq:t:1:3" {
		t.Fatalf("fallback key = %s", got)
	}
}
