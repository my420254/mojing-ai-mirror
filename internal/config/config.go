// Package config reads a YAML file in HotGo's layout, then lets environment
// variables override it. The YAML holds no secrets: every secret field is an
// env://NAME reference, filled from the process environment (.env locally).
//
// 【架构定位】
// config 包是 mojing-backend（包括 mojing-server、mojing-worker、mojing-migrate）的统一配置中心：
// 1. 兼容旧版 HotGo 的 YAML 结构（config/local.yaml），支持 Strangler Fig 渐进式迁移；
// 2. 通过 `env://VAR_NAME` 引用与环境变量覆盖机制，实现配置与密钥解耦（YAML 不落盘明文密钥）；
// 3. 按需提供细粒度加载函数（Load 全量、LoadDatabase 仅 DB、LoadWorker 仅 Worker），避免工具进程因缺少无关密钥启动失败。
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
// DefaultFile 是默认 YAML 配置文件的相对路径（要求运行进程的工作目录位于模块根目录）。
const DefaultFile = "config/local.yaml"

// Config 聚合了 mojing-server HTTP 服务所需的全部运行配置与外部依赖配置。
type Config struct {
	// HTTP 服务监听地址、CORS 白名单及普通短请求上下文超时。
	HTTP HTTP
	// Postgres 连接 DSN 与最大连接数上限。
	Postgres Postgres
	// Redis 地址、DB 索引与密码。
	Redis Redis
	// Auth 包含 Agent 内部投影密钥及微信小程序 AppID/Secret。
	Auth Auth
	// Centrifuge 控制实时消息推送服务端点及签发客户端 JWT 的 HMAC 密钥。
	Centrifuge Centrifuge
	// Runtime 保存静态/稳定媒体对外访问根地址等运行时基础信息。
	Runtime Runtime
	// VolcTOS 保存火山引擎对象存储（TOS）配置，用于硬件抓拍与固件分发预签名直传。
	VolcTOS VolcTOS
	// VolcRTC 保存火山引擎实时音视频回调签名密钥。
	VolcRTC VolcRTC
	// Public 保存对外暴露的可定制回调/转发路由路径。
	Public Public
	// DeviceRegistration 保存设备出厂预注册与 HMAC 校验密钥配置。
	DeviceRegistration DeviceRegistration
	// AgentBaseURL is mojing_agent's internal API (task retry/cancel).
	// AgentBaseURL 是 mojing_agent 内部服务根地址，用于聊天转发、任务重试与取消。
	AgentBaseURL string
	// External 保存下游 AI/内容算法微服务的 HTTP 端点与超时配置。
	External External
	// Location formats the "Y-m-d H:i:s" times of the app API. HotGo used
	// the host's zone; this is explicit (MOJING_TIME_ZONE, default
	// Asia/Shanghai) so a UTC container does not shift every timestamp.
	// Location 显式指定业务时区（默认 Asia/Shanghai），确保在 UTC 容器内格式化给小程序的本地时间不发生 8 小时偏移。
	Location *time.Location
}

// HTTP 定义 HTTP 服务监听、跨域与单次请求超时参数。
type HTTP struct {
	// Addr 为监听地址，默认 "127.0.0.1:8011"，可通过 MOJING_HTTP_ADDR 覆盖。
	Addr string
	// CORSOrigins 为允许的浏览器跨域 Origin 列表；为空表示不启用 CORS 头（微信小程序请求不受浏览器同源限制）。
	CORSOrigins []string
	// RequestTimeout 为普通 API 请求的 context 超时上限（默认 10s；SSE 与 WebSocket 长连接会被中间件豁免）。
	RequestTimeout time.Duration
}

// Postgres 定义 PostgreSQL 连接池配置。
type Postgres struct {
	// URL 为标准 libpq/postgres DSN 连接串。
	URL string
	// MaxConns 为 pgxpool 最大连接数（mojing-server 与 mojing-worker 默认 8，mojing-migrate 默认 2，可通过 DATABASE_MAX_CONNS 调整）。
	MaxConns int32
}

// Redis 定义 Redis 客户端连接配置。
type Redis struct {
	// Addr 为 host:port 格式地址。
	Addr string
	// DB 为逻辑库编号（0~15）。
	DB int
	// Password 为认证密码（可为空）。
	Password string
}

// Auth 定义服务间鉴权与第三方登录凭证。
type Auth struct {
	// AgentProjectionToken 是 mojing_agent 调用 /internal/agent/* 时携带的共享 Bearer Token。
	AgentProjectionToken string
	// WechatMiniAppID 是微信小程序 AppID（用于 code2Session 登录）。
	WechatMiniAppID string
	// WechatMiniAppSecret 是微信小程序 AppSecret。
	WechatMiniAppSecret string
}

