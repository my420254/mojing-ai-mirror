package config

import (
	"errors"
	"fmt"
	"mojing-backend/internal/dbutil"
	"net"
	"os"
	"strings"
	"time"
)

// Worker is everything cmd/mojing-worker needs. It reads the same HotGo YAML
// sections (queue.kafka, mojing.mq, mojing.centrifuge, mojing.externalServices,
// mojing.agent) so one file still describes one environment.
// Worker 聚合了后台 Kafka 消费进程 cmd/mojing-worker 的全部运行参数，
// 复用同一份 HotGo YAML 文件以保证 API 与 Worker 对同一环境配置同源。
type Worker struct {
	// Postgres 连接配置（用于任务状态更新与 mq_consumed_messages 幂等去重表）。
	Postgres Postgres
	// Kafka 集群 Broker、TLS/SASL 认证与初始消费偏移量策略。
	Kafka Kafka
	// Consumers 为 4 个外部服务状态流消费者配置列表（测肤、护肤品库、深度报告、肌肤日记）。
	Consumers []StatusConsumer
	// HardwareDialogue 为硬件魔镜对话流消费者配置。
	HardwareDialogue DialogueConsumer
	// Centrifuge 为向小程序实时推送状态变更的配置（Shadow 模式下会被强制关闭）。
	Centrifuge Centrifuge
	// AgentBaseURL / AgentToken 为向 mojing_agent 回传任务事件所需的接口地址与认证密钥。
	AgentBaseURL string
	AgentToken   string
	// TaskTimeout is MOJING_TASK_TIMEOUT (a Go duration), default one hour.
	// TaskTimeout 为任务卡死巡检（ScanStuck）判定超时的阈值，默认 1 小时。
	TaskTimeout time.Duration
	// Mode is MOJING_WORKER_MODE: ModePrimary owns the groups and acts on
	// failures; ModeShadow only observes. See LoadWorker.
	// Mode 为运行模式：ModePrimary 拥有正式消费者组并产生副作用；ModeShadow 仅旁路只读消费。
	Mode string
}

const (
	// ModePrimary 主模式：加入正式消费者组，执行状态更新、Centrifugo 推送、Agent 回调与 DLQ 投递。
	ModePrimary = "primary"
	// ModeShadow 影子模式：加入带后缀的独立消费者组，关闭写入/推送副作用，用于灰度验证或本地镜像调试。
	ModeShadow = "shadow"
)

// Shadow reports whether the worker must stay read-only towards Kafka, the
// Agent and Centrifugo.
// Shadow 判断当前 Worker 是否处于只读影子模式。
func (w Worker) Shadow() bool { return w.Mode == ModeShadow }

// Kafka 保存 Kafka 客户端连接与安全认证配置。
type Kafka struct {
	// Brokers 为 Kafka 节点 host:port 列表。
	Brokers []string
	// SecurityProtocol 为传输安全协议（如 PLAINTEXT、SASL_SSL、SSL）。
	SecurityProtocol string
	// SASLMechanism 为 SASL 认证机制（如 PLAIN、SCRAM-SHA-256）。
	SASLMechanism string
	// UserName / Password 为 SASL 账号密码。
	UserName string
	Password string
	// SSLCALocation 为自签证书 CA 文件路径。
	SSLCALocation string
	// SSLVerify 控制是否校验证书链（默认 true）。
	SSLVerify bool
	// FromEarliest 当消费者组无已提交 Offset 时是否从最早位置开始消费（MOJING_KAFKA_START=earliest）。
	FromEarliest bool
}

// StatusConsumer is one external service's status stream. ConsumerName is
// the key in backend.mq_consumed_messages and must stay equal to HotGo's so
// already-recorded messages are recognised as duplicates after the switch.
// StatusConsumer 描述一条外部服务任务状态 Kafka 流的消费元信息与故障探测配置。
type StatusConsumer struct {
	// Topic 为订阅的 Kafka Topic 名。
	Topic string
	// EventPrefix 为事件名前缀（如 "skin_analysis."），用于拼接默认事件集合。
	EventPrefix string
	// Events 为该消费者关心的事件类型白名单（accepted/progress/completed/failed/cancelled）。
	Events []string
	// ConsumerGroup 为 Kafka 消费者组 ID（必须与旧 HotGo queue 一致或受控切换）。
	ConsumerGroup string
	// ConsumerName 为数据库 mq_consumed_messages 幂等去重表中的 consumer 字段标识，必须与 HotGo 保持一致。
	ConsumerName string
	// ServiceDomain 为服务域标识（如 skin_analysis）。
	ServiceDomain string
	// TaskType 为任务类型（如 analyze_skin）。
	TaskType string
	// DisplayName 为面向日志/展示的服务可读名。
	DisplayName string
	// PublishTries 为 Centrifugo 推送重试次数（至少为 1）。
	PublishTries int
	// Watch 为任务卡死时的下游服务健康探测配置。
	Watch FailureWatch
}

