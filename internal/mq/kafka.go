// Package mq 是 mojing-backend 唯一的 Kafka 接入层（防腐层）。
// 在整个三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包统一封装了面向 Kafka 的同步生产与手动提交消费，用于任务状态事件流（status）、
// 硬件对话事件流（dialogue）等核心异步通道。
//
// 之所以禁止业务代码直接使用 kafka-go 默认配置，是因为 kafka-go 有两个极其危险的默认行为：
//  1. Writer 未配置 Balancer 时默认 RoundRobin，会忽略 Message.Key，破坏同一任务/会话的分区顺序性；
//  2. Reader.ReadMessage 会在交由业务处理前自动提交 offset，导致业务处理失败或 panic 时消息丢失。
//
// 因此，调用方必须通过本包的 Writer、Process 和 Run 来收发消息，从架构上杜绝误用。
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

	"github.com/cenkalti/backoff/v4"
	"github.com/segmentio/kafka-go"
	"github.com/segmentio/kafka-go/sasl"
	"github.com/segmentio/kafka-go/sasl/plain"
	"github.com/segmentio/kafka-go/sasl/scram"
)

// Settings 对应配置文件中的 queue.kafka 段，与原 HotGo YAML 结构保持兼容。
type Settings struct {
	// Brokers Kafka 集群节点地址列表（如 ["127.0.0.1:9092"]）。
	Brokers []string
	// SecurityProtocol 安全协议：PLAINTEXT / SASL_PLAINTEXT / SSL / SASL_SSL（支持横杠或下划线，大小写不敏感）。
	SecurityProtocol string
	// SASLMechanism SASL 认证机制：PLAIN / SCRAM-SHA-256 / SCRAM-SHA-512。
	SASLMechanism string
	// UserName SASL 认证用户名；只要非空，即使 SecurityProtocol 为空也会自动开启 SASL_PLAINTEXT。
	UserName string
	// Password SASL 认证密码。
	Password string
	// SSLCALocation 自定义根证书（PEM 格式）文件路径，为空则仅使用系统默认根证书池。
	SSLCALocation string
	// SSLVerify 是否校验证书合法性；false 时跳过服务端证书验证（适用于测试环境自签证书）。
	SSLVerify bool
	// FromEarliest 当消费者组在 Kafka 中尚无已提交位点（committed offset）时，
	// true 表示从分区最早消息（FirstOffset）开始消费，false 表示从最新消息（LastOffset）开始消费。
	FromEarliest bool
}

// security 根据 Settings 解析 TLS 与 SASL 配置，语义与早期 Sarama worker 保持一致：
// 只要配置了用户名就开启 SASL，只要协议名包含 SSL 就开启 TLS。
// 返回值：tlsConfig（未启用 TLS 时为 nil）、SASL 认证机制（未启用 SASL 时为 nil）及解析错误。
func (s Settings) security() (*tls.Config, sasl.Mechanism, error) {
	// 规范化协议字符串：去空白、将 "-" 替换为 "_" 并转大写，兼容 "sasl-ssl" 等写法。
	protocol := strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(s.SecurityProtocol), "-", "_"))
	if protocol == "" {
		protocol = "PLAINTEXT"
		// 兼容旧配置习惯：未显式指定协议但填了用户名时，默认升级为 SASL_PLAINTEXT。
		if strings.TrimSpace(s.UserName) != "" {
			protocol = "SASL_PLAINTEXT"
		}
	}
	var tlsConfig *tls.Config
	if strings.Contains(protocol, "SSL") {
		// 强制最低 TLS 1.2，避免弱加密套件风险；InsecureSkipVerify 由配置项 SSLVerify 显式控制。
		tlsConfig = &tls.Config{MinVersion: tls.VersionTLS12, InsecureSkipVerify: !s.SSLVerify} //nolint:gosec // test clusters use self-signed certs; controlled by sslVerify
		if ca := strings.TrimSpace(s.SSLCALocation); ca != "" {
			// 优先加载系统受信任根证书池；若系统池不可用（如精简容器），回退到空证书池。
			pool, err := x509.SystemCertPool()
			if err != nil || pool == nil {
				pool = x509.NewCertPool()
			}
			// 读取配置的 PEM 格式 CA 证书文件。
			pem, err := os.ReadFile(ca)
			if err != nil {
				return nil, nil, err
			}
			// 将自定义 CA 证书追加到根证书池，确保能解析出有效证书。
			if !pool.AppendCertsFromPEM(pem) {
				return nil, nil, fmt.Errorf("kafka CA file has no certificate: %s", ca)
			}
			tlsConfig.RootCAs = pool
		}
	}
	// 若协议不包含 SASL 且未配置用户名和 SASL 机制，则跳过 SASL 构造直接返回。
	if !strings.Contains(protocol, "SASL") && strings.TrimSpace(s.UserName) == "" && strings.TrimSpace(s.SASLMechanism) == "" {
		return tlsConfig, nil, nil
	}
	var mechanism sasl.Mechanism
	var err error
	// 根据机制名称构造对应的 SASL 认证器。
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

