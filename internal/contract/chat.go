package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

const contractChatSession = "contract-chat-1"

var chatCreated = []string{"session_id", "created_at", "trace_id"}

// Chat covers session list/create/delete and message history. Send is left
// out: it streams SSE from the agent.
var Chat = Module{
	Name: "chat",
	Seed: SeedChat,
	Cases: []Case{
		{Name: "list without token", Method: "GET", Path: "/api/mojing/chat/sessions"},
		{Name: "list expired token", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "expired"},
		{Name: "list", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "a"},
		{Name: "list other user", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "b"},
		{Name: "messages", Method: "GET", Path: "/api/mojing/chat/sessions/" + contractChatSession + "/messages", Token: "a"},
		{Name: "messages missing", Method: "GET", Path: "/api/mojing/chat/sessions/no-such-session/messages", Token: "a"},
		{Name: "sync missing session", Method: "POST", Path: "/api/mojing/messages/sync", Token: "a", Body: `{}`},
		{Name: "sync", Method: "POST", Path: "/api/mojing/messages/sync", Token: "a",
			Body: `{"session_id":"` + contractChatSession + `"}`},
		{Name: "delete missing", Method: "DELETE", Path: "/api/mojing/chat/sessions/no-such-session", Token: "a"},
		{Name: "delete", Method: "DELETE", Path: "/api/mojing/chat/sessions/" + contractChatSession, Token: "a"},
		{Name: "messages after delete", Method: "GET", Path: "/api/mojing/chat/sessions/" + contractChatSession + "/messages", Token: "a"},
		{Name: "list after delete", Method: "GET", Path: "/api/mojing/chat/sessions", Token: "a"},
		{Name: "create", Method: "POST", Path: "/api/mojing/chat/sessions", Token: "a", Body: `{"title":"新会话"}`, Ignore: chatCreated},
		{Name: "create unbound device", Method: "POST", Path: "/api/mojing/chat/sessions", Token: "a",
			Body: `{"device_id":"` + missingDevice + `"}`},
	},
}

// SeedChat resets fixture users and one app chat session with a single message.
func SeedChat(ctx context.Context, db *pgxpool.Pool) error {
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
