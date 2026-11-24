// 本文件（account_wipe.go）实现账号注销一键隐私清零（G-SEC-03）：
//   - 服务端纯管理流程（0 大模型调用、0 Token）；
//   - 同步联动 mojing_agent `/internal/agent/privacy/wipe` 销毁向量库、记忆/百科、本地上传单据与 Agent 侧 Redis；
//   - 在删除数据库媒体记录前查询该用户全部 TOS object_key 并调用 tosStore.Delete 销毁云端人脸/单据原图；
//   - 在 PostgreSQL 单事务内解绑该用户名下全部硬件设备、吊销令牌，并级联删除媒体引用、护肤柜、测肤/报告/日记、聊天记录及用户身份；
//   - 严格按命名空间与段边界清除 Go 侧 Redis 缓存键（遇到存储异常如实向上返回错误，绝不静默假装成功）。
package auth

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"mojing-backend/internal/httpx"
)

func (a *Authenticator) cancelAccount(c *gin.Context) {
	if a.pool == nil {
		httpx.AppJSON(c, nil, httpx.Unavailable("AUTH_STORE_UNAVAILABLE"))
		return
	}
	user := Current(c)
	userID := strings.TrimSpace(user.UserID)
	if _, err := uuid.Parse(userID); err != nil {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("AUTH_TOKEN_INVALID"))
		return
	}

	ctx, cancel := context.WithTimeout(c.Request.Context(), 5*time.Second)
	defer cancel()

	// 1) 联动 mojing_agent 同步清理个人向量分块、记忆/百科文档、上传医疗单据与 Agent 侧 Redis 缓存。
	if a.agentWiper != nil {
		if err := a.agentWiper.WipeUserPrivacy(ctx, userID); err != nil {
			httpx.AppJSON(c, nil, httpx.Unavailable("ACCOUNT_PRIVACY_WIPE_AGENT_FAILED"))
			return
		}
	}

	// 2) 收集待失效的访问令牌哈希、活跃绑定设备 ID 与 TOS 对象键（必须在删除 media_assets 之前提取）。
	tokenHashes, boundDeviceIDs, objectKeys, err := a.collectUserSessionArtifacts(ctx, userID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}

	// 3) 若配置了对象存储客户端，先销毁云端人脸自拍/上传单据物理对象。
	deletedTOSKeys := 0
	if a.tosStore != nil {
		tosActive := true
		if checker, ok := a.tosStore.(interface{ Configured() bool }); ok {
			tosActive = checker.Configured()
		}
		if tosActive {
			for _, objKey := range objectKeys {
				if err := a.tosStore.Delete(ctx, objKey); err != nil {
					httpx.AppJSON(c, nil, httpx.Unavailable("ACCOUNT_PRIVACY_WIPE_TOS_FAILED"))
					return
				}
				deletedTOSKeys++
			}
		}
	}

	// 4) 单事务级联清除该用户在 backend.*（及兼容表）的全部隐私数据并解绑设备。
	if err := a.wipeBackendUserTx(ctx, userID, boundDeviceIDs); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}

	// 5) 严格按命名空间与精确段边界驱逐 Go 侧 Redis 缓存，若 Redis 异常如实返回错误。
	purgedRedisKeys := 0
	if a.cache != nil && a.cache.Enabled() {
		keysToDelete := make([]string, 0, len(tokenHashes)+len(boundDeviceIDs)*2+2)
		for _, h := range tokenHashes {
			if h != "" {
				keysToDelete = append(keysToDelete, tokenCacheKey(h))
			}
		}
		for _, devID := range boundDeviceIDs {
			if devID != "" {
				keysToDelete = append(
					keysToDelete,
					"device:"+devID,
					"device:owner:"+devID,
					"device:status:"+devID,
					"device:snapshot:"+devID,
				)
			}
		}
		delExplicit, delErr := a.cache.DeleteErr(ctx, keysToDelete...)
		if delErr != nil {
			httpx.AppJSON(c, nil, httpx.Unavailable("ACCOUNT_PRIVACY_WIPE_REDIS_FAILED"))
			return
		}
		delUser, purgeErr := a.cache.PurgeUserKeys(ctx, userID)
		if purgeErr != nil {
			httpx.AppJSON(c, nil, httpx.Unavailable("ACCOUNT_PRIVACY_WIPE_REDIS_FAILED"))
			return
		}
		purgedRedisKeys = delExplicit + delUser
	}

	httpx.AppJSON(c, gin.H{
		"cancelled":         true,
		"deleted":           true,
		"user_id":           userID,
		"purged_redis_keys": purgedRedisKeys,
		"deleted_tos_keys":  deletedTOSKeys,
	}, nil)
}

