package behavior

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/httpx"
)

// Service 封装行为埋点批量校验与 PostgreSQL 批量幂等落库核心业务逻辑。
type Service struct {
	pool *pgxpool.Pool    // PostgreSQL 连接池，用于写入 dashboard.app_behavior_events
	now  func() time.Time // 时钟注入函数（默认 time.Now），便于单元测试控制事件发生时间窗口校验
}

// NewService 创建行为埋点服务实例。
func NewService(pool *pgxpool.Pool) *Service {
	return &Service{pool: pool, now: time.Now}
}

// Batch 对客户端上报的一批原始事件 JSON 进行批次级校验、单条解码/校验分流及数据库批量幂等写入：
//  1. 批次级 Fast-Fail：空数组、超过 maxBatchSize（100 条）、X-Trace-Id 非法直接整体报错返回；
//  2. 逐条分流处理：单条体积超 4KB、JSON 解码失败或 Schema/动作参数不合法的条目，归入 rejected 列表（携带 reason 与尽力提取的 event_id），
//     避免“一颗老鼠屎坏了一锅粥”；
//  3. 合法条目通过 insertBatch 一次性管线写入 PostgreSQL，并利用 ON CONFLICT (event_id) DO NOTHING 去重；
//  4. 统计 AcceptedCount（实际新插入行数）与 DuplicateCount（len(valid) - accepted，即并发或客户端重传导致的重复事件数）。
func (s *Service) Batch(ctx context.Context, userID, traceID string, rawEvents []json.RawMessage) (*BatchResult, error) {
	if len(rawEvents) == 0 {
		return nil, httpx.InvalidParameter("BEHAVIOR_EVENT_BATCH_EMPTY")
	}
	if len(rawEvents) > maxBatchSize {
		return nil, httpx.InvalidParameter("BEHAVIOR_EVENT_BATCH_TOO_LARGE")
	}
	traceID = strings.TrimSpace(traceID)
	if !validOptionalPostgresText(traceID, maxIdentifierBytes) {
		return nil, httpx.InvalidParameter("BEHAVIOR_TRACE_ID_INVALID")
	}

	valid := make([]Event, 0, len(rawEvents))
	rejected := make([]Rejected, 0)
	now := s.now()
	for _, rawEvent := range rawEvents {
		// 先检查单条原始 JSON 体积（<= 4 KiB），防止超大单条负载消耗过多解码 CPU；
		// 仅在 <= 8 KiB 时尝试提取 event_id 供前端定位失败条目（safeEventIDFromRaw）。
		if len(rawEvent) > maxEventPayloadBytes {
			rejected = append(rejected, Rejected{EventID: safeEventIDFromRaw(rawEvent), Reason: "event_payload_too_large"})
			continue
		}
		event, decodeErr := decodeEvent(rawEvent)
		if decodeErr != nil {
			rejected = append(rejected, Rejected{EventID: eventIDFromRaw(rawEvent), Reason: "event_payload_invalid"})
			continue
		}
		event = normalizeEvent(event)
		if reason := validateEvent(event, now); reason != "" {
			rejected = append(rejected, Rejected{EventID: event.EventID, Reason: reason})
			continue
		}
		valid = append(valid, event)
	}

	accepted := 0
	if len(valid) > 0 {
		var err error
		accepted, err = s.insertBatch(ctx, userID, traceID, valid)
		if err != nil {
			return nil, err
		}
		// 防御性不变量检查：成功影响行数不可能小于 0 或超过合法输入切片长度
		if accepted < 0 || accepted > len(valid) {
			return nil, httpx.Internal("BEHAVIOR_EVENT_STORE_RESULT_INVALID")
		}
	}
	out := &BatchResult{
		AcceptedCount:  accepted,
		DuplicateCount: len(valid) - accepted,
	}
	if len(rejected) > 0 {
		out.Rejected = rejected
	}
	return out, nil
}

// insertBatch 在单个数据库事务内使用 pgx.Batch 管线批量插入合法行为事件：
// - SQL 语句采用 `on conflict (event_id) do nothing`，以客户端生成的 event_id 作为幂等唯一键；
// - 相比逐条 Exec 减少网络 RTT 次数（N 次 -> 1 次批发送）；
// - 累加每条语句的 tag.RowsAffected()（新插入返回 1，冲突忽略返回 0），精确得出实际新接受数量；
// - 注意：必须显式关闭 results（results.Close()）再 Commit 事务，确保 pgx 连接状态干净释放。
func (s *Service) insertBatch(ctx context.Context, userID, traceID string, events []Event) (int, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(ctx)
	const insertSQL = `
		insert into dashboard.app_behavior_events (
		  id, schema_version, event_id, user_id, mini_session_id, page_view_id,
		  page_id, event_type, trigger_id, source_page_id, occurred_at,
		  device_id, value, app_version, trace_id
		) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb,$14,$15)
		on conflict (event_id) do nothing`
	batch := &pgx.Batch{}
	for _, event := range events {
		valueJSON, err := marshalValue(event.Value)
		if err != nil {
			return 0, err
		}
		batch.Queue(insertSQL, uuid.NewString(), event.SchemaVersion, event.EventID, userID, event.MiniSessionID,
			nullText(event.PageViewID), event.PageID, event.EventType, event.TriggerID,
			nullText(event.SourcePageID), event.OccurredAt, nullText(event.DeviceID),
			valueJSON, event.AppVersion, nullText(traceID))
	}
	results := tx.SendBatch(ctx, batch)
	accepted := 0
	for range events {
		tag, execErr := results.Exec()
		if execErr != nil {
			_ = results.Close()
			return 0, httpx.Internal("BEHAVIOR_EVENT_STORE_FAILED")
		}
		// 新写入行 RowsAffected 为 1；因 event_id 冲突被 DO NOTHING 跳过的行 RowsAffected 为 0
		accepted += int(tag.RowsAffected())
	}
	if err := results.Close(); err != nil {
		return 0, httpx.Internal("BEHAVIOR_EVENT_STORE_FAILED")
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, httpx.Internal("BEHAVIOR_EVENT_STORE_FAILED")
	}
	return accepted, nil
}

// nullText 将空白字符串转为 nil 以便 PostgreSQL 写入 SQL NULL。
func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}
