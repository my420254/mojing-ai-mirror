// 文件定位：设备产线预注册、激活认证、固件版本同步与抓拍预签名上传（internal/device/registration.go）。
package device

import (
	"context"
	"crypto/hmac"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"io"
	"log/slog"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/baiduiot"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
	"net/http"
	"os"
	"strings"
)

func (h *Handler) RegisterDevice(ctx context.Context, req map[string]any) (map[string]any, error) {
	if stringField(req, "pairing_token") != "" {
		return h.registerPairedDevice(ctx, req)
	}
	return h.registerDevice(ctx, req)
}

func (h *Handler) registerDevice(ctx context.Context, req map[string]any) (map[string]any, error) {
	if err := validateRegistrationSecret(req); err != nil {
		return nil, err
	}
	pairingToken := stringField(req, "pairing_token")
	pairingSessionID := stringField(req, "pairing_session_id")
	if pairingToken != "" {
		if err := h.validatePairingTokenForRegistration(ctx, pairingToken, pairingSessionID); err != nil {
			return nil, err
		}
	}
	deviceCode := stringField(req, "device_code")
	if deviceCode == "" {
		deviceCode = generateDeviceCode()
	}
	deviceType := firstText(stringField(req, "device_type"), "mojing_mirror")
	fingerprint := normalizeHardwareFingerprint(req)
	if fingerprint == "" {
		return nil, httpx.InvalidParameter("DEVICE_HARDWARE_FINGERPRINT_REQUIRED")
	}
	deviceSN := normalizeDeviceSN(req, fingerprint)
	if deviceSN == "" {
		return nil, httpx.InvalidParameter("DEVICE_SN_REQUIRED")
	}
	hardwareHash := firstText(stringField(req, "hardware_fingerprint_hash"), auth.HashSecret(fingerprint))
	hardwarePublicKey := firstText(stringField(req, "hardware_public_key"), stringField(req, "public_key"))
	if err := h.ensureRegistrationIdentityAvailable(ctx, hardwareHash, deviceSN, deviceCode, hardwarePublicKey); err != nil {
		return nil, err
	}
	deviceID, storedCode, err := h.upsertDevice(ctx, deviceCode, deviceSN, deviceType,
		stringField(req, "display_name"), stringField(req, "firmware_version"),
		fingerprint, hardwareHash, hardwarePublicKey, "", nil, "legacy")
	if err != nil {
		return nil, err
	}
	credential, err := h.registrationMQTTCredential(ctx, storedCode, stringField(req, "trace_id"))
	if err != nil {
		if recErr := h.recordRegistrationError(ctx, deviceID, "BAIDU_IOT_PROVISION_FAILED", err.Error(), stringField(req, "trace_id")); recErr != nil {
			slog.WarnContext(ctx, "device.registration.record_error_failed", "device_id", deviceID, "err", recErr)
		}
		return nil, httpx.Business("BAIDU_IOT_PROVISION_FAILED")
	}
	if err := h.upsertMQTTCredential(ctx, deviceID, credential); err != nil {
		return nil, err
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return nil, err
	}
	if clrErr := h.clearRegistrationError(ctx, deviceID); clrErr != nil {
		slog.WarnContext(ctx, "device.registration.clear_error_failed", "device_id", deviceID, "err", clrErr)
	}
	if err := h.markDeviceRegistered(ctx, deviceID); err != nil {
		return nil, err
	}
	if pairingToken != "" {
		if err := h.markPairingDeviceRegistered(ctx, pairingToken, pairingSessionID, deviceID); err != nil {
			return nil, err
		}
	}
	deviceAuth, err := h.IssueDeviceToken(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	mqtt := map[string]any{
		"iotcore_id": credential.IoTCoreID, "device_key": credential.DeviceKey,
		"auth_algorithm": credential.AuthAlgorithm,
		"topic_command":  fmt.Sprintf("$iot/%s/user/command", credential.DeviceKey),
		"topic_response": fmt.Sprintf("$iot/%s/user/response", credential.DeviceKey),
		"topic_status":   fmt.Sprintf("$iot/%s/user/status", credential.DeviceKey),
		"broker_host":    credential.BrokerHost, "broker_port": credential.BrokerPort,
		"region": credential.Region, "use_tls": credential.UseTLS, "qos": 1,
	}
	if credential.DeviceSecret != "" {
		mqtt["device_secret"] = credential.DeviceSecret
		mqtt["secret_delivery"] = "one_time"
	}
	return map[string]any{
		"device_id": deviceID, "device_code": storedCode, "device_sn": deviceSN,
		"lifecycle_state": "registered", "mqtt": mqtt, "device_auth": deviceAuth,
	}, nil
}

func (h *Handler) registerPairedDevice(ctx context.Context, req map[string]any) (map[string]any, error) {
	// Full pairing replay sealing is HotGo-specific; registerDevice validates registration_secret.
	return h.registerDevice(ctx, req)
}

type registrationMQTTCredential struct {
	Provider, IoTCoreID, Region, DeviceKey, DeviceSecret, SecretRef, AuthAlgorithm, BrokerHost string
	BrokerPort                                                                                 int
	UseTLS                                                                                     bool
}

func (h *Handler) registrationMQTTCredential(ctx context.Context, deviceCode, traceID string) (registrationMQTTCredential, error) {
	if localCred, ok, err := localMQTTRegistrationCredential(deviceCode); err != nil {
		return registrationMQTTCredential{}, err
	} else if ok {
		return localCred, nil
	}
	cfg, ok := baiduiot.ConfigFromEnv()
	if !ok {
		return registrationMQTTCredential{}, httpx.Business("BAIDU_IOT_PROVIDER_NOT_CONFIGURED")
	}
	client := baiduiot.NewClient(cfg)
	result, err := client.ProvisionDevice(ctx, baiduiot.ProvisionInput{DeviceCode: deviceCode, TraceID: traceID})
	if err != nil {
		return registrationMQTTCredential{}, err
	}
	port := result.BrokerPort
	if port == 0 {
		port = 1884
	}
	return registrationMQTTCredential{
		Provider: firstText(result.Provider, "baidu-iot"), IoTCoreID: result.IoTCoreID, Region: result.Region,
		DeviceKey: firstText(result.MQTTDeviceKey, deviceCode), DeviceSecret: result.MQTTDeviceSecret,
		SecretRef:     firstText(result.MQTTSecretRef, "secret-ref:"+hashShort(result.MQTTDeviceKey)),
		AuthAlgorithm: firstText(result.AuthAlgorithm, "MD5"),
		BrokerHost:    result.BrokerHost, BrokerPort: port, UseTLS: result.UseTLS,
	}, nil
}

func validateRegistrationSecret(req map[string]any) error {
	expected := strings.TrimSpace(os.Getenv("MOJING_DEVICE_REGISTRATION_SECRET"))
	if expected == "" {
		env := strings.ToLower(strings.TrimSpace(dbutil.FirstText(os.Getenv("MOJING_ENV"), os.Getenv("APP_ENV"))))
		if env == "prod" || env == "production" {
			return httpx.Unavailable("DEVICE_REGISTER_SECRET_UNCONFIGURED")
		}
		return nil
	}
	provided := stringField(req, "registration_secret")
	if !hmac.Equal([]byte(provided), []byte(expected)) {
		return httpx.InvalidParameter("DEVICE_REGISTER_SECRET_INVALID")
	}
	return nil
}

func generateDeviceCode() string {
	prefix := dbutil.FirstText(os.Getenv("MOJING_DEVICE_CODE_PREFIX"), "MJ")
	token := strings.ToUpper(hashShort(randomToken()))
	for len(token) < 8 {
		token += strings.ToUpper(hashShort(randomToken()))
	}
	return prefix + token[:8]
}

func normalizeHardwareFingerprint(req map[string]any) string {
	return strings.ToLower(firstText(stringField(req, "hardware_fingerprint"), stringField(req, "hardware_fingerprint_hint")))
}

func normalizeDeviceSN(req map[string]any, fingerprint string) string {
	return strings.ToUpper(strings.TrimSpace(firstText(stringField(req, "device_sn"), fingerprint)))
}

func (h *Handler) markDeviceRegistered(ctx context.Context, deviceID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.devices set lifecycle_status='registered', updated_at=now()
		where id=$1 and lifecycle_status='provisioning' and deleted=false
	`, deviceID)
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

func (h *Handler) recordRegistrationError(ctx context.Context, deviceID, code, message, traceID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set last_registration_error_code=$2, last_registration_error_message=$3,
		    last_registration_trace_id=coalesce($4,last_registration_trace_id), updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, nullText(code), nullText(message), nullText(traceID))
	return err
}

func (h *Handler) clearRegistrationError(ctx context.Context, deviceID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set last_registration_error_code=null, last_registration_error_message=null, updated_at=now()
		where id=$1 and deleted=false
	`, deviceID)
	return err
}