// FailureWatch is enabled when BaseURL is set.
// FailureWatch 定义当任务长时间无进展时主动探测下游算法服务是否宕机的配置。
type FailureWatch struct {
	// BaseURL 为下游服务根地址；非空即启用探活。
	BaseURL string
	// ProbeSuffix 为探活探测的 HTTP 路径后缀（如 DeepResearch 使用 "/api/deep-report/reports?limit=1"）。
	ProbeSuffix string
	// Timeout 为单次健康探测的 HTTP 超时。
	Timeout time.Duration
	// UnavailableCode 为判定服务不可用时写入任务的错误码。
	UnavailableCode string
	// UserMessage 为推送给小程序前端的友好失败提示语。
	UserMessage string
}

// DialogueConsumer 描述硬件对话流消费者配置。
type DialogueConsumer struct {
	// Topic 为硬件对话 Kafka Topic。
	Topic string
	// ConsumerGroup 为消费者组 ID，默认 "hotgo-hardware-dialogue-consumer-local"。
	ConsumerGroup string
	// PublishTries 为 Centrifugo 推送最大尝试次数。
	PublishTries int
}

// Centrifuge 描述 Centrifugo 实时推送服务配置（同时被 server 签发 token 与 worker 发布消息复用）。
type Centrifuge struct {
	// Enabled 控制是否真实发起 HTTP 发布（false 时降级为 LogPublisher）。
	Enabled bool
	// APIURL 为 Centrifugo HTTP API 地址。
	APIURL string
	// APIKey 为 Centrifugo HTTP API 认证密钥。
	APIKey string
	// TokenHMACSecretKey 为签发前端连接/订阅 JWT Token 的 HMAC 密钥（仅 server 使用）。
	TokenHMACSecretKey string
	// Timeout 为单次 HTTP 发布超时（默认 3s）。
	Timeout time.Duration
}

// workerFile 映射 YAML 中 Worker 所需的配置结构（queue.kafka + mojing.*）。
type workerFile struct {
	Queue struct {
		Kafka struct {
			Address          any    `yaml:"address"`
			SecurityProtocol string `yaml:"securityProtocol"`
			SASLMechanism    string `yaml:"saslMechanism"`
			UserName         string `yaml:"userName"`
			Password         string `yaml:"password"`
			SSLCALocation    string `yaml:"sslCaLocation"`
			SSLVerify        *bool  `yaml:"sslVerify"`
		} `yaml:"kafka"`
	} `yaml:"queue"`
	Mojing struct {
		Runtime struct {
			Auth struct {
				AgentProjectionTokenRef string `yaml:"agentProjectionTokenRef"`
			} `yaml:"auth"`
			Postgres filePostgres `yaml:"postgres"`
		} `yaml:"runtime"`
		Agent struct {
			BaseURL string `yaml:"baseUrl"`
		} `yaml:"agent"`
		MQ struct {
			Enabled          bool         `yaml:"enabled"`
			Driver           string       `yaml:"driver"`
			SkinAnalysis     fileConsumer `yaml:"skinAnalysis"`
			SkinVault        fileConsumer `yaml:"skinVault"`
			DeepResearch     fileConsumer `yaml:"deepResearch"`
			SkinDiary        fileConsumer `yaml:"skinDiary"`
			HardwareDialogue fileConsumer `yaml:"hardwareDialogue"`
		} `yaml:"mq"`
		ExternalServices struct {
			DeepResearch  fileEndpoint `yaml:"deepResearch"`
			SkinDiary     fileEndpoint `yaml:"skinDiary"`
			SkinProcessor fileEndpoint `yaml:"skinProcessor"`
			SkinVault     fileEndpoint `yaml:"skinVault"`
		} `yaml:"externalServices"`
		Centrifuge struct {
			Enabled               bool   `yaml:"enabled"`
			APIURL                string `yaml:"apiUrl"`
			APIKey                string `yaml:"apiKey"`
			PublishTimeoutSeconds int    `yaml:"publishTimeoutSeconds"`
		} `yaml:"centrifuge"`
	} `yaml:"mojing"`
}

