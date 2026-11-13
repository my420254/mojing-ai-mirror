package auth

import (
	"context"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

func (a *Authenticator) applyMobileRebind(ctx context.Context, userID, phone string) error {
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	if _, err := tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended($1, 0))`, phoneAccountLockKey(phone)); err != nil {
		return err
	}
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

func rebindPhone(ctx context.Context, tx pgx.Tx, userID, phone string) error {
	var one int
	err := tx.QueryRow(ctx, `
		select 1 from backend.users where id = $1 and deleted = false for update`, userID).Scan(&one)
	if err == pgx.ErrNoRows {
		return httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `
		update backend.users
		set mobile = $2, has_phone_identity = true, updated_at = now()
		where id = $1 and deleted = false`, userID, phone); err != nil {
		return err
	}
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
	return insertPhoneIdentity(ctx, tx, uuid.NewString(), userID, in, []byte(`{}`))
}