func (h *Handler) upsertMQTTCredential(ctx context.Context, deviceID string, cred registrationMQTTCredential) error {
	var id string
	err := h.pool.QueryRow(ctx, `
		select id::text from backend.device_mqtt_credentials
		where device_id=$1 and credential_status='active' and deleted=false
	`, deviceID).Scan(&id)
	if err == nil {
		_, err = h.pool.Exec(ctx, `
			update backend.device_mqtt_credentials
			set provider=$2, provider_instance_id=$3, region=$4, mqtt_device_key=$5, mqtt_secret_ref=$6,
			    broker_host=$7, broker_port=$8, updated_at=now()
			where id=$1
		`, id, cred.Provider, nullText(cred.IoTCoreID), nullText(cred.Region), cred.DeviceKey, cred.SecretRef, nullText(cred.BrokerHost), cred.BrokerPort)
		return err
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return err
	}
	_, err = h.pool.Exec(ctx, `
		insert into backend.device_mqtt_credentials
		  (id, device_id, provider, provider_instance_id, region, mqtt_device_key, mqtt_secret_ref, broker_host, broker_port, auth_type, credential_status)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,'device_secret','active')
	`, uuid.Must(uuid.NewV7()).String(), deviceID, cred.Provider, nullText(cred.IoTCoreID), nullText(cred.Region), cred.DeviceKey, cred.SecretRef, nullText(cred.BrokerHost), cred.BrokerPort)
	return err
}