// Writer 封装单 Topic 的同步 Kafka 生产者。
//
// 核心约束与设计原因：
//  1. 分区策略（Balancer）：使用 &kafka.Hash{}（FNV-1a 哈希），与 Sarama 默认分区器算法一致，
//     保证相同 Key（如 task_id）始终路由到同一分区，避免从 HotGo 迁移期间同一任务事件乱序；
//  2. 可靠性（RequiredAcks + Async）：Async=false 同步阻塞写入，RequiredAcks=kafka.RequireAll（acks=-1），
//     确保所有 ISR（In-Sync Replicas）副本均落盘后 Write 才返回成功；
//  3. 禁止自动建 Topic（AllowAutoTopicCreation=false）：防止拼错 Topic 名污染集群。
//
// 注意：kafka-go 高层 Writer 未启用幂等生产者（enable.idempotence），网络丢 ack 引发的重试
// 可能导致同一条消息在 Broker 写入两次；因此每条消息都携带 idempotency_key，由下游消费者
// 通过 PostgreSQL 的 backend.mq_consumed_messages 表实现业务层严格去重。
type Writer struct {
	writer *kafka.Writer
}

// NewWriter 创建一个绑定到指定 topic 的同步 Kafka 生产者。
// 参数：settings 为连接与安全配置；topic 为目标 Topic 名称。
// 返回：初始化后的 Writer 实例或安全配置解析错误。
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

// Write 同步发送单条 Kafka 消息，并强制要求消息必须携带非空 Key（用于分区保序）。
// 参数：ctx 控制写入超时与取消；message 为待发送消息（message.Topic 留空由 Writer 统一指定）。
func (w *Writer) Write(ctx context.Context, message kafka.Message) error {
	// 强校验 Key 非空：若允许空 Key，kafka.Hash 会退化为随机分发，破坏同一 task_id/device_id 的局部有序性。
	if len(message.Key) == 0 {
		return errors.New("kafka message key is required")
	}
	return w.writer.WriteMessages(ctx, message)
}

// Close 优雅关闭底层 kafka.Writer，刷新并释放网络连接。
func (w *Writer) Close() error { return w.writer.Close() }

// ReaderConfig 生成禁用自动提交的消费者组配置（kafka.ReaderConfig）。
// 关键参数说明：
//   - CommitInterval: 0，禁用后台定期自动提交，使后续调用 CommitMessages 时变为同步阻塞提交；
//   - StartOffset: 仅在消费者组在 Broker 侧尚无历史已提交位点时生效；默认 LastOffset（对应 Sarama OffsetNewest），
//     当 settings.FromEarliest 为 true 时设为 FirstOffset；
//   - MaxWait: 2s，Broker 在无足够批量数据时最多阻塞等待 2 秒后返回。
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

// Dialer 构造带认证与 TLS 配置的 kafka.Dialer，主要供健康检查与诊断工具使用。
func Dialer(settings Settings) (*kafka.Dialer, error) {
	tlsConfig, mechanism, err := settings.security()
	if err != nil {
		return nil, err
	}
	return newDialer(tlsConfig, mechanism), nil
}

// newDialer 创建底层拨号器，统一设置 10 秒连接超时与双栈网络支持。
func newDialer(tlsConfig *tls.Config, mechanism sasl.Mechanism) *kafka.Dialer {
	return &kafka.Dialer{Timeout: 10 * time.Second, DualStack: true, TLS: tlsConfig, SASLMechanism: mechanism}
}

