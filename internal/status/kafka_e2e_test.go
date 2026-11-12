package status

import (
	"context"
	"net"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/segmentio/kafka-go"

	"mojing-backend/internal/config"
	"mojing-backend/internal/mq"
	"mojing-backend/internal/push"
)

// TestKafkaEndToEnd runs the real consumer loop against a local cluster and a
// migrated throwaway database (scripts/test_integration.sh). It uses its own
// topics and a *-local group, so it never touches shared consumer groups.
func TestKafkaEndToEnd(t *testing.T) {
	brokers := strings.Split(os.Getenv("MOJING_TEST_KAFKA_BROKERS"), ",")
	if brokers[0] == "" {
		t.Skip("MOJING_TEST_KAFKA_BROKERS not set")
	}
	pool := testPool(t)
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()

	suffix := uuid.NewString()[:8]
	topic, group := "mojing_e2e_"+suffix, "mojing-e2e-"+suffix+"-local"
	createTopics(t, brokers, topic, topic+".dlq")
	settings := mq.Settings{Brokers: brokers}

	spec := config.StatusConsumer{
		Topic: topic, EventPrefix: "deep_research.", ConsumerGroup: group, ConsumerName: "e2e-" + suffix,
		ServiceDomain: "deep_research", TaskType: "deep_report", DisplayName: "DeepResearch",
		Events: []string{"deep_research.accepted", "deep_research.progress", "deep_research.completed", "deep_research.failed", "deep_research.cancelled"},
	}
	store := &Store{DB: pool, ConsumerName: spec.ConsumerName, ConsumerGroup: group, ServiceDomain: spec.ServiceDomain, TaskType: spec.TaskType, DisplayName: spec.DisplayName}
	pub := &push.LogPublisher{}
	worker := NewWorker(spec, Deps{Store: store, Publisher: pub, Logger: quiet})

	dlq, err := mq.NewWriter(settings, topic+".dlq")
	if err != nil {
		t.Fatal(err)
	}
	defer dlq.Close()
	readerConfig, err := mq.ReaderConfig(settings, group, topic)
	if err != nil {
		t.Fatal(err)
	}
	readerConfig.StartOffset = kafka.FirstOffset // fresh topic; production keeps LastOffset
	consumer := &mq.Consumer{Config: readerConfig, Handle: worker.Handle, Logger: quiet,
		DLQ: func(ctx context.Context, m kafka.Message, reason error) error {
			return dlq.Write(ctx, mq.DLQMessage(m, reason, time.Now()))
		}}

	userID, taskID := uuid.NewString(), "task-e2e-"+suffix
	producer, err := mq.NewWriter(settings, topic)
	if err != nil {
		t.Fatal(err)
	}
	defer producer.Close()
	key := []byte(taskID)
	err = producer.Write(ctx, kafka.Message{Key: key, Value: event(userID, taskID, "accepted", "e2e-acc-"+suffix, "")})
	if err == nil {
		err = producer.Write(ctx, kafka.Message{Key: key, Value: []byte(`{"broken":`), Headers: []kafka.Header{
			{Key: "event_type", Value: []byte("deep_research.progress")}, {Key: "msg_id", Value: []byte("poison-" + suffix)}}})
	}
	if err == nil {
		err = producer.Write(ctx, kafka.Message{Key: key, Value: event(userID, taskID, "completed", "e2e-done-"+suffix, `,"content_id":"report-e2e"`)})
	}
	if err != nil {
		t.Fatal(err)
	}

	runCtx, stop := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() { _ = consumer.Run(runCtx); close(done) }()

	deadline := time.Now().Add(60 * time.Second)
	for {
		var status string
		_ = pool.QueryRow(ctx, `select status from backend.backend_tasks where task_id=$1`, taskID).Scan(&status)
		if status == "completed" {
			break
		}
		if time.Now().After(deadline) {
			stop()
			t.Fatalf("task not completed, status=%q", status)
		}
		time.Sleep(300 * time.Millisecond)
	}
	stop()
	<-done

	dlqMsg := readOne(t, ctx, brokers, topic+".dlq")
	if string(dlqMsg.Key) != taskID || mq.Header(dlqMsg, "x-idempotency-key") != "dlq:poison-"+suffix ||
		mq.Header(dlqMsg, "x-original-topic") != topic || mq.Header(dlqMsg, "x-death-reason") == "" {
		t.Fatalf("dlq message key=%s headers=%v", dlqMsg.Key, dlqMsg.Headers)
	}

	committed := committedTotal(t, ctx, brokers[0], group, topic)
	if committed != 3 {
		t.Fatalf("committed offsets total = %d, want 3", committed)
	}
	if n := len(pub.Published()); n != 3 {
		t.Fatalf("published = %d, want task.changed x2 + notification.created", n)
	}
}