func (h *Handler) upsertDevice(ctx context.Context, code, deviceSN, typ, displayName, firmware, hardwareHint, hardwareHash, hardwarePublicKey, factoryBatch string, factoryManufactured any, registrationSecretVersion string) (string, string, error) {
	var id, storedCode, storedPubKey string
	err := h.pool.QueryRow(ctx, `
		select id::text, device_code, coalesce(hardware_public_key,'')
		from backend.devices
		where deleted=false and (
		  ($1<>'' and hardware_fingerprint_hash=$1) or ($2<>'' and device_sn=$2) or device_code=$3
		)
		order by case when $1<>'' and hardware_fingerprint_hash=$1 then 0 when $2<>'' and device_sn=$2 then 1 else 2 end, created_at asc
		limit 1
	`, hardwareHash, deviceSN, code).Scan(&id, &storedCode, &storedPubKey)
	if err == nil {
		storedPubKey = strings.TrimSpace(storedPubKey)
		provided := strings.TrimSpace(hardwarePublicKey)
		if storedPubKey != "" && provided == "" {
			return "", "", httpx.InvalidParameter("DEVICE_HARDWARE_PUBLIC_KEY_REQUIRED")
		}
		if storedPubKey != "" && provided != "" && storedPubKey != provided {
			return "", "", httpx.NotAuthorized("DEVICE_HARDWARE_PUBLIC_KEY_MISMATCH")
		}
		_, err = h.pool.Exec(ctx, `
			update backend.devices
			set device_sn=coalesce(device_sn,$2), device_type=$3, display_name=coalesce($4,display_name),
			    current_firmware_version=coalesce($5,current_firmware_version),
			    hardware_fingerprint_hint=coalesce($6,hardware_fingerprint_hint),
			    hardware_fingerprint_hash=coalesce($7,hardware_fingerprint_hash),
			    hardware_public_key=coalesce($8,hardware_public_key),
			    lifecycle_status=case
			      when lifecycle_status in ('registered','activated') and not exists (
			        select 1 from backend.device_mqtt_credentials where device_id=$1 and credential_status='active' and deleted=false
			      ) then 'provisioning' else lifecycle_status end,
			    updated_at=now()
			where id=$1
		`, id, nullText(deviceSN), typ, nullText(displayName), nullText(firmware), nullText(hardwareHint), nullText(hardwareHash), nullText(hardwarePublicKey))
		return id, storedCode, err
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return "", "", err
	}
	id = uuid.Must(uuid.NewV7()).String()
	_, err = h.pool.Exec(ctx, `
		insert into backend.devices
		  (id, device_code, device_sn, device_type, display_name, current_firmware_version,
		   hardware_fingerprint_hint, hardware_fingerprint_hash, hardware_public_key,
		   factory_batch_id, factory_manufactured_at, registration_secret_version, lifecycle_status)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,'provisioning')
	`, id, code, deviceSN, typ, nullText(displayName), nullText(firmware), nullText(hardwareHint), nullText(hardwareHash), nullText(hardwarePublicKey), nullText(factoryBatch), factoryManufactured, nullText(registrationSecretVersion))
	return id, code, err
}

func (h *Handler) ensureRegistrationIdentityAvailable(ctx context.Context, hardwareHash, deviceSN, deviceCode, _ string) error {
	var storedHash string
	err := h.pool.QueryRow(ctx, `
		select coalesce(d.hardware_fingerprint_hash,'')
		from backend.devices d
		where d.deleted=false and (
		  ($1<>'' and d.hardware_fingerprint_hash=$1) or ($2<>'' and d.device_sn=$2) or d.device_code=$3
		)
		order by d.created_at asc limit 1
	`, hardwareHash, deviceSN, deviceCode).Scan(&storedHash)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	if storedHash != "" && storedHash != hardwareHash {
		return httpx.Business("DEVICE_SN_CONFLICT")
	}
	return nil
}

func (h *Handler) validatePairingTokenForRegistration(ctx context.Context, pairingToken, pairingSessionID string) error {
	var id string
	err := h.pool.QueryRow(ctx, `
		select id::text from backend.device_pairing_sessions
		where pairing_token_hash=$1 and ($2='' or id=nullif($2,'')::uuid)
		  and expires_at>now() and device_id is null
		  and status in ('pending','wifi_sent') and deleted=false
	`, auth.HashSecret(pairingToken), pairingSessionID).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.InvalidParameter("PAIRING_TOKEN_INVALID")
	}
	return err
}

type InternalDeps struct {
	LicenseCredential func(*gin.Context, string, string) (any, error)                 // 查询设备激活所需的第三方 License 凭证
	LicenseActivate   func(*gin.Context, string, string, map[string]any) (any, error) // 执行第三方 License 激活（默认 provider 为 volc_rtc）
	RTCCredential     func(*gin.Context, map[string]any, RequestMeta) (any, error)    // 签发设备加入实时音视频房间的 RTC Token
}

