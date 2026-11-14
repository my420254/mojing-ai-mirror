// 本文件（send.go）实现小程序核心对话发送接口（POST /api/mojing/chat/sessions/:session_id/send）的 SSE 全链路：
// 1. 前置校验消息非空、会话归属权，脱离全局 10s 请求超时并设置 10 分钟流式超时与 SSE 响应头；
// 2. 解析媒体资产并签发给 Agent 使用的临时下载链接（DownloadURL）；
// 3. 若携带 card_id + option_id，执行事务内交互决策卡片状态更新（支持 30 秒内防重放回放）；
// 4. 先幂等落库用户消息（idempotency_key），再通过 IngressClient.Stream 代理 Agent SSE 流；
// 5. 流过程中通过 ProjectCard 实时投影 business_event；流结束后按 `:reply` / `:reply:{i}` 幂等键落库助手回复与卡片，并推送 messages.changed；
// 6. 当 Agent 未配置或流式不可达时，降级到本地 fallbackLocalStream 给出兜底回执，保证接口可用性。
package chat

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/card"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// sendBody 描述发送对话消息或确认交互卡片选项的 JSON 请求体。
type sendBody struct {
	Content        string           `json:"content"`
	MessageType    string           `json:"message_type"`
	MediaAssetID   string           `json:"media_asset_id"`
	ImageURL       string           `json:"image_url"`
	VoiceURL       string           `json:"voice_url"`
	ReportID       string           `json:"report_id"`
	AnalysisID     string           `json:"analysis_id"`
	CardID         string           `json:"card_id"`
	OptionID       string           `json:"option_id"`
	IdempotencyKey string           `json:"idempotency_key"`
	UserLocation   *userLocationReq `json:"user_location"`
}

// userLocationReq 描述客户端可选上报的地理位置信息。
type userLocationReq struct {
	Latitude       float64 `json:"latitude"`
	Longitude      float64 `json:"longitude"`
	CoordinateType string  `json:"coordinate_type"`
}

// sendMessage 处理 SSE 对话发送：
// 在开启 SSE 响应头（200 text/event-stream）前先完成同步校验，校验失败可正常返回标准 JSON 错误响应；
// 一旦进入 SSE 流模式，错误将通过 `data: {"type":"error",...}` 事件输出到流中。
func (h *Handler) sendMessage(c *gin.Context) {
	var uri sessionURI
	var body sendBody
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	traceID := platform.TraceID(c.Request.Context())
	content := strings.TrimSpace(body.Content)
	cardID := strings.TrimSpace(body.CardID)
	optionID := strings.TrimSpace(body.OptionID)
	// 文本、媒体、有效卡片选项至少需提供其一。
	if content == "" && strings.TrimSpace(body.MediaAssetID) == "" && strings.TrimSpace(body.ImageURL) == "" && (cardID == "" || optionID == "") {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("CHAT_MESSAGE_EMPTY"))
		return
	}
	if err := h.ensureChatSessionOwner(c.Request.Context(), user.UserID, uri.SessionID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}

	// isLongLivedRequest 已在 Timeout 中间件豁免 10s 短超时；保留请求 Context 以实时感知客户端断连。
	streamCtx, cancel := context.WithTimeout(platform.WithTraceID(c.Request.Context(), traceID), streamTimeout)
	defer cancel()

	// 设置 SSE 响应头并禁用 Nginx 代理缓存。
	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("X-Accel-Buffering", "no")
	c.Status(200)

	// 封装流式写函数：写入并立即 Flush，确保每个 SSE chunk 实时到达小程序。
	write := func(chunk []byte) error {
		if _, err := c.Writer.Write(chunk); err != nil {
			return err
		}
		if f, ok := c.Writer.(interface{ Flush() }); ok {
			f.Flush()
		}
		return nil
	}

	if err := h.streamChatMessage(streamCtx, user.UserID, uri.SessionID, body, traceID, write); err != nil {
		h.logger.WarnContext(streamCtx, "chat send stream failed", "session_id", uri.SessionID, "err", err)
		_ = write([]byte(fmt.Sprintf("data: {\"type\":\"error\",\"node\":null,\"data\":{\"message\":%q}}\n\n", shortErr(err))))
	}
}

// shortErr 将错误脱敏为有限的错误码，避免把内部 SQL 或堆栈直接暴露进 SSE 错误事件。
func shortErr(err error) string {
	if e, ok := err.(*httpx.Error); ok {
		return e.Code
	}
	return "CHAT_STREAM_FAILED"
}