// Fetcher 抽象了 Process 所需的 kafka.Reader 最小接口（拉取 + 提交位点），
// 方便单元测试注入 Mock/Fake 实现，避免依赖真实 Kafka 集群。
type Fetcher interface {
	FetchMessage(ctx context.Context) (kafka.Message, error)
	CommitMessages(ctx context.Context, msgs ...kafka.Message) error
}

// Process 严格执行“拉取 -> 业务处理 ->（失败则投递死信队列）-> 手动提交位点”的单条消费闭环：
//  1. 调用 FetchMessage 拉取一条消息（不会自动提交 offset）；
//  2. 调用 handle 处理消息；
//  3. 若 handle 返回错误：若未配置 dlq 则直接返回错误（offset 保持未提交）；
//     若已配置 dlq 则尝试投递死信队列，只有 dlq 返回 nil（死信落盘成功）才继续提交原消息 offset，
//     若 dlq 也失败则返回错误（保留未提交状态以便重建 Reader 重试）；
//  4. 仅当 handle 成功或 dlq 接收成功后，才调用 CommitMessages 同步提交 offset。
//
// 这一顺序保证了 At-Least-Once（至少一次）投递语义，绝不因先提交再处理而丢消息。
func Process(ctx context.Context, in Fetcher, handle func(context.Context, kafka.Message) error, dlq func(context.Context, kafka.Message, error) error) error {
	message, err := in.FetchMessage(ctx)
	if err != nil {
		return err
	}
	if err = handle(ctx, message); err != nil {
		if dlq == nil {
			// 未配置死信队列时直接报错上抛，不提交 offset，触发外层重建 Reader。
			return err
		}
		if dlqErr := dlq(ctx, message, err); dlqErr != nil {
			// 死信队列投递也失败（如 Kafka 短暂不可用），绝不能提交原消息 offset，防止毒丸消息静默丢失。
			return fmt.Errorf("dlq: %w", dlqErr)
		}
	}
	// 仅在业务处理成功或死信队列成功接管后，才同步提交当前消息位点。
	if err = in.CommitMessages(ctx, message); err != nil {
		return fmt.Errorf("commit offset: %w", err)
	}
	return nil
}

// Consumer 封装单个消费者组对单个 Topic 的长期运行循环。
type Consumer struct {
	// Config 消费者组配置（通常由 ReaderConfig 构建）。
	Config kafka.ReaderConfig
	// Handle 业务处理回调函数；返回 nil 表示成功，返回非 nil 触发 DLQ 或重试。
	Handle func(context.Context, kafka.Message) error
	// DLQ 可选的死信队列处理函数；为 nil 时任意 Handle 错误都会阻塞重试并重建 Reader。
	DLQ func(context.Context, kafka.Message, error) error
	// Logger 结构化日志记录器（调用方通常已附带 topic 与 group 上下文）。
	Logger *slog.Logger
	// NewReader Reader 工厂函数，默认使用 kafka.NewReader，单元测试可替换为假实现。
	NewReader func(kafka.ReaderConfig) ReadCloser
}

// ReadCloser 组合了 Fetcher 与资源关闭能力，对应生产环境中的 *kafka.Reader。
type ReadCloser interface {
	Fetcher
	Close() error
}