// fileConsumer 映射 YAML 中单个 MQ 消费者的定义。
type fileConsumer struct {
	Topic            string   `yaml:"topic"`
	EventPrefix      string   `yaml:"eventPrefix"`
	Events           []string `yaml:"events"`
	ConsumerGroup    string   `yaml:"consumerGroup"`
	RetryMaxAttempts int      `yaml:"retryMaxAttempts"`
}

// fileEndpoint 映射 YAML 中外部服务 URL 与超时秒数。
type fileEndpoint struct {
	BaseURL        string `yaml:"baseUrl"`
	TimeoutSeconds int    `yaml:"timeoutSeconds"`
}

// service describes the fixed identity of each HotGo status consumer.
// service 定义 4 个外部服务状态流在从 HotGo 迁移过程中必须保持不变的固定元数据（如幂等名与默认主题）。
type service struct {
	envName       string
	defaultTopic  string
	defaultGroup  string
	consumerName  string
	serviceDomain string
	taskType      string
	displayName   string
	probeSuffix   string
	unavailable   string
	userMessage   string
}

// services 固化了 4 条状态流消费者在 HotGo 时期的组名、幂等消费者名、故障错误码与中文用户提示。
var services = []service{
	{"SKIN_ANALYSIS", "skin_analysis", "hotgo-consumer-local", "hotgo-skin-analysis-status-consumer",
		"skin_analysis", "analyze_skin", "Skin analysis", "", "SKIN_ANALYSIS_UNAVAILABLE", "测肤失败"},
	{"SKIN_VAULT", "skincare_cabinet", "hotgo-skinvault-consumer-local", "hotgo-skinvault-status-consumer",
		"skinvault", "skincare_cabinet", "SkinVault", "", "SKIN_VAULT_UNAVAILABLE", "护肤品资料失败"},
	{"DEEP_RESEARCH", "deep_research", "hotgo-deepresearch-consumer-local", "hotgo-deepresearch-status-consumer",
		"deep_research", "deep_report", "DeepResearch", "/api/deep-report/reports?limit=1", "DEEP_RESEARCH_UNAVAILABLE", "深度报告失败"},
	{"SKIN_DIARY", "skin_diary", "hotgo-skindiary-consumer-local", "hotgo-skindiary-status-consumer",
		"skin_diary", "skin_diary", "SkinDiary", "", "SKIN_DIARY_UNAVAILABLE", "肌肤日记失败"},
}

