// Package mq is the only Kafka entry point for mojing-backend. kafka-go's defaults
// are the two settings this process must not inherit: a writer with no balancer
// ignores keys, and ReadMessage commits an offset before the handler returns.
// Callers use Writer, Process and Run so those defaults cannot be selected by
// accident.
package mq

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strings"
	"time"

	"github.com/segmentio/kafka-go"
	"github.com/segmentio/kafka-go/sasl"
	"github.com/segmentio/kafka-go/sasl/plain"
	"github.com/segmentio/kafka-go/sasl/scram"
)

// Settings mirrors queue.kafka in the HotGo YAML.
type Settings struct {
	Brokers          []string
	SecurityProtocol string
	SASLMechanism    string
	UserName         string
	Password         string
	SSLCALocation    string
	SSLVerify        bool
	// FromEarliest starts a group that has no committed offset at the
	// beginning of the log instead of the end.
	FromEarliest bool
}

// security resolves TLS and SASL the way the Sarama workers did: a user name
// alone turns on SASL, and any protocol containing SSL turns on TLS.
func (s Settings) security() (*tls.Config, sasl.Mechanism, error) {
	protocol := strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(s.SecurityProtocol), "-", "_"))
	if protocol == "" {
		protocol = "PLAINTEXT"
		if strings.TrimSpace(s.UserName) != "" {
			protocol = "SASL_PLAINTEXT"
		}
	}
	var tlsConfig *tls.Config
	if strings.Contains(protocol, "SSL") {
		tlsConfig = &tls.Config{MinVersion: tls.VersionTLS12, InsecureSkipVerify: !s.SSLVerify} //nolint:gosec // test clusters use self-signed certs; controlled by sslVerify
		if ca := strings.TrimSpace(s.SSLCALocation); ca != "" {
			pool, err := x509.SystemCertPool()
			if err != nil || pool == nil {
				pool = x509.NewCertPool()
			}
			pem, err := os.ReadFile(ca)
			if err != nil {
				return nil, nil, err
			}
			if !pool.AppendCertsFromPEM(pem) {
				return nil, nil, fmt.Errorf("kafka CA file has no certificate: %s", ca)
			}
			tlsConfig.RootCAs = pool
		}
	}
	if !strings.Contains(protocol, "SASL") && strings.TrimSpace(s.UserName) == "" && strings.TrimSpace(s.SASLMechanism) == "" {
		return tlsConfig, nil, nil
	}
	var mechanism sasl.Mechanism
	var err error
	switch strings.ToUpper(strings.TrimSpace(s.SASLMechanism)) {
	case "", "PLAIN":
		mechanism = plain.Mechanism{Username: s.UserName, Password: s.Password}
	case "SCRAM-SHA-256", "SCRAM_SHA_256":
		mechanism, err = scram.Mechanism(scram.SHA256, s.UserName, s.Password)
	case "SCRAM-SHA-512", "SCRAM_SHA_512":
		mechanism, err = scram.Mechanism(scram.SHA512, s.UserName, s.Password)
	default:
		err = fmt.Errorf("unsupported kafka sasl mechanism: %s", s.SASLMechanism)
	}
	return tlsConfig, mechanism, err
}

// Writer produces to one topic. Same key stays on the same partition because
// the balancer is kafka.Hash, the algorithm Sarama's default partitioner uses,
// so records keep their partition across the switch from HotGo. Async is off
// and acks are all, so Write returns only after every in-sync replica has the
// record.
//
// The high-level Writer does not enable the idempotent producer. A retry after
// a lost ack can write the record twice. Every record carries an idempotency
// key and the consumer's mq_consumed_messages table rejects the duplicate.
type Writer struct {
	writer *kafka.Writer
}

