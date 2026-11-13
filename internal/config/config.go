// Package config reads a YAML file in HotGo's layout, then lets environment
// variables override it. The YAML holds no secrets: every secret field is an
// env://NAME reference, filled from the process environment (.env locally).
package config

import (
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

// DefaultFile is relative to the working directory; the scripts run from the
// module root.
const DefaultFile = "config/local.yaml"

type Config struct {
	HTTP               HTTP
	Postgres           Postgres
	Redis              Redis
	Auth               Auth
	Centrifuge         Centrifuge
	Runtime            Runtime
	VolcTOS            VolcTOS
	VolcRTC            VolcRTC
	Public             Public
	DeviceRegistration DeviceRegistration
	// AgentBaseURL is mojing_agent's internal API (task retry/cancel).
	AgentBaseURL string
	External     External
	// Location formats the "Y-m-d H:i:s" times of the app API. HotGo used
	// the host's zone; this is explicit (MOJING_TIME_ZONE, default
	// Asia/Shanghai) so a UTC container does not shift every timestamp.
	Location *time.Location
}

type HTTP struct {
	Addr           string
	CORSOrigins    []string
	RequestTimeout time.Duration
}

type Postgres struct {
	URL      string
	MaxConns int32
}

type Redis struct {
	Addr     string
	DB       int
	Password string
}

type Auth struct {
	AgentProjectionToken string
	WechatMiniAppID      string
	WechatMiniAppSecret  string
}

// External are the content services the app API reads through
// (mojing.externalServices). An empty BaseURL answers <SERVICE>_BASE_URL_REQUIRED.
type External struct {
	DeepResearch, SkinDiary, SkinPhotoProcessor, SkinProcessor, SkinVault Endpoint
}

type Endpoint struct {
	BaseURL string
	Timeout time.Duration
}

type Runtime struct {
	StableMediaBaseURL string
}

// VolcTOS holds photo-bucket object storage for app media uploads.
type VolcTOS struct {
	Enabled           bool
	Endpoint          string
	PublicEndpoint    string
	Region            string
	PhotoBucket       string
	FirmwareBucket    string
	AccessKey         string
	SecretKey         string
	PresignTTLSeconds int
}

func (v VolcTOS) Configured() bool {
	return v.Enabled &&
		strings.TrimSpace(v.Endpoint) != "" &&
		strings.TrimSpace(v.Region) != "" &&
		strings.TrimSpace(v.PhotoBucket) != "" &&
		strings.TrimSpace(v.AccessKey) != "" &&
		strings.TrimSpace(v.SecretKey) != ""
}

func (v VolcTOS) FirmwareConfigured() bool {
	return v.Configured() && strings.TrimSpace(v.FirmwareBucket) != ""
}

type VolcRTC struct {
	CallbackSignature string
}

type Public struct {
	AgentForwardPath string
	VolcCallbackPath string
}

type DeviceRegistration struct {
	Enabled                 bool
	RegistrationSecret      string
	FactoryBatchID          string
	FactoryManufacturedAtMS int64
}

func (f fileEndpoint) endpoint(env string, defaultSeconds int) Endpoint {
	return Endpoint{BaseURL: envOr(env, f.BaseURL), Timeout: seconds(f.TimeoutSeconds, defaultSeconds)}
}

// Load resolves the config file from MOJING_CONFIG_FILE (falling back to the
// HotGo local file) and applies environment overrides.
func Load() (Config, error) {
	file, err := readFile(firstNonEmpty(os.Getenv("MOJING_CONFIG_FILE"), DefaultFile))
	if err != nil {
		return Config{}, err
	}
	rt, ext := file.Mojing.Runtime, file.Mojing.ExternalServices
	cfg := Config{
		HTTP: HTTP{
			Addr:           firstNonEmpty(os.Getenv("MOJING_HTTP_ADDR"), "127.0.0.1:8011"),
			CORSOrigins:    splitList(os.Getenv("MOJING_CORS_ORIGINS")),
			RequestTimeout: 10 * time.Second,
		},
		Postgres: Postgres{
			URL:      firstNonEmpty(os.Getenv("DATABASE_URL"), rt.Postgres.url()),
			MaxConns: 8,
		},
		Redis: Redis{
			Addr:     firstNonEmpty(os.Getenv("REDIS_ADDR"), rt.Redis.Address),
			Password: firstNonEmpty(os.Getenv("REDIS_PASSWORD"), resolveRef(rt.Redis.Password)),
		},
		Auth: Auth{
			AgentProjectionToken: resolveRef(firstNonEmpty(rt.Auth.AgentProjectionTokenRef, "env://MOJING_AGENT_PROJECTION_TOKEN")),
			WechatMiniAppID:      firstNonEmpty(os.Getenv("MOJING_WECHAT_MINIAPP_ID"), resolveRef(rt.Auth.WechatMiniAppIDRef)),
			WechatMiniAppSecret:  firstNonEmpty(os.Getenv("MOJING_WECHAT_MINIAPP_SECRET"), resolveRef(rt.Auth.WechatMiniAppSecretRef)),
		},
		Centrifuge: Centrifuge{
			Enabled:            file.Mojing.Centrifuge.Enabled,
			APIURL:             envOr("MOJING_CENTRIFUGE_API_URL", file.Mojing.Centrifuge.APIURL),
			APIKey:             envOr("MOJING_CENTRIFUGE_API_KEY", file.Mojing.Centrifuge.APIKey),
			TokenHMACSecretKey: envOr("MOJING_CENTRIFUGE_TOKEN_HMAC_SECRET", resolveRef(file.Mojing.Centrifuge.TokenHMACSecretRef)),
			Timeout:            seconds(file.Mojing.Centrifuge.PublishTimeoutSeconds, 3),
		},
		Runtime: Runtime{
			StableMediaBaseURL: envOr("MOJING_STABLE_MEDIA_BASE_URL", file.Mojing.Runtime.StableMediaBaseURL),
		},
		VolcTOS: loadVolcTOS(file.Mojing.VolcTOS),
		VolcRTC: VolcRTC{
			CallbackSignature: envOr("MOJING_VOLC_RTC_CALLBACK_SIGNATURE", resolveRef(file.Mojing.VolcRTC.CallbackSignatureRef)),
		},
		Public: Public{
			AgentForwardPath: firstNonEmpty(envOr("MOJING_AGENT_FORWARD_PATH", ""), file.Mojing.Public.AgentForwardPath, "/agent/forward/v1/chat/completions"),
			VolcCallbackPath: firstNonEmpty(envOr("MOJING_VOLC_CALLBACK_PATH", ""), file.Mojing.Public.VolcCallbackPath, "/volc/callback"),
		},
		DeviceRegistration: loadDeviceRegistration(file.Mojing.DeviceRegistration),
		AgentBaseURL:       envOr("MOJING_AGENT_BASE_URL", file.Mojing.Agent.BaseURL),
		External: External{
			DeepResearch:       ext.DeepResearch.endpoint("MOJING_DEEP_RESEARCH_BASE_URL", 10),
			SkinDiary:          ext.SkinDiary.endpoint("MOJING_SKIN_DIARY_BASE_URL", 10),
			SkinPhotoProcessor: ext.SkinPhotoProcessor.endpoint("MOJING_SKIN_PHOTO_PROCESSOR_BASE_URL", 20),
			SkinProcessor:      ext.SkinProcessor.endpoint("MOJING_SKIN_PROCESSOR_BASE_URL", 20),
			SkinVault:          ext.SkinVault.endpoint("MOJING_SKIN_VAULT_BASE_URL", 10),
		},
	}
	if raw := os.Getenv("MOJING_CENTRIFUGE_ENABLED"); raw != "" {
		cfg.Centrifuge.Enabled = raw == "true" || raw == "1"
	}
	if cfg.Location, err = time.LoadLocation(firstNonEmpty(os.Getenv("MOJING_TIME_ZONE"), "Asia/Shanghai")); err != nil {
		return Config{}, fmt.Errorf("MOJING_TIME_ZONE: %w", err)
	}
	if cfg.Redis.DB, err = atoiOrZero(firstNonEmpty(os.Getenv("REDIS_DB"), rt.Redis.DB)); err != nil {
		return Config{}, fmt.Errorf("redis db: %w", err)
	}
	if raw := os.Getenv("DATABASE_MAX_CONNS"); raw != "" {
		n, convErr := strconv.Atoi(raw)
		if convErr != nil || n <= 0 {
			return Config{}, fmt.Errorf("DATABASE_MAX_CONNS must be a positive integer")
		}
		cfg.Postgres.MaxConns = int32(n)
	}
	return cfg, cfg.validate()
}

// LoadDatabase resolves only the Postgres settings, for tools such as the
// migrate command that must not require the HTTP secrets.
func LoadDatabase() (Postgres, error) {
	file, err := readFile(firstNonEmpty(os.Getenv("MOJING_CONFIG_FILE"), DefaultFile))
	if err != nil {
		return Postgres{}, err
	}
	dsn := firstNonEmpty(os.Getenv("DATABASE_URL"), file.Mojing.Runtime.Postgres.url())
	if dsn == "" {
		return Postgres{}, errors.New("postgres address is missing (DATABASE_URL or mojing.runtime.postgres)")
	}
	return Postgres{URL: dsn, MaxConns: 2}, nil
}

func (c Config) validate() error {
	var errs []error
	if c.Postgres.URL == "" {
		errs = append(errs, errors.New("postgres address is missing (DATABASE_URL or mojing.runtime.postgres)"))
	}
	if c.Redis.Addr == "" {
		errs = append(errs, errors.New("redis address is missing (REDIS_ADDR or mojing.runtime.redis.address)"))
	}
	if c.Auth.AgentProjectionToken == "" {
		errs = append(errs, errors.New("MOJING_AGENT_PROJECTION_TOKEN is empty"))
	}
	if c.Centrifuge.Enabled && (c.Centrifuge.APIURL == "" || c.Centrifuge.APIKey == "") {
		errs = append(errs, errors.New("centrifuge is enabled but apiUrl or apiKey is empty"))
	}
	return errors.Join(errs...)
}

type fileConfig struct {
	Mojing struct {
		Runtime struct {
			StableMediaBaseURL string `yaml:"stableMediaBaseUrl"`
			Auth               struct {
				AgentProjectionTokenRef string `yaml:"agentProjectionTokenRef"`
				WechatMiniAppIDRef      string `yaml:"wechatMiniAppIdRef"`
				WechatMiniAppSecretRef  string `yaml:"wechatMiniAppSecretRef"`
			} `yaml:"auth"`
			Postgres filePostgres `yaml:"postgres"`
			Redis    struct {
				Address  string `yaml:"address"`
				DB       string `yaml:"db"`
				Password string `yaml:"password"`
			} `yaml:"redis"`
		} `yaml:"runtime"`
		VolcTOS fileVolcTOS `yaml:"volcTos"`
		VolcRTC struct {
			CallbackSignatureRef string `yaml:"callbackSignatureRef"`
		} `yaml:"volcRtc"`
		Public struct {
			AgentForwardPath string `yaml:"agentForwardPath"`
			VolcCallbackPath string `yaml:"volcCallbackPath"`
		} `yaml:"public"`
		DeviceRegistration fileDeviceRegistration `yaml:"deviceRegistration"`
		Agent              struct {
			BaseURL string `yaml:"baseUrl"`
		} `yaml:"agent"`
		Centrifuge struct {
			Enabled               bool   `yaml:"enabled"`
			APIURL                string `yaml:"apiUrl"`
			APIKey                string `yaml:"apiKey"`
			TokenHMACSecretRef    string `yaml:"tokenHmacSecretKey"`
			PublishTimeoutSeconds int    `yaml:"publishTimeoutSeconds"`
		} `yaml:"centrifuge"`
		ExternalServices struct {
			DeepResearch       fileEndpoint `yaml:"deepResearch"`
			SkinDiary          fileEndpoint `yaml:"skinDiary"`
			SkinPhotoProcessor fileEndpoint `yaml:"skinPhotoProcessor"`
			SkinProcessor      fileEndpoint `yaml:"skinProcessor"`
			SkinVault          fileEndpoint `yaml:"skinVault"`
		} `yaml:"externalServices"`
	} `yaml:"mojing"`
}

type filePostgres struct {
	Host     string `yaml:"host"`
	Port     string `yaml:"port"`
	User     string `yaml:"user"`
	Password string `yaml:"password"`
	Database string `yaml:"database"`
	SSLMode  string `yaml:"sslMode"`
}

func (p filePostgres) url() string {
	if p.Host == "" || p.User == "" || p.Database == "" {
		return ""
	}
	u := url.URL{
		Scheme:   "postgres",
		User:     url.UserPassword(p.User, resolveRef(p.Password)),
		Host:     net.JoinHostPort(p.Host, firstNonEmpty(p.Port, "5432")),
		Path:     "/" + p.Database,
		RawQuery: "sslmode=" + url.QueryEscape(firstNonEmpty(p.SSLMode, "disable")),
	}
	return u.String()
}

func readFile(path string) (fileConfig, error) {
	var parsed fileConfig
	return parsed, readYAML(path, &parsed)
}

// readYAML leaves out untouched when the file does not exist, so a deployment
// may configure everything through the environment.
func readYAML(path string, out any) error {
	data, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if err := yaml.Unmarshal(data, out); err != nil {
		return fmt.Errorf("parse %s: %w", path, err)
	}
	return nil
}

func resolveRef(ref string) string {
	ref = strings.TrimSpace(ref)
	if name, ok := strings.CutPrefix(ref, "env://"); ok {
		return strings.TrimSpace(os.Getenv(name))
	}
	return ref
}

func atoiOrZero(raw string) (int, error) {
	if strings.TrimSpace(raw) == "" {
		return 0, nil
	}
	return strconv.Atoi(strings.TrimSpace(raw))
}

func splitList(raw string) []string {
	var out []string
	for _, part := range strings.Split(raw, ",") {
		if part = strings.TrimSpace(part); part != "" {
			out = append(out, part)
		}
	}
	return out
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

type fileVolcTOS struct {
	Enabled           bool   `yaml:"enabled"`
	Endpoint          string `yaml:"endpoint"`
	PublicEndpoint    string `yaml:"publicEndpoint"`
	Region            string `yaml:"region"`
	PhotoBucket       string `yaml:"photoBucket"`
	FirmwareBucket    string `yaml:"firmwareBucket"`
	AccessKeyRef      string `yaml:"accessKeyRef"`
	SecretKeyRef      string `yaml:"secretKeyRef"`
	PresignTTLSeconds int    `yaml:"presignTtlSeconds"`
}

type fileDeviceRegistration struct {
	Enabled                 bool   `yaml:"enabled"`
	RegistrationSecret      string `yaml:"registrationSecret"`
	RegistrationSecretRef   string `yaml:"registrationSecretRef"`
	FactoryBatchID          string `yaml:"factoryBatchId"`
	FactoryManufacturedAtMS int64  `yaml:"factoryManufacturedAt"`
}

func loadVolcTOS(f fileVolcTOS) VolcTOS {
	enabled := f.Enabled
	if raw := os.Getenv("MOJING_VOLC_TOS_ENABLED"); raw != "" {
		enabled = raw == "true" || raw == "1"
	}
	return VolcTOS{
		Enabled:           enabled,
		Endpoint:          envOr("MOJING_VOLC_TOS_ENDPOINT", f.Endpoint),
		PublicEndpoint:    envOr("MOJING_VOLC_TOS_PUBLIC_ENDPOINT", f.PublicEndpoint),
		Region:            envOr("MOJING_VOLC_TOS_REGION", f.Region),
		PhotoBucket:       envOr("MOJING_VOLC_TOS_PHOTO_BUCKET", f.PhotoBucket),
		FirmwareBucket:    envOr("MOJING_VOLC_TOS_FIRMWARE_BUCKET", f.FirmwareBucket),
		AccessKey:         envOr("MOJING_VOLC_TOS_ACCESS_KEY", resolveRef(f.AccessKeyRef)),
		SecretKey:         envOr("MOJING_VOLC_TOS_SECRET_KEY", resolveRef(f.SecretKeyRef)),
		PresignTTLSeconds: f.PresignTTLSeconds,
	}
}

func loadDeviceRegistration(f fileDeviceRegistration) DeviceRegistration {
	enabled := f.Enabled
	if raw := os.Getenv("MOJING_DEVICE_REGISTRATION_ENABLED"); raw != "" {
		enabled = raw == "true" || raw == "1"
	}
	secret := firstNonEmpty(
		os.Getenv("MOJING_DEVICE_REGISTRATION_SECRET"),
		resolveRef(f.RegistrationSecretRef),
		strings.TrimSpace(f.RegistrationSecret),
	)
	if strings.HasPrefix(secret, "literal://") {
		secret = strings.TrimPrefix(secret, "literal://")
	}
	return DeviceRegistration{
		Enabled:                 enabled,
		RegistrationSecret:      secret,
		FactoryBatchID:          envOr("MOJING_FACTORY_BATCH_ID", f.FactoryBatchID),
		FactoryManufacturedAtMS: f.FactoryManufacturedAtMS,
	}
}