// RegisterInternal 在 Gin 引擎根路由上挂载兼容 HotGo 的硬件注册、激活、授权及 MQTT 桥接路由。
func (h *Handler) RegisterInternal(engine *gin.Engine, deps InternalDeps) {
	engine.POST("/internal/devices/register", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		return h.RegisterDevice(c.Request.Context(), mergeJSONBody(c))
	}))
	engine.POST("/mojing/app-api/hardware/photo/trigger", h.hardwarePhotoTrigger)
	engine.POST("/internal/mqtt/presence", h.wrapInternalJSON(h.mqttPresenceHTTP))
	engine.POST("/internal/mqtt/state", h.wrapInternalJSON(h.mqttStateHTTP))
	engine.POST("/internal/mqtt/command-responses", h.wrapInternalJSON(h.mqttCommandResponseHTTP))
	engine.POST("/internal/commands/:command_id/timeout", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		return h.commandTimeout(c.Request.Context(), c.Param("command_id"), c.GetHeader("X-Trace-Id"))
	}))
	if deps.LicenseCredential != nil {
		engine.GET("/internal/devices/:device_id/license-credential", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := map[string]any{"device_id": c.Param("device_id")}
			if _, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
				return nil, err
			}
			return deps.LicenseCredential(c, c.Param("device_id"), c.Query("provider"))
		}))
	}
	if deps.LicenseActivate != nil {
		engine.POST("/internal/devices/:device_id/license/activate", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := mergeJSONBody(c)
			req["device_id"] = c.Param("device_id")
			authCtx, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req)
			if err != nil {
				return nil, err
			}
			provider := firstText(reqString(req, "provider"), "volc_rtc")
			return deps.LicenseActivate(c, authCtx.DeviceID, provider, req)
		}))
	}
	if deps.RTCCredential != nil {
		engine.POST("/internal/devices/:device_id/rtc/credential", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
			req := mergeJSONBody(c)
			req["device_id"] = c.Param("device_id")
			var err error
			if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
				return nil, err
			}
			return deps.RTCCredential(c, req, requestMeta(c))
		}))
	}
	engine.POST("/internal/devices/:device_id/activate", h.wrapInternalJSON(func(c *gin.Context) (any, error) {
		req := map[string]any{"device_id": c.Param("device_id")}
		if _, _, err := h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
			return nil, err
		}
		return h.activateDevice(c.Request.Context(), c.Param("device_id"))
	}))
}

// requestMeta 从 HTTP 请求头抽取 Authorization 与 X-Trace-Id 构建 RequestMeta。
func requestMeta(c *gin.Context) RequestMeta {
	return RequestMeta{Authorization: c.GetHeader("Authorization"), TraceID: c.GetHeader("X-Trace-Id")}
}

// mergeJSONBody 安全读取 HTTP 请求体并解码为宽松字典 map[string]any。
// 防护要点：使用 io.LimitReader(..., 1<<20) 将单次内部请求体严格截断在 1 MiB 以内，
// 防止恶意或异常超大 JSON 载荷导致内存 OOM；空包或非法 JSON 时返回空 map 而非 panic。
func mergeJSONBody(c *gin.Context) map[string]any {
	req := map[string]any{}
	if c == nil || c.Request == nil || c.Request.Body == nil {
		return req
	}
	const maxInternalBodyBytes = 1 << 20
	raw, err := io.ReadAll(io.LimitReader(c.Request.Body, maxInternalBodyBytes))
	if err != nil || len(raw) == 0 {
		return req
	}
	_ = json.Unmarshal(raw, &req)
	return req
}

// wrapInternalJSON 将返回 (any, error) 的处理器统一包装为标准 httpx.JSON 信封响应。
func (h *Handler) wrapInternalJSON(fn func(*gin.Context) (any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		data, err := fn(c)
		httpx.JSON(c, data, err)
	}
}

// mqttPresenceHTTP 处理经 HTTP 桥接上报的设备上下线状态，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttPresenceHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTPresence(c.Request.Context(), req, requestMeta(c))
}

// mqttStateHTTP 处理经 HTTP 桥接上报的设备状态遥测，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttStateHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTState(c.Request.Context(), req, requestMeta(c))
}

// mqttCommandResponseHTTP 处理经 HTTP 桥接上报的指令执行回执，先经 deviceAuth 验证设备 Bearer Token。
func (h *Handler) mqttCommandResponseHTTP(c *gin.Context) (any, error) {
	req := mergeJSONBody(c)
	var err error
	if _, req, err = h.deviceAuth(c.Request.Context(), requestMeta(c), req); err != nil {
		return nil, err
	}
	return h.MQTTCommandResponse(c.Request.Context(), req, requestMeta(c))
}

// writeHardwarePhotoTrigger 输出符合旧版 HotGo /mojing/app-api/hardware/photo/trigger 协议的简单 JSON 响应（HTTP 200 + code/msg/data）。
func writeHardwarePhotoTrigger(c *gin.Context, code int, msg string, data bool) {
	c.JSON(http.StatusOK, gin.H{"code": code, "msg": msg, "data": data})
}

