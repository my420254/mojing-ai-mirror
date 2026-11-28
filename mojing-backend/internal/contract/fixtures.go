package contract

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"

	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/card"
)

// 固定确定性的测试夹具用户 UUID 与 Token 映射。
// 与 HotGo 及 mojing-backend 生产实现一致，数据库仅持久化 Access Token 的 SHA-256 十六进制摘要，
// 明文 Token 仅在请求头（Authorization: Bearer <token>）中出现。
const (
	// UserA 为主测试账号 UUID，大部分资源与任务夹具均归属于该用户。
	UserA = "11111111-1111-4111-8111-111111111111"
	// UserB 为隔离对照账号 UUID，用于验证跨用户越权访问返回 404/空列表等隔离逻辑。
	UserB = "22222222-2222-4222-8222-222222222222"
)

// tokens 将契约 Case.Token 使用的简短别名映射为固定不透明 Bearer Token 字符串：
//   - "a": UserA 长期有效的访问令牌；
//   - "b": UserB 长期有效的访问令牌；
//   - "expired": 归属于 UserA 但已过期的访问令牌（expires_at = 2020-01-01）。
var tokens = map[string]string{"a": "contract-token-user-a", "b": "contract-token-user-b", "expired": "contract-token-expired"}

// TokenOf 将 Case.Token 中的夹具别名解析为实际 Bearer Token；若不是预设别名（如 "not-a-token" 或 ""），
// 则原样返回以便测试服务端对未知或空 Token 的鉴权拒绝行为。
func TokenOf(name string) string {
	if t, ok := tokens[name]; ok {
		return t
	}
	return name
}

