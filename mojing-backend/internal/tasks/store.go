// Package tasks 为微信小程序提供 /api/mojing/tasks 系列 REST 接口：
// 涵盖后台长耗时 Agent 任务的分页列表、单条详情、结果读取，以及重试（retry）、取消（cancel）、
// 关闭失败卡片（dismiss）等用户交互动作，并兼管旅程事件上报代理（/api/agent/journey/event）。
//
// 在三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 本包是任务读模型（Read Model）与用户动作桥接层，响应字段与原 HotGo mojing/task 模块保持逐字段兼容。
package tasks

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/card"
	"mojing-backend/internal/platform"
)

// record 对应 backend.backend_tasks 表的单行查询投影结构体。
type record struct {
	TaskID, TaskType, ExternalTaskID, Status, Stage string
	ProgressPercent                                 int
	StatusChangedAt                                 *time.Time
	Title, ResultSummary, CardJSON                  string
	ContentID, RenderViewID, DetailURL              string
	FailureCode, FailureMessage                     string
	Retryable                                       bool
	TraceID                                         string
	CreatedAt, UpdatedAt                            time.Time
}

// projection 定义所有读取任务详情/列表的统一 SELECT 列清单，使用 coalesce 将可空列安全转为零值。
const projection = `
	task_id, task_type, coalesce(external_task_id, ''), status, coalesce(stage, ''),
	coalesce(progress_percent, 0), status_changed_at, coalesce(title, ''), coalesce(result_summary, ''),
	coalesce(card_json::text, ''), coalesce(content_id, ''), coalesce(render_view_id, ''),
	coalesce(detail_url, ''), coalesce(failure_code, ''), coalesce(failure_message, ''),
	retryable, coalesce(trace_id, ''), created_at, updated_at`

// scan 将 pgx.Row 按 projection 列顺序扫描进 record 结构体。
func scan(row pgx.Row) (record, error) {
	var r record
	err := row.Scan(&r.TaskID, &r.TaskType, &r.ExternalTaskID, &r.Status, &r.Stage,
		&r.ProgressPercent, &r.StatusChangedAt, &r.Title, &r.ResultSummary,
		&r.CardJSON, &r.ContentID, &r.RenderViewID,
		&r.DetailURL, &r.FailureCode, &r.FailureMessage,
		&r.Retryable, &r.TraceID, &r.CreatedAt, &r.UpdatedAt)
	return r, err
}

// store 封装任务域对 PostgreSQL 的数据访问方法。
type store struct{ db *pgxpool.Pool }

// listFilter 定义任务分页列表的筛选条件。
type listFilter struct {
	UserID, TaskType, Status string
	Limit, Offset            int
}

func buildTaskTypeWhereClause(rawTaskType string) (string, []any) {
	t := strings.TrimSpace(rawTaskType)
	if t == "" {
		return "", nil
	}
	if t == "deep_report" || t == "deep_research" {
		return ` and task_type in ('deep_report', 'deep_research')`, nil
	}
	if t == "skin_diary" || t == "skin_diary_generation" {
		return ` and task_type in ('skin_diary', 'skin_diary_generation')`, nil
	}
	return ` and task_type = $2`, []any{t}
}