func createTopics(t *testing.T, brokers []string, topics ...string) {
	t.Helper()
	conn, err := kafka.Dial("tcp", brokers[0])
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	controller, err := conn.Controller()
	if err != nil {
		t.Fatal(err)
	}
	cc, err := kafka.Dial("tcp", net.JoinHostPort(controller.Host, strconv.Itoa(controller.Port)))
	if err != nil {
		t.Fatal(err)
	}
	defer cc.Close()
	configs := make([]kafka.TopicConfig, 0, len(topics))
	for _, topic := range topics {
		configs = append(configs, kafka.TopicConfig{Topic: topic, NumPartitions: 3, ReplicationFactor: 3})
	}
	if err := cc.CreateTopics(configs...); err != nil {
		t.Fatal(err)
	}
	// Topic metadata reaches every broker asynchronously, and a write goes to
	// whichever broker leads the partition, so every broker must know it.
	for _, addr := range brokers {
		client := &kafka.Client{Addr: kafka.TCP(addr), Timeout: 5 * time.Second}
		for deadline := time.Now().Add(30 * time.Second); ; time.Sleep(200 * time.Millisecond) {
			meta, err := client.Metadata(context.Background(), &kafka.MetadataRequest{Topics: topics})
			ready := err == nil && len(meta.Topics) == len(topics)
			for _, topic := range meta.Topics {
				ready = ready && topic.Error == nil && len(topic.Partitions) == 3
				for _, p := range topic.Partitions {
					ready = ready && p.Error == nil && p.Leader.ID >= 0
				}
			}
			if ready {
				break
			}
			if time.Now().After(deadline) {
				t.Fatalf("topics not ready on %s: %v", addr, err)
			}
		}
	}
	t.Cleanup(func() {
		if c, err := kafka.Dial("tcp", net.JoinHostPort(controller.Host, strconv.Itoa(controller.Port))); err == nil {
			_ = c.DeleteTopics(topics...)
			_ = c.Close()
		}
	})
}

func readOne(t *testing.T, ctx context.Context, brokers []string, topic string) kafka.Message {
	t.Helper()
	r := kafka.NewReader(kafka.ReaderConfig{Brokers: brokers, GroupID: "mojing-e2e-dlq-" + uuid.NewString()[:8] + "-local", Topic: topic, StartOffset: kafka.FirstOffset, MaxWait: time.Second})
	defer r.Close()
	readCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	m, err := r.ReadMessage(readCtx)
	if err != nil {
		t.Fatalf("read %s: %v", topic, err)
	}
	return m
}

func committedTotal(t *testing.T, ctx context.Context, broker, group, topic string) int64 {
	t.Helper()
	client := &kafka.Client{Addr: kafka.TCP(broker), Timeout: 10 * time.Second}
	resp, err := client.OffsetFetch(ctx, &kafka.OffsetFetchRequest{GroupID: group, Topics: map[string][]int{topic: {0, 1, 2}}})
	if err != nil {
		t.Fatal(err)
	}
	var total int64
	for _, p := range resp.Topics[topic] {
		if p.CommittedOffset > 0 {
			total += p.CommittedOffset
		}
	}
	return total
}
