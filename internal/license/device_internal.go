package license

import (
	"context"
	"encoding/base64"
	"errors"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// LicenseCredential 为设备端下载已激活的火山引擎 RTC（或其他 provider）License 凭据二进制文件（Base64 编码交付）。
//
// 参数：
//   - ctx: 请求上下文；
//   - deviceID: 设备 UUID；
//   - provider: 凭据提供商标识，默认 "volc_rtc"。
//
// 前置校验：
//  1. 设备必须已存在对应 provider 的 License 记录；
//  2. `license_status` 必须为 `"activated"`，否则返回业务错误 `DEVICE_LICENSE_NOT_ACTIVATED`；
//  3. `credential_object_key` 必须非空且能在对象存储中读取到字节内容，否则返回 `DEVICE_LICENSE_CREDENTIAL_NOT_FOUND`。
func (h *Handler) LicenseCredential(ctx context.Context, deviceID, provider string) (map[string]any, error) {
	provider = strings.TrimSpace(provider)
	if provider == "" {
		provider = "volc_rtc"
	}
	// 查询设备 License 完整状态，复用 `licenseStatus` 确保字段与小程序查询一致。
	status, err := h.licenseStatus(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	// 状态机前置守卫：仅允许处于 activated 状态的设备拉取凭据文件。
	if status["license_status"] != "activated" {
		return nil, httpx.Business("DEVICE_LICENSE_NOT_ACTIVATED")
	}
	objectKey, _ := status["credential_object_key"].(string)
	objectKey = strings.TrimSpace(objectKey)
	if objectKey == "" {
		return nil, httpx.NotFound("DEVICE_LICENSE_CREDENTIAL_NOT_FOUND")
	}
	// 从对象存储加载 License 证书二进制内容；当前未接入独立 TOS License 读取时返回未配置错误并统一映射 404。
	content, err := h.loadLicenseCredentialBytes(ctx, objectKey)
	if err != nil {
		return nil, httpx.NotFound("DEVICE_LICENSE_CREDENTIAL_NOT_FOUND")
	}
	// 使用标准 Base64 编码封装二进制证书，适配嵌入式设备 JSON 解析直接落盘。
	return map[string]any{
		"device_id": deviceID, "license_provider": provider,
		"credential_object_key":      objectKey,
		"credential_media_asset_id":  status["credential_media_asset_id"],
		"credential_mime_type":       "application/octet-stream",
		"credential_size":            len(content),
		"credential_base64":          base64.StdEncoding.EncodeToString(content),
		"credential_delivery_format": "base64",
	}, nil
}

// ActivateLicense 幂等地激活设备 License（当未接入外部火山 License 自动签发平台时，完成本地数据库状态流转）。
//
// 幂等与并发控制：
//  1. 先校验设备记录存在且未删除；
//  2. 通过 `readableStoredLicense` 检查是否已处于 `activated`，若已激活直接原样返回（幂等短路）；
//  3. 插入 `backend.device_licenses` 时使用 `ON CONFLICT DO NOTHING`，并发竞争插入下仅一条成功，
//     无论本请求是否实际插入成功（`RowsAffected() == 0`），最终都回查并返回最新的数据库状态快照。
func (h *Handler) ActivateLicense(ctx context.Context, deviceID, provider string, req map[string]any) (map[string]any, error) {
	// 多级回退解析 provider：显式参数 -> req["license_provider"] -> req["provider"] -> 默认 "volc_rtc"。
	provider = firstText(provider, stringField(req, "license_provider"), stringField(req, "provider"), "volc_rtc")
	// 防止为不存在或已删除的设备创建孤儿 License 记录。
	if err := h.ensureDeviceExists(ctx, deviceID); err != nil {
		return nil, err
	}
	// 幂等快路径：若该设备+provider 已激活，直接返回已有记录，避免重复插入或产生无意义冲突。
	existing, found, err := h.readableStoredLicense(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	if found {
		return existing, nil
	}
	traceID := stringField(req, "trace_id")
	// 原子插入激活态记录，`on conflict do nothing` 依赖表上的唯一约束保证并发安全。
	tag, err := h.pool.Exec(ctx, `
		insert into backend.device_licenses
		  (id, device_id, license_provider, license_status, bound_at, activated_at, trace_id)
		values (gen_random_uuid(), $1, $2, 'activated', now(), now(), $3)
		on conflict do nothing
	`, deviceID, provider, nullText(traceID))
	if err != nil {
		return nil, err
	}
	// 若发生并发插入冲突（RowsAffected == 0）或正常插入成功，均回查最新权威记录返回给设备。
	if tag.RowsAffected() == 0 {
		return h.LicenseStatusMap(ctx, deviceID, provider)
	}
	return h.LicenseStatusMap(ctx, deviceID, provider)
}

// LicenseStatusMap 将 `licenseStatus` 返回的 `gin.H` 拷贝转换为标准 `map[string]any`，
// 解除对 Gin 类型的耦合以便在 `internal/device` 内部桥接回调接口中返回。
func (h *Handler) LicenseStatusMap(ctx context.Context, deviceID, provider string) (map[string]any, error) {
	data, err := h.licenseStatus(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	out := map[string]any{}
	for k, v := range data {
		out[k] = v
	}
	return out, nil
}

// readableStoredLicense 检查指定设备与 provider 是否已经存在且处于 `activated` 状态的 License。
// 仅当状态明确为 "activated" 时返回 found=true 及完整状态字典；若未激活或不存在则由调用方继续推进激活。
func (h *Handler) readableStoredLicense(ctx context.Context, deviceID, provider string) (map[string]any, bool, error) {
	var status string
	err := h.pool.QueryRow(ctx, `
		select license_status from backend.device_licenses
		where device_id=$1 and license_provider=$2 and deleted=false
	`, deviceID, provider).Scan(&status)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	if status == "activated" {
		m, err := h.licenseStatus(ctx, deviceID, provider)
		return m, true, err
	}
	return nil, false, nil
}

// ensureDeviceExists 校验目标设备 ID 在 `backend.devices` 中存在且未被软删除。
func (h *Handler) ensureDeviceExists(ctx context.Context, deviceID string) error {
	var one int
	err := h.pool.QueryRow(ctx, `select 1 from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&one)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return err
}

// loadLicenseCredentialBytes 预留从对象存储加载 License 证书二进制字节的扩展点。
// 当前版本在 mojing-backend 中未直接拉取 TOS License 对象，保留与 HotGo 兼容的错误契约以便上层映射 404。
func (h *Handler) loadLicenseCredentialBytes(ctx context.Context, objectKey string) ([]byte, error) {
	// Credential bytes live in object storage (Volc TOS in HotGo). This path is satisfied when
	// MOJING_VOLC_TOS_* is configured and license activation stored the object; otherwise
	// DEVICE_LICENSE_CREDENTIAL_NOT_FOUND is returned to the device.
	return nil, errors.New("license credential object store not configured in mojing-backend")
}

// stringField 安全读取 map 中的字符串字段并清理前后空格。
func stringField(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	s, _ := m[key].(string)
	return strings.TrimSpace(s)
}

// firstText 返回参数列表中的第一个非空（去除空白后）字符串。
func firstText(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

// nullText 将纯空白字符串转换为 SQL NULL（Go nil），非空字符串原样（trimmed）入库。
func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}