// list 分页查询用户的未软删除任务列表，并返回总条数 total。
// 兼容性说明：当查询参数 task_type 为 "deep_report"/"deep_research" 或 "skin_diary"/"skin_diary_generation" 时，
// 统一按 IN (...) 查询，兼容历史新旧任务类型命名。
func (s store) list(ctx context.Context, f listFilter) ([]record, int, error) {
	where := `user_id = $1 and deleted = false`
	args := []any{f.UserID}
	if clause, extraArgs := buildTaskTypeWhereClause(f.TaskType); clause != "" {
		where += clause
		args = append(args, extraArgs...)
	}
	if st := strings.TrimSpace(f.Status); st != "" {
		args = append(args, st)
		where += ` and status = $` + strconv.Itoa(len(args))
	}
	var total int
	// 先查满足条件的记录总数用于前端分页展示。
	if err := s.db.QueryRow(ctx, `select count(*) from backend.backend_tasks where `+where, args...).Scan(&total); err != nil {
		return nil, 0, err
	}
	args = append(args, f.Limit, f.Offset)
	// 按 updated_at 倒序、id 倒序作为稳定二级排序键，防止同秒更新记录翻页抖动。
	rows, err := s.db.Query(ctx, `select `+projection+` from backend.backend_tasks where `+where+
		` order by updated_at desc, id desc limit $`+strconv.Itoa(len(args)-1)+` offset $`+strconv.Itoa(len(args)), args...)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()
	out := make([]record, 0, f.Limit)
	for rows.Next() {
		r, err := scan(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, err
	}
	if total == 0 && f.Offset == 0 && (f.TaskType == "image_analysis" || f.TaskType == "analyze_skin") && (f.Status == "" || f.Status == "completed") {
		if fallback, ok := s.listCompletedImageAnalysisFallback(ctx, f.UserID, f.Limit); ok && len(fallback) > 0 {
			return fallback, len(fallback), nil
		}
	}
	return out, total, nil
}

// listCompletedImageAnalysisFallback 兜底查询 agent.agent_runtime_tasks 中已成功的测肤记录，
// 避免 image_analysis 未投影至 backend_tasks 时前端准备卡片一直显示未完成。
func (s store) listCompletedImageAnalysisFallback(ctx context.Context, userID string, limit int) ([]record, bool) {
	if limit <= 0 {
		limit = 1
	}
	rows, err := s.db.Query(ctx, `
		select task_id, coalesce(summary, ''), created_at, updated_at
		from agent.agent_runtime_tasks
		where tenant_key = $1
		  and task_type = 'image_analysis'
		  and status = 'succeeded'
		  and deleted = false
		order by updated_at desc, created_at desc
		limit $2`, userID, limit)
	if err != nil {
		return nil, false
	}
	defer rows.Close()
	var out []record
	for rows.Next() {
		var r record
		if err := rows.Scan(&r.TaskID, &r.ResultSummary, &r.CreatedAt, &r.UpdatedAt); err != nil {
			return nil, false
		}
		r.TaskType = "image_analysis"
		r.Status = "completed"
		r.Title = "肌肤检测"
		r.ProgressPercent = 100
		out = append(out, r)
	}
	if rows.Err() != nil {
		return nil, false
	}
	return out, true
}

var errNotFound = errors.New("task not found")

// find 按 (user_id, task_id) 查询单条有效任务记录（确保水平权限隔离，用户只能查自己的任务）。
func (s store) find(ctx context.Context, userID, taskID string) (record, error) {
	r, err := scan(s.db.QueryRow(ctx, `select `+projection+` from backend.backend_tasks
		where user_id = $1 and task_id = $2 and deleted = false`, userID, taskID))
	if errors.Is(err, pgx.ErrNoRows) {
		return record{}, errNotFound
	}
	return r, err
}

// markResultRead 仅在 result_read_at 为 NULL 时记录首次阅读时间。
// 注意刻意不修改 updated_at：任务列表按 updated_at 倒序排列，查看旧任务结果不应导致其顶置到列表最前。
func (s store) markResultRead(ctx context.Context, userID, taskID string) error {
	_, err := s.db.Exec(ctx, `update backend.backend_tasks
		set result_read_at = now()
		where user_id = $1 and task_id = $2 and deleted = false and result_read_at is null`, userID, taskID)
	return err
}

// dismissCard 在同一事务内同时执行两步操作：
//  1. 将 backend_tasks.card_json 设为持久化的关闭标记 '{"dismissed":true}'，防止后续进度刷新或状态重放把卡片再写回来；
//  2. 将聊天历史表 backend.chat_messages 中关联的 task 卡片置为 null，保证历史消息流不再渲染该卡片。
func dismissCard(ctx context.Context, tx pgx.Tx, userID, taskID string) error {
	if _, err := tx.Exec(ctx, `update backend.backend_tasks
		set card_json = '{"dismissed":true}'::jsonb, updated_at = now()
		where task_id = $1 and user_id = $2 and deleted = false`, taskID, userID); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, `update backend.chat_messages
		set card_json = null, updated_at = now()
		where user_id = $2::uuid and deleted = false
		  and card_json->>'card_kind' = 'task'
		  and (coalesce(card_json->'task'->>'task_id', '') = $1 or coalesce(task_id, '') = $1)`, taskID, userID)
	return err
}

// dismiss 开启数据库事务执行 dismissCard。
func (s store) dismiss(ctx context.Context, userID, taskID string) error {
	return platform.InTx(ctx, s.db, func(tx pgx.Tx) error { return dismissCard(ctx, tx, userID, taskID) })
}

// cancel 在单个数据库事务内原子性地将进行中的任务置为 'cancelled' 并关闭其关联卡片。
// 这样可消除原 HotGo 分两次写库时中间失败导致的“任务已取消但聊天卡片仍显示取消按钮”状态分裂。
func (s store) cancel(ctx context.Context, userID, taskID string) error {
	return platform.InTx(ctx, s.db, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, `update backend.backend_tasks
			set status = 'cancelled', retryable = true, status_changed_at = now(), updated_at = now()
			where task_id = $1 and user_id = $2 and status not in ('completed', 'failed', 'cancelled') and deleted = false`,
			taskID, userID); err != nil {
			return err
		}
		return dismissCard(ctx, tx, userID, taskID)
	})
}