// streamChatMessage 编排单轮对话发送的媒体解析、卡片决策确认、用户消息落库、Agent SSE 代理与助手消息持久化。
func (h *Handler) streamChatMessage(
	ctx context.Context,
	userID, sessionID string,
	req sendBody,
	traceID string,
	write func([]byte) error,
) error {
	content := strings.TrimSpace(req.Content)
	cardID := strings.TrimSpace(req.CardID)
	optionID := strings.TrimSpace(req.OptionID)

	messageType := firstText(req.MessageType, "text")
	mediaAssetID := strings.TrimSpace(req.MediaAssetID)
	imageURL := strings.TrimSpace(req.ImageURL)
	agentImageURL := imageURL
	voiceURL := strings.TrimSpace(req.VoiceURL)
	// 若关联了媒资 ID，校验属主权限并分别获取持久化展示 URL（media_url）与给 Agent 临时拉取的签名下载 URL（DownloadURL）。
	if mediaAssetID != "" {
		asset, err := h.media.Asset(ctx, mediaAssetID)
		if err != nil {
			return err
		}
		if owner, _ := asset["user_id"].(string); owner != "" && owner != userID {
			return httpx.NotAuthorized("MEDIA_FORBIDDEN")
		}
		mediaType, _ := asset["media_type"].(string)
		if messageType == "text" && mediaType != "" {
			messageType = mediaType
		}
		if imageURL == "" && (mediaType == "image" || messageType == "image") {
			imageURL, _ = asset["media_url"].(string)
		}
		if mediaType == "image" || messageType == "image" {
			agentImageURL, err = h.media.DownloadURL(ctx, asset)
			if err != nil {
				return err
			}
		}
		if voiceURL == "" && (mediaType == "voice" || mediaType == "audio" || messageType == "voice") {
			voiceURL, _ = asset["media_url"].(string)
		}
	}

	// 处理交互决策卡片确认：支持 30 秒内重复点击直接回放已选卡片，避免重复触发 Agent 推理。
	var decisionMeta map[string]any
	if cardID != "" || optionID != "" {
		if cardID == "" || optionID == "" {
			return httpx.InvalidParameter("CARD_OPTION_INVALID")
		}
		selection, replay, err := h.confirmSessionDecision(ctx, userID, sessionID, cardID, optionID, req.IdempotencyKey)
		if err != nil {
			return decisionError(err)
		}
		if replay {
			return writeDecisionReplay(write, selection.Card)
		}
		if content == "" {
			content = selection.SendText
		}
		decisionMeta = map[string]any{
			"card_id": cardID, "option_id": optionID, "decision_status": "done",
		}
	}

	// 先幂等落库用户消息，获取权威 userMessageID 再透传给 Agent，确保两侧消息链路可关联追踪。
	streamKey := strings.TrimSpace(req.IdempotencyKey)
	userMessage, err := h.appendChatMessageFull(ctx, userID, sessionID, "user", messageType, content, mediaAssetID, imageURL, voiceURL, "", traceID, streamKey, nil)
	if err != nil {
		return err
	}
	userMessageID, _ := userMessage["message_id"].(string)

	agentMetadata := map[string]any{
		"analysis_id":  strings.TrimSpace(req.AnalysisID),
		"message_type": messageType,
	}
	if decisionMeta != nil {
		agentMetadata["decision"] = decisionMeta
	}

	// 未配置 Agent 地址时，直接进入本地降级回执流。
	if !h.ingress.Configured() {
		return h.fallbackLocalStream(ctx, userID, sessionID, content, userMessageID, streamKey, traceID, write)
	}

	// 调用 mojing_agent /agent/ingress 并实时代理 SSE 流，同时注入 ProjectCard 回调处理流中夹带的 business_event。
	result, err := h.ingress.Stream(ctx, agent.IngressRequest{
		TenantKey:       userID,
		SessionID:       sessionID,
		OriginSessionID: sessionID,
		Message:         content,
		MessageID:       userMessageID,
		Media:           []string{agentImageURL},
		ReportID:        strings.TrimSpace(req.ReportID),
		CapturePhoto:    true,
		PromptSurface:   "app",
		TraceID:         traceID,
		Metadata:        agentMetadata,
		Location:        validatedLocation(req.UserLocation),
		ProjectCard: func(messageCard map[string]any, eventID string) (map[string]any, error) {
			bodyText, _ := messageCard["body"].(string)
			_, _, err := h.appendAgentMessageWithCard(ctx, userID, sessionID, bodyText, eventID, "business_event", "", traceID, messageCard)
			return messageCard, err
		},
	}, write)
	if err != nil {
		// Agent 流请求失败时，降级输出本地兜底响应并持久化，确保用户消息不致“有去无回”。
		h.logger.WarnContext(ctx, "agent ingress stream failed; falling back", "err", err)
		return h.fallbackLocalStream(ctx, userID, sessionID, content, userMessageID, streamKey, traceID, write)
	}

	// 持久化流式收集到的助手文本与卡片列表：
	// - 若无卡片但有文本，也会构造 [result.Card]（即 [nil]）进入循环落库纯文本助手回复；
	// - 若有多张卡片，第 0 张承载完整 AssistantText，后续卡片承载各自 card["body"]，并以 ":reply" / ":reply:{i}" 派生幂等键。
	var assistantMessage map[string]any
	if result != nil {
		cards := result.Cards
		if len(cards) == 0 && (strings.TrimSpace(result.AssistantText) != "" || result.Card != nil) {
			cards = []map[string]any{result.Card}
		}
		for i, messageCard := range cards {
			text := ""
			if i == 0 {
				text = result.AssistantText
			} else if messageCard != nil {
				text, _ = messageCard["body"].(string)
			}
			replyKey := ""
			if streamKey != "" {
				if i == 0 {
					replyKey = streamKey + ":reply"
				} else {
					replyKey = fmt.Sprintf("%s:reply:%d", streamKey, i)
				}
			}
			assistantMessage, err = h.appendChatMessageFull(ctx, userID, sessionID, "assistant", "text", text, "", "", "", "", traceID, replyKey, messageCard)
			if err != nil {
				return err
			}
		}
	}
	assistantID := ""
	if assistantMessage != nil {
		assistantID, _ = assistantMessage["message_id"].(string)
	}
	// 通知同一用户的其他端/重连客户端同步消息。
	h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
		"action": "chat_messages_changed", "session_id": sessionID,
		"user_message_id": userMessageID, "assistant_message_id": assistantID,
		"sync_path": "/api/mojing/messages/sync",
	})
	return nil
}

