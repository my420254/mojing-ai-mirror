package auth

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgerrcode"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"mojing-backend/internal/httpx"
)

type identityIn struct {
	identityType string
	issuer       string
	subject      string
	provider     string
	channel      string
	subjectType  string
	mobile       string
	email        string
	username     string
	passwordHash string
	nickname     string
	rawProfile   map[string]any
}

func normalizeIdentityKey(targetType, value string) string {
	value = strings.TrimSpace(value)
	switch targetType {
	case "email", "username":
		return strings.ToLower(value)
	default:
		return value
	}
}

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

func phoneAccountLockKey(mobile string) string { return "mojing-phone:" + mobile }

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
	userID, identityID = uuid.NewString(), uuid.NewString()
	if err := insertPhoneAccount(ctx, tx, userID, identityID, in, rawProfile); err != nil {
		return "", "", err
	}
	return userID, identityID, tx.Commit(ctx)
}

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
		limit 1`, in.identityType, nullIfEmpty(in.issuer), in.subject).Scan(&userID, &identityID)
	if errors.Is(err, pgx.ErrNoRows) {
		userID, identityID = uuid.NewString(), uuid.NewString()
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
			userID, nullIfEmpty(in.mobile), nullIfEmpty(in.email), nullIfEmpty(in.username),
			nullIfEmpty(in.passwordHash), passwordUpdatedAt(in.passwordHash), nullIfEmpty(in.nickname),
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
		userID, nullIfEmpty(in.mobile), nullIfEmpty(in.email), nullIfEmpty(in.username),
		nullIfEmpty(in.passwordHash), passwordUpdatedAt(in.passwordHash), nullIfEmpty(in.nickname),
		in.identityType == "phone", in.identityType == "email", in.identityType == "username"); err != nil {
		return "", "", err
	}
	return userID, identityID, nil
}

func insertPhoneAccount(ctx context.Context, tx pgx.Tx, userID, identityID string, in identityIn, rawProfile []byte) error {
	if _, err := tx.Exec(ctx, `
		insert into backend.users
		  (id, mobile, email, username, password_hash, password_updated_at, nickname,
		   has_phone_identity, has_email_identity, has_username_identity,
		   has_wechat_miniapp_identity, has_wechat_app_identity, auth_identity_count, last_login_at, status)
		values ($1,$2,null,null,null,null,$3,true,false,false,false,false,1,now(),'active')`,
		userID, in.mobile, nullIfEmpty(in.nickname)); err != nil {
		return err
	}
	return insertPhoneIdentity(ctx, tx, identityID, userID, in, rawProfile)
}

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
		where id = $1 and deleted = false`, userID, nullIfEmpty(in.nickname))
	return err
}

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

func insertUsernameUser(ctx context.Context, tx pgx.Tx, userID, identityID, username, hash, nickname, channel string) error {
	if _, err := tx.Exec(ctx, `
		insert into backend.users
		  (id, username, password_hash, password_updated_at, nickname,
		   has_username_identity, auth_identity_count, last_login_at, status)
		values ($1,$2,$3,now(),$4,true,1,now(),'active')`,
		userID, username, hash, nullIfEmpty(nickname)); err != nil {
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

func passwordUpdatedAt(hash string) any {
	if strings.TrimSpace(hash) == "" {
		return nil
	}
	return time.Now()
}

func isUniqueViolation(err error) bool {
	var pe *pgconn.PgError
	return errors.As(err, &pe) && pe.Code == pgerrcode.UniqueViolation
}
