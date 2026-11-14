// Package volcrtc 负责接收、验签、解析并幂等持久化火山引擎 RTC（Volcengine RTC）服务端事件回调。
//
// 在三端架构（小程序端 <-> mojing-backend <-> 火山 RTC 云端 / mojing_agent）中的定位：
//   - 上游调用方：火山引擎 RTC 服务端在房间状态变更、字幕生成（ASR/TTS）或 Function Call 触发时，
//     向本包暴露的公开回调路径（默认 `/volc/callback/:room_id` 与 `/volc/callback/:room_id/fc`）发起 HTTP POST；
//   - 安全防护：采用 `io.LimitReader(body, 2<<20)` 限制 2 MiB 请求体、使用 `subtle.ConstantTimeCompare` 恒定时间比对签名防时序侧信道攻击、
//     校验房间与任务归属防串房伪造；
//   - 幂等持久化：基于 `(room_id, event_kind, payload_sha256)` 唯一索引执行 `ON CONFLICT DO UPDATE` 幂等落库到 `backend.device_rtc_callback_events`。
package volcrtc

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// Handler 封装火山 RTC 回调所需的数据库连接池与配置（含回调验签密钥）。
type Handler struct {
	// db 为 PostgreSQL 连接池，查询 `device_rtc_rooms` 并幂等写入 `device_rtc_callback_events`。
	db *pgxpool.Pool
	// cfg 保存系统配置（包含 `VolcRTC.CallbackSignature` 预期签名密钥）。
	cfg config.Config
}

// New 创建火山 RTC 回调 Handler 实例。
func New(db *pgxpool.Pool, cfg config.Config) *Handler {
	return &Handler{db: db, cfg: cfg}
}

// Register 将火山 RTC 健康探针、通用房间回调与 Function Call 回调路由挂载到 Gin 引擎。
func (h *Handler) Register(r gin.IRoutes, basePath string) {
	basePath = strings.TrimRight(strings.TrimSpace(basePath), "/")
	if basePath == "" {
		basePath = "/volc/callback"
	}
	r.GET(basePath+"/status", h.status)
	r.POST(basePath+"/:room_id", h.roomCallback)
	r.POST(basePath+"/:room_id/fc", h.functionCallCallback)
}

// status 提供给运维与负载均衡/火山后台的轻量级存活检查接口。
func (h *Handler) status(c *gin.Context) {
	c.JSON(200, gin.H{"code": "OK", "message": "ok", "timestamp": time.Now().Format(time.RFC3339Nano)})
}

// roomCallback 处理标准房间事件回调（内部按二进制魔数自动区分 status 与 subtitle 事件）。
func (h *Handler) roomCallback(c *gin.Context) {
	h.handleCallback(c, "")
}

// functionCallCallback 处理火山智能体触发的 Function Call 回调事件（显式标记 kind="function_call"）。
func (h *Handler) functionCallCallback(c *gin.Context) {
	h.handleCallback(c, "function_call")
}

// handleCallback 统一读取 HTTP 请求体（限制 2 MiB 防大包攻击），提取上下文元数据后转交核心业务方法。
func (h *Handler) handleCallback(c *gin.Context, kind string) {
	// 使用 io.LimitReader 限制单次回调请求体最大读取 2 MiB，防止恶意超大 Body 耗尽服务端内存。
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, 2<<20))
	if err != nil {
		httpx.JSON(c, nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_BODY_INVALID"))
		return
	}
	data, err := h.HandleCallback(c.Request.Context(), CallbackInput{
		RoomID:      c.Param("room_id"),
		ContentType: c.GetHeader("Content-Type"),
		Body:        body,
		TraceID:     platform.TraceID(c.Request.Context()),
		Kind:        kind,
	})
	httpx.JSON(c, data, err)
}

// CallbackInput 封装与 HTTP 框架解耦的火山 RTC 回调处理入参（便于单元测试直接调用）。
type CallbackInput struct {
	// RoomID 来自路由路径参数 `:room_id`。
	// ContentType 请求头 Content-Type。
	// TraceID 链路追踪标识。
	// Kind 回调大类（"" 表示通用 room 回调，"function_call" 表示工具调用回调）。
	RoomID, ContentType, TraceID, Kind string
	// Body 原始 HTTP 请求体字节。
	Body []byte
}