// hardwarePhotoTrigger 响应硬件侧（如物理按键或边缘服务）触发的快速拍照请求。
//
// 处理流程：
//  1. 兼容 camelCase（deviceCode/deviceId）与 snake_case（device_code/device_id）双字段提取；
//  2. 解析规范设备 UUID，查询当前 active 绑定属主（未绑定则拒绝 DEVICE_NOT_BOUND）；
//  3. 生成 "hw_photo_<8位id>_<8位rand>" 指令 ID，调用 CreateCommand 签发预签名上传 URL 并下发 capture_photo MQTT 指令。
func (h *Handler) hardwarePhotoTrigger(c *gin.Context) {
	req := mergeJSONBody(c)
	deviceCode := firstText(reqString(req, "deviceCode"), reqString(req, "device_code"))
	deviceID := firstText(reqString(req, "deviceId"), reqString(req, "device_id"))
	quality := firstText(reqString(req, "quality"), "medium")
	if deviceID == "" && deviceCode == "" {
		writeHardwarePhotoTrigger(c, 1, "MISSING_DEVICE_CODE", false)
		return
	}
	ctx := c.Request.Context()
	id, err := h.ResolveDeviceID(ctx, deviceID, deviceCode)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	owner, err := h.ActiveBindingOwner(ctx, id)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	if owner == "" {
		writeHardwarePhotoTrigger(c, 1, "DEVICE_NOT_BOUND", false)
		return
	}
	commandID := "hw_photo_" + strings.ReplaceAll(id, "-", "")[:8] + "_" + randomToken()[:8]
	_, err = h.CreateCommand(ctx, commandID, id, owner, "internal", "capture_photo",
		map[string]any{"quality": quality}, c.GetHeader("X-Trace-Id"), true)
	if err != nil {
		writeHardwarePhotoTrigger(c, 1, httpx.ShortCode(err), false)
		return
	}
	writeHardwarePhotoTrigger(c, 0, "", true)
}

func (h *Handler) activateDevice(ctx context.Context, deviceID string) (map[string]any, error) {
	userID := ""
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(ctx)
	// 加事务级设备配网锁，防止并发激活或同时发起手动绑定产生竞态。
	if err := lockPairingDevice(ctx, tx, deviceID); err != nil {
		return nil, err
	}
	// 行级悲观锁（FOR UPDATE）锁定活跃的首次配网会话，确保提取的发起用户归属唯一且不可被并发修改。
	rows, err := tx.Query(ctx, `
		select user_id::text
		from backend.device_pairing_sessions
		where device_id=$1 and operation_type='initial' and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
		for update
	`, deviceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var owner string
		if err := rows.Scan(&owner); err != nil {
			rows.Close()
			return nil, err
		}
		if userID != "" && userID != owner {
			rows.Close()
			return nil, httpx.Business("DEVICE_BOUND_CONFLICT")
		}
		userID = owner
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()
	if err := h.ensureDeviceActivationReady(ctx, deviceID); err != nil {
		return nil, err
	}
	if userID != "" {
		if err := h.ensureUserHasPhone(ctx, userID); err != nil {
			return nil, err
		}
	}
	if _, err := tx.Exec(ctx, `
		update backend.devices
		set lifecycle_status='activated', activated_at=coalesce(activated_at,now()), updated_at=now()
		where id=$1 and deleted=false
	`, deviceID); err != nil {
		return nil, err
	}
	if userID != "" {
		if _, err := h.bindDeviceForUser(ctx, tx, deviceID, userID, "我的魔镜", "app"); err != nil {
			return nil, err
		}
		if err := h.refreshUserDeviceSummaryTx(ctx, tx, userID); err != nil {
			return nil, err
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, err
		}
		if err := h.markPairingActivated(ctx, deviceID); err != nil {
			return nil, err
		}
		// 事务提交后再失效 Redis 缓存，防止先删缓存后未提交事务期间的并发读将旧值重新回填进缓存。
		h.invalidateDeviceCache(ctx, deviceID)
		h.invalidateUserCache(ctx, userID)
		if err := h.markPairingBound(ctx, deviceID, userID); err != nil {
			return nil, err
		}
		return map[string]any{"device_id": deviceID, "lifecycle_state": "activated", "owner_user_id": userID}, nil
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, err
	}
	if err := h.markPairingActivated(ctx, deviceID); err != nil {
		return nil, err
	}
	h.invalidateDeviceCache(ctx, deviceID)
	return map[string]any{"device_id": deviceID, "lifecycle_state": "activated"}, nil
}

// ensureDeviceActivationReady 汇总校验设备激活的三道前置门禁：
// 1) 未进入 disabled/retired 终态；2) 已签发有效的 MQTT 凭证且 volc_rtc License 已激活；3) 当前处于在线且 MQTT 已连接状态。
func (h *Handler) ensureDeviceActivationReady(ctx context.Context, deviceID string) error {
	state, err := h.deviceLifecycleState(ctx, deviceID)
	if err != nil {
		return err
	}
	if err := rejectTerminalLifecycle(state); err != nil {
		return err
	}
	if err := h.ensureActivationPrerequisites(ctx, deviceID); err != nil {
		return err
	}
	return h.ensureDeviceReachable(ctx, deviceID)
}

// ensureActivationPrerequisites 校验设备是否同时具备 active MQTT 凭证与已激活的 volc_rtc 授权。
func (h *Handler) ensureActivationPrerequisites(ctx context.Context, deviceID string) error {
	var mqttOK bool
	if err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_mqtt_credentials
		  where device_id=$1 and credential_status='active' and deleted=false
		)`, deviceID).Scan(&mqttOK); err != nil {
		return err
	}
	if !mqttOK {
		return httpx.NotFound("DEVICE_MQTT_CREDENTIAL_NOT_FOUND")
	}
	var licenseOK bool
	if err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_licenses
		  where device_id=$1 and license_provider='volc_rtc' and license_status='activated' and deleted=false
		)`, deviceID).Scan(&licenseOK); err != nil {
		return err
	}
	if !licenseOK {
		return httpx.Business("DEVICE_LICENSE_NOT_ACTIVATED")
	}
	return nil
}

