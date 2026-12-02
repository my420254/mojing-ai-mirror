// 本文件（hardware.go）实现小程序查看硬件魔镜对话历史与时间分段的只读聚合查询层：
// 1. 直接跨 Schema 联合读取 agent.agent_messages、backend.media_assets 与 backend.user_device_bindings；
// 2. 通过 PostgreSQL 窗口函数（hardwareSegmentsCTE）按 (device_id, binding_id) 分区，并以 2 小时（interval '2 hours'）空闲窗口自动切分对话段落（segments）与轮次（turns）；
// 3. 提供基于 Keyset Cursor（游标分页：before / after）的硬件段落列表与段落内消息分页查询，避免深分页性能衰减；
// 4. 在 listAgentHardwareSessions 与 agentHardwareMessages 中为 sessions.go 和 messages.go 提供 type=1 / main:{device_id} 硬件会话分支支持。
package chat

import (
	"context"
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// hardwareHistoryVisibleSessionsSQL lists Agent hardware session_ids the user may open.
// 返回当前用户有权限查看的所有硬件主对话 session_id（格式 "main:<device_id>"）：
// 由三部分并集组成：当前活跃绑定的设备、用户作为 owner 的消息所在会话、用户作为 owner 的图片资产所在会话。
const hardwareHistoryVisibleSessionsSQL = `
		select 'main:' || b.device_id::text as session_id
		from backend.user_device_bindings b
		where b.user_id::text = $1
		  and b.status = 'active'
		  and b.deleted = false
		union
		select m.session_id
		from agent.agent_messages m
		where m.owner_user_id::text = $1
		  and m.deleted = false
		  and m.role in ('user', 'assistant')
		  and coalesce(m.visible_to_user, true) = true
		  and m.session_id like 'main:%'
		union
		select a.session_id
		from backend.media_assets a
		where coalesce(a.owner_user_id, a.user_id)::text = $1
		  and a.deleted = false
		  and a.media_type = 'image'
		  and nullif(a.media_url, '') is not null
		  and a.session_id like 'main:%'
	`

// hardwareSegmentsCTE 是基于 PostgreSQL 多级 CTE + 窗口函数的硬件对话时间分段引擎：
//   - events: 将文本/语音消息（event_kind=0）与拍照图片（event_kind=1）统一投影为标准化事件流；
//   - activity: 使用 lag(created_at) 按 (device_id=split_part(session_id, ':', 2), binding_id) 计算上一条事件时间；
//   - numbered: 使用累积窗口 sum(...) 切分段落与轮次：
//   - 若距离上一条事件 >= 2 小时（或首条事件），segment_number + 1（开启新的独立硬件对话段）；
//   - 若遇到用户非图片发言，turn_number + 1（划分对话轮次）；
//   - identified: 用 first_value(...) 稳定选出每段的首个非图片用户发言（优先）作为 segment_id，每轮首条事件作为 turn_id；
//   - labelled: 倒序窗口标注出整段中最新的轮次 latest_turn_id（便于小程序首屏折叠历史轮次、直接突出当前最新轮）；
//   - segments: 按段聚合起止时间、总消息数、轮次数、最后一条助手摘要 preview，以及剔除 latest_turn_id 后的前序统计（previous_*）。
func hardwareSegmentsCTE(sessionParam string) string {
	msgSessionFilter := "and m.session_id like 'main:%'"
	mediaSessionFilter := "and a.session_id like 'main:%'"
	if sessionParam != "" {
		msgSessionFilter = "and m.session_id = " + sessionParam
		mediaSessionFilter = "and a.session_id = " + sessionParam
	}
	return `
with events as (
    select 'agent-message:' || m.message_id as message_id,
           m.session_id, coalesce(m.binding_id::text, '') as binding_id,
           m.role as sender_type,
           case when m.message_type in ('user_message', 'assistant_reply') then 'text'
                else m.message_type end as message_type,
           coalesce(m.text_content, '') as content, '' as image_url,
           m.created_at, 0 as event_kind, m.seq as internal_seq
    from agent.agent_messages m
    join agent.agent_sessions s on s.session_id = m.session_id and s.deleted = false
    where m.owner_user_id::text = $1 and m.deleted = false
      ` + msgSessionFilter + ` and m.role in ('user', 'assistant')
      and coalesce(m.message_type, 'text') in ('text', 'voice', 'user_message', 'assistant_reply')
      and coalesce(m.visible_to_user, true) = true
      and nullif(btrim(coalesce(m.text_content, '')), '') is not null
    union all
    select 'agent-media:' || coalesce(a.media_id, a.id::text), a.session_id,
           coalesce(a.binding_id::text, ''), 'user', 'image', '', a.media_url,
           a.created_at, 1, 0::bigint
    from backend.media_assets a
    join agent.agent_sessions s on s.session_id = a.session_id and s.deleted = false
    where coalesce(a.owner_user_id, a.user_id)::text = $1 and a.deleted = false
      ` + mediaSessionFilter + ` and a.media_type = 'image'
      and nullif(a.media_url, '') is not null
), activity as (
    select events.*, lag(created_at) over (
        partition by split_part(session_id, ':', 2), binding_id
        order by created_at, event_kind, internal_seq, message_id
    ) as previous_at
    from events
), numbered as (
    select activity.*,
        sum(case when previous_at is null or created_at - previous_at >= interval '2 hours'
                 then 1 else 0 end) over w as segment_number,
        sum(case when sender_type = 'user' and message_type <> 'image'
                 then 1 else 0 end) over w as turn_number
    from activity
    window w as (partition by split_part(session_id, ':', 2), binding_id
        order by created_at, event_kind, internal_seq, message_id rows unbounded preceding)
), identified as (
    select numbered.*,
        first_value(message_id) over (
            partition by split_part(session_id, ':', 2), binding_id, segment_number
            order by case when sender_type = 'user' and message_type <> 'image' then 0
                          when sender_type = 'assistant' then 1 else 2 end,
                     created_at, event_kind, internal_seq, message_id
        ) as segment_id,
        first_value(session_id) over (
            partition by split_part(session_id, ':', 2), binding_id, segment_number
            order by case when sender_type = 'user' and message_type <> 'image' then 0
                          when sender_type = 'assistant' then 1 else 2 end,
                     created_at, event_kind, internal_seq, message_id
        ) as segment_session_id,
        first_value(message_id) over (
            partition by split_part(session_id, ':', 2), binding_id, segment_number, turn_number
            order by created_at, event_kind, internal_seq, message_id
        ) as turn_id
    from numbered
), labelled as (
    select identified.*, first_value(turn_id) over (
        partition by segment_id
        order by created_at desc, event_kind desc, internal_seq desc, message_id desc
    ) as latest_turn_id
    from identified
), segments as (
    select segment_id, segment_session_id as session_id, binding_id, latest_turn_id,
        min(created_at) as started_at, max(created_at) as ended_at,
        count(*) as message_count,
        count(*) filter (where sender_type = 'user' and message_type <> 'image') as round_count,
        coalesce((array_agg(content order by created_at desc, event_kind desc, internal_seq desc, message_id desc)
            filter (where sender_type = 'assistant'))[1], '') as preview,
        count(*) filter (where turn_id <> latest_turn_id) as previous_message_count,
        count(*) filter (where turn_id <> latest_turn_id and sender_type = 'user' and message_type <> 'image') as previous_round_count,
        max(created_at) filter (where turn_id <> latest_turn_id) as previous_ended_at,
        coalesce((array_agg(content order by created_at desc, event_kind desc, internal_seq desc, message_id desc)
            filter (where turn_id <> latest_turn_id and sender_type = 'assistant'))[1], '') as previous_preview
    from labelled
    group by segment_id, segment_session_id, binding_id, latest_turn_id
)
`
}

// hardwareSegmentsQuery 绑定硬件对话分段列表的游标分页参数。
type hardwareSegmentsQuery struct {
	// Before 上一页末尾返回的 segment_id 游标，用于向更早时间翻页。
	Before string `form:"before"`
	// PageSize 每页条数（默认 20，最大 100）。
	PageSize int `form:"page_size"`
	// CurrentSessionID 可选传入当前正在展示的硬件 session_id，接口会顺带返回其最新一轮（current_turn）消息。
	CurrentSessionID string `form:"current_session_id"`
}

// segmentMessagesQuery 绑定单个硬件段落内部消息列表的游标分页参数。
type segmentMessagesQuery struct {
	// After 游标 message_id，向后拉取更晚到达的消息。
	After string `form:"after"`
	// PageSize 每页消息条数（默认 20，最大 100）。
	PageSize int `form:"page_size"`
	// ExcludeTurnID 可选排除某轮（通常排除已单独展示的 latest_turn_id，仅展开历史轮次）。
	ExcludeTurnID string `form:"exclude_turn_id"`
}

// hardwareHistoryPageSize 将硬件历史分页大小钳位到 [1, 100]，非正数默认为 20。
func hardwareHistoryPageSize(size int) int {
	if size <= 0 {
		return 20
	}
	if size > 100 {
		return 100
	}
	return size
}

// listHardwareSegments 处理 GET /api/mojing/chat/hardware-segments。
func (h *Handler) listHardwareSegments(c *gin.Context) {
	var q hardwareSegmentsQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	out, err := h.listHardwareSegmentsForUser(c.Request.Context(), auth.Current(c).UserID, q)
	httpx.AppJSON(c, out, err)
}

// listHardwareSegmentsForUser 使用 (started_at, segment_id) 复合元组游标与 size+1 多查一条技巧查询硬件对话分段，
// 并依据服务端当前时间计算每一段是否已空闲超过 2 小时（idle = now.Sub(endedAt) >= 2*time.Hour）。
func (h *Handler) listHardwareSegmentsForUser(ctx context.Context, userID string, q hardwareSegmentsQuery) (gin.H, error) {
	size := hardwareHistoryPageSize(q.PageSize)
	// 多查 1 条（limit size+1）用于精确判断 has_more，无需额外 count(*) 全表扫描。
	rows, err := h.db.Query(ctx, hardwareSegmentsCTE("")+`
        select segment_id, session_id, started_at, ended_at, round_count, message_count, preview,
               latest_turn_id, previous_round_count, previous_message_count, previous_ended_at, previous_preview
        from segments
        where ($2 = '' or (started_at, segment_id) < (
            select started_at, segment_id from segments where segment_id = $2
        ))
        order by started_at desc, segment_id desc limit $3
    `, userID, q.Before, size+1)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := make([]map[string]any, 0)
	now := time.Now().UTC()
	for rows.Next() {
		var (
			segmentID, sessionID, preview, latestTurnID, previousPreview string
			startedAt, endedAt                                           time.Time
			previousEndedAt                                              *time.Time
			roundCount, messageCount, prevRound, prevMsg                 int
		)
		if err := rows.Scan(&segmentID, &sessionID, &startedAt, &endedAt, &roundCount, &messageCount, &preview,
			&latestTurnID, &prevRound, &prevMsg, &previousEndedAt, &previousPreview); err != nil {
			return nil, err
		}
		list = append(list, map[string]any{
			"segment_id": segmentID, "session_id": sessionID,
			"started_at": isoTime(startedAt), "ended_at": isoTime(endedAt),
			"round_count": roundCount, "message_count": messageCount,
			"preview": preview, "latest_turn_id": latestTurnID,
			"idle":                   now.Sub(endedAt) >= 2*time.Hour,
			"previous_round_count":   prevRound,
			"previous_message_count": prevMsg,
			"previous_ended_at":      isoTimePtr(previousEndedAt),
			"previous_preview":       previousPreview,
		})
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	more := len(list) > size
	if more {
		list = list[:size]
	}
	cursor := ""
	if more && len(list) > 0 {
		cursor, _ = list[len(list)-1]["segment_id"].(string)
	}
	current := []map[string]any{}
	// 若客户端传了 current_session_id，顺带拉取该会话最近一轮（turn_id）的完整消息流用于首屏即时渲染。
	if sessionID := strings.TrimSpace(q.CurrentSessionID); sessionID != "" {
		turnRows, queryErr := h.db.Query(ctx, hardwareSegmentsCTE("$2")+`
            select message_id, session_id, segment_id, turn_id, sender_type, message_type, content, image_url, created_at
            from labelled where session_id = $2 and turn_id = (
                select turn_id from labelled where session_id = $2
                order by created_at desc, event_kind desc, internal_seq desc, message_id desc limit 1
            ) order by created_at, event_kind, internal_seq, message_id
        `, userID, sessionID)
		if queryErr != nil {
			return nil, queryErr
		}
		defer turnRows.Close()
		for turnRows.Next() {
			msg, scanErr := scanHardwareMessage(turnRows)
			if scanErr != nil {
				return nil, scanErr
			}
			current = append(current, msg)
		}
		if err := turnRows.Err(); err != nil {
			return nil, err
		}
	}
	return gin.H{
		"segments": list, "has_more": more, "next_cursor": cursor,
		"server_now": now.Format(time.RFC3339Nano), "current_turn": current,
	}, nil
}

// hardwareSegmentMessages 处理 GET /api/mojing/chat/sessions/:session_id/hardware-segments/:segment_id/messages。
func (h *Handler) hardwareSegmentMessages(c *gin.Context) {
	var uri segmentURI
	var q segmentMessagesQuery
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	out, err := h.hardwareSegmentMessagesForUser(c.Request.Context(), auth.Current(c).UserID, uri.SessionID, uri.SegmentID, q)
	httpx.AppJSON(c, out, err)
}

// hardwareSegmentMessagesForUser 校验指定分段归属后，按四元组 (created_at, event_kind, internal_seq, message_id) 游标正序分页返回段落内消息，
// 并批量调用 h.stable.Rewrite 重写拍照图片访问 URL。
func (h *Handler) hardwareSegmentMessagesForUser(ctx context.Context, userID, sessionID, segmentID string, q segmentMessagesQuery) (gin.H, error) {
	size := hardwareHistoryPageSize(q.PageSize)
	var found bool
	if err := h.db.QueryRow(ctx, hardwareSegmentsCTE("$3")+`
        select exists(select 1 from segments where segment_id = $2 and session_id = $3)
    `, userID, segmentID, sessionID).Scan(&found); err != nil {
		return nil, err
	}
	if !found {
		return nil, httpx.NotFound("HARDWARE_SEGMENT_NOT_FOUND")
	}
	rows, err := h.db.Query(ctx, hardwareSegmentsCTE("")+`
        select message_id, session_id, segment_id, turn_id, sender_type, message_type, content, image_url, created_at
        from labelled
        where segment_id = $2 and exists (select 1 from segments where segment_id = $2 and session_id = $3)
          and ($5 = '' or turn_id <> $5)
          and ($4 = '' or (created_at, event_kind, internal_seq, message_id) > (
              select created_at, event_kind, internal_seq, message_id from labelled
              where segment_id = $2 and message_id = $4
          ))
        order by created_at, event_kind, internal_seq, message_id limit $6
    `, userID, segmentID, sessionID, q.After, q.ExcludeTurnID, size+1)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	messages := make([]map[string]any, 0)
	for rows.Next() {
		msg, scanErr := scanHardwareMessage(rows)
		if scanErr != nil {
			return nil, scanErr
		}
		messages = append(messages, msg)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	more := len(messages) > size
	if more {
		messages = messages[:size]
	}
	cursor := ""
	if more && len(messages) > 0 {
		cursor, _ = messages[len(messages)-1]["message_id"].(string)
	}
	// 收集本页非空 image_url 并一次性批量重写为稳定链接（避免 N+1 查询）。
	urls := make([]string, 0, len(messages))
	for _, m := range messages {
		if u, _ := m["image_url"].(string); u != "" {
			urls = append(urls, u)
		}
	}
	if len(urls) > 0 && h.stable != nil {
		h.stable.Rewrite(ctx, userID, urls)
		i := 0
		for _, m := range messages {
			if u, _ := m["image_url"].(string); u != "" {
				m["image_url"] = urls[i]
				i++
			}
		}
	}
	return gin.H{"messages": messages, "has_more": more, "next_cursor": cursor}, nil
}

// scannable 抽象 pgx.Row / pgx.Rows 扫描接口。
type scannable interface {
	Scan(dest ...any) error
}

// scanHardwareMessage 将硬件窗口视图单行结果扫描为标准消息字典。
func scanHardwareMessage(row scannable) (map[string]any, error) {
	var (
		messageID, sessionID, segmentID, turnID string
		sender, msgType, content, imageURL      string
		createdAt                               time.Time
	)
	if err := row.Scan(&messageID, &sessionID, &segmentID, &turnID, &sender, &msgType, &content, &imageURL, &createdAt); err != nil {
		return nil, err
	}
	return map[string]any{
		"message_id": messageID, "session_id": sessionID, "segment_id": segmentID, "turn_id": turnID,
		"sender_type": sender, "message_type": msgType,
		"content": strings.TrimSpace(content), "image_url": imageURL, "created_at": isoTime(createdAt),
	}, nil
}

// listAgentHardwareSessions 为 listSessions(type=1) 提供硬件主会话列表，
// 左连接 backend.devices 获取设备名称，并通过 LATERAL 子查询高效地只取每个硬件会话最近一条可见事件（文本或图片）作为摘要。
func (h *Handler) listAgentHardwareSessions(ctx context.Context, userID string, pageNo, pageSize, offset int) (gin.H, error) {
	var total int
	if err := h.db.QueryRow(ctx, `
		select count(1)
		from (`+hardwareHistoryVisibleSessionsSQL+`) v
		join agent.agent_sessions s
		  on s.session_id = v.session_id
		 and s.deleted = false
	`, userID).Scan(&total); err != nil {
		return nil, err
	}
	// substr(s.session_id, 6) 去掉 "main:" 前缀提取 device_id。
	rows, err := h.db.Query(ctx, `
		select s.session_id,
		       substr(s.session_id, 6) as device_id,
		       coalesce(nullif(d.display_name, ''), nullif(d.device_code, ''), '魔镜精灵') as title,
		       s.created_at,
		       coalesce(last_event.created_at, s.updated_at, s.created_at) as updated_at,
		       coalesce(last_event.message_type, '') as last_message_type,
		       coalesce(last_event.content, '') as last_message_content,
		       last_event.created_at as last_message_send_time
		from (`+hardwareHistoryVisibleSessionsSQL+`) v
		join agent.agent_sessions s
		  on s.session_id = v.session_id
		 and s.deleted = false
		left join backend.devices d
		  on d.id::text = substr(s.session_id, 6)
		 and d.deleted = false
		left join lateral (
		  select event.message_type, event.content, event.created_at
		  from (
		    select m.message_type,
		           coalesce(m.text_content, '') as content,
		           m.created_at
		    from agent.agent_messages m
		    where m.session_id = s.session_id
		      and m.owner_user_id::text = $1
		      and m.role in ('user', 'assistant')
		      and coalesce(m.visible_to_user, true) = true
		      and m.deleted = false
		    union all
		    select 'image' as message_type, '[图片]' as content, a.created_at
		    from backend.media_assets a
		    where a.session_id = s.session_id
		      and coalesce(a.owner_user_id, a.user_id)::text = $1
		      and a.media_type = 'image'
		      and nullif(a.media_url, '') is not null
		      and a.deleted = false
		  ) event
		  order by event.created_at desc
		  limit 1
		) last_event on true
		order by coalesce(last_event.created_at, s.updated_at, s.created_at) desc
		limit $2 offset $3
	`, userID, pageSize, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := make([]map[string]any, 0)
	for rows.Next() {
		var (
			sessionID, deviceID, title, lastType, lastContent string
			createdAt, updatedAt                              time.Time
			lastSend                                          *time.Time
		)
		if err := rows.Scan(&sessionID, &deviceID, &title, &createdAt, &updatedAt, &lastType, &lastContent, &lastSend); err != nil {
			return nil, err
		}
		item := map[string]any{
			"session_id": sessionID, "sessionId": sessionID, "title": title,
			"session_type": "hardware_dialogue", "type": 1, "status": 0,
			"device_id": deviceID, "deviceId": deviceID,
			"created_at": isoTime(createdAt), "createTime": isoTime(createdAt),
			"updated_at": isoTime(updatedAt), "updateTime": isoTime(updatedAt),
		}
		if lastSend != nil {
			item["lastMessage"] = map[string]any{
				"content": lastContent, "messageType": lastType, "sendTime": isoTimePtr(lastSend),
			}
			item["last_message"] = item["lastMessage"]
		}
		list = append(list, item)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return gin.H{"list": list, "total": total, "pageNo": pageNo, "pageSize": pageSize}, nil
}

// agentHardwareMessages 为 chatMessages 提供硬件会话（main:{device_id}）的消息查询与增量同步分支：
// 1. 先检查 sessionID 是否属于该用户的可见硬件会话，不属于则返回 found=false 交回 App 表逻辑；
// 2. 用 row_number() 为文本消息和图片资产生成稳定连续序号 message_seq；
// 3. 过滤 message_seq > afterSeq，倒序取 limit 条后通过 reverseMessages 反转为时间正序返回。
func (h *Handler) agentHardwareMessages(ctx context.Context, userID, sessionID string, afterSeq int64, limit int) ([]map[string]any, bool, error) {
	var owned bool
	err := h.db.QueryRow(ctx, `
		select exists(
		  select 1
		  from agent.agent_sessions s
		  where s.session_id = $2
		    and s.deleted = false
		    and exists (
		      select 1
		      from (`+hardwareHistoryVisibleSessionsSQL+`) v
		      where v.session_id = s.session_id
		    )
		)
	`, userID, sessionID).Scan(&owned)
	if err != nil {
		return nil, false, err
	}
	if !owned {
		return nil, false, nil
	}
	query := `
		with events as (
		  select 'agent-message:' || m.message_id as message_id,
		         m.role as sender_type,
		         case when m.message_type = 'user_message' then 'text'
		              when m.message_type = 'assistant_reply' then 'text'
		              else m.message_type end as message_type,
		         coalesce(m.text_content, '') as content,
		         '' as image_url,
		         m.created_at,
		         0 as event_kind,
		         m.seq as internal_seq
		  from agent.agent_messages m
		  where m.session_id = $1
		    and m.owner_user_id::text = $3
		    and m.role in ('user', 'assistant')
		    and nullif(btrim(coalesce(m.text_content, '')), '') is not null
		    and coalesce(m.visible_to_user, true) = true
		    and m.deleted = false
		  union all
		  select 'agent-media:' || coalesce(a.media_id, a.id::text) as message_id,
		         'user' as sender_type,
		         'image' as message_type,
		         '' as content,
		         a.media_url as image_url,
		         a.created_at,
		         1 as event_kind,
		         0::bigint as internal_seq
		  from backend.media_assets a
		  where a.session_id = $1
		    and coalesce(a.owner_user_id, a.user_id)::text = $3
		    and a.media_type = 'image'
		    and nullif(a.media_url, '') is not null
		    and a.deleted = false
		), numbered as (
		  select events.*,
		         row_number() over (
		           order by created_at, event_kind, internal_seq, message_id
		         ) as message_seq
		  from events
		)
		select message_id, sender_type, message_type, content, image_url, created_at, message_seq
		from numbered
		where message_seq > $2
		order by message_seq desc`
	args := []any{sessionID, afterSeq, userID}
	if limit > 0 {
		query += ` limit $4`
		args = append(args, limit)
	}
	rows, err := h.db.Query(ctx, query, args...)
	if err != nil {
		return nil, true, err
	}
	defer rows.Close()
	messages := make([]map[string]any, 0)
	for rows.Next() {
		var (
			messageID, sender, msgType, content, imageURL string
			createdAt                                     time.Time
			seq                                           int64
		)
		if err := rows.Scan(&messageID, &sender, &msgType, &content, &imageURL, &createdAt, &seq); err != nil {
			return nil, true, err
		}
		messages = append(messages, map[string]any{
			"message_id": messageID, "session_id": sessionID, "message_seq": seq,
			"user_id": userID, "sender_type": sender, "message_type": msgType,
			"content": content, "image_url": imageURL, "created_at": isoTime(createdAt),
		})
	}
	if err := rows.Err(); err != nil {
		return nil, true, err
	}
	return reverseMessages(messages), true, nil
}
