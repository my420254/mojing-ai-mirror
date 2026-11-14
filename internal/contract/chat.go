package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

// contractChatSession 是预置给 UserA 的确定性会话 ID，供消息列表、增量同步与删除用例串联测试。
const contractChatSession = "contract-chat-1"

// chatCreated 列出了新建会话接口响应中每次随机生成的易变字段（新会话 ID、创建时间及链路追踪 ID）。
var chatCreated = []string{"session_id", "created_at", "trace_id"}

// Chat 定义对话会话与历史消息域（/api/mojing/chat/* 及 /api/mojing/messages/sync）的黄金契约模块。
// 覆盖会话列表（鉴权与跨用户隔离）、会话历史消息读取、消息同步、软删除及删除后二次访问 404/空列表校验，
// 以及创建新会话、绑定未授权设备拦截。
// 说明：流式发消息接口（SSE send）因依赖 Agent 流式事件推送与实时生成内容，未纳入本静态 JSON 契约集。
var Chat = Module{
	Name: "chat",
	Seed: SeedChat,
	Cases: []Case{
		// 1. 会话列表鉴权与多租户隔离验证
		{Name: "list without token", Method: "GET", Path: "/api/mojing/chat/sessions"},
		{Name: "list expired token", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "expired"},
		{Name: "list", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "a"},
		{Name: "list other user", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "b"},

		// 2. 消息历史查询与增量同步校验
		{Name: "messages", Method: "GET", Path: "/api/mojing/chat/sessions/" + contractChatSession + "/messages", Token: "a"},
		{Name: "messages missing", Method: "GET", Path: "/api/mojing/chat/sessions/no-such-session/messages", Token: "a"},
		{Name: "sync missing session", Method: "POST", Path: "/api/mojing/messages/sync", Token: "a", Body: `{}`},
		{Name: "sync", Method: "POST", Path: "/api/mojing/messages/sync", Token: "a",
			Body: `{"session_id":"` + contractChatSession + `"}`},

		// 3. 删除会话状态变更及其对后续消息读取与列表查询的可见性影响
		{Name: "delete missing", Method: "DELETE", Path: "/api/mojing/chat/sessions/no-such-session", Token: "a"},
		{Name: "delete", Method: "DELETE", Path: "/api/mojing/chat/sessions/" + contractChatSession, Token: "a"},
		{Name: "messages after delete", Method: "GET", Path: "/api/mojing/chat/sessions/" + contractChatSession + "/messages", Token: "a"},
		{Name: "list after delete", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "a"},

		// 4. 新建会话：成功创建（忽略随机 ID/时间）与携带未绑定设备 ID 被拒绝
		{Name: "create", Method: "POST", Path: "/api/mojing/chat/sessions", Token: "a", Body: `{"title":"新会话"}`, Ignore: chatCreated},
		{Name: "create unbound device", Method: "POST", Path: "/api/mojing/chat/sessions", Token: "a",
			Body: `{"device_id":"` + missingDevice + `"}`},
	},
}

// SeedChat 重置夹具用户，并为 UserA 植入一条包含 1 条用户文本消息的 app_chat 活跃会话（contract-chat-1）。
func SeedChat(ctx context.Context, db *pgxpool.Pool) error {
	// 先删除子表 chat_messages，再删除父表 chat_sessions，防止外键/引用冲突并清理上轮 create 创建的会话。
	if _, err := db.Exec(ctx, `delete from backend.chat_messages where user_id in ($1, $2) or session_id = $3`, UserA, UserB, contractChatSession); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.chat_sessions where user_id in ($1, $2) or session_id = $3`, UserA, UserB, contractChatSession); err != nil {
		return err
	}
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `
		insert into backend.chat_sessions
		  (id, session_id, user_id, session_type, title, status, created_at, updated_at, last_message_id, last_message_at)
		values ('c1000000-0000-4000-8000-000000000001', $1, $2, 'app_chat', '合同会话', 'active',
		        '2026-11-01T00:00:00Z', '2026-11-01T00:05:00Z', 'contract-chat-msg-1', '2026-11-01T00:05:00Z')`,
		contractChatSession, UserA); err != nil {
		return err
	}
	_, err := db.Exec(ctx, `
		insert into backend.chat_messages
		  (id, message_id, session_id, message_seq, user_id, sender_type, message_type, content, created_at, updated_at)
		values ('c2000000-0000-4000-8000-000000000001', 'contract-chat-msg-1', $1, 1, $2, 'user', 'text', '你好',
		        '2026-11-01T00:05:00Z', '2026-11-01T00:05:00Z')`, contractChatSession, UserA)
	return err
}
