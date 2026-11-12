package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const workerYAML = `
queue:
  kafka:
    address: "env://TEST_KAFKA_ADDR"
    securityProtocol: "SASL_SSL"
    saslMechanism: "SCRAM-SHA-256"
    userName: "env://TEST_KAFKA_USER"
    password: "env://TEST_KAFKA_PASS"
    sslVerify: false
mojing:
  runtime:
    postgres: {host: db, user: u, password: p, database: Mojing}
  agent:
    baseUrl: "http://agent:8003"
  mq:
    enabled: true
    driver: kafka
    skinAnalysis:
      topic: skin_analysis
      events: [skin_analysis.accepted, skin_analysis.failed]
      consumerGroup: hotgo-consumer-local
      retryMaxAttempts: 3
    deepResearch:
      topic: deep_research
      eventPrefix: deep_research
    hardwareDialogue:
      topic: hardware_dialogue
  externalServices:
    deepResearch: {baseUrl: "https://dr", timeoutSeconds: 10}
  centrifuge:
    enabled: true
    apiUrl: "https://cf/api"
    apiKey: "env://TEST_CF_KEY"
`

func TestLoadWorkerReadsHotGoSections(t *testing.T) {
	path := filepath.Join(t.TempDir(), "c.yaml")
	if err := os.WriteFile(path, []byte(workerYAML), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("MOJING_CONFIG_FILE", path)
	t.Setenv("TEST_KAFKA_ADDR", "a:9092, b:9092")
	t.Setenv("TEST_KAFKA_USER", "user")
	t.Setenv("TEST_KAFKA_PASS", "pass")
	t.Setenv("TEST_CF_KEY", "cf")
	t.Setenv("DATABASE_URL", "")
	t.Setenv("MOJING_ALLOW_REMOTE_PRIMARY", "true")

	w, err := LoadWorker()
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(w.Kafka.Brokers, ",") != "a:9092,b:9092" || w.Kafka.UserName != "user" || w.Kafka.SSLVerify || w.Kafka.SASLMechanism != "SCRAM-SHA-256" {
		t.Fatalf("kafka = %+v", w.Kafka)
	}
	if len(w.Consumers) != 2 {
		t.Fatalf("consumers = %+v", w.Consumers)
	}
	skin, dr := w.Consumers[0], w.Consumers[1]
	if skin.ConsumerName != "hotgo-skin-analysis-status-consumer" || skin.PublishTries != 3 || len(skin.Events) != 2 || skin.Watch.BaseURL != "" {
		t.Fatalf("skin = %+v", skin)
	}
	if dr.EventPrefix != "deep_research." || len(dr.Events) != 5 || dr.ConsumerGroup != "hotgo-deepresearch-consumer-local" ||
		dr.ServiceDomain != "deep_research" || dr.Watch.BaseURL != "https://dr" || dr.Watch.ProbeSuffix == "" {
		t.Fatalf("deep research = %+v", dr)
	}
	if w.HardwareDialogue.ConsumerGroup != "hotgo-hardware-dialogue-consumer-local" || w.Centrifuge.APIKey != "cf" || w.AgentBaseURL != "http://agent:8003" {
		t.Fatalf("worker = %+v", w)
	}

	t.Setenv("MOJING_KAFKA_BROKERS", "localhost:9092")
	t.Setenv("MOJING_CENTRIFUGE_ENABLED", "false")
	t.Setenv("MOJING_EXTERNAL_DEEP_RESEARCH_BASE_URL", "http://127.0.0.1:1")
	w, err = LoadWorker()
	if err != nil {
		t.Fatal(err)
	}
	if w.Kafka.Brokers[0] != "localhost:9092" || w.Centrifuge.Enabled || w.Consumers[1].Watch.BaseURL != "http://127.0.0.1:1" {
		t.Fatalf("overrides not applied: %+v", w)
	}
}

func shadowEnv(t *testing.T) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "c.yaml")
	if err := os.WriteFile(path, []byte(workerYAML), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("MOJING_CONFIG_FILE", path)
	t.Setenv("TEST_KAFKA_ADDR", "kafka.cloud.example:9491")
	t.Setenv("TEST_CF_KEY", "cf")
	t.Setenv("DATABASE_URL", "")
	t.Setenv("MOJING_ALLOW_REMOTE_PRIMARY", "")
	t.Setenv("MOJING_SHADOW_GROUP_SUFFIX", "")
}

func TestPrimaryRefusesRemoteBrokers(t *testing.T) {
	shadowEnv(t)
	t.Setenv("MOJING_WORKER_MODE", "")
	if _, err := LoadWorker(); err == nil || !strings.Contains(err.Error(), "MOJING_WORKER_MODE=shadow") {
		t.Fatalf("remote primary accepted: %v", err)
	}
	t.Setenv("MOJING_KAFKA_BROKERS", "127.0.0.1:9092,localhost:9093,[::1]:9094")
	if _, err := LoadWorker(); err != nil {
		t.Fatalf("loopback brokers rejected: %v", err)
	}
}

func TestShadowUsesOwnGroupsAndNeverPushes(t *testing.T) {
	shadowEnv(t)
	t.Setenv("MOJING_WORKER_MODE", "shadow")
	t.Setenv("MOJING_SHADOW_GROUP_SUFFIX", "-shadow-test")
	t.Setenv("MOJING_KAFKA_START", "earliest")
	w, err := LoadWorker()
	if err != nil {
		t.Fatal(err)
	}
	if !w.Shadow() || w.Centrifuge.Enabled || !w.Kafka.FromEarliest {
		t.Fatalf("worker = %+v", w)
	}
	for _, c := range w.Consumers {
		if !strings.HasSuffix(c.ConsumerGroup, "-shadow-test") {
			t.Fatalf("group %s shared with the environment", c.ConsumerGroup)
		}
	}
	if w.HardwareDialogue.ConsumerGroup != "hotgo-hardware-dialogue-consumer-local-shadow-test" {
		t.Fatalf("dialogue group = %s", w.HardwareDialogue.ConsumerGroup)
	}
	t.Setenv("MOJING_WORKER_MODE", "mirror")
	if _, err := LoadWorker(); err == nil {
		t.Fatal("unknown mode accepted")
	}
}

func TestLoadWorkerFailsClosed(t *testing.T) {
	path := filepath.Join(t.TempDir(), "c.yaml")
	_ = os.WriteFile(path, []byte("mojing:\n  mq: {enabled: true, driver: kafka}\n  centrifuge: {enabled: true}\n"), 0o600)
	t.Setenv("MOJING_CONFIG_FILE", path)
	t.Setenv("DATABASE_URL", "")
	t.Setenv("MOJING_KAFKA_BROKERS", "")
	_, err := LoadWorker()
	if err == nil {
		t.Fatal("empty config accepted")
	}
	for _, want := range []string{"postgres", "kafka brokers", "no consumer", "centrifuge"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error lacks %q: %v", want, err)
		}
	}
}