func NewWriter(settings Settings, topic string) (*Writer, error) {
	tlsConfig, mechanism, err := settings.security()
	if err != nil {
		return nil, err
	}
	return &Writer{writer: &kafka.Writer{
		Addr:                   kafka.TCP(settings.Brokers...),
		Topic:                  topic,
		Balancer:               &kafka.Hash{},
		RequiredAcks:           kafka.RequireAll,
		Async:                  false,
		AllowAutoTopicCreation: false,
		Transport:              &kafka.Transport{TLS: tlsConfig, SASL: mechanism},
	}}, nil
}

func (w *Writer) Write(ctx context.Context, message kafka.Message) error {
	if len(message.Key) == 0 {
		return errors.New("kafka message key is required")
	}
	return w.writer.WriteMessages(ctx, message)
}

func (w *Writer) Close() error { return w.writer.Close() }

// ReaderConfig is a consumer group that does not commit on its own.
// CommitInterval zero makes CommitMessages synchronous. StartOffset applies
// only when the group has no committed offset; LastOffset matches the Sarama
// workers, which start at OffsetNewest.
func ReaderConfig(settings Settings, group, topic string) (kafka.ReaderConfig, error) {
	tlsConfig, mechanism, err := settings.security()
	if err != nil {
		return kafka.ReaderConfig{}, err
	}
	start := kafka.LastOffset
	if settings.FromEarliest {
		start = kafka.FirstOffset
	}
	return kafka.ReaderConfig{
		Brokers:        settings.Brokers,
		GroupID:        group,
		Topic:          topic,
		CommitInterval: 0,
		StartOffset:    start,
		MaxWait:        2 * time.Second,
		Dialer:         newDialer(tlsConfig, mechanism),
	}, nil
}

// Dialer is the authenticated dialer readers use, for diagnostics.
func Dialer(settings Settings) (*kafka.Dialer, error) {
	tlsConfig, mechanism, err := settings.security()
	if err != nil {
		return nil, err
	}
	return newDialer(tlsConfig, mechanism), nil
}

func newDialer(tlsConfig *tls.Config, mechanism sasl.Mechanism) *kafka.Dialer {
	return &kafka.Dialer{Timeout: 10 * time.Second, DualStack: true, TLS: tlsConfig, SASLMechanism: mechanism}
}

// Fetcher is the slice of kafka.Reader that Process needs. Tests supply a fake.
type Fetcher interface {
	FetchMessage(ctx context.Context) (kafka.Message, error)
	CommitMessages(ctx context.Context, msgs ...kafka.Message) error
}

// Process fetches one record and commits its offset only after it is done.
// A handler error is given to dlq. The offset is committed when dlq accepts
// the record, and left uncommitted when dlq fails.
func Process(ctx context.Context, in Fetcher, handle func(context.Context, kafka.Message) error, dlq func(context.Context, kafka.Message, error) error) error {
	message, err := in.FetchMessage(ctx)
	if err != nil {
		return err
	}
	if err = handle(ctx, message); err != nil {
		if dlq == nil {
			return err
		}
		if dlqErr := dlq(ctx, message, err); dlqErr != nil {
			return fmt.Errorf("dlq: %w", dlqErr)
		}
	}
	if err = in.CommitMessages(ctx, message); err != nil {
		return fmt.Errorf("commit offset: %w", err)
	}
	return nil
}

// Consumer runs one consumer group on one topic until ctx ends.
type Consumer struct {
	Config kafka.ReaderConfig
	Handle func(context.Context, kafka.Message) error
	DLQ    func(context.Context, kafka.Message, error) error
	Logger *slog.Logger
	// NewReader is replaced in tests.
	NewReader func(kafka.ReaderConfig) ReadCloser
}

type ReadCloser interface {
	Fetcher
	Close() error
}