// LoadWorker resolves the worker settings. Every secret accepts env://NAME,
// and MOJING_* variables override the file so a deployment never needs
// secrets written into YAML.
// LoadWorker 解析并构建 mojing-worker 配置：
// 1. 校验 mojing.mq.enabled=true 且 driver="kafka"；
// 2. 组装 Postgres、Kafka（支持单字符串或数组格式的 address）、Centrifugo、Agent 回调与 4+1 条消费流；
// 3. 调用 applyMode 防止开发机误连远程生产 Broker 抢占分区；
// 4. 调用 validate 校验必填参数。
func LoadWorker() (Worker, error) {
	path := dbutil.FirstText(os.Getenv("MOJING_CONFIG_FILE"), DefaultFile)
	var file workerFile
	if err := readYAML(path, &file); err != nil {
		return Worker{}, err
	}
	m := file.Mojing
	if !m.MQ.Enabled || strings.TrimSpace(m.MQ.Driver) != "kafka" {
		return Worker{}, fmt.Errorf("mojing.mq must be enabled with driver kafka")
	}
	k := file.Queue.Kafka
	w := Worker{
		Postgres: Postgres{
			URL:      dbutil.FirstText(os.Getenv("DATABASE_URL"), m.Runtime.Postgres.url()),
			MaxConns: 8,
		},
		Kafka: Kafka{
			Brokers:          splitList(dbutil.FirstText(os.Getenv("MOJING_KAFKA_BROKERS"), joinAddresses(k.Address))),
			SecurityProtocol: envOr("MOJING_KAFKA_SECURITY_PROTOCOL", k.SecurityProtocol),
			SASLMechanism:    envOr("MOJING_KAFKA_SASL_MECHANISM", k.SASLMechanism),
			UserName:         envOr("MOJING_KAFKA_USERNAME", k.UserName),
			Password:         envOr("MOJING_KAFKA_PASSWORD", k.Password),
			SSLCALocation:    envOr("MOJING_KAFKA_SSL_CA", k.SSLCALocation),
			SSLVerify:        k.SSLVerify == nil || *k.SSLVerify,
		},
		Centrifuge: Centrifuge{
			Enabled: m.Centrifuge.Enabled,
			APIURL:  envOr("MOJING_CENTRIFUGE_API_URL", m.Centrifuge.APIURL),
			APIKey:  envOr("MOJING_CENTRIFUGE_API_KEY", m.Centrifuge.APIKey),
			Timeout: seconds(m.Centrifuge.PublishTimeoutSeconds, 3),
		},
		AgentBaseURL: envOr("MOJING_AGENT_BASE_URL", m.Agent.BaseURL),
		AgentToken:   resolveRef(dbutil.FirstText(m.Runtime.Auth.AgentProjectionTokenRef, "env://MOJING_AGENT_PROJECTION_TOKEN")),
	}
	// 默认卡死判定超时为 1 小时，可通过 MOJING_TASK_TIMEOUT 调整（如测试时设为 90s）。
	w.TaskTimeout = time.Hour
	if raw := os.Getenv("MOJING_TASK_TIMEOUT"); raw != "" {
		d, err := time.ParseDuration(raw)
		if err != nil || d <= 0 {
			return Worker{}, fmt.Errorf("MOJING_TASK_TIMEOUT must be a positive duration such as 1h or 90s")
		}
		w.TaskTimeout = d
	}
	if raw := os.Getenv("MOJING_KAFKA_SSL_VERIFY"); raw != "" {
		w.Kafka.SSLVerify = raw != "false" && raw != "0"
	}
	if raw := os.Getenv("MOJING_CENTRIFUGE_ENABLED"); raw != "" {
		w.Centrifuge.Enabled = raw == "true" || raw == "1"
	}

	// 按固定顺序配对 YAML 消费者配置与对应外部服务探活端点。
	files := []fileConsumer{m.MQ.SkinAnalysis, m.MQ.SkinVault, m.MQ.DeepResearch, m.MQ.SkinDiary}
	endpoints := []fileEndpoint{m.ExternalServices.SkinProcessor, m.ExternalServices.SkinVault, m.ExternalServices.DeepResearch, m.ExternalServices.SkinDiary}
	for i, svc := range services {
		fc := files[i]
		// 若 Topic 与 Events 均为空，说明该流在当前环境中未启用，跳过注册。
		if strings.TrimSpace(fc.Topic) == "" && len(fc.Events) == 0 {
			continue
		}
		prefix := withDot(dbutil.FirstText(fc.EventPrefix, svc.defaultTopic+"."))
		events := fc.Events
		// 未显式列举 events 时，自动生成 5 个标准生命周期事件名。
		if len(events) == 0 {
			for _, s := range []string{"accepted", "progress", "completed", "failed", "cancelled"} {
				events = append(events, prefix+s)
			}
		}
		endpoint := endpoints[i]
		w.Consumers = append(w.Consumers, StatusConsumer{
			Topic:         dbutil.FirstText(fc.Topic, svc.defaultTopic),
			EventPrefix:   prefix,
			Events:        events,
			ConsumerGroup: dbutil.FirstText(fc.ConsumerGroup, svc.defaultGroup),
			ConsumerName:  svc.consumerName,
			ServiceDomain: svc.serviceDomain,
			TaskType:      svc.taskType,
			DisplayName:   svc.displayName,
			PublishTries:  max(fc.RetryMaxAttempts, 1),
			Watch: FailureWatch{
				BaseURL:         envOr("MOJING_EXTERNAL_"+svc.envName+"_BASE_URL", endpoint.BaseURL),
				ProbeSuffix:     svc.probeSuffix,
				Timeout:         seconds(endpoint.TimeoutSeconds, 5),
				UnavailableCode: svc.unavailable,
				UserMessage:     svc.userMessage,
			},
		})
	}
	// 配置硬件对话流消费者（若 Topic 非空）。
	if hd := m.MQ.HardwareDialogue; strings.TrimSpace(hd.Topic) != "" {
		w.HardwareDialogue = DialogueConsumer{
			Topic:         hd.Topic,
			ConsumerGroup: dbutil.FirstText(hd.ConsumerGroup, "hotgo-hardware-dialogue-consumer-local"),
			PublishTries:  max(hd.RetryMaxAttempts, 1),
		}
	}
	if err := w.applyMode(); err != nil {
		return Worker{}, err
	}
	return w, w.validate()
}

