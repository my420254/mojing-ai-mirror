// Package rtc 负责为魔镜硬件端签发火山引擎 RTC（Volcengine RTC）音视频房间接入凭据与 AccessToken。
//
// 在三端架构（小程序端 <-> mojing-backend <-> mojing_agent / 魔镜硬件端）中的定位：
//   - 上游调用方：`internal/device/register_internal.go` 挂载的 `POST /internal/devices/:device_id/rtc/credential`，
//     鉴权通过后回调本包的 `GetCredential`；
//   - 房间生命周期协同：本包在 `backend.device_rtc_rooms` 中创建或复用 `room_status='active'` 的房间会话记录，
//     `mojing_agent` 与 `internal/device/agent_command.go` 通过 `leaveRoom` / `start_voice_chat` 等指令协同房间状态，
//     `internal/volcrtc` 则接收火山 RTC 回调并按 `room_id` 关联回写事件表。
package rtc

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
)

// Handler 封装火山 RTC 凭据签发与房间会话管理所需的数据库连接池与设备认证能力。
type Handler struct {
	// pool 为 PostgreSQL 连接池，操作 `backend.device_rtc_rooms` 与 `backend.user_device_bindings`。
	pool *pgxpool.Pool
	// devices 为设备领域处理器，负责设备签名/密钥认证（AuthenticateDevice）。
	devices *device.Handler
}

// New 创建 RTC 凭据 Handler 实例。
func New(pool *pgxpool.Pool, devices *device.Handler) *Handler {
	return &Handler{pool: pool, devices: devices}
}

// GetCredential 为发起实时语音交互的魔镜设备签发火山 RTC 房间信息与 001 版本 AccessToken。
//
// 核心流程：
//  1. 调用 `AuthenticateDevice` 校验设备身份合法性（HMAC/设备密钥签名）；
//  2. 读取环境变量 `MOJING_VOLC_RTC_APP_ID` 与 `MOJING_VOLC_RTC_APP_KEY`，缺失时 Fail-Fast 报错；
//  3. 查询设备当前活跃绑定用户（未绑定用户返回 `DEVICE_NOT_BOUND`，防止匿名设备白嫖 RTC 语音算力）；
//  4. 构造基于设备哈希与音频编码的确定性 `room_id`、`rtc_user_id`、`bot_user_id` 及随机 `task_id`；
//  5. 调用 `prepareCredentialSession` 复用已有的 `active` 房间或创建新房间记录；
//  6. 若复用已有房间，重新生成新的 Token 并刷新 `rtc_token_hash` 与 `trace_id` 后返回。
func (h *Handler) GetCredential(ctx context.Context, req map[string]any, meta device.RequestMeta) (map[string]any, error) {
	// 第一步：校验设备内部认证凭据，获取可信的 DeviceID 与 DeviceCode。
	authCtx, err := h.devices.AuthenticateDevice(ctx, req, meta)
	if err != nil {
		return nil, err
	}
	// 第二步：每次从环境变量动态读取火山 RTC AppID/AppKey，支持热更新密钥配置而无需重建 Handler。
	appID := strings.TrimSpace(os.Getenv("MOJING_VOLC_RTC_APP_ID"))
	appKey := strings.TrimSpace(os.Getenv("MOJING_VOLC_RTC_APP_KEY"))
	if appID == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_APP_ID_REQUIRED")
	}
	if appKey == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_APP_KEY_REQUIRED")
	}
	// 第三步：确认设备已被小程序用户绑定，获取设备归属用户 ID（用于房间与扣费/上下文归属）。
	owner, err := h.activeBindingOwner(ctx, authCtx.DeviceID)
	if err != nil {
		return nil, err
	}
	if owner == "" {
		return nil, httpx.NotFound("DEVICE_NOT_BOUND")
	}
	// 第四步：读取请求期望的音频编码（默认 OPUS），生成候选房间标识与 RTC 用户标识。
	audioCodec := strings.ToUpper(firstText(stringField(req, "audio_codec"), "OPUS"))
	roomRecordID := uuid.NewString()
	// 使用设备 ID 的 SHA 摘要前 12 位构造 room_id/rtc_user_id/bot_user_id，既避免暴露原始 UUID 又保证可读性。
	roomID := "room_" + hashShort(authCtx.DeviceID) + "_" + strings.ToLower(audioCodec)
	rtcUserID := "user_" + hashShort(authCtx.DeviceID)
	botUserID := "bot_" + hashShort(authCtx.DeviceID)
	taskID := "task_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	// 第五步：按候选 RoomID/RTCUserID 签发火山 RTC 001 AccessToken。
	token, err := generatePermanentRTCToken(appID, appKey, roomID, rtcUserID)
	if err != nil {
		return nil, err
	}
	// 第六步：尝试复用该设备当前尚未离开（room_status='active'）的房间会话，否则插入新记录。
	session, reused, err := h.prepareCredentialSession(ctx, sessionCandidate{
		RecordID: roomRecordID, DeviceID: authCtx.DeviceID, UserID: owner,
		RoomID: roomID, TaskID: taskID, RTCUserID: rtcUserID, BotUserID: botUserID, Token: token,
	}, meta.TraceID)
	if err != nil {
		return nil, err
	}
	// 若命中了既有的活跃房间（reused=true），必须使用数据库里原有的 RoomID 与 RTCUserID 重新签发 Token，
	// 并刷新数据库中保存的 rtc_token_hash（仅存哈希不存明文 Token，降低泄露面）。
	if reused {
		token, err = generatePermanentRTCToken(appID, appKey, session.RoomID, session.RTCUserID)
		if err != nil {
			return nil, err
		}
		if _, err := h.pool.Exec(ctx, `
			update backend.device_rtc_rooms
			set rtc_token_hash=$2, trace_id=coalesce($3,trace_id), updated_at=now()
			where id=$1 and room_status='active' and deleted=false
		`, session.RecordID, auth.HashSecret(token), nullText(meta.TraceID)); err != nil {
			return nil, err
		}
	}
	// 返回设备端加入火山 RTC 房间所需全套参数；room_duration_mode="explicit_leave" 表示需显式触发 leaveRoom 结束会话。
	return map[string]any{
		"device_id": authCtx.DeviceID, "device_code": authCtx.DeviceCode, "user_id": session.UserID,
		"app_id": appID, "room_id": session.RoomID, "task_id": session.TaskID,
		"user_id_for_rtc": session.RTCUserID, "rtc_user_id": session.RTCUserID,
		"bot_user_id": session.BotUserID, "token": token,
		"room_duration_mode": "explicit_leave", "session_reused": reused, "session_recreated": false,
		"start_voice_chat": map[string]any{},
	}, nil
}

