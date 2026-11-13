package config

import (
	"errors"
	"fmt"
	"net"
	"os"
	"strings"
	"time"
)

// Worker is everything cmd/mojing-worker needs. It reads the same HotGo YAML
// sections (queue.kafka, mojing.mq, mojing.centrifuge, mojing.externalServices,
// mojing.agent) so one file still describes one environment.
type Worker struct {
	Postgres         Postgres
	Kafka            Kafka
	Consumers        []StatusConsumer
	HardwareDialogue DialogueConsumer
	Centrifuge       Centrifuge
	AgentBaseURL     string
	AgentToken       string
	// TaskTimeout is MOJING_TASK_TIMEOUT (a Go duration), default one hour.
	TaskTimeout time.Duration
	// Mode is MOJING_WORKER_MODE: ModePrimary owns the groups and acts on
	// failures; ModeShadow only observes. See LoadWorker.
	Mode string
}

const (
	ModePrimary = "primary"
	ModeShadow  = "shadow"
)

// Shadow reports whether the worker must stay read-only towards Kafka, the
// Agent and Centrifugo.
func (w Worker) Shadow() bool { return w.Mode == ModeShadow }

type Kafka struct {
	Brokers          []string
	SecurityProtocol string
	SASLMechanism    string
	UserName         string
	Password         string
	SSLCALocation    string
	SSLVerify        bool
	FromEarliest     bool
}

// StatusConsumer is one external service's status stream. ConsumerName is
// the key in backend.mq_consumed_messages and must stay equal to HotGo's so
// already-recorded messages are recognised as duplicates after the switch.
type StatusConsumer struct {
	Topic         string
	EventPrefix   string
	Events        []string
	ConsumerGroup string
	ConsumerName  string
	ServiceDomain string
	TaskType      string
	DisplayName   string
	PublishTries  int
	Watch         FailureWatch
}

// FailureWatch is enabled when BaseURL is set.
type FailureWatch struct {
	BaseURL         string
	ProbeSuffix     string
	Timeout         time.Duration
	UnavailableCode string
	UserMessage     string
}

type DialogueConsumer struct {
	Topic         string
	ConsumerGroup string
	PublishTries  int
}

type Centrifuge struct {
	Enabled            bool
	APIURL             string
	APIKey             string
	TokenHMACSecretKey string
	Timeout            time.Duration
}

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

type fileConsumer struct {
	Topic            string   `yaml:"topic"`
	EventPrefix      string   `yaml:"eventPrefix"`
	Events           []string `yaml:"events"`
	ConsumerGroup    string   `yaml:"consumerGroup"`
	RetryMaxAttempts int      `yaml:"retryMaxAttempts"`
}

type fileEndpoint struct {
	BaseURL        string `yaml:"baseUrl"`
	TimeoutSeconds int    `yaml:"timeoutSeconds"`
}

// service describes the fixed identity of each HotGo status consumer.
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
func LoadWorker() (Worker, error) {
	path := firstNonEmpty(os.Getenv("MOJING_CONFIG_FILE"), DefaultFile)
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
			URL:      firstNonEmpty(os.Getenv("DATABASE_URL"), m.Runtime.Postgres.url()),
			MaxConns: 8,
		},
		Kafka: Kafka{
			Brokers:          splitList(firstNonEmpty(os.Getenv("MOJING_KAFKA_BROKERS"), joinAddresses(k.Address))),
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
		AgentToken:   resolveRef(firstNonEmpty(m.Runtime.Auth.AgentProjectionTokenRef, "env://MOJING_AGENT_PROJECTION_TOKEN")),
	}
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

	files := []fileConsumer{m.MQ.SkinAnalysis, m.MQ.SkinVault, m.MQ.DeepResearch, m.MQ.SkinDiary}
	endpoints := []fileEndpoint{m.ExternalServices.SkinProcessor, m.ExternalServices.SkinVault, m.ExternalServices.DeepResearch, m.ExternalServices.SkinDiary}
	for i, svc := range services {
		fc := files[i]
		if strings.TrimSpace(fc.Topic) == "" && len(fc.Events) == 0 {
			continue
		}
		prefix := withDot(firstNonEmpty(fc.EventPrefix, svc.defaultTopic+"."))
		events := fc.Events
		if len(events) == 0 {
			for _, s := range []string{"accepted", "progress", "completed", "failed", "cancelled"} {
				events = append(events, prefix+s)
			}
		}
		endpoint := endpoints[i]
		w.Consumers = append(w.Consumers, StatusConsumer{
			Topic:         firstNonEmpty(fc.Topic, svc.defaultTopic),
			EventPrefix:   prefix,
			Events:        events,
			ConsumerGroup: firstNonEmpty(fc.ConsumerGroup, svc.defaultGroup),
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
	if hd := m.MQ.HardwareDialogue; strings.TrimSpace(hd.Topic) != "" {
		w.HardwareDialogue = DialogueConsumer{
			Topic:         hd.Topic,
			ConsumerGroup: firstNonEmpty(hd.ConsumerGroup, "hotgo-hardware-dialogue-consumer-local"),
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
func (w *Worker) applyMode() error {
	w.Mode = firstNonEmpty(strings.TrimSpace(os.Getenv("MOJING_WORKER_MODE")), ModePrimary)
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
			suffix = "-shadow-" + firstNonEmpty(host, "local")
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

func envOr(name, fileValue string) string {
	return firstNonEmpty(os.Getenv(name), resolveRef(fileValue))
}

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

func withDot(prefix string) string {
	if prefix != "" && !strings.HasSuffix(prefix, ".") {
		return prefix + "."
	}
	return prefix
}

func seconds(value, fallback int) time.Duration {
	if value <= 0 {
		value = fallback
	}
	return time.Duration(value) * time.Second
}