// HandleCallback 执行火山 RTC 回调的核心验签、解包、房间归属校验与幂等持久化逻辑。
//
// 安全与幂等设计：
//  1. 签名校验采用 `subtle.ConstantTimeCompare`（恒定时间比较），防止攻击者通过响应时间差逐字节爆破 Signature；
//  2. 校验载荷内声明的 RoomID / TaskID 与数据库当前房间记录一致，防止已泄露的通用签名被用于伪造跨房间事件；
//  3. 对原始 `input.Body` 计算 SHA-256 摘要作为内容指纹，利用数据库部分唯一索引
//     `(room_id, event_kind, payload_sha256) WHERE deleted = false` 实现 `ON CONFLICT DO UPDATE` 幂等去重，
//     优雅应对火山 RTC Webhook 的 "At-Least-Once" 超时重试投递。
func (h *Handler) HandleCallback(ctx context.Context, input CallbackInput) (gin.H, error) {
	roomID := strings.TrimSpace(input.RoomID)
	if roomID == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_ROOM_REQUIRED")
	}
	// 若服务端未配置预期回调签名密钥，拒绝处理以防止无鉴权裸奔。
	expected := strings.TrimSpace(h.cfg.VolcRTC.CallbackSignature)
	if expected == "" {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_SIGNATURE_REQUIRED")
	}
	// 解析 JSON 外层信封并解包内层协议（Base64+二进制帧头 或 Function Call 扁平 JSON）。
	payload, eventKind, eventName, signature, err := parseRTCCallback(input)
	if err != nil {
		return nil, err
	}
	// 恒定时间比对签名（Constant-Time Compare），杜绝时序侧信道攻击。
	if subtle.ConstantTimeCompare([]byte(signature), []byte(expected)) != 1 {
		return nil, httpx.NotAuthorized("VOLC_RTC_CALLBACK_SIGNATURE_INVALID")
	}
	// 根据路径中的 roomID 查找最近一条未删除的房间记录，关联获取 device_id 与 task_id。
	var roomRecordID, deviceID, taskID string
	err = h.db.QueryRow(ctx, `
		select id::text, device_id::text, task_id
		from backend.device_rtc_rooms
		where room_id = $1 and deleted = false
		order by created_at desc
		limit 1`, roomID).Scan(&roomRecordID, &deviceID, &taskID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("RTC_ROOM_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	// 一致性校验：若载荷中包含 RoomID/RoomId 或 TaskID/TaskId，必须与路径及数据库房间记录严格一致。
	if callbackRoomID := firstNonEmpty(strFromMap(payload, "RoomID"), strFromMap(payload, "RoomId")); callbackRoomID != "" && callbackRoomID != roomID {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_ROOM_MISMATCH")
	}
	if callbackTaskID := firstNonEmpty(strFromMap(payload, "TaskID"), strFromMap(payload, "TaskId")); callbackTaskID != "" && callbackTaskID != taskID {
		return nil, httpx.InvalidParameter("VOLC_RTC_CALLBACK_TASK_MISMATCH")
	}
	// 使用原始 HTTP Body 的 SHA-256 十六进制值作为去重指纹，确保相同回调重试时哈希完全一致。
	digest := sha256.Sum256(input.Body)
	payloadJSON, _ := json.Marshal(payload)
	if input.Kind != "" {
		eventKind = input.Kind
	}
	// INSERT ... SELECT ... ON CONFLICT DO UPDATE：
	//   - 通过 SELECT 从 device_rtc_rooms 原子带出外键关联的 device_id 与 user_id；
	//   - 若同一房间、同一事件类型、相同报文指纹的事件已落库，仅刷新 updated_at 与 trace_id，不产生重复行。
	_, err = h.db.Exec(ctx, `
		insert into backend.device_rtc_callback_events
		  (id, rtc_room_id, device_id, user_id, room_id, task_id, event_kind, event_name,
		   external_event_time, round_id, signature_valid, payload_sha256, payload, trace_id)
		select $1, r.id, r.device_id, r.user_id, r.room_id, r.task_id, $3, $4, $5, $6, true, $7, $8::jsonb, $9
		from backend.device_rtc_rooms r
		where r.id = $2 and r.deleted = false
		on conflict (room_id, event_kind, payload_sha256) where deleted = false
		do update set updated_at = now(), trace_id = excluded.trace_id`,
		uuid.NewString(), roomRecordID, eventKind, nullText(eventName),
		nullableInt64(int64(jsonNumber(payload, "EventTime"))),
		nullableInt64(int64(jsonNumber(payload, "RoundID"))),
		hex.EncodeToString(digest[:]), string(payloadJSON), nullText(input.TraceID))
	if err != nil {
		return nil, err
	}
	return gin.H{
		"status": "accepted", "event_kind": eventKind, "event_name": eventName,
		"room_id": roomID, "task_id": taskID, "device_id": deviceID,
	}, nil
}

// parseRTCCallback 解析火山 RTC 回调 JSON 外壳，兼容 Function Call 扁平模式与二进制封装模式（conv/subv）。
//
// 返回值依次为：解包后的事件负载 map、事件大类（status/subtitle/function_call）、事件子名称、请求签名、错误。
func parseRTCCallback(input CallbackInput) (map[string]any, string, string, string, error) {
	envelope := map[string]any{}
	if err := json.Unmarshal(input.Body, &envelope); err != nil {
		return nil, "", "", "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_BODY_INVALID")
	}
	// Function Call 回调分支：Payload 本身即在顶层 JSON，提取签名后从持久化载荷中剥离 Signature 字段。
	if strings.EqualFold(strings.TrimSpace(input.Kind), "function_call") {
		signature := firstNonEmpty(strFromMap(envelope, "Signature"), strFromMap(envelope, "signature"))
		delete(envelope, "Signature")
		delete(envelope, "signature")
		return envelope, "function_call", firstNonEmpty(strFromMap(envelope, "Type"), "function_call"), signature, nil
	}
	// 通用房间事件回调分支：外层包含 signature 与 Base64 编码的 message/Message 字段。
	signature := firstNonEmpty(strFromMap(envelope, "signature"), strFromMap(envelope, "Signature"))
	payload, eventKind, err := unpackRTCCallbackMessage(firstNonEmpty(strFromMap(envelope, "message"), strFromMap(envelope, "Message")))
	if err != nil {
		return nil, "", "", "", err
	}
	// 根据事件大类提取语义化的 eventName（status 取 Stage.Description，subtitle 取 type）。
	eventName := ""
	switch eventKind {
	case "status":
		if stage, ok := payload["Stage"].(map[string]any); ok {
			eventName = strFromMap(stage, "Description")
		}
	case "subtitle":
		eventName = firstNonEmpty(strFromMap(payload, "type"), "subtitle")
	}
	return payload, eventKind, eventName, signature, nil
}

