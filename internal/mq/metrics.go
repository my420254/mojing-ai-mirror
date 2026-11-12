package mq

import (
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/segmentio/kafka-go"
)

// Consumer metrics. topic, group and partition are bounded by configuration,
// so they are safe labels.
var (
	consumedMessages = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_kafka_messages_total",
		Help: "Records handled by a consumer. result: ok, dlq (poison record; in shadow mode skipped), error (left uncommitted, reader rebuilt).",
	}, []string{"topic", "group", "result"})
	handleDuration = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_kafka_handle_duration_seconds",
		Help:    "Time the handler spent on one record, DLQ and commit excluded.",
		Buckets: []float64{.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30},
	}, []string{"topic", "group"})
	consumerLag = promauto.NewGaugeVec(prometheus.GaugeOpts{
		Name: "mojing_kafka_consumer_lag",
		Help: "Records behind the partition's high watermark, as of the last fetched record.",
	}, []string{"topic", "group", "partition"})
	readerRebuilds = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_kafka_reader_rebuilds_total",
		Help: "Times a consumer closed its reader after a failure and resumed from the committed offset.",
	}, []string{"topic", "group"})
)

const (
	resultOK    = "ok"
	resultDLQ   = "dlq"
	resultError = "error"
)

func observeHandled(topic, group string, message kafka.Message, took time.Duration) {
	handleDuration.WithLabelValues(topic, group).Observe(took.Seconds())
	if message.HighWaterMark > 0 {
		lag := max(message.HighWaterMark-message.Offset-1, 0)
		consumerLag.WithLabelValues(topic, group, strconv.Itoa(message.Partition)).Set(float64(lag))
	}
}