// External are the content services the app API reads through
// (mojing.externalServices). An empty BaseURL answers <SERVICE>_BASE_URL_REQUIRED.
// External 聚合了 app API 需要透传/聚合的 5 个外部算法与内容服务端点。
type External struct {
	DeepResearch, SkinDiary, SkinPhotoProcessor, SkinProcessor, SkinVault Endpoint
}

// Endpoint 描述单个下游 HTTP 微服务的根 URL 与调用超时。
type Endpoint struct {
	BaseURL string
	Timeout time.Duration
}

// Runtime 描述运行时公共基础设施 URL。
type Runtime struct {
	// StableMediaBaseURL 为媒体代理/稳定对外访问域名根地址。
	StableMediaBaseURL string
}

// VolcTOS holds photo-bucket object storage for app media uploads.
// VolcTOS 保存火山引擎 TOS 对象存储访问凭证与存储桶参数。
type VolcTOS struct {
	// Enabled 为总开关，需为 true 且凭证完整才算已配置。
	Enabled bool
	// Endpoint 为服务端访问 TOS 的内网或公网 Endpoint。
	Endpoint string
	// PublicEndpoint 为生成给客户端/硬件直传的公网 Endpoint（若为空则退回 Endpoint）。
	PublicEndpoint string
	// Region 为 TOS 区域标识（如 cn-beijing）。
	Region string
	// PhotoBucket 为用户/硬件照片存储桶名。
	PhotoBucket string
	// FirmwareBucket 为设备 OTA 固件包存储桶名。
	FirmwareBucket string
	// AccessKey / SecretKey 为火山引擎 IAM AK/SK。
	AccessKey string
	SecretKey string
	// PresignTTLSeconds 为预签名 URL 的有效秒数。
	PresignTTLSeconds int
}

// Configured 检查照片对象存储所需的全部核心参数是否均非空且已启用。
func (v VolcTOS) Configured() bool {
	return v.Enabled &&
		strings.TrimSpace(v.Endpoint) != "" &&
		strings.TrimSpace(v.Region) != "" &&
		strings.TrimSpace(v.PhotoBucket) != "" &&
		strings.TrimSpace(v.AccessKey) != "" &&
		strings.TrimSpace(v.SecretKey) != ""
}

// FirmwareConfigured 在 Configured() 基础上额外要求配置了固件存储桶 FirmwareBucket。
func (v VolcTOS) FirmwareConfigured() bool {
	return v.Configured() && strings.TrimSpace(v.FirmwareBucket) != ""
}

// VolcRTC 保存火山引擎 RTC 回调验签配置。
type VolcRTC struct {
	// CallbackSignature 为火山 RTC 事件回调签名密钥。
	CallbackSignature string
}

// Public 保存需对外暴露且允许路径重映射的回调路由路径。
type Public struct {
	// AgentForwardPath 为 Agent 模型请求转发路径，默认 "/agent/forward/v1/chat/completions"。
	AgentForwardPath string
	// VolcCallbackPath 为火山引擎 RTC 回调路径，默认 "/volc/callback"。
	VolcCallbackPath string
}

// DeviceRegistration 保存硬件设备产线注册与密钥校验参数。
type DeviceRegistration struct {
	// Enabled 控制是否开启设备注册/出厂鉴权流程。
	Enabled bool
	// RegistrationSecret 为设备注册签名共享密钥。
	RegistrationSecret string
	// FactoryBatchID 为默认出厂批次号。
	FactoryBatchID string
	// FactoryManufacturedAtMS 为默认出厂时间戳（毫秒）。
	FactoryManufacturedAtMS int64
}

// endpoint 将 YAML 中的 fileEndpoint 结合环境变量覆盖转为运行时 Endpoint，超时时间<=0时使用 defaultSeconds。
func (f fileEndpoint) endpoint(env string, defaultSeconds int) Endpoint {
	return Endpoint{BaseURL: envOr(env, f.BaseURL), Timeout: seconds(f.TimeoutSeconds, defaultSeconds)}
}