// ensureDeviceReachable 校验设备在 device_state_current 中是否满足 online_state='online' 且 mqtt_state='connected'。
// 未上线则拒绝激活并返回 DEVICE_OFFLINE。
func (h *Handler) ensureDeviceReachable(ctx context.Context, deviceID string) error {
	var ok bool
	err := h.pool.QueryRow(ctx, `
		select exists(
		  select 1 from backend.device_state_current
		  where device_id=$1 and online_state='online' and mqtt_state='connected' and deleted=false
		)`, deviceID).Scan(&ok)
	if err != nil {
		return err
	}
	if !ok {
		return httpx.Business("DEVICE_OFFLINE")
	}
	return nil
}

// markPairingActivated 在配网会话中记录 activated_at 里程碑时间并重算会话总进度。
func (h *Handler) markPairingActivated(ctx context.Context, deviceID string) error {
	if _, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set activated_at=coalesce(activated_at,now()), updated_at=now()
		where device_id=$1 and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
	`, deviceID); err != nil {
		return err
	}
	return h.refreshPairingProgress(ctx, deviceID)
}

// markPairingMQTTOnline 在配网会话中推进 mqtt_online_at 里程碑时间并重算总进度。
// 关键细节：对于 reconfigure（重新配网）会话，必须无条件覆盖为 now()，以便与 wifi_sent_at 进行时序比较
// （仅当 mqtt_online_at >= wifi_sent_at 时才证明设备是在下发新 Wi-Fi 之后重新上线，防止旧连接误判成功）。
func (h *Handler) markPairingMQTTOnline(ctx context.Context, deviceID string) error {
	if _, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set mqtt_online_at=case when operation_type='reconfigure' then now() else coalesce(mqtt_online_at,now()) end,
		    updated_at=now()
		where device_id=$1 and expires_at>now()
		  and status not in ('success','timeout','cancelled','failed') and deleted=false
	`, deviceID); err != nil {
		return err
	}
	return h.refreshPairingProgress(ctx, deviceID)
}

// markPairingDeviceRegistered 将硬件注册时持有的配网令牌与生成的 deviceID 原子绑定，
// 并将会话状态推进至 device_registered。
// 通过 `and device_id is null` 实现单次消费防重放（已被消费则报错 PAIRING_TOKEN_USED）。
func (h *Handler) markPairingDeviceRegistered(ctx context.Context, pairingToken, pairingSessionID, deviceID string) error {
	var id string
	err := h.pool.QueryRow(ctx, `
		update backend.device_pairing_sessions
		set device_id=$3, status='device_registered',
		    device_registered_at=coalesce(device_registered_at,now()), updated_at=now()
		where pairing_token_hash=$1
		  and ($2='' or id=nullif($2,'')::uuid)
		  and expires_at>now() and device_id is null
		  and status in ('pending','wifi_sent') and deleted=false
		returning id::text
	`, auth.HashSecret(pairingToken), pairingSessionID, deviceID).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.InvalidParameter("PAIRING_TOKEN_USED")
	}
	return err
}