// Run 持续运行消费者循环直至 ctx 被取消。
//
// 为什么在 Process 报错后必须 Close 并重建 Reader，而不是继续调用 FetchMessage？
// 因为 Kafka 的 offset 提交是按分区单调递增的“水位线”模型：如果当前第 100 号消息处理失败
// （未提交）而 Reader 继续往后拉取并提交了第 101 号消息，Kafka 会将第 101 号之前的位点
// 全部视为已消费，从而把第 100 号消息隐式跳过导致永久丢数！
// 关闭并重建 Reader 会清空内存预取缓冲，使消费者重新从上一个已提交位点（第 100 号）恢复拉取，
// 同时配合指数退避（1s -> 2s -> 4s ... 最大 30s）避免下游故障时打满日志和 CPU。
func (c *Consumer) Run(ctx context.Context) error {
	newReader := c.NewReader
	if newReader == nil {
		newReader = func(cfg kafka.ReaderConfig) ReadCloser { return kafka.NewReader(cfg) }
	}
	topic, group := c.Config.Topic, c.Config.GroupID
	// handled 标记本次循环是否已真正进入业务 Handle（用于区分 FetchMessage 失败与业务失败）；
	// sentToDLQ 标记该消息是否最终通过 DLQ 成功消化。
	var handled, sentToDLQ bool
	handle := func(ctx context.Context, message kafka.Message) error {
		handled = true
		start := time.Now()
		err := c.Handle(ctx, message)
		// 统计业务处理耗时与当前分区消费积压（Lag），不包含 DLQ 和 Commit 耗时。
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
	// 使用 cenkalti/backoff 指数退避（带随机抖动），初始 1s，上限 30s，避免集群重启时惊群重连。
	bo := backoff.NewExponentialBackOff()
	bo.InitialInterval = time.Second
	bo.MaxInterval = 30 * time.Second
	bo.MaxElapsedTime = 0
	bo.Reset()
	for ctx.Err() == nil {
		reader := newReader(c.Config)
		var err error
		for err == nil {
			handled, sentToDLQ = false, false
			err = Process(ctx, reader, handle, dlq)
			// 只有成功拉取并进入 Handle 的消息才计入消费结果 Counter（避免空轮询或连接失败污染指标）。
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
			// 只要有一条消息完整走通（成功或进 DLQ 并完成提交），立即重置退避间隔。
			if err == nil {
				bo.Reset()
			}
		}
		// 发生任何错误（Fetch/Handle+DLQ/Commit 失败）后立即关闭当前 Reader，防止后续误提交跳过失败位点。
		_ = reader.Close()
		if ctx.Err() != nil {
			break
		}
		delay := bo.NextBackOff()
		// 记录一次 Reader 重建指标并打印错误日志，等待退避后重新从上次提交位点消费。
		readerRebuilds.WithLabelValues(topic, group).Inc()
		// c.Logger already carries topic and group.
		c.Logger.Error("kafka consumer stopped, rebuilding reader", "retry_in", delay.String(), "err", err)
		select {
		case <-ctx.Done():
		case <-time.After(delay):
		}
	}
	return nil
}

// Header 从 Kafka 消息头列表中查找并返回第一个匹配 key 的字符串值；若不存在则返回空字符串。
func Header(message kafka.Message, key string) string {
	for _, header := range message.Headers {
		if header.Key == key {
			return string(header.Value)
		}
	}
	return ""
}

// dlqReservedHeaders 定义了由死信构造器统一覆写的系统级 Header，
// 防止原消息（或多次进入 DLQ 的消息）自带同名 Header 造成重复或冲突。
var dlqReservedHeaders = map[string]struct{}{
	"x-original-topic": {}, "x-original-partition": {}, "x-original-offset": {},
	"x-death-reason": {}, "x-death-timestamp": {}, "x-idempotency-key": {},
}

// DLQKey 生成死信消息的唯一幂等键，规则与 Python 端（mojing_agent）及原 Sarama worker 保持完全一致：
// 优先级依次为 msg_id Header -> 消息原始 Key -> topic:partition:offset，并统一加上 "dlq:" 前缀。
func DLQKey(message kafka.Message) string {
	if id := Header(message, "msg_id"); id != "" {
		return "dlq:" + id
	}
	if len(message.Key) > 0 {
		return "dlq:" + string(message.Key)
	}
	return fmt.Sprintf("dlq:%s:%d:%d", message.Topic, message.Partition, message.Offset)
}

// DLQMessage 构造投递到死信 Topic 的 Kafka 消息，附带与 HotGo 一致的死信元数据 Header。
// 注意：返回的消息不设置 Topic 字段，因为调用方的 DLQ Writer 在初始化时已绑定为 "<原topic>.dlq"。
func DLQMessage(message kafka.Message, reason error, now time.Time) kafka.Message {
	key := DLQKey(message)
	text := ""
	if reason != nil {
		text = reason.Error()
	}
	// 预分配足够容量：先保留非保留业务 Header，再追加 6 个死信追溯 Header。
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
	// 若原消息未携带 Key，则回退使用 DLQKey 作为分区键，满足 Writer.Write 对 Key 非空的硬性要求。
	recordKey := message.Key
	if len(recordKey) == 0 {
		recordKey = []byte(key)
	}
	return kafka.Message{Key: recordKey, Value: message.Value, Headers: headers}
}
