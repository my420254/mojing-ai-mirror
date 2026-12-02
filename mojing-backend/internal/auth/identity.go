package auth

import (
	"context"
	"encoding/json"
	"errors"
	"mojing-backend/internal/dbutil"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgerrcode"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"mojing-backend/internal/httpx"
)

// identityIn 封装“多身份归一账号体系”中创建或更新账号身份所需的上下文参数。
// 一个 backend.users 可绑定多个 backend.auth_identities（如 phone / email / username / wechat）。
type identityIn struct {
	identityType string         // 身份类型：phone / email / username / wechat_miniapp / wechat_app
	issuer       string         // 第三方签发方标识（如微信 appid），本地身份通常为空
	subject      string         // 该身份在对应域下的唯一主体标识（手机号/邮箱/小写用户名/openid）
	provider     string         // 认证提供方（phone/email/password 等）
	channel      string         // 注册/登录渠道（app/miniapp/web）
	subjectType  string         // 主体语义类型（mobile/email/username/sub）
	mobile       string         // 关联手机号（可空）
	email        string         // 关联邮箱（可空）
	username     string         // 关联用户名（可空）
	passwordHash string         // 关联 bcrypt 密码哈希（可空）
	nickname     string         // 可选昵称（仅当原值为空或传非空时更新）
	rawProfile   map[string]any // 登录元信息快照，序列化为 jsonb 存入 auth_identities.raw_profile
}

// normalizeIdentityKey 按目标类型规范化身份键：email 与 username 统一转小写并 trim，phone 仅去空白。
func normalizeIdentityKey(targetType, value string) string {
	value = strings.TrimSpace(value)
	switch targetType {
	case "email", "username":
		return strings.ToLower(value)
	default:
		return value
	}
}

// mapSubjectType 将内部 identityType 映射为 auth_identities.subject_type 标准枚举。
func mapSubjectType(identityType string) string {
	switch identityType {
	case "phone":
		return "mobile"
	case "email":
		return "email"
	case "username":
		return "username"
	default:
		return "sub"
	}
}

// channelFromPlatform 将细粒度客户端平台归一化为统计渠道（miniapp / web / app）。
func channelFromPlatform(platform string) string {
	switch normalizePlatform(platform) {
	case "miniprogram", "wechat_miniprogram", "wechat_miniapp":
		return "miniapp"
	case "web":
		return "web"
	default:
		return "app"
	}
}

// phoneAccountLockKey 生成基于手机号的 PostgreSQL 事务咨询锁键。
// 该锁键被 enterAccountByPhone 与 applyMobileRebind 共享，保证“手机号并发注册登录”与“手机号换绑”互斥。
func phoneAccountLockKey(mobile string) string { return "mojing-phone:" + mobile }