// sessionCandidate 表示一次 RTC 房间会话的候选或已复用元信息。
type sessionCandidate struct {
	RecordID, DeviceID, UserID, RoomID, TaskID, RTCUserID, BotUserID, Token string
}

// prepareCredentialSession 查询设备是否已有 `room_status='active'` 的未结束房间；
// 若存在则复用（返回 reused=true），否则写入一条新房间记录（返回 reused=false）。
func (h *Handler) prepareCredentialSession(ctx context.Context, candidate sessionCandidate, traceID string) (sessionCandidate, bool, error) {
	var activeID, roomID, taskID, rtcUser, botUser string
	err := h.pool.QueryRow(ctx, `
		select id::text, room_id, task_id, rtc_user_id, bot_user_id
		from backend.device_rtc_rooms
		where device_id=$1 and room_status='active' and deleted=false
		order by created_at desc limit 1
	`, candidate.DeviceID).Scan(&activeID, &roomID, &taskID, &rtcUser, &botUser)
	if err == nil {
		// 命中活跃会话：保留数据库中的 RoomID/TaskID/RTCUserID/BotUserID，同时将当前 UserID 同步为最新绑定人。
		return sessionCandidate{
			RecordID: activeID, DeviceID: candidate.DeviceID, UserID: candidate.UserID,
			RoomID: roomID, TaskID: taskID, RTCUserID: rtcUser, BotUserID: botUser,
		}, true, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return candidate, false, err
	}
	// 未命中活跃会话：插入新的 active 房间记录，start_status 初始化为 pending 等待语音交互启动。
	_, err = h.pool.Exec(ctx, `
		insert into backend.device_rtc_rooms
		  (id, device_id, user_id, room_id, task_id, rtc_user_id, bot_user_id, rtc_token_hash,
		   room_status, start_status, start_request, start_response, trace_id)
		values ($1,$2,$3,$4,$5,$6,$7,$8,'active','pending','{}'::jsonb,'{}'::jsonb,$9)
	`, candidate.RecordID, candidate.DeviceID, candidate.UserID, candidate.RoomID, candidate.TaskID,
		candidate.RTCUserID, candidate.BotUserID, auth.HashSecret(candidate.Token), nullText(traceID))
	return candidate, false, err
}

// activeBindingOwner 查询设备最近一次处于 active 状态的绑定用户 ID；若无有效绑定返回空串。
func (h *Handler) activeBindingOwner(ctx context.Context, deviceID string) (string, error) {
	var userID string
	err := h.pool.QueryRow(ctx, `
		select user_id::text from backend.user_device_bindings
		where device_id=$1 and status='active' and deleted=false
		order by bound_at desc limit 1
	`, deviceID).Scan(&userID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", nil
	}
	return userID, err
}

// stringField 安全提取 map 中的字符串值并去除首尾空白。
func stringField(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	s, _ := m[key].(string)
	return strings.TrimSpace(s)
}

// firstText 按序返回第一个非空白字符串。
func firstText(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

// nullText 将纯空白字符串转为 SQL NULL（Go nil）。
func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}

// hashShort 计算输入字符串的密钥哈希并截取前 12 个十六进制字符，用于生成短标识符。
func hashShort(s string) string {
	h := auth.HashSecret(s)
	if len(h) >= 12 {
		return h[:12]
	}
	return h
}

// ensure JSON import used when extending start_request payloads.
var _ = json.Marshal
