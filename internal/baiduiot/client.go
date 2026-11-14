// Package baiduiot 负责在设备注册（Provisioning）阶段对接百度天工物联网核心（Baidu IoT Core），
// 为魔镜硬件端（virtual-mirror / 实体镜）分配独立的 IoT 设备身份与 MQTT 接入密钥。
//
// 在三端架构（小程序端 <-> mojing-backend <-> mojing_agent / 魔镜硬件端）中的定位：
//   - 上游调用方：`internal/device/registration.go` 在处理 `/internal/devices/register` 时调用本包；
//   - 下游依赖方：百度 IoT Core OpenAPI（或具备 BCE v1 签名能力的网关/Sidecar 代理）；
//   - 注意事项：当前 HTTP 客户端 `call` 方法使用 HTTP BasicAuth 透传 AK/SK，依赖网关/Sidecar 完成
//     Baidu BCE v1 规范签名；直连百度公网端点而未经过签名网关时会返回认证错误。
package baiduiot

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
)

// maxResponseBytes 限制百度 IoT Core OpenAPI 响应体的最大读取字节数（1 MiB），
// 防止上游异常或恶意大响应体导致服务端内存 OOM。
const maxResponseBytes = 1 << 20

// deviceNamePattern 校验设备编码（DeviceCode）是否满足百度 IoT Core 对设备名称的格式约束：
// 仅允许 1~40 位 ASCII 字母、数字、下划线或短横线，防止路径/参数注入或上游 400 拒绝。
var deviceNamePattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,40}$`)

// Config 封装百度 IoT Core OpenAPI 调用及下发给设备的 MQTT Broker 连接配置。
type Config struct {
	// Endpoint 为百度 IoT Core OpenAPI（或本地签名 Sidecar 网关）的基础 URL，例如 https://iot.bj.baidubce.com。
	Endpoint string
	// AccessKey 为百度云 BCE 访问密钥 AK（Access Key ID）。
	AccessKey string
	// SecretKey 为百度云 BCE 访问密钥 SK（Secret Access Key），敏感凭证禁止落盘或日志输出。
	SecretKey string
	// IoTCoreID 为百度天工 IoT Core 实例 ID，用于拼接 API 路径及默认 Broker 域名。
	IoTCoreID string
	// Region 为百度云区域标识（如 bj、gz），用于构造默认 MQTT Broker 域名。
	Region string
	// DeviceTemplateID 为百度 IoT Core 设备模板 ID，新建设备时绑定物模型/权限策略。
	DeviceTemplateID string
	// BrokerHost 为下发给设备端的 MQTT Broker 主机名；未配置时自动推导为 <IoTCoreID>.iot.<Region>.baidubce.com。
	BrokerHost string
	// BrokerPort 为下发给设备端的 MQTT Broker 端口号，默认 1884（TLS 端口）。
	BrokerPort int
	// UseTLS 指示设备连接 MQTT Broker 是否启用 TLS 加密传输。
	UseTLS bool
	// AuthAlgorithm 指定 MQTT 动态鉴权签名算法（"MD5" 或 "SHA256"），默认 "MD5"。
	AuthAlgorithm string
	// Timeout 为单次 OpenAPI HTTP 请求超时时间，默认 10 秒。
	Timeout time.Duration
}

// ConfigFromEnv 从环境变量加载百度 IoT Core 与设备端 MQTT 配置。
// 返回值 cfg 为解析后的配置结构体；第二个返回值 ok 为 true 表示核心必填项齐全，可启用百度 IoT 设备签发。
func ConfigFromEnv() (Config, bool) {
	// 逐项读取环境变量并去除首尾空白字符，避免配置中心/容器注入尾随换行符导致校验失败。
	cfg := Config{
		Endpoint:         strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_ENDPOINT")),
		AccessKey:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_ACCESS_KEY")),
		SecretKey:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_SECRET_KEY")),
		IoTCoreID:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_CORE_ID")),
		Region:           strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_REGION")),
		DeviceTemplateID: strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_DEVICE_TEMPLATE_ID")),
		BrokerHost:       strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_BROKER_HOST")),
		// 默认使用 MD5（百度 IoT Core thingidp 兼容模式），并统一转换为大写。
		AuthAlgorithm: strings.ToUpper(firstNonEmpty(os.Getenv("MOJING_DEVICE_MQTT_AUTH_ALGORITHM"), "MD5")),
		// 统一设置 10 秒 HTTP 超时，防止上游挂死拖垮设备注册接口的 Goroutine。
		Timeout: 10 * time.Second,
	}
	// 若显式配置了端口字符串则解析为整数，解析失败保持零值并由下方逻辑兜底。
	if p := strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_BROKER_PORT")); p != "" {
		fmt.Sscanf(p, "%d", &cfg.BrokerPort)
	}
	// 端口未配置或为 0 时默认使用百度 IoT Core 标准 TLS 端口 1884。
	if cfg.BrokerPort == 0 {
		cfg.BrokerPort = 1884
	}
	// 当显式开启 TLS 或端口为 1884 时启用 TLS。
	cfg.UseTLS = os.Getenv("MOJING_DEVICE_MQTT_USE_TLS") == "true" || cfg.BrokerPort == 1884
	// 任一核心凭证或实例标识缺失时返回 false，调用方据此返回 BAIDU_IOT_PROVIDER_NOT_CONFIGURED。
	if cfg.Endpoint == "" || cfg.AccessKey == "" || cfg.SecretKey == "" || cfg.IoTCoreID == "" || cfg.Region == "" || cfg.DeviceTemplateID == "" {
		return cfg, false
	}
	// 未单独指定 BrokerHost 时按百度 IoT Core 域名规范自动拼接。
	if cfg.BrokerHost == "" {
		cfg.BrokerHost = fmt.Sprintf("%s.iot.%s.baidubce.com", cfg.IoTCoreID, cfg.Region)
	}
	return cfg, true
}

// ProvisionInput 表示一次设备身份签发（创建百度 IoT 设备）的输入参数。
type ProvisionInput struct {
	// DeviceCode 为魔镜设备的唯一编码（将作为百度 IoT Core 的 device name）。
	DeviceCode string
	// TraceID 为链路追踪标识，透传至下游 HTTP 请求头 `X-Trace-Id` 便于跨系统排障。
	TraceID string
}

// ProvisionResult 表示百度 IoT Core 签发完成后的设备身份与 MQTT 连接信息。
type ProvisionResult struct {
	// Provider 固定为 "baidu-iot"，标识凭据来源。
	Provider string
	// IoTCoreID 所属百度 IoT Core 实例 ID。
	IoTCoreID string
	// Region 所属百度云地域。
	Region string
	// MQTTDeviceKey 设备在百度 IoT Core 中的唯一设备名（deviceKey）。
	MQTTDeviceKey string
	// MQTTDeviceSecret 百度 IoT Core 返回的设备密钥（deviceSecret），用于生成 MQTT 连接密码。
	MQTTDeviceSecret string
	// MQTTSecretRef 密钥逻辑引用路径（secret://baidu-iot/device/<name>），用于数据库脱敏引用记录。
	MQTTSecretRef string
	// AuthAlgorithm 下发给设备端计算 MQTT 密码的算法（MD5 / SHA256）。
	AuthAlgorithm string
	// BrokerHost 设备需要连接的 MQTT Broker 域名。
	BrokerHost string
	// BrokerPort 设备需要连接的 MQTT Broker 端口。
	BrokerPort int
	// UseTLS 设备连接 MQTT Broker 是否启用 TLS。
	UseTLS bool
}

// Client 封装了与百度 IoT Core OpenAPI 通信的 Resty HTTP 客户端与配置。
type Client struct {
	// cfg 保存初始化时传入的不可变配置快照。
	cfg Config
	// rest 为预配置了超时时间与响应体大小上限的 resty 客户端实例（并发安全，可复用）。
	rest *resty.Client
}

// NewClient 根据给定 Config 创建百度 IoT Core 客户端实例，并设置超时与响应体上限保护。
func NewClient(cfg Config) *Client {
	return &Client{
		cfg: cfg,
		rest: resty.New().
			SetTimeout(cfg.Timeout).
			SetResponseBodyLimit(maxResponseBytes),
	}
}

// ProvisionDevice 调用百度 IoT Core 接口创建新设备并获取设备密钥（SecretKey）。
//
// 参数：
//   - ctx: 上游请求上下文，用于超时与取消传播；
//   - in: 包含 DeviceCode 与 TraceID 的输入结构体。
//
// 返回：成功时返回包含设备密钥和 Broker 信息的 ProvisionResult；
// 失败时返回明确错误码（BAIDU_IOT_DEVICE_NAME_INVALID / BAIDU_IOT_DEVICE_SECRET_MISSING / API 错误）。
func (c *Client) ProvisionDevice(ctx context.Context, in ProvisionInput) (ProvisionResult, error) {
	// 清理设备编码空白并执行白名单正则校验（Fail-Fast），防止非法字符拼接进路径或请求体。
	deviceName := strings.TrimSpace(in.DeviceCode)
	if !deviceNamePattern.MatchString(deviceName) {
		return ProvisionResult{}, errors.New("BAIDU_IOT_DEVICE_NAME_INVALID")
	}
	// 构造百度 IoT Core 创建设备接口的 JSON 请求体，认证方式采用 SIGNATURE（密钥签名模式）。
	body, _ := json.Marshal(map[string]any{
		"name": deviceName, "templateId": c.cfg.DeviceTemplateID, "authType": "SIGNATURE", "desc": "mojing device " + deviceName,
	})
	// 对 IoTCoreID 进行 URL 路径转义后拼接接口路径。
	path := fmt.Sprintf("/v1/iotcore/%s/device/new", url.PathEscape(c.cfg.IoTCoreID))
	// 仅反序列化接口响应中关心的设备名与密钥字段。
	var created struct {
		Name      string `json:"name"`
		SecretKey string `json:"secretKey"`
	}
	// 发起 POST 请求调用远程（或网关代理后的）百度 IoT Core OpenAPI。
	if err := c.call(ctx, http.MethodPost, path, body, in.TraceID, &created); err != nil {
		return ProvisionResult{}, err
	}
	// 若服务端未回传 name 字段，回退使用请求时的 deviceName。
	if created.Name == "" {
		created.Name = deviceName
	}
	// 强校验设备密钥非空；缺失密钥意味着后续无法生成 MQTT 登录凭据，必须阻断注册流程。
	if strings.TrimSpace(created.SecretKey) == "" {
		return ProvisionResult{}, errors.New("BAIDU_IOT_DEVICE_SECRET_MISSING")
	}
	// 组装返回结果，供 `device.Handler` 持久化到 `device_mqtt_credentials` 并返回给硬件端。
	return ProvisionResult{
		Provider: "baidu-iot", IoTCoreID: c.cfg.IoTCoreID, Region: c.cfg.Region,
		MQTTDeviceKey: created.Name, MQTTDeviceSecret: created.SecretKey,
		MQTTSecretRef: "secret://baidu-iot/device/" + created.Name,
		AuthAlgorithm: c.cfg.AuthAlgorithm, BrokerHost: c.cfg.BrokerHost,
		BrokerPort: c.cfg.BrokerPort, UseTLS: c.cfg.UseTLS,
	}, nil
}

// call 执行底层 HTTP 请求并统一处理端点校验、请求头注入、HTTP 状态码检查和 JSON 解码。
func (c *Client) call(ctx context.Context, method, path string, body []byte, traceID string, out any) error {
	// 解析并校验 Endpoint 是否为包含 Host 的合法 URL。
	endpoint, err := url.Parse(c.cfg.Endpoint)
	if err != nil || endpoint.Host == "" {
		return errors.New("BAIDU_IOT_ENDPOINT_INVALID")
	}
	// 去除 Endpoint 末尾斜杠后安全拼接子路径，避免出现双斜杠 `//v1/...`。
	endpoint.Path = strings.TrimRight(endpoint.Path, "/") + path
	r := c.rest.R().
		SetContext(ctx).
		// Baidu OpenAPI auth omitted here — deployments with BAIDU_IOT credentials configured
		// expect the gateway or sidecar to sign requests; raw keys without signing return API errors.
		SetBasicAuth(c.cfg.AccessKey, c.cfg.SecretKey)
	// 当存在请求体时显式设置 JSON Content-Type 并写入负载。
	if len(body) > 0 {
		r.SetHeader("Content-Type", "application/json").SetBody(body)
	}
	// 透传全链路追踪 ID，方便与签名网关/Sidecar 日志对齐排查。
	if traceID != "" {
		r.SetHeader("X-Trace-Id", traceID)
	}
	// 执行 HTTP 调用；resty 已配置 Timeout 与 ResponseBodyLimit 防止慢连接或大包攻击。
	resp, err := r.Execute(method, endpoint.String())
	if err != nil {
		return err
	}
	// 非 2xx/3xx 响应（>=400）统一映射为结构化业务错误前缀，屏蔽底层 HTML/敏感信息。
	if resp.StatusCode() >= 400 {
		return fmt.Errorf("BAIDU_IOT_API_ERROR status=%d", resp.StatusCode())
	}
	// 若调用方传入接收指针且响应体非空，则进行 JSON 反序列化。
	if out != nil && len(resp.Body()) > 0 {
		return json.Unmarshal(resp.Body(), out)
	}
	return nil
}

// firstNonEmpty 按顺序返回第一个非纯空白字符串（并去除首尾空白），全为空时返回空串。
func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}