// Run keeps processing until ctx is cancelled. When Process fails, the reader
// is closed and rebuilt instead of reading on: a later commit on the same
// partition would implicitly commit the failed offset too, and the rebuilt
// reader resumes from the last committed offset.
func (c *Consumer) Run(ctx context.Context) error {
	newReader := c.NewReader
	if newReader == nil {
		newReader = func(cfg kafka.ReaderConfig) ReadCloser { return kafka.NewReader(cfg) }
	}
	topic, group := c.Config.Topic, c.Config.GroupID
	var handled, sentToDLQ bool
	handle := func(ctx context.Context, message kafka.Message) error {
		handled = true
		start := time.Now()
		err := c.Handle(ctx, message)
		observeHandled(topic, group, message, time.Since(start))
		return err
	}
	var dlq func(context.Context, kafka.Message, error) error
	if c.DLQ != nil {
		dlq = func(ctx context.Context, message kafka.Message, reason error) error {
			err := c.DLQ(ctx, message, reason)
			sentToDLQ = err == nil
			return err
		}
	}
	delay := time.Second
	for ctx.Err() == nil {
		reader := newReader(c.Config)
		var err error
		for err == nil {
			handled, sentToDLQ = false, false
			err = Process(ctx, reader, handle, dlq)
			if handled {
				result := resultOK
				switch {
				case err != nil:
					result = resultError
				case sentToDLQ:
					result = resultDLQ
				}
				consumedMessages.WithLabelValues(topic, group, result).Inc()
			}
			if err == nil {
				delay = time.Second
			}
		}
		_ = reader.Close()
		if ctx.Err() != nil {
			break
		}
		readerRebuilds.WithLabelValues(topic, group).Inc()
		// c.Logger already carries topic and group.
		c.Logger.Error("kafka consumer stopped, rebuilding reader", "retry_in", delay.String(), "err", err)
		select {
		case <-ctx.Done():
		case <-time.After(delay):
		}
		delay = min(delay*2, 30*time.Second)
	}
	return nil
}

// Header returns the first header value with the given key.
func Header(message kafka.Message, key string) string {
	for _, header := range message.Headers {
		if header.Key == key {
			return string(header.Value)
		}
	}
	return ""
}

var dlqReservedHeaders = map[string]struct{}{
	"x-original-topic": {}, "x-original-partition": {}, "x-original-offset": {},
	"x-death-reason": {}, "x-death-timestamp": {}, "x-idempotency-key": {},
}

// DLQKey matches the Python consumers and the Sarama workers: msg_id header,
// else record key, else topic/partition/offset, always prefixed with dlq:.
func DLQKey(message kafka.Message) string {
	if id := Header(message, "msg_id"); id != "" {
		return "dlq:" + id
	}
	if len(message.Key) > 0 {
		return "dlq:" + string(message.Key)
	}
	return fmt.Sprintf("dlq:%s:%d:%d", message.Topic, message.Partition, message.Offset)
}

// DLQMessage builds the dead-letter record with the same headers HotGo wrote.
// The returned message has no Topic; the DLQ writer is bound to topic+".dlq".
func DLQMessage(message kafka.Message, reason error, now time.Time) kafka.Message {
	key := DLQKey(message)
	text := ""
	if reason != nil {
		text = reason.Error()
	}
	headers := make([]kafka.Header, 0, len(message.Headers)+len(dlqReservedHeaders))
	for _, header := range message.Headers {
		if _, reserved := dlqReservedHeaders[header.Key]; !reserved {
			headers = append(headers, header)
		}
	}
	headers = append(headers,
		kafka.Header{Key: "x-original-topic", Value: []byte(message.Topic)},
		kafka.Header{Key: "x-original-partition", Value: []byte(fmt.Sprint(message.Partition))},
		kafka.Header{Key: "x-original-offset", Value: []byte(fmt.Sprint(message.Offset))},
		kafka.Header{Key: "x-death-reason", Value: []byte(text)},
		kafka.Header{Key: "x-death-timestamp", Value: []byte(now.Format(time.RFC3339))},
		kafka.Header{Key: "x-idempotency-key", Value: []byte(key)},
	)
	recordKey := message.Key
	if len(recordKey) == 0 {
		recordKey = []byte(key)
	}
	return kafka.Message{Key: recordKey, Value: message.Value, Headers: headers}
}