func (a *Authenticator) collectUserSessionArtifacts(ctx context.Context, userID string) ([]string, []string, []string, error) {
	var tokenHashes []string
	rows, err := a.pool.Query(ctx, `
		select coalesce(access_token_hash, '')
		from backend.auth_tokens
		where user_id = $1::uuid
	`, userID)
	if err != nil {
		return nil, nil, nil, fmt.Errorf("query user tokens for wipe: %w", err)
	}
	for rows.Next() {
		var h string
		if scanErr := rows.Scan(&h); scanErr != nil {
			rows.Close()
			return nil, nil, nil, fmt.Errorf("scan user token hash: %w", scanErr)
		}
		if h != "" {
			tokenHashes = append(tokenHashes, h)
		}
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, nil, nil, fmt.Errorf("iterate user tokens: %w", err)
	}

	var deviceIDs []string
	devRows, err := a.pool.Query(ctx, `
		select distinct device_id::text
		from backend.user_device_bindings
		where user_id = $1::uuid and status = 'active' and deleted = false
	`, userID)
	if err != nil {
		return nil, nil, nil, fmt.Errorf("query bound devices for wipe: %w", err)
	}
	for devRows.Next() {
		var d string
		if scanErr := devRows.Scan(&d); scanErr != nil {
			devRows.Close()
			return nil, nil, nil, fmt.Errorf("scan bound device: %w", scanErr)
		}
		if d != "" {
			deviceIDs = append(deviceIDs, d)
		}
	}
	devRows.Close()
	if err := devRows.Err(); err != nil {
		return nil, nil, nil, fmt.Errorf("iterate bound devices: %w", err)
	}

	var objectKeys []string
	mediaRows, err := a.pool.Query(ctx, `
		select distinct ma.object_key
		from backend.media_assets ma
		left join backend.device_commands dc on dc.id = ma.source_command_id
		where coalesce(ma.object_key, '') <> ''
		  and (ma.user_id = $1::uuid or dc.user_id = $1::uuid)
	`, userID)
	if err != nil {
		return nil, nil, nil, fmt.Errorf("query user media object keys for wipe: %w", err)
	}
	for mediaRows.Next() {
		var k string
		if scanErr := mediaRows.Scan(&k); scanErr != nil {
			mediaRows.Close()
			return nil, nil, nil, fmt.Errorf("scan media object key: %w", scanErr)
		}
		if trimmed := strings.TrimSpace(k); trimmed != "" {
			objectKeys = append(objectKeys, trimmed)
		}
	}
	mediaRows.Close()
	if err := mediaRows.Err(); err != nil {
		return nil, nil, nil, fmt.Errorf("iterate media object keys: %w", err)
	}

	return tokenHashes, deviceIDs, objectKeys, nil
}

func (a *Authenticator) wipeBackendUserTx(ctx context.Context, userID string, boundDeviceIDs []string) error {
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin account wipe tx: %w", err)
	}
	defer tx.Rollback(ctx)

	for _, devID := range boundDeviceIDs {
		if _, err := tx.Exec(ctx, `
			update backend.device_tokens
			set revoked_at = coalesce(revoked_at, now()), updated_at = now()
			where device_id = $1::uuid and revoked_at is null and deleted = false
		`, devID); err != nil {
			return fmt.Errorf("revoke device tokens on wipe: %w", err)
		}
		if _, err := tx.Exec(ctx, `
			update backend.device_mqtt_credentials
			set credential_status = 'revoked', revoked_at = coalesce(revoked_at, now()), updated_at = now()
			where device_id = $1::uuid and credential_status = 'active' and deleted = false
		`, devID); err != nil {
			return fmt.Errorf("revoke device mqtt credentials on wipe: %w", err)
		}
		if _, err := tx.Exec(ctx, `
			update backend.device_state_current
			set online_state = 'offline', mqtt_state = 'disconnected', updated_at = now()
			where device_id = $1::uuid and deleted = false
		`, devID); err != nil {
			return fmt.Errorf("mark device offline on wipe: %w", err)
		}
	}

	deleteStatements := []string{
		`delete from backend.media_assets where user_id = $1::uuid or source_command_id in (select id from backend.device_commands where user_id = $1::uuid)`,
		`delete from backend.skincare_cabinet_products where user_id = $1::uuid`,
		`delete from backend.skin_analyses where user_id = $1::uuid`,
		`delete from backend.skin_diaries where user_id = $1::uuid`,
		`delete from backend.deep_reports where user_id = $1::uuid`,
		`delete from backend.hitl_approvals where user_id = $1::uuid`,
		`delete from backend.hardware_dialogue_session_links where user_id = $1::uuid`,
		`delete from backend.chat_messages where user_id = $1::uuid`,
		`delete from backend.chat_sessions where user_id = $1::uuid`,
		`delete from backend.backend_tasks where user_id = $1::uuid`,
		`delete from backend.notifications where user_id = $1::uuid`,
		`delete from backend.mq_consumed_messages where user_id = $1::uuid`,
		`delete from backend.device_pairing_sessions where user_id = $1::uuid`,
		`delete from backend.device_commands where user_id = $1::uuid`,
		`delete from backend.device_rtc_callback_events where user_id = $1::uuid`,
		`delete from backend.device_rtc_rooms where user_id = $1::uuid`,
		`delete from backend.user_device_bindings where user_id = $1::uuid`,
		`delete from backend.auth_tokens where user_id = $1::uuid`,
		`delete from backend.auth_identities where user_id = $1::uuid`,
	}
	for _, stmt := range deleteStatements {
		if _, err := tx.Exec(ctx, stmt, userID); err != nil {
			return fmt.Errorf("wipe backend user data (%s): %w", stmt, err)
		}
	}

	optionalTables := []struct {
		name string
		stmt string
	}{
		{"dashboard.app_behavior_events", `delete from dashboard.app_behavior_events where user_id = $1::uuid`},
		{"backend.user_safety_ontology", `delete from backend.user_safety_ontology where user_id::text = $1`},
	}
	for _, opt := range optionalTables {
		var reg *string
		if err := tx.QueryRow(ctx, `select to_regclass($1)::text`, opt.name).Scan(&reg); err != nil {
			return fmt.Errorf("check optional table %s: %w", opt.name, err)
		}
		if reg != nil && *reg != "" {
			if _, err := tx.Exec(ctx, opt.stmt, userID); err != nil {
				return fmt.Errorf("wipe optional table %s: %w", opt.name, err)
			}
		}
	}

	if _, err := tx.Exec(ctx, `delete from backend.users where id = $1::uuid`, userID); err != nil {
		return fmt.Errorf("delete user row on wipe: %w", err)
	}
	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit account wipe tx: %w", err)
	}
	return nil
}