// hash 计算明文 Token 的 SHA-256 十六进制摘要，用于写入 backend.auth_tokens.access_token_hash。
func hash(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

// SeedUsers 幂等地重置夹具用户 UserA / UserB 及其三条认证令牌（a、b、expired）。
// 几乎所有模块的 Seed 函数都会先调用 SeedUsers 以建立一致的鉴权基线。
func SeedUsers(ctx context.Context, db *pgxpool.Pool) error {
	// 先清理旧令牌再清理用户，避免外键约束冲突。
	if _, err := db.Exec(ctx, `delete from backend.auth_tokens where user_id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.users where id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `insert into backend.users (id, nickname, status) values ($1, 'contract-a', 'active'), ($2, 'contract-b', 'active')`, UserA, UserB); err != nil {
		return err
	}
	rows := []struct {
		id, user, token, expires string
	}{
		{"aaaaaaaa-0000-4000-8000-00000000000a", UserA, tokens["a"], "2099-01-01T00:00:00Z"},
		{"bbbbbbbb-0000-4000-8000-00000000000b", UserB, tokens["b"], "2099-01-01T00:00:00Z"},
		{"eeeeeeee-0000-4000-8000-00000000000e", UserA, tokens["expired"], "2020-01-01T00:00:00Z"},
	}
	for _, r := range rows {
		if _, err := db.Exec(ctx, `
			insert into backend.auth_tokens (id, user_id, client_platform, access_token_hash, access_expires_at)
			values ($1, $2, 'WechatMiniProgram', $3, $4)`, r.id, r.user, hash(r.token), r.expires); err != nil {
			return err
		}
	}
	return nil
}

// taskRow 描述写入 backend.backend_tasks 表的单条任务夹具记录。
type taskRow struct {
	TaskID, User, Domain, Type, Status, Stage  string
	Progress                                   *int
	Title, Summary, ContentID, RenderView, URL string
	FailureCode, FailureMessage, TraceID       string
	Retryable, Deleted                         bool
	Card                                       any
	ChangedAt                                  string
}

func intp(v int) *int { return &v }

// mustCard 校验由 card 包构造的任务/结果卡片结构体，构造失败时直接 panic 暴露夹具定义错误。
func mustCard(c map[string]any, err error) map[string]any {
	if err != nil {
		panic(err)
	}
	return c
}

// taskRows 构造覆盖任务全生命周期与边界条件的 11 条任务夹具：
// 涵盖排队(requested)、进行中(progress)、已完成(含带空白符 detail_url 与无 content_id 两种)、
// 可重试失败(failed+retryable)、不可重试失败、已取消、卡片已隐藏(dismissed)、
// 旧版遗留类型/状态(deep_research/accepted)、软删除(deleted=true)以及归属 UserB 的跨用户任务。
func taskRows() []taskRow {
	return []taskRow{
		{TaskID: "ct-requested", User: UserA, Domain: "skin_analysis", Type: "analyze_skin", Status: "requested",
			Title: "测肤", ChangedAt: "2026-11-01T08:00:00+08:00"},
		{TaskID: "ct-progress", User: UserA, Domain: "deep_research", Type: "deep_report", Status: "progress",
			Stage: "searching_sources", Progress: intp(40), Title: "深度报告", TraceID: "trace-progress",
			Card:      mustCard(card.TaskCard("card-progress", "deep_report", "深度报告", "正在检索资料", "ct-progress", "active", 40, false)),
			ChangedAt: "2026-11-01T08:01:00+08:00"},
		{TaskID: "ct-completed", User: UserA, Domain: "skin_diary", Type: "skin_diary", Status: "completed", Progress: intp(100),
			Title: "肌肤日记", Summary: "本周肤况稳定", ContentID: "content-1", RenderView: "rv-1", URL: " /pages/skin-diary/index?id=content-1 ",
			Card:      mustCard(card.ResultCard("card-completed", "skin_diary", "肌肤日记", "本周肤况稳定", "ct-completed", "result-1", "content-1", "/pages/skin-diary/index?id=content-1")),
			ChangedAt: "2026-11-01T08:02:00+08:00"},
		{TaskID: "ct-completed-empty", User: UserA, Domain: "skin_diary", Type: "skin_diary", Status: "completed",
			Title: "肌肤日记", ChangedAt: "2026-11-01T08:03:00+08:00"},
		{TaskID: "ct-failed", User: UserA, Domain: "deep_research", Type: "deep_report", Status: "failed",
			FailureCode: "UPSTREAM", FailureMessage: "深度报告失败", Retryable: true,
			Card:      mustCard(card.TaskCard("card-failed", "deep_report", "深度报告", "深度报告失败", "ct-failed", "failed", 0, true)),
			ChangedAt: "2026-11-01T08:04:00+08:00"},
		{TaskID: "ct-failed-final", User: UserA, Domain: "skin_analysis", Type: "analyze_skin", Status: "failed",
			FailureCode: "SKIN_ANALYSIS_UNAVAILABLE", FailureMessage: "测肤失败", Retryable: false,
			ChangedAt: "2026-11-01T08:05:00+08:00"},
		{TaskID: "ct-cancelled", User: UserA, Domain: "skinvault", Type: "skincare_cabinet", Status: "cancelled", Retryable: true,
			ChangedAt: "2026-11-01T08:06:00+08:00"},
		{TaskID: "ct-dismissed", User: UserA, Domain: "deep_research", Type: "deep_report", Status: "failed",
			FailureMessage: "深度报告失败", Card: map[string]any{"dismissed": true}, ChangedAt: "2026-11-01T08:07:00+08:00"},
		{TaskID: "ct-legacy-deep", User: UserA, Domain: "deep_research", Type: "deep_research", Status: "accepted",
			ChangedAt: "2026-11-01T08:08:00+08:00"},
		{TaskID: "ct-deleted", User: UserA, Domain: "skin_diary", Type: "skin_diary", Status: "requested", Deleted: true,
			ChangedAt: "2026-11-01T08:09:00+08:00"},
		{TaskID: "ct-other-user", User: UserB, Domain: "skin_diary", Type: "skin_diary", Status: "requested",
			ChangedAt: "2026-11-01T08:10:00+08:00"},
	}
}

// SeedTasks 重置夹具用户、任务表 backend_tasks 以及任务关联聊天卡片。
// 特别地，使用固定规则生成的确定性主键 UUID（c0000000-0000-4000-8000-000000000001..11），
// 确保任何依赖主键或排序的查询在不同运行环境下结果完全一致。
func SeedTasks(ctx context.Context, db *pgxpool.Pool) error {
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	// 同时按 user_id 与 task_id 前缀清理，确保前次测试产生的衍生重试任务（如 ct-failed-retry）一并清除。
	if _, err := db.Exec(ctx, `delete from backend.backend_tasks where user_id in ($1, $2) or task_id like 'ct-%'`, UserA, UserB); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.chat_messages where user_id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	for i, t := range taskRows() {
		var cardJSON *string
		if t.Card != nil {
			b, err := json.Marshal(t.Card)
			if err != nil {
				return err
			}
			s := string(b)
			cardJSON = &s
		}
		_, err := db.Exec(ctx, `
			insert into backend.backend_tasks (id, task_id, user_id, session_id, service_domain, task_type, status, stage,
				progress_percent, status_changed_at, title, result_summary, card_json, content_id, render_view_id,
				detail_url, failure_code, failure_message, retryable, trace_id, created_at, updated_at, deleted)
			values ($1, $2, $3, 'contract-session', $4, $5, $6, nullif($7, ''), $8, $9, nullif($10, ''), nullif($11, ''),
				$12::jsonb, nullif($13, ''), nullif($14, ''), nullif($15, ''), nullif($16, ''), nullif($17, ''), $18,
				nullif($19, ''), $9, $9, $20)`,
			fmt.Sprintf("c0000000-0000-4000-8000-%012d", i+1), t.TaskID, t.User, t.Domain, t.Type, t.Status, t.Stage,
			t.Progress, t.ChangedAt, t.Title, t.Summary, cardJSON, t.ContentID, t.RenderView, t.URL,
			t.FailureCode, t.FailureMessage, t.Retryable, t.TraceID, t.Deleted)
		if err != nil {
			return fmt.Errorf("seed %s: %w", t.TaskID, err)
		}
	}
	// 为 ct-failed 预先植入一条聊天任务卡片消息：用于验证 dismiss 与 cancel 接口会同步清理关联卡片。
	failedCard, _ := json.Marshal(mustCard(card.TaskCard("card-failed", "deep_report", "深度报告", "深度报告失败", "ct-failed", "failed", 0, true)))
	_, err := db.Exec(ctx, `
		insert into backend.chat_messages (id, message_id, session_id, user_id, sender_type, task_id, card_json, created_at, updated_at)
		values ('d0000000-0000-4000-8000-000000000001', 'contract-msg-1', 'contract-session', $1, 'agent', 'ct-failed', $2::jsonb,
			'2026-11-01T08:04:00+08:00', '2026-11-01T08:04:00+08:00')`, UserA, string(failedCard))
	return err
}

// AgentStub 返回模拟 Python Agent 服务（mojing_agent）的 HTTP Handler。
// 覆盖两个核心内部协议端点：
//   - POST /agent/ingress: 返回最小可用 SSE 事件流，满足对话网关连通性测试；
//   - POST /internal/tasks/{id}/{action}: 模拟任务重试（返回 "<id>-retry" / "requested"）与取消（返回 "cancelled"）。
func AgentStub() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /agent/ingress", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = w.Write([]byte("event: ok\ndata: {}\n\n"))
	})
	mux.HandleFunc("POST /internal/tasks/{id}/{action}", func(w http.ResponseWriter, r *http.Request) {
		taskID, action := r.PathValue("id"), r.PathValue("action")
		w.Header().Set("Content-Type", "application/json")
		switch action {
		case "retry":
			_ = json.NewEncoder(w).Encode(map[string]string{"task_id": taskID + "-retry", "status": "requested"})
		case "cancel":
			_ = json.NewEncoder(w).Encode(map[string]string{"task_id": taskID, "status": "cancelled"})
		default:
			http.NotFound(w, r)
		}
	})
	return mux
}
