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

type userLocationReq struct {
	Latitude       float64 `json:"latitude"`
	Longitude      float64 `json:"longitude"`
	CoordinateType string  `json:"coordinate_type"`
}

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
	if content == "" && strings.TrimSpace(body.MediaAssetID) == "" && strings.TrimSpace(body.ImageURL) == "" && (cardID == "" || optionID == "") {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("CHAT_MESSAGE_EMPTY"))
		return
	}
	if err := h.ensureChatSessionOwner(c.Request.Context(), user.UserID, uri.SessionID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}

	// Detach from the global 10s request timeout; Write failures cover disconnect.
	streamCtx, cancel := context.WithTimeout(platform.WithTraceID(context.WithoutCancel(c.Request.Context()), traceID), streamTimeout)
	defer cancel()

	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("X-Accel-Buffering", "no")
	c.Status(200)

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

func shortErr(err error) string {
	if e, ok := err.(*httpx.Error); ok {
		return e.Code
	}
	return "CHAT_STREAM_FAILED"
}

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

	if !h.ingress.Configured() {
		return h.fallbackLocalStream(ctx, userID, sessionID, content, userMessageID, streamKey, traceID, write)
	}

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
		h.logger.WarnContext(ctx, "agent ingress stream failed; falling back", "err", err)
		return h.fallbackLocalStream(ctx, userID, sessionID, content, userMessageID, streamKey, traceID, write)
	}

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
	h.publishMessagesChanged(ctx, userID, sessionID, traceID, map[string]any{
		"action": "chat_messages_changed", "session_id": sessionID,
		"user_message_id": userMessageID, "assistant_message_id": assistantID,
		"sync_path": "/api/mojing/messages/sync",
	})
	return nil
}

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