func (h *Handler) syncFirmwareFromCommandResult(ctx context.Context, deviceID, commandID, commandStatus, message string, result map[string]any) error {
	if commandStatus != "ack_success" {
		_, err := h.pool.Exec(ctx, `
			update backend.devices
			set ota_status='failed', last_ota_command_id=$2, last_ota_result_at=now(),
			    last_ota_error_code='DEVICE_COMMAND_ACK_FAILED', last_ota_error_message=$3, updated_at=now()
			where id=$1 and deleted=false
		`, deviceID, commandID, nullText(message))
		return err
	}
	// 兼容不同固件版本上报的字段别名（version_name / version / current_firmware_version）。
	versionName := firstText(reqString(result, "version_name"), reqString(result, "version"), reqString(result, "current_firmware_version"))
	versionCode, hasCode := numericResult(result, "version_code")
	if versionName == "" || !hasCode {
		// 回退读取下发升级任务时写入的目标版本元数据，防止硬件简单回复 success 导致版本号未更新。
		var storedName string
		var storedCode int
		_ = h.pool.QueryRow(ctx, `
			select coalesce(target_firmware_version,''), coalesce(target_firmware_version_code,0)
			from backend.devices where id=$1 and deleted=false
		`, deviceID).Scan(&storedName, &storedCode)
		if versionName == "" {
			versionName = storedName
		}
		if !hasCode {
			versionCode, hasCode = storedCode, storedCode > 0
		}
	}
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set current_firmware_version=coalesce($2,current_firmware_version),
		    current_firmware_version_code=coalesce($3,current_firmware_version_code),
		    ota_status='completed', last_ota_command_id=$4, last_ota_result_at=now(),
		    last_ota_error_code=null, last_ota_error_message=null, updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, nullText(versionName), nullablePositiveInt(versionCode), commandID)
	if err == nil {
		// 固件版本与状态变更后立即失效 device:status 与 device:snapshot 缓存，保证三端读取到最新版本号。
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// syncFirmwareFromStateReport 在设备状态上报（MQTTState）时同步提取并更新固件版本与 OTA 状态。
//
// 校验规则：
//   - 若请求携带 ota_status，必须在合法枚举集合内（idle/pending/sent/downloading/ack_success/ack_failed/failed/completed/timeout），
//     否则返回 httpx.InvalidParameter("DEVICE_STATE_INVALID")；
//   - 若版本名称、版本号、OTA 状态均未携带，则直接跳过写库（避免无意义的写放大与缓存失效）。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//   - req: 状态上报载荷字典。
//
// 返回值：
//   - error: 参数枚举非法或数据库执行错误。
func (h *Handler) syncFirmwareFromStateReport(ctx context.Context, deviceID string, req map[string]any) error {
	versionName := firstText(reqString(req, "firmware_version"), reqString(req, "version"), reqString(req, "current_firmware_version"))
	versionCode, hasCode := numericResult(req, "version_code")
	if !hasCode {
		versionCode, hasCode = numericResult(req, "firmware_version_code")
	}
	otaStatus := reqString(req, "ota_status")
	if otaStatus != "" && !inSet(otaStatus, "idle", "pending", "sent", "downloading", "ack_success", "ack_failed", "failed", "completed", "timeout") {
		return httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	if versionName == "" && !hasCode && otaStatus == "" {
		return nil
	}
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set current_firmware_version=coalesce($2,current_firmware_version),
		    current_firmware_version_code=coalesce($3,current_firmware_version_code),
		    ota_status=coalesce($4,ota_status),
		    last_ota_result_at=case when $4 is null then last_ota_result_at else now() end,
		    updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, nullText(versionName), nullablePositiveInt(versionCode), nullText(otaStatus))
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// syncFirmwareCommandTimeout 在 firmware_update 指令超时时同步将设备主表的 ota_status 标记为 'timeout'。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//   - commandID: 超时的 OTA 指令 ID。
//
// 返回值：
//   - error: 数据库更新异常。
func (h *Handler) syncFirmwareCommandTimeout(ctx context.Context, deviceID, commandID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set ota_status='timeout', last_ota_command_id=$2, last_ota_result_at=now(),
		    last_ota_error_code='DEVICE_COMMAND_TIMEOUT', last_ota_error_message='command timed out',
		    updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, commandID)
	return err
}

// nullablePositiveInt 将非正整数转换为 SQL NULL（nil），防止把 0 或负数覆盖写入有效版本号。
func nullablePositiveInt(v int) any {
	if v <= 0 {
		return nil
	}
	return v
}

type CaptureUploadPlan struct {
	AssetID      string // 关联的 backend.media_assets 记录 UUID
	ObjectKey    string // 对象存储内的目标路径 Key
	UploadURL    string // 带时效签名的预签名直传 URL（含签名参数，不可持久化进静态字段）
	UploadMethod string // 上传 HTTP 方法，固定为 "PUT"
	ContentType  string // 期望的媒体 MIME 类型（如 "image/jpeg"）
}

// CaptureUploadPreparer 抽象了拍照指令所需的对象存储上传准备与回执确认能力（由 internal/media 实现并在启动时注入）。
type CaptureUploadPreparer interface {
	// UploadConfigured 报告对象存储（BOS/S3）是否已完成配置且可用。
	UploadConfigured() bool
	// PrepareCaptureUpload 创建一条新的 media_assets 待上传记录并签发首次 PUT 预签名 URL。
	PrepareCaptureUpload(ctx context.Context, userID, deviceID, commandUUID, commandID string) (*CaptureUploadPlan, error)
	// PresignCapturePut 对已存在的 objectKey 重新签发一次 PUT 预签名 URL（用于同一 command_id 幂等重试场景）。
	PresignCapturePut(objectKey, contentType string) (string, error)
	// MarkCaptureUploaded 在硬件确认上传成功后回写资产状态为已就绪并记录文件字节大小。
	MarkCaptureUploaded(ctx context.Context, commandUUID, assetID string, byteSize int64) error
}

// attachCaptureUpload 为 capture_photo 指令准备预签名上传计划，并将上传参数注入下行 MQTT 载荷 publishParams。
//
// 幂等重放安全设计：
//   - 若同一 command_id 之前已创建过关联的 result_asset_id 与 object_key（如首次 MQTT 发布失败后重试），
//     则直接复用原媒体资产并调用 PresignCapturePut 刷新预签名 URL，避免重复插入孤儿 media_assets 记录；
//   - 若尚未关联资产，则调用 PrepareCaptureUpload 新建媒体资产并将 result_type='image'、result_asset_id 回写到 device_commands。
//
// 参数：
//   - ctx: 请求上下文。
//   - recordID: backend.device_commands 主键 UUID。
//   - commandID: 业务侧幂等指令 ID。
//   - deviceID: 目标设备 UUID。
//   - userID: 发起指令的用户 UUID。
//   - publishParams: 待发布到 MQTT 下行消息 data 字段的参数映射（原地修改写入 upload_url 等字段）。
//
// 返回值：
//   - error: 存储未配置返回 httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")，其余为 DB 或签名错误。
func (h *Handler) attachCaptureUpload(ctx context.Context, recordID, commandID, deviceID, userID string, publishParams map[string]any) error {
	if h.capturePreparer == nil || !h.capturePreparer.UploadConfigured() {
		return httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")
	}

	var assetID, objectKey, mimeType string
	// 查询当前指令记录是否已绑定媒体资产（支持未发布成功的幂等指令复用已有资产与 object_key）。
	err := h.pool.QueryRow(ctx, `
		select coalesce(dc.result_asset_id::text,''), coalesce(ma.object_key,''), coalesce(ma.mime_type,'image/jpeg')
		from backend.device_commands dc
		left join backend.media_assets ma on ma.id = dc.result_asset_id and ma.deleted = false
		where dc.id = $1 and dc.deleted = false
	`, recordID).Scan(&assetID, &objectKey, &mimeType)
	if err != nil {
		return err
	}

	var plan *CaptureUploadPlan
	if strings.TrimSpace(assetID) != "" && strings.TrimSpace(objectKey) != "" {
		// 复用已有资产，仅重新签名生成新鲜的预签名 PUT URL。
		uploadURL, signErr := h.capturePreparer.PresignCapturePut(objectKey, mimeType)
		if signErr != nil {
			return signErr
		}
		if strings.TrimSpace(mimeType) == "" {
			mimeType = "image/jpeg"
		}
		plan = &CaptureUploadPlan{
			AssetID:      assetID,
			ObjectKey:    objectKey,
			UploadURL:    uploadURL,
			UploadMethod: "PUT",
			ContentType:  mimeType,
		}
	} else {
		// 首次准备：创建 media_assets 占位记录并签发上传计划。
		plan, err = h.capturePreparer.PrepareCaptureUpload(ctx, userID, deviceID, recordID, commandID)
		if err != nil {
			return err
		}
		// 将资产 ID 持久化关联到指令行，供后续状态查询与最终回执使用。
		if _, updErr := h.pool.Exec(ctx, `
			update backend.device_commands
			set result_type = 'image',
			    result_asset_id = nullif($2,'')::uuid,
			    updated_at = now()
			where id = $1 and deleted = false
		`, recordID, plan.AssetID); updErr != nil {
			return updErr
		}
	}

	// 将上传目标参数注入下行 MQTT payload["data"]，注意不修改落库的 request_params（避免签名 URL 过期污染幂等比较）。
	publishParams["upload_url"] = plan.UploadURL
	publishParams["upload_method"] = plan.UploadMethod
	publishParams["asset_id"] = plan.AssetID
	publishParams["object_key"] = plan.ObjectKey
	publishParams["content_type"] = plan.ContentType
	return nil
}

// finalizeCaptureAck 在 capture_photo 指令收到硬件 ack_success 回执后，触发媒体资产上传完成标记。
//
// 兼容硬件端回传字节数时使用 "byte_size" 或 "size" 两种字段名。
// 内部失败不阻断指令回执主流程（尽力而为标记，便于后续巡检或重试）。
//
// 参数：
//   - ctx: 请求上下文。
//   - commandUUID: backend.device_commands 主键 UUID（非业务 command_id）。
//   - result: 硬件端 MQTT response 报文中携带的 result 对象。
func (h *Handler) finalizeCaptureAck(ctx context.Context, commandUUID string, result map[string]any) {
	if h.capturePreparer == nil {
		return
	}
	assetID := reqString(result, "asset_id")
	byteSize := intField(result, "byte_size")
	if byteSize <= 0 {
		// 兼容部分硬件固件使用 "size" 上报文件大小的写法。
		byteSize = intField(result, "size")
	}
	if err := h.capturePreparer.MarkCaptureUploaded(ctx, commandUUID, assetID, byteSize); err != nil {
		slog.WarnContext(ctx, "finalizeCaptureAck mark uploaded failed", "command_uuid", commandUUID, "asset_id", assetID, "err", err)
	}
}
