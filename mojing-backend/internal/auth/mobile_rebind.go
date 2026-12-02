package auth

import (
	"context"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// applyMobileRebind 在单个 PostgreSQL 事务内完成用户手机号的原子绑定/换绑：
//  1. 使用 pg_advisory_xact_lock 对目标手机号加事务级咨询锁（锁键与 enterAccountByPhone 完全一致），
//     消除“同时两个用户抢绑同一新手机号”或“同一手机号并发注册登录与换绑”之间的竞态条件；
//  2. 调用 phoneOwnedByOther 校验目标手机号未被其他未删除账号或 phone 身份占用；
//  3. 调用 rebindPhone 锁行更新 users.mobile 与 auth_identities 记录后提交事务。
func (a *Authenticator) applyMobileRebind(ctx context.Context, userID, phone string) error {
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	// 基于目标手机号哈希申请事务级咨询锁，事务提交或回滚时自动释放
	if _, err := tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended($1, 0))`, phoneAccountLockKey(phone)); err != nil {
		return err
	}
	// 检查目标手机号是否已被其他用户占用（涵盖 users 主表与 auth_identities 身份表）
	occupied, err := phoneOwnedByOther(ctx, tx, userID, phone)
	if err != nil {
		return err
	}
	if occupied {
		return httpx.Business("AUTH_MOBILE_OCCUPIED")
	}
	if err := rebindPhone(ctx, tx, userID, phone); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// phoneOwnedByOther 双表联合检查目标手机号是否归属于除 userID 以外的活跃账号：
// 同时检查 backend.users.mobile 与 backend.auth_identities（identity_type='phone'），防止部分数据历史不一致导致串号。
func phoneOwnedByOther(ctx context.Context, tx pgx.Tx, userID, phone string) (bool, error) {
	var occupied bool
	err := tx.QueryRow(ctx, `
		select exists(
			select 1 from backend.users
			where deleted = false and mobile = $2 and id::text <> $1
		) or exists(
			select 1 from backend.auth_identities
			where deleted = false and identity_type = 'phone' and subject = $2 and user_id::text <> $1
		)`, userID, phone).Scan(&occupied)
	return occupied, err
}

// rebindPhone 在咨询锁保护的事务中执行换绑写入：
//  1. 先通过 SELECT ... FOR UPDATE 锁定当前用户行，确认用户存在且未被删除，同时防止同一用户的并发写冲突；
//  2. 更新 backend.users 的 mobile 与 has_phone_identity 冗余标志位；
//  3. 尝试原地更新用户已有的 phone 身份记录；若用户此前仅通过用户名/邮箱注册而尚无 phone 身份（RowsAffected == 0），
//     则将 users.auth_identity_count 加 1 并插入新的 phone 身份记录，保证双表数据强一致。
func rebindPhone(ctx context.Context, tx pgx.Tx, userID, phone string) error {
	var one int
	// 行级排他锁：确认当前用户存在且未逻辑删除，防止并发换绑/注销竞态
	err := tx.QueryRow(ctx, `
		select 1 from backend.users where id = $1 and deleted = false for update`, userID).Scan(&one)
	if err == pgx.ErrNoRows {
		return httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	// 更新用户主表的手机号及身份摘要标志
	if _, err := tx.Exec(ctx, `
		update backend.users
		set mobile = $2, has_phone_identity = true, updated_at = now()
		where id = $1 and deleted = false`, userID, phone); err != nil {
		return err
	}
	// 若已有 phone 类型的认证身份，则原地更新 subject 与 provider_subject
	tag, err := tx.Exec(ctx, `
		update backend.auth_identities
		set subject = $2, provider_subject = $2, updated_at = now()
		where user_id = $1 and identity_type = 'phone' and deleted = false`, userID, phone)
	if err != nil {
		return err
	}
	if tag.RowsAffected() > 0 {
		return nil
	}
	// 首次绑定手机身份：递增认证身份计数并补充写入 auth_identities 流水行
	if _, err := tx.Exec(ctx, `
		update backend.users
		set auth_identity_count = auth_identity_count + 1, updated_at = now()
		where id = $1`, userID); err != nil {
		return err
	}
	in := identityIn{
		provider:     "phone",
		channel:      "app",
		subjectType:  "mobile",
		identityType: "phone",
		subject:      phone,
		mobile:       phone,
	}
	return insertPhoneIdentity(ctx, tx, uuid.Must(uuid.NewV7()).String(), userID, in, []byte(`{}`))
}
