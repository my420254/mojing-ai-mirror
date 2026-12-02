// 文件定位：硬件端 Bearer Token 鉴权、签发与请求体设备身份绑定（internal/device/auth.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责保护设备侧 /internal/* HTTP API（如激活、License 获取、RTC 凭证、MQTT 桥接上报）：
//  1. 校验 Authorization: Bearer dev_... 令牌（数据库仅存储 token_hash，不存明文）；
//  2. 检查令牌吊销态（revoked_at）与设备终态（disabled/retired）；
//  3. 防止越权假冒：校验请求体若携带 device_id / device_code 必须与令牌所属设备严格一致；
//  4. 认证通过后回填规范 device_id 与 device_code 到请求字典中。
package device

import (
	"context"
	"errors"
	"log/slog"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// DeviceAuth 保存硬件端 Bearer Token 校验通过后的可信设备身份上下文。
type DeviceAuth struct {
	TokenID    string // backend.device_tokens 主键 UUID
	DeviceID   string // 关联的 backend.devices 主键 UUID
	DeviceCode string // 设备短码（如 MJXXXXXXXX）
}

// RequestMeta 携带从 HTTP 请求头提取的透传元数据，与原 HotGo MojingRequestContext 保持一致。
type RequestMeta struct {
	Authorization string // HTTP Authorization 请求头原文（预期格式为 "Bearer <token>"）
	TraceID       string // HTTP X-Trace-Id 链路追踪 ID
}

// AuthenticateDevice 执行完整的硬件端 Bearer Token 鉴权流程。
//
// 校验步骤：
//  1. 解析 Bearer Token，缺失返回 httpx.NotAuthorized("DEVICE_TOKEN_REQUIRED")；
//  2. 对明文 Token 计算 auth.HashSecret(token) 后关联查询 device_tokens 与 devices 表，
//     若无记录或已被吊销（revoked_at is not null）返回 DEVICE_TOKEN_INVALID；
//  3. 若设备处于 disabled/retired 终态，分别拒绝为 DEVICE_DISABLED / DEVICE_RETIRED；
//  4. 防假冒校验：若请求参数显式传入了 device_id 或 device_code 但与 Token 归属不一致，
//     返回 DEVICE_AUTH_DEVICE_MISMATCH；
//  5. 异步容错更新令牌的 last_used_at 最近使用时间戳（失败不阻断正常业务请求）。
//
// 参数：
//   - ctx: 请求上下文。
//   - req: 请求参数映射（用于防越权比对可选的 device_id / device_code）。
//   - meta: 包含 Authorization 与 TraceID 的请求头元数据。
//
// 返回值：
//   - *DeviceAuth: 鉴权成功后的可信设备上下文。
//   - error: 401 鉴权失败错误或底层数据库异常。
func (h *Handler) AuthenticateDevice(ctx context.Context, req map[string]any, meta RequestMeta) (*DeviceAuth, error) {
	token := httpx.BearerToken(meta.Authorization)
	if token == "" {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_REQUIRED")
	}
	var (
		tokenID, deviceID, deviceCode, lifecycle string
		revoked                                  bool
	)
	// 仅查询 token_hash，确保即使数据库只读副本泄露也无法反推出硬件明文 Token。
	err := h.pool.QueryRow(ctx, `
		select t.id::text, d.id::text, d.device_code, d.lifecycle_status,
		       (t.revoked_at is not null)
		from backend.device_tokens t
		join backend.devices d on d.id = t.device_id and d.deleted = false
		where t.token_hash = $1 and t.deleted = false
		order by t.created_at desc
		limit 1
	`, auth.HashSecret(token)).Scan(&tokenID, &deviceID, &deviceCode, &lifecycle, &revoked)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
		}
		return nil, err
	}
	if revoked {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
	}
	switch lifecycle {
	case "disabled":
		return nil, httpx.NotAuthorized("DEVICE_DISABLED")
	case "retired":
		return nil, httpx.NotAuthorized("DEVICE_RETIRED")
	}
	// 防止已认证设备 A 在路径或 Body 中传入设备 B 的 ID 进行越权操作。
	if bodyDeviceID := reqString(req, "device_id"); bodyDeviceID != "" && bodyDeviceID != deviceID {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	if bodyDeviceCode := reqString(req, "device_code"); bodyDeviceCode != "" && bodyDeviceCode != deviceCode {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	// 刷新最近使用时间（旁路更新，记录非致命写错误日志）。
	if _, err := h.pool.Exec(ctx, `
		update backend.device_tokens
		set last_used_at = now(), updated_at = now()
		where id = $1
	`, tokenID); err != nil {
		slog.WarnContext(ctx, "device_tokens last_used_at update failed", "token_id", tokenID, "err", err)
	}
	return &DeviceAuth{TokenID: tokenID, DeviceID: deviceID, DeviceCode: deviceCode}, nil
}

// IssueDeviceToken 在设备注册成功后为其签发一枚新的硬件 API Bearer Token（格式：dev_<48hex>）。
//
// 安全说明：明文令牌仅在本次注册响应中一次性返回给硬件持久化保存，
// 数据库 backend.device_tokens 表仅落库 auth.HashSecret(token) 不可逆摘要，token_scope='hardware_api'。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 目标设备 UUID。
//
// 返回值：
//   - map[string]any: 包含 device_id、device_code、device_token 与 token_type="Bearer" 的字典。
//   - error: 设备不存在返回 DEVICE_NOT_FOUND 或数据库异常。
func (h *Handler) IssueDeviceToken(ctx context.Context, deviceID string) (map[string]any, error) {
	var deviceCode string
	err := h.pool.QueryRow(ctx, `
		select device_code from backend.devices where id=$1 and deleted=false
	`, deviceID).Scan(&deviceCode)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	token := "dev_" + randomToken()
	tokenID := uuid.Must(uuid.NewV7()).String()
	if _, err := h.pool.Exec(ctx, `
		insert into backend.device_tokens (id, device_id, token_hash, token_scope)
		values ($1,$2,$3,'hardware_api')
	`, tokenID, deviceID, auth.HashSecret(token)); err != nil {
		return nil, err
	}
	return map[string]any{
		"device_id": deviceID, "device_code": deviceCode,
		"device_token": token, "token_type": "Bearer",
	}, nil
}

// deviceAuth 是内部路由处理器使用的统一鉴权包装器。
// 鉴权成功后会将令牌对应的规范 device_id 与 device_code 强制写入 req 字典，
// 确保后续业务处理器（如 MQTTPresence、RTCCredential）始终使用经过鉴权验证的可信身份。
func (h *Handler) deviceAuth(ctx context.Context, meta RequestMeta, req map[string]any) (*DeviceAuth, map[string]any, error) {
	if req == nil {
		req = map[string]any{}
	}
	authCtx, err := h.AuthenticateDevice(ctx, req, meta)
	if err != nil {
		return nil, nil, err
	}
	req["device_id"] = authCtx.DeviceID
	req["device_code"] = authCtx.DeviceCode
	return authCtx, req, nil
}

// AuthenticateForwardCaller 校验 `/agent/forward/*` 入站调用者的真实硬件或活跃 RTC 房间凭证：
//   - 优先复用 AuthenticateDevice 校验 `backend.device_tokens` Bearer 令牌；
//   - 若非 `dev_` 令牌（例如火山 RTC Custom LLM 携带房间凭证回调），回查 `backend.device_rtc_rooms` 中
//     `room_status='active'` 的 `rtc_token_hash` 并核对 `claimedDeviceID`/`claimedDeviceCode`；
//   - 未带合法凭证或尝试跨设备冒用一律返回 401。
func (h *Handler) AuthenticateForwardCaller(
	ctx context.Context,
	authHeader, traceID, claimedDeviceID, claimedDeviceCode string,
) (*DeviceAuth, error) {
	if h == nil || h.pool == nil {
		return nil, httpx.Unavailable("DEVICE_STORE_UNAVAILABLE")
	}
	token := httpx.BearerToken(authHeader)
	if token == "" {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_REQUIRED")
	}
	req := map[string]any{}
	if claimedDeviceID != "" {
		req["device_id"] = claimedDeviceID
	}
	if claimedDeviceCode != "" {
		req["device_code"] = claimedDeviceCode
	}
	authCtx, err := h.AuthenticateDevice(ctx, req, RequestMeta{
		Authorization: authHeader,
		TraceID:       traceID,
	})
	if err == nil {
		return authCtx, nil
	}
	var appErr *httpx.Error
	if !errors.As(err, &appErr) || appErr.Code != "DEVICE_TOKEN_INVALID" {
		return nil, err
	}

	var roomID, deviceID, deviceCode, lifecycle string
	rtcErr := h.pool.QueryRow(ctx, `
		select r.id::text, d.id::text, d.device_code, d.lifecycle_status
		from backend.device_rtc_rooms r
		join backend.devices d on d.id = r.device_id and d.deleted = false
		where r.rtc_token_hash = $1
		  and r.room_status = 'active'
		  and r.deleted = false
		order by r.updated_at desc
		limit 1
	`, auth.HashSecret(token)).Scan(&roomID, &deviceID, &deviceCode, &lifecycle)
	if rtcErr != nil {
		if errors.Is(rtcErr, pgx.ErrNoRows) {
			return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
		}
		return nil, rtcErr
	}
	switch lifecycle {
	case "disabled":
		return nil, httpx.NotAuthorized("DEVICE_DISABLED")
	case "retired":
		return nil, httpx.NotAuthorized("DEVICE_RETIRED")
	}
	if claimedDeviceID != "" && claimedDeviceID != deviceID {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	if claimedDeviceCode != "" && claimedDeviceCode != deviceCode {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	return &DeviceAuth{TokenID: roomID, DeviceID: deviceID, DeviceCode: deviceCode}, nil
}