// fallbackLocalStream 在 mojing_agent 未配置或不可达时，生成并持久化一条本地兜底助手消息（"已收到：" + content），
// 并按 Mojing SSE 格式输出 chunk + done 事件，最后推送 messages.changed。
func (h *Handler) fallbackLocalStream(
	ctx context.Context,
	userID, sessionID, content, userMessageID, streamKey, traceID string,
	write func([]byte) error,
) error {
	assistantContent := "已收到：" + content
	replyKey := ""
	if streamKey != "" {
		replyKey = streamKey + ":reply"
	}
	assistantMessage, err := h.appendChatMessageFull(ctx, userID, sessionID, "assistant", "text", assistantContent, "", "", "", "", traceID, replyKey, nil)
	if err != nil {
		return err
	}
	assistantID, _ := assistantMessage["message_id"].(string)
	payloads := []map[string]any{
		{"type": "chunk", "node": "expert", "data": map[string]any{"text": assistantContent, "source": "fallback"}},
		{"type": "done", "node": nil, "data": map[string]any{
			"user_message_id": userMessageID, "assistant_message_id": assistantID, "trace_id": traceID,
		}},
	}
	for _, p := range payloads {
		raw, err := json.Marshal(p)
		if err != nil {
			return err
		}
		if err := write([]byte("data: " + string(raw) + "\n\n")); err != nil {
			return err
		}
	}
	h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
		"action": "chat_messages_changed", "session_id": sessionID,
		"user_message_id": userMessageID, "assistant_message_id": assistantID,
		"sync_path": "/api/mojing/messages/sync",
	})
	return nil
}

// validatedLocation 校验用户坐标边界（WGS84 经纬度）；当前 mojing-backend 尚未接入 QWeather 逆地理编码，校验后返回 nil 省略坐标。
func validatedLocation(loc *userLocationReq) map[string]any {
	if loc == nil {
		return nil
	}
	if loc.Latitude < -90 || loc.Latitude > 90 || loc.Longitude < -180 || loc.Longitude > 180 {
		return nil
	}
	if strings.ToLower(strings.TrimSpace(loc.CoordinateType)) != "wgs84" {
		return nil
	}
	// QWeather reverse-geocode is not wired in mojing-backend yet; coordinates
	// alone are omitted (HotGo also skips when QWeather is disabled).
	return nil
}