// Load resolves the config file from MOJING_CONFIG_FILE (falling back to the
// HotGo local file) and applies environment overrides.
// Load 加载全量服务配置：优先从 MOJING_CONFIG_FILE 指定的 YAML 文件（不存在则回退到 DefaultFile，文件缺失也不报错以支持纯环境变量部署）读取，
// 随后应用环境变量覆盖，最后执行必填项与格式合法性校验（Fail-Fast）。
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
	// 允许通过环境变量显式开启/关闭 Centrifugo 实时推送（支持 "true" 或 "1"）。
	if raw := os.Getenv("MOJING_CENTRIFUGE_ENABLED"); raw != "" {
		cfg.Centrifuge.Enabled = raw == "true" || raw == "1"
	}
	// 解析显式业务时区（依赖 cmd/mojing-server 中导入的 _ "time/tzdata" 保证无系统时区库的精简镜像也能成功）。
	if cfg.Location, err = time.LoadLocation(firstNonEmpty(os.Getenv("MOJING_TIME_ZONE"), "Asia/Shanghai")); err != nil {
		return Config{}, fmt.Errorf("MOJING_TIME_ZONE: %w", err)
	}
	// 解析 Redis DB 编号，空串按 0 处理，非法数字直接报错。
	if cfg.Redis.DB, err = atoiOrZero(firstNonEmpty(os.Getenv("REDIS_DB"), rt.Redis.DB)); err != nil {
		return Config{}, fmt.Errorf("redis db: %w", err)
	}
	// 允许运维通过 DATABASE_MAX_CONNS 调优连接池大小，校验必须为正整数。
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
// LoadDatabase 仅解析数据库连接配置（供 mojing-migrate 使用），避免迁移工具因缺少 Redis/Auth 等 HTTP 运行期密钥而报错。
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

// validate 对关键基础设施与认证配置执行启动前强校验，收集所有错误后通过 errors.Join 一次性报告。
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

// fileConfig 映射 HotGo/Mojing YAML 配置文件的顶层结构体（仅内部反序列化使用）。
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

// filePostgres 映射 YAML 中分字段描述的 Postgres 连接配置。
type filePostgres struct {
	Host     string `yaml:"host"`
	Port     string `yaml:"port"`
	User     string `yaml:"user"`
	Password string `yaml:"password"`
	Database string `yaml:"database"`
	SSLMode  string `yaml:"sslMode"`
}

// url 将 YAML 的分字段 Postgres 配置拼装为标准 URI（使用 url.URL 自动对用户名/密码中的特殊字符进行转义）。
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

// readFile 读取并反序列化 server 配置文件为 fileConfig。
func readFile(path string) (fileConfig, error) {
	var parsed fileConfig
	return parsed, readYAML(path, &parsed)
}

// readYAML leaves out untouched when the file does not exist, so a deployment
// may configure everything through the environment.
// readYAML 读取指定路径的 YAML 文件并解码到 out；若文件不存在（os.ErrNotExist），静默返回 nil 以支持纯环境变量无文件部署。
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

// resolveRef 解析配置值引用：若以 "env://" 开头则读取对应环境变量并裁剪首尾空白，否则原样返回字面值。
func resolveRef(ref string) string {
	ref = strings.TrimSpace(ref)
	if name, ok := strings.CutPrefix(ref, "env://"); ok {
		return strings.TrimSpace(os.Getenv(name))
	}
	return ref
}

// atoiOrZero 将字符串转为整数；空白字符串视为 0。
func atoiOrZero(raw string) (int, error) {
	if strings.TrimSpace(raw) == "" {
		return 0, nil
	}
	return strconv.Atoi(strings.TrimSpace(raw))
}

// splitList 将逗号分隔的字符串拆分为去空白后的非空字符串切片（用于 CORSOrigin、Kafka Brokers 等）。
func splitList(raw string) []string {
	var out []string
	for _, part := range strings.Split(raw, ",") {
		if part = strings.TrimSpace(part); part != "" {
			out = append(out, part)
		}
	}
	return out
}

// firstNonEmpty 按优先级返回第一个裁剪空白后非空的字符串。
func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

// fileVolcTOS 映射 YAML 中火山 TOS 对象存储配置块。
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

// fileDeviceRegistration 映射 YAML 中设备出厂注册配置块。
type fileDeviceRegistration struct {
	Enabled                 bool   `yaml:"enabled"`
	RegistrationSecret      string `yaml:"registrationSecret"`
	RegistrationSecretRef   string `yaml:"registrationSecretRef"`
	FactoryBatchID          string `yaml:"factoryBatchId"`
	FactoryManufacturedAtMS int64  `yaml:"factoryManufacturedAt"`
}

// loadVolcTOS 合并 YAML 与环境变量覆盖生成 VolcTOS 配置。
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

// loadDeviceRegistration 合并 YAML 与环境变量生成设备注册配置；支持 `literal://` 前缀用于显式声明明文测试密钥。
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