// applyMode resolves MOJING_WORKER_MODE.
//
// A shadow worker joins its own consumer groups (suffix -shadow-<host>, or
// MOJING_SHADOW_GROUP_SUFFIX), so it receives a full copy of the stream
// without taking partitions from the environment's real consumers, and it
// never writes back: Centrifugo is forced off and cmd/mojing-worker drops the
// producer, the DLQ writes and the Agent calls.
//
// A primary worker pointed at brokers outside this machine would join the
// shared groups of a real environment, so that needs
// MOJING_ALLOW_REMOTE_PRIMARY=true.
// applyMode 应用运行模式安全护栏：
//   - Primary 模式：若检测到非本机回环（localhost/127.x/::1）的远程 Broker，必须显式设置 MOJING_ALLOW_REMOTE_PRIMARY=true，
//     防止开发者在本地误启动 Primary 抢占测试/生产环境的 Kafka 分区；
//   - Shadow 模式：为所有消费者组自动追加独立后缀（避免影响正式组消费位移），并强制关闭 Centrifugo 推送。
func (w *Worker) applyMode() error {
	w.Mode = dbutil.FirstText(strings.TrimSpace(os.Getenv("MOJING_WORKER_MODE")), ModePrimary)
	w.Kafka.FromEarliest = os.Getenv("MOJING_KAFKA_START") == "earliest"
	switch w.Mode {
	case ModePrimary:
		if remote := remoteBrokers(w.Kafka.Brokers); len(remote) > 0 && os.Getenv("MOJING_ALLOW_REMOTE_PRIMARY") != "true" {
			return fmt.Errorf("brokers %v are not on this machine: run with MOJING_WORKER_MODE=shadow, "+
				"or set MOJING_ALLOW_REMOTE_PRIMARY=true when this process is the environment's real consumer", remote)
		}
		return nil
	case ModeShadow:
		suffix := os.Getenv("MOJING_SHADOW_GROUP_SUFFIX")
		if suffix == "" {
			host, _ := os.Hostname()
			suffix = "-shadow-" + dbutil.FirstText(host, "local")
		}
		for i := range w.Consumers {
			w.Consumers[i].ConsumerGroup += suffix
		}
		if w.HardwareDialogue.Topic != "" {
			w.HardwareDialogue.ConsumerGroup += suffix
		}
		w.Centrifuge.Enabled = false
		return nil
	default:
		return fmt.Errorf("MOJING_WORKER_MODE must be %q or %q", ModePrimary, ModeShadow)
	}
}

// remoteBrokers 筛选出所有非本机回环地址（非 localhost 且非 loopback IP）的 Broker 地址列表。
func remoteBrokers(brokers []string) []string {
	var remote []string
	for _, b := range brokers {
		host, _, err := net.SplitHostPort(strings.TrimSpace(b))
		if err != nil {
			host = strings.TrimSpace(b)
		}
		if host == "localhost" {
			continue
		}
		if ip := net.ParseIP(host); ip != nil && ip.IsLoopback() {
			continue
		}
		remote = append(remote, b)
	}
	return remote
}

// validate 校验 Worker 启动所需的核心依赖是否齐全。
func (w Worker) validate() error {
	var errs []error
	if w.Postgres.URL == "" {
		errs = append(errs, errors.New("postgres address is missing"))
	}
	if len(w.Kafka.Brokers) == 0 {
		errs = append(errs, errors.New("kafka brokers are missing (MOJING_KAFKA_BROKERS or queue.kafka.address)"))
	}
	if len(w.Consumers) == 0 && w.HardwareDialogue.Topic == "" {
		errs = append(errs, errors.New("no consumer is configured under mojing.mq"))
	}
	if w.Centrifuge.Enabled && (w.Centrifuge.APIURL == "" || w.Centrifuge.APIKey == "") {
		errs = append(errs, errors.New("centrifuge is enabled but apiUrl or apiKey is empty"))
	}
	return errors.Join(errs...)
}

// envOr 优先读取环境变量 name；为空时解析配置文件值 fileValue（支持 env:// 引用）。
func envOr(name, fileValue string) string {
	return dbutil.FirstText(os.Getenv(name), resolveRef(fileValue))
}

// joinAddresses 兼容 YAML 中 address 既可能是逗号分隔字符串也可能是字符串数组（[]any）的写法，并解析其中的 env:// 引用。
func joinAddresses(value any) string {
	switch typed := value.(type) {
	case string:
		return resolveRef(typed)
	case []any:
		parts := make([]string, 0, len(typed))
		for _, item := range typed {
			parts = append(parts, resolveRef(fmt.Sprint(item)))
		}
		return strings.Join(parts, ",")
	default:
		return ""
	}
}

// withDot 确保非空事件前缀以 "." 结尾，便于拼接事件后缀。
func withDot(prefix string) string {
	if prefix != "" && !strings.HasSuffix(prefix, ".") {
		return prefix + "."
	}
	return prefix
}

// seconds 将整型秒数转为 time.Duration；若 value <= 0 则使用 fallback 秒数。
func seconds(value, fallback int) time.Duration {
	if value <= 0 {
		value = fallback
	}
	return time.Duration(value) * time.Second
}