// enterAccountByPhone 实现手机号维度的并发安全“存在则登录更新、不存在则建号”：
//  1. 开启事务并申请 pg_advisory_xact_lock(hashtextextended($1, 0))，对同一手机号请求排他串行化；
//     （避免高并发下两个请求同时查无此号而发生唯一键冲突或产生孤立 users 行）；
//  2. 查询 backend.auth_identities 中是否存在活跃的 phone 身份；
//  3. 若命中则调用 touchPhoneAccount 刷新登录时间与 raw_profile；否则调用 insertPhoneAccount 新建 users + auth_identities；
//  4. 提交事务（事务结束自动释放咨询锁）。
func (a *Authenticator) enterAccountByPhone(ctx context.Context, in identityIn) (userID, identityID string, err error) {
	if in.channel == "" {
		in.channel = "app"
	}
	if in.rawProfile == nil {
		in.rawProfile = map[string]any{}
	}
	rawProfile, err := json.Marshal(in.rawProfile)
	if err != nil {
		return "", "", err
	}
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		return "", "", err
	}
	defer tx.Rollback(ctx)
	// PostgreSQL 事务级咨询锁：同一 mobile 在并发请求下按 FIFO 排队，事务 commit/rollback 自动解锁
	if _, err := tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended($1, 0))`, phoneAccountLockKey(in.mobile)); err != nil {
		return "", "", err
	}
	err = tx.QueryRow(ctx, `
		select user_id::text, id::text
		from backend.auth_identities
		where identity_type = 'phone' and subject = $1 and deleted = false
		limit 1`, in.mobile).Scan(&userID, &identityID)
	if err == nil {
		if err := touchPhoneAccount(ctx, tx, userID, identityID, in, rawProfile); err != nil {
			return "", "", err
		}
		return userID, identityID, tx.Commit(ctx)
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return "", "", err
	}
	userID, identityID = uuid.Must(uuid.NewV7()).String(), uuid.Must(uuid.NewV7()).String()
	if err := insertPhoneAccount(ctx, tx, userID, identityID, in, rawProfile); err != nil {
		return "", "", err
	}
	return userID, identityID, tx.Commit(ctx)
}

// upsertIdentityUser 处理非手机号身份（如邮箱 OTP）的查找或建号：
// 1. 按 (identity_type, issuer, subject) 查询是否已绑定身份（使用 IS NOT DISTINCT FROM 正确处理 NULL issuer 比较）；
// 2. 若未找到（pgx.ErrNoRows），开启事务同时写入 backend.users 与 backend.auth_identities（若触发 23505 唯一约束则映射为 AUTH_USERNAME_TAKEN）；
// 3. 若已存在，则刷新 auth_identities.last_login_at 并用 coalesce 合并更新 users 冗余字段及身份标志位。
func (a *Authenticator) upsertIdentityUser(ctx context.Context, in identityIn) (userID, identityID string, err error) {
	if in.channel == "" {
		in.channel = "app"
	}
	if in.rawProfile == nil {
		in.rawProfile = map[string]any{}
	}
	rawProfile, err := json.Marshal(in.rawProfile)
	if err != nil {
		return "", "", err
	}
	err = a.pool.QueryRow(ctx, `
		select user_id::text, id::text
		from backend.auth_identities
		where identity_type = $1 and issuer is not distinct from $2 and subject = $3 and deleted = false
		limit 1`, in.identityType, dbutil.NullText(in.issuer), in.subject).Scan(&userID, &identityID)
	if errors.Is(err, pgx.ErrNoRows) {
		userID, identityID = uuid.Must(uuid.NewV7()).String(), uuid.Must(uuid.NewV7()).String()
		tx, txErr := a.pool.Begin(ctx)
		if txErr != nil {
			return "", "", txErr
		}
		defer tx.Rollback(ctx)
		if _, txErr = tx.Exec(ctx, `
			insert into backend.users
			  (id, mobile, email, username, password_hash, password_updated_at, nickname,
			   has_phone_identity, has_email_identity, has_username_identity,
			   has_wechat_miniapp_identity, has_wechat_app_identity, auth_identity_count, last_login_at, status)
			values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,1,now(),'active')`,
			userID, dbutil.NullText(in.mobile), dbutil.NullText(in.email), dbutil.NullText(in.username),
			dbutil.NullText(in.passwordHash), passwordUpdatedAt(in.passwordHash), dbutil.NullText(in.nickname),
			in.identityType == "phone", in.identityType == "email", in.identityType == "username",
			in.identityType == "wechat_miniapp", in.identityType == "wechat_app"); txErr != nil {
			if isUniqueViolation(txErr) {
				return "", "", httpx.Business("AUTH_USERNAME_TAKEN")
			}
			return "", "", txErr
		}
		if txErr = insertIdentityRow(ctx, tx, identityID, userID, in, rawProfile); txErr != nil {
			return "", "", txErr
		}
		return userID, identityID, tx.Commit(ctx)
	}
	if err != nil {
		return "", "", err
	}
	if _, err = a.pool.Exec(ctx, `
		update backend.auth_identities
		set last_login_at = now(), raw_profile = $2::jsonb, updated_at = now()
		where id = $1`, identityID, string(rawProfile)); err != nil {
		return "", "", err
	}
	if _, err = a.pool.Exec(ctx, `
		update backend.users
		set mobile = coalesce($2, mobile),
		    email = coalesce($3, email),
		    username = coalesce($4, username),
		    password_hash = coalesce($5, password_hash),
		    password_updated_at = coalesce($6, password_updated_at),
		    nickname = coalesce($7, nickname),
		    has_phone_identity = has_phone_identity or $8,
		    has_email_identity = has_email_identity or $9,
		    has_username_identity = has_username_identity or $10,
		    last_login_at = now(),
		    updated_at = now()
		where id = $1 and deleted = false`,
		userID, dbutil.NullText(in.mobile), dbutil.NullText(in.email), dbutil.NullText(in.username),
		dbutil.NullText(in.passwordHash), passwordUpdatedAt(in.passwordHash), dbutil.NullText(in.nickname),
		in.identityType == "phone", in.identityType == "email", in.identityType == "username"); err != nil {
		return "", "", err
	}
	return userID, identityID, nil
}

// insertPhoneAccount 在事务内创建一个以手机号为初始身份的新用户及其 auth_identities 记录。
func insertPhoneAccount(ctx context.Context, tx pgx.Tx, userID, identityID string, in identityIn, rawProfile []byte) error {
	if _, err := tx.Exec(ctx, `
		insert into backend.users
		  (id, mobile, email, username, password_hash, password_updated_at, nickname,
		   has_phone_identity, has_email_identity, has_username_identity,
		   has_wechat_miniapp_identity, has_wechat_app_identity, auth_identity_count, last_login_at, status)
		values ($1,$2,null,null,null,null,$3,true,false,false,false,false,1,now(),'active')`,
		userID, in.mobile, dbutil.NullText(in.nickname)); err != nil {
		return err
	}
	return insertPhoneIdentity(ctx, tx, identityID, userID, in, rawProfile)
}

// insertPhoneIdentity 向 backend.auth_identities 插入一条已验证（verified_at=now()）的 phone 身份行。
func insertPhoneIdentity(ctx context.Context, tx pgx.Tx, identityID, userID string, in identityIn, rawProfile []byte) error {
	subjectType := in.subjectType
	if subjectType == "" {
		subjectType = "mobile"
	}
	if len(rawProfile) == 0 {
		rawProfile = []byte(`{}`)
	}
	_, err := tx.Exec(ctx, `
		insert into backend.auth_identities
		  (id, user_id, provider, provider_channel, provider_app_id, provider_subject, subject_type,
		   identity_type, issuer, subject, verified_at, last_login_at, raw_profile)
		values ($1,$2,'phone',$3,$4,$5,$6,'phone',$7,$5,now(),now(),$8::jsonb)`,
		identityID, userID, in.channel, in.issuer, in.mobile, subjectType, in.issuer, string(rawProfile))
	return err
}

// touchPhoneAccount 在老用户通过手机号/微信再次登录时刷新两张表的活跃时间戳与昵称（仅当传入非空昵称时覆盖）。
func touchPhoneAccount(ctx context.Context, tx pgx.Tx, userID, identityID string, in identityIn, rawProfile []byte) error {
	if _, err := tx.Exec(ctx, `
		update backend.auth_identities
		set last_login_at = now(), raw_profile = $2::jsonb, updated_at = now()
		where id = $1`, identityID, string(rawProfile)); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, `
		update backend.users
		set nickname = coalesce($2, nickname),
		    has_phone_identity = true,
		    last_login_at = now(),
		    updated_at = now()
		where id = $1 and deleted = false`, userID, dbutil.NullText(in.nickname))
	return err
}

// insertIdentityRow 通用插入一条已验证的 auth_identities 记录。
func insertIdentityRow(ctx context.Context, tx pgx.Tx, identityID, userID string, in identityIn, rawProfile []byte) error {
	subjectType := in.subjectType
	if subjectType == "" {
		subjectType = mapSubjectType(in.identityType)
	}
	if len(rawProfile) == 0 {
		rawProfile = []byte(`{}`)
	}
	_, err := tx.Exec(ctx, `
		insert into backend.auth_identities
		  (id, user_id, provider, provider_channel, provider_app_id, provider_subject, subject_type,
		   identity_type, issuer, subject, verified_at, last_login_at, raw_profile)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,now(),now(),$11::jsonb)`,
		identityID, userID, in.provider, in.channel, in.issuer, in.subject, subjectType,
		in.identityType, in.issuer, in.subject, string(rawProfile))
	return err
}

// insertUsernameUser 在事务内创建用户名密码注册账号，并将数据库唯一索引冲突（23505）转换为业务错误 AUTH_USERNAME_TAKEN。
func insertUsernameUser(ctx context.Context, tx pgx.Tx, userID, identityID, username, hash, nickname, channel string) error {
	if _, err := tx.Exec(ctx, `
		insert into backend.users
		  (id, username, password_hash, password_updated_at, nickname,
		   has_username_identity, auth_identity_count, last_login_at, status)
		values ($1,$2,$3,now(),$4,true,1,now(),'active')`,
		userID, username, hash, dbutil.NullText(nickname)); err != nil {
		if isUniqueViolation(err) {
			return httpx.Business("AUTH_USERNAME_TAKEN")
		}
		return err
	}
	in := identityIn{
		identityType: "username",
		subject:      username,
		provider:     "password",
		channel:      channel,
		subjectType:  "username",
		username:     username,
		passwordHash: hash,
		nickname:     nickname,
		rawProfile:   map[string]any{"login_method": "password_register"},
	}
	raw, _ := json.Marshal(in.rawProfile)
	return insertIdentityRow(ctx, tx, identityID, userID, in, raw)
}

// passwordUpdatedAt 当且仅当存在密码哈希时返回当前时间，避免无密码账号写入虚假的密码更新时间。
func passwordUpdatedAt(hash string) any {
	if strings.TrimSpace(hash) == "" {
		return nil
	}
	return time.Now()
}

// isUniqueViolation 判断 PostgreSQL 错误是否为 23505 唯一约束冲突。
func isUniqueViolation(err error) bool {
	var pe *pgconn.PgError
	return errors.As(err, &pe) && pe.Code == pgerrcode.UniqueViolation
}