// insertRetry 从原任务拷贝上下文并插入一条 status='requested' 的重试跟进任务行（task_id=retryID）。
// 由于 Agent 会根据 idempotency_key 确定性派生 retryID，此处通过 on conflict (task_id) do nothing
// 实现自然幂等，重复重试请求不会产生脏数据或报错。后续详细阶段与结果将由 Kafka status 消费者异步回填。
func (s store) insertRetry(ctx context.Context, userID, originalID, retryID string) error {
	_, err := s.db.Exec(ctx, `insert into backend.backend_tasks
			(id, task_id, user_id, session_id, service_domain, task_type, status, title, retryable, created_at, updated_at, deleted)
		select gen_random_uuid(), $1, user_id, session_id, service_domain, task_type, 'requested', title, true, now(), now(), false
		from backend.backend_tasks where task_id = $2 and user_id = $3 and deleted = false
		on conflict (task_id) do nothing`, retryID, originalID, userID)
	return err
}

func (s store) updateProgress(ctx context.Context, taskID string, p progressProjectionBody) (string, error) {
	var userID string
	err := platform.InTx(ctx, s.db, func(tx pgx.Tx) error {
		var curStatus, curStage, curContentID, curSummary, curFailCode, curFailMsg string
		var curProgress int
		var curRetryable bool
		var curCardRaw []byte
		err := tx.QueryRow(ctx, `select user_id::text, status, coalesce(stage, ''), coalesce(progress_percent, 0),
			coalesce(content_id, ''), coalesce(result_summary, ''), coalesce(failure_code, ''), coalesce(failure_message, ''),
			retryable, coalesce(card_json::text, '')::bytea
			from backend.backend_tasks
			where task_id = $1 and deleted = false
			for update`, taskID).Scan(
			&userID, &curStatus, &curStage, &curProgress,
			&curContentID, &curSummary, &curFailCode, &curFailMsg,
			&curRetryable, &curCardRaw,
		)
		if errors.Is(err, pgx.ErrNoRows) {
			return errNotFound
		}
		if err != nil {
			return err
		}

		inStatus := strings.TrimSpace(p.Status)
		nextStatus := curStatus
		isCurTerminal := curStatus == "completed" || curStatus == "failed" || curStatus == "cancelled"
		if !isCurTerminal && inStatus != "" {
			nextStatus = inStatus
		}
		nextStage := curStage
		if s := strings.TrimSpace(p.Stage); s != "" {
			nextStage = s
		}
		nextProgress := curProgress
		if p.ProgressPercent > nextProgress {
			nextProgress = p.ProgressPercent
		}
		if nextStatus == "completed" {
			nextProgress = 100
		}
		nextContentID := curContentID
		if cid := strings.TrimSpace(p.ContentID); cid != "" {
			nextContentID = cid
		}
		nextSummary := curSummary
		if sum := strings.TrimSpace(p.ResultSummary); sum != "" {
			nextSummary = sum
		}
		nextFailCode := curFailCode
		if fc := strings.TrimSpace(p.FailureCode); fc != "" {
			nextFailCode = fc
		}
		nextFailMsg := curFailMsg
		if fm := strings.TrimSpace(p.FailureMessage); fm != "" {
			nextFailMsg = fm
		}

		var nextCardJSON *string
		if len(curCardRaw) > 0 && !card.Dismissed(string(curCardRaw)) {
			var curCard map[string]any
			if json.Unmarshal(curCardRaw, &curCard) == nil && curCard != nil {
				synced := card.SyncWithTaskState(
					curCard,
					nextStatus,
					nextStage,
					taskID,
					nextContentID,
					nextSummary,
					nextFailMsg,
					nextProgress,
					curRetryable,
				)
				if synced != nil {
					rev := int64(1)
					switch v := curCard["revision"].(type) {
					case float64:
						rev = int64(v) + 1
					case int64:
						rev = v + 1
					case int:
						rev = int64(v) + 1
					}
					synced["revision"] = rev
					b, mErr := json.Marshal(synced)
					if mErr != nil {
						return fmt.Errorf("marshal synced task card: %w", mErr)
					}
					str := string(b)
					nextCardJSON = &str
				}
			}
		}

		_, err = tx.Exec(ctx, `update backend.backend_tasks
			set status = $2,
				stage = nullif($3, ''),
				progress_percent = $4,
				content_id = coalesce(nullif($5, ''), content_id),
				result_summary = coalesce(nullif($6, ''), result_summary),
				failure_code = coalesce(nullif($7, ''), failure_code),
				failure_message = coalesce(nullif($8, ''), failure_message),
				card_json = coalesce(cast($9 as jsonb), card_json),
				status_changed_at = case when status <> $2 then now() else status_changed_at end,
				updated_at = now()
			where task_id = $1 and deleted = false`,
			taskID, nextStatus, nextStage, nextProgress,
			nextContentID, nextSummary, nextFailCode, nextFailMsg,
			nextCardJSON,
		)
		return err
	})
	if err != nil {
		return "", err
	}
	return userID, nil
}
