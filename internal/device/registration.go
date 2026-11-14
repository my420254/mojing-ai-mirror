package device

import (
	"context"
	"crypto/hmac"
	"errors"
	"fmt"
	"os"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/baiduiot"
	"mojing-backend/internal/httpx"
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
		_ = h.recordRegistrationError(ctx, deviceID, "BAIDU_IOT_PROVISION_FAILED", err.Error(), stringField(req, "trace_id"))
		return nil, httpx.Business("BAIDU_IOT_PROVISION_FAILED")
	}
	if err := h.upsertMQTTCredential(ctx, deviceID, credential); err != nil {
		return nil, err
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return nil, err
	}
	_ = h.clearRegistrationError(ctx, deviceID)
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
	if err := validateRegistrationSecret(req); err != nil {
		return nil, err
	}
	// Full pairing replay sealing is HotGo-specific; call through when no conflicting session.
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
		env := strings.ToLower(strings.TrimSpace(firstNonEmptyStr(os.Getenv("MOJING_ENV"), os.Getenv("APP_ENV"))))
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
	prefix := firstNonEmptyStr(os.Getenv("MOJING_DEVICE_CODE_PREFIX"), "MJ")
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

func firstNonEmptyStr(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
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
	`, uuid.NewString(), deviceID, cred.Provider, nullText(cred.IoTCoreID), nullText(cred.Region), cred.DeviceKey, cred.SecretRef, nullText(cred.BrokerHost), cred.BrokerPort)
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
	id = uuid.NewString()
	_, err = h.pool.Exec(ctx, `
		insert into backend.devices
		  (id, device_code, device_sn, device_type, display_name, current_firmware_version,
		   hardware_fingerprint_hint, hardware_fingerprint_hash, hardware_public_key,
		   factory_batch_id, factory_manufactured_at, registration_secret_version, lifecycle_status)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,'provisioning')
	`, id, code, deviceSN, typ, nullText(displayName), nullText(firmware), nullText(hardwareHint), nullText(hardwareHash), nullText(hardwarePublicKey), nullText(factoryBatch), factoryManufactured, nullText(registrationSecretVersion))
	return id, code, err
}

func (h *Handler) ensureRegistrationIdentityAvailable(ctx context.Context, hardwareHash, deviceSN, deviceCode, hardwarePublicKey string) error {
	var deviceID, storedPubKey, storedSN, storedHash string
	var bound bool
	err := h.pool.QueryRow(ctx, `
		select d.id::text, coalesce(d.hardware_public_key,''), coalesce(d.device_sn,''),
		       coalesce(d.hardware_fingerprint_hash,''),
		       exists(select 1 from backend.user_device_bindings b where b.device_id=d.id and b.status='active' and b.deleted=false)
		from backend.devices d
		where d.deleted=false and (
		  ($1<>'' and d.hardware_fingerprint_hash=$1) or ($2<>'' and d.device_sn=$2) or d.device_code=$3
		)
		order by d.created_at asc limit 1
	`, hardwareHash, deviceSN, deviceCode).Scan(&deviceID, &storedPubKey, &storedSN, &storedHash, &bound)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	_ = deviceID
	_ = bound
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
