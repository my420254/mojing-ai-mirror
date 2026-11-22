package mq

import (
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/segmentio/kafka-go"
)

// Kafka 消费者 Prometheus 监控指标集合。
// 注意：所有标签（topic、group、partition、result）的基数均受静态配置或固定枚举约束，
// 不会出现高基数标签（如 task_id / user_id）导致 Prometheus 内存爆炸的风险。
var (
	// consumedMessages 统计每条进入业务回调的消息最终结果：
	//   - ok: 业务处理成功且位点提交成功；
	//   - dlq: 业务处理失败但已成功转入死信队列并提交原位点（影子模式下直接忽略也属于安全跳过）；
	//   - error: 业务/死信/提交阶段出错，位点未提交，即将重建 Reader。
	consumedMessages = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_kafka_messages_total",
		Help: "Records handled by a consumer. result: ok, dlq (poison record; in shadow mode skipped), error (left uncommitted, reader rebuilt).",
	}, []string{"topic", "group", "result"})

	// handleDuration 统计业务 Handle 函数的耗时分布（单位：秒），不包含 DLQ 写入与位点提交时间。
	handleDuration = promauto.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "mojing_kafka_handle_duration_seconds",
		Help:    "Time the handler spent on one record, DLQ and commit excluded.",
		Buckets: []float64{.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30},
	}, []string{"topic", "group"})

	// consumerLag 记录每个分区的当前消费积压量（以最后拉取消息时刻的 HighWaterMark 为基准）。
	consumerLag = promauto.NewGaugeVec(prometheus.GaugeOpts{
		Name: "mojing_kafka_consumer_lag",
		Help: "Records behind the partition's high watermark, as of the last fetched record.",
	}, []string{"topic", "group", "partition"})

	// readerRebuilds 统计消费者因错误关闭并重建 Reader（回退到上次已提交位点）的累计次数。
	readerRebuilds = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_kafka_reader_rebuilds_total",
		Help: "Times a consumer closed its reader after a failure and resumed from the committed offset.",
	}, []string{"topic", "group"})
)

// 消费结果标签枚举常量，防止拼写错误产生脏时间序列。
const (
	resultOK    = "ok"
	resultDLQ   = "dlq"
	resultError = "error"
)

// observeHandled 在单条消息业务处理完成后上报耗时直方图，并按需更新分区消费积压仪表盘。
// 参数：topic/group 为消费组标识；message 为刚处理的消息；took 为 Handle 函数耗时。
func observeHandled(topic, group string, message kafka.Message, took time.Duration) {
	handleDuration.WithLabelValues(topic, group).Observe(took.Seconds())
	// HighWaterMark 表示分区下一条待写入消息的 offset（即最新消息 offset + 1）。
	// 因此当前消费落后条数 = HighWaterMark - message.Offset - 1，并使用 max(..., 0) 防止时钟/缓存边界出现负值。
	if message.HighWaterMark > 0 {
		lag := max(message.HighWaterMark-message.Offset-1, 0)
		consumerLag.WithLabelValues(topic, group, strconv.Itoa(message.Partition)).Set(float64(lag))
	}
}