// unpackRTCCallbackMessage 解码火山 RTC 回调中的 Base64 二进制帧：
// 帧结构 = [4 字节魔数 ("conv"|"subv")] + [4 字节大端序 uint32 长度] + [N 字节 JSON 载荷]。
func unpackRTCCallbackMessage(encoded string) (map[string]any, string, error) {
	data, err := base64.StdEncoding.DecodeString(strings.TrimSpace(encoded))
	// 至少需要 8 字节头部（4B Magic + 4B BigEndian Length）。
	if err != nil || len(data) < 8 {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_INVALID")
	}
	// 按大端序读取声明的载荷长度，并严格校验实际切片总长度等于 8 + length，防止越界或截断脏帧。
	length := int(binary.BigEndian.Uint32(data[4:8]))
	if length < 0 || len(data) != 8+length {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_LENGTH_INVALID")
	}
	// 依据 4 字节魔数识别事件大类："conv" 对应会话状态变更，"subv" 对应实时字幕数据。
	eventKind := ""
	switch string(data[:4]) {
	case "conv":
		eventKind = "status"
	case "subv":
		eventKind = "subtitle"
	default:
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_MESSAGE_MAGIC_INVALID")
	}
	payload := map[string]any{}
	if err := json.Unmarshal(data[8:], &payload); err != nil {
		return nil, "", httpx.InvalidParameter("VOLC_RTC_CALLBACK_PAYLOAD_INVALID")
	}
	return payload, eventKind, nil
}

// strFromMap 安全提取 map 中的字符串值并去除首尾空白。
func strFromMap(m map[string]any, key string) string {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case string:
			return strings.TrimSpace(t)
		}
	}
	return ""
}

// jsonNumber 安全提取 map 中的数值字段（兼容 JSON 解码默认的 float64 与 int）。
func jsonNumber(m map[string]any, key string) float64 {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case float64:
			return t
		case int:
			return float64(t)
		}
	}
	return 0
}

// firstNonEmpty 返回第一个非纯空白字符串。
func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

// nullText 将纯空白字符串转为 SQL NULL（Go nil）。
func nullText(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

// nullableInt64 将非正整数（<=0）转为 SQL NULL，防止外部缺省时间/轮次 0 值污染业务字段。
func nullableInt64(n int64) any {
	if n <= 0 {
		return nil
	}
	return n
}