// writeDecisionReplay 在命中 30 秒决策卡片重放窗口时，向 SSE 流直接下发原卡片与带 decision_replay=true 的 done 事件。
func writeDecisionReplay(write func([]byte) error, messageCard map[string]any) error {
	if write == nil {
		return nil
	}
	payload, err := json.Marshal(map[string]any{
		"type": "card", "node": "expert", "data": map[string]any{"card": messageCard},
	})
	if err != nil {
		return err
	}
	if err := write([]byte("data: " + string(payload) + "\n\n")); err != nil {
		return err
	}
	return write([]byte("data: {\"type\":\"done\",\"node\":null,\"data\":{\"current_state\":\"expert\",\"decision_replay\":true}}\n\n"))
}

// decisionError 将决策卡片处理返回的错误映射为准确的 HTTP 状态码（404 CARD_NOT_FOUND 或 400 InvalidParameter）。
func decisionError(err error) error {
	if err == nil {
		return nil
	}
	switch err.Error() {
	case "CARD_NOT_FOUND":
		return httpx.NotFound(err.Error())
	default:
		return httpx.InvalidParameter(err.Error())
	}
}

// confirmSessionDecision 在数据库事务中锁定目标决策卡片并应用用户选择的 optionID：
//   - 排序优先选中仍处于 pending（未选 option 且 decision_status <> 'done'）的卡片，加 FOR UPDATE 行锁防并发连点；
//   - 若 card.ApplySelection 判定为重复点击（Replay）：
//   - 若距上次更新不足 decisionReplayWindow（30s），直接返回 replay=true 回放原卡片；
//   - 否则视为超过窗口后的重新确认，刷新 updated_at 并放行继续走 Agent 推理；
//   - 首次确认时写入 confirmation_idempotency_key 与更新后的 card_json 并提交事务。
func (h *Handler) confirmSessionDecision(ctx context.Context, userID, sessionID, cardID, optionID, idempotencyKey string) (*card.Selection, bool, error) {
	tx, err := h.db.Begin(ctx)
	if err != nil {
		return nil, false, err
	}
	defer tx.Rollback(ctx)

	if err := h.ensureChatSessionOwner(ctx, userID, sessionID); err != nil {
		return nil, false, err
	}
	var (
		messageID string
		cardRaw   []byte
		updatedAt time.Time
	)
	err = tx.QueryRow(ctx, `
		select message_id, card_json, updated_at
		from backend.chat_messages
		where user_id = $1::uuid and session_id = $2 and deleted = false
		  and card_json is not null and card_json->>'card_id' = $3
		order by
		  case when coalesce(card_json->>'selected_option_id', '') = ''
		        and coalesce(card_json->>'decision_status', 'pending') <> 'done'
		       then 0 else 1 end,
		  message_seq desc
		limit 1
		for update
	`, userID, sessionID, cardID).Scan(&messageID, &cardRaw, &updatedAt)
	if err == pgx.ErrNoRows {
		return nil, false, fmt.Errorf("CARD_NOT_FOUND")
	}
	if err != nil {
		return nil, false, err
	}
	var existing map[string]any
	if raw := strings.TrimSpace(string(cardRaw)); raw != "" && raw != "null" {
		if err := json.Unmarshal([]byte(raw), &existing); err != nil {
			return nil, false, fmt.Errorf("CARD_NOT_FOUND")
		}
	}
	result, err := card.ApplySelection(existing, optionID)
	if err != nil {
		return nil, false, err
	}
	replay := result.Replay
	if result.Replay {
		if !updatedAt.IsZero() && time.Since(updatedAt) < decisionReplayWindow {
			if err := tx.Commit(ctx); err != nil {
				return nil, false, err
			}
			return result, true, nil
		}
		replay = false
		if _, err := tx.Exec(ctx, `
			update backend.chat_messages set updated_at = now()
			where message_id = $1 and user_id = $2::uuid and deleted = false
		`, messageID, userID); err != nil {
			return nil, false, err
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, false, err
		}
		return result, false, nil
	}
	if strings.TrimSpace(idempotencyKey) != "" {
		result.Card["confirmation_idempotency_key"] = strings.TrimSpace(idempotencyKey)
	}
	cardJSON, err := card.JSON(result.Card)
	if err != nil {
		return nil, false, err
	}
	if _, err := tx.Exec(ctx, `
		update backend.chat_messages
		set card_json = $1::jsonb, updated_at = now()
		where message_id = $2 and user_id = $3::uuid and deleted = false
	`, string(cardJSON), messageID, userID); err != nil {
		return nil, false, err
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, false, err
	}
	return result, replay, nil
}
