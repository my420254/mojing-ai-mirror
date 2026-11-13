package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

// RealtimeHMAC is the Centrifugo signing key record_self.sh exports for
// POST /realtime/token. It is a contract fixture, not a deployment secret.
const RealtimeHMAC = "contract-realtime-hmac"

const (
	authIdentityID = "cccccccc-0000-4000-8000-00000000000c"
	authRefreshRow = "ffffffff-0000-4000-8000-00000000000f"
	authRefresh    = "contract-refresh-user-a"
	authPhone      = "13900001111"
	authUsername   = "contractuser"
)

// Tokens issued by register/login/refresh/phone login are random, and a new
// account's user_id is too. Refresh of the fixture user keeps user_id.
var issuedAccount = []string{"access_token", "refresh_token", "access_expires_at", "refresh_expires_at", "user_id"}
var issuedRefresh = []string{"access_token", "refresh_token", "access_expires_at", "refresh_expires_at"}
var verificationVolatile = []string{"event_id", "expires_at"}

// Auth covers password register/login, refresh, verification send, phone-code
// login (default OTP 123456), profile and logout. WeChat login is left out:
// it needs a real phone-code lookup.
var Auth = Module{
	Name: "auth",
	Seed: SeedAuth,
	Cases: []Case{
		{Name: "register missing fields", Method: "POST", Path: "/api/mojing/auth/password-register", Body: `{}`},
		{Name: "register short password", Method: "POST", Path: "/api/mojing/auth/password-register",
			Body: `{"username":"contractuser","password":"short"}`},
		{Name: "register blank username", Method: "POST", Path: "/api/mojing/auth/password-register",
			Body: `{"username":"  ","password":"password1"}`},
		{Name: "login unknown user", Method: "POST", Path: "/api/mojing/auth/password-login",
			Body: `{"username":"nobody","password":"password1"}`},
		{Name: "register", Method: "POST", Path: "/api/mojing/auth/password-register",
			Body: `{"username":"ContractUser","password":"password1","nickname":"合同用户"}`, Ignore: issuedAccount},
		{Name: "login wrong password", Method: "POST", Path: "/api/mojing/auth/password-login",
			Body: `{"username":"contractuser","password":"wrongpass"}`},
		{Name: "login", Method: "POST", Path: "/api/mojing/auth/password-login",
			Body: `{"username":"contractuser","password":"password1"}`, Ignore: issuedAccount},

		{Name: "refresh missing", Method: "POST", Path: "/api/mojing/auth/refresh", Body: `{}`},
		{Name: "refresh unknown", Method: "POST", Path: "/api/mojing/auth/refresh", Body: `{"refresh_token":"nope"}`},
		{Name: "refresh", Method: "POST", Path: "/api/mojing/auth/refresh",
			Body: `{"refresh_token":"` + authRefresh + `"}`, Ignore: issuedRefresh},
		{Name: "refresh again", Method: "POST", Path: "/api/mojing/auth/refresh",
			Body: `{"refresh_token":"` + authRefresh + `"}`},

		{Name: "verification bad scene", Method: "POST", Path: "/api/mojing/auth/verification-codes/send",
			Body: `{"target_type":"phone","target":"` + authPhone + `","scene":"nope"}`},
		{Name: "verification blank target", Method: "POST", Path: "/api/mojing/auth/verification-codes/send",
			Body: `{"target_type":"phone","target":" "}`},
		{Name: "verification send", Method: "POST", Path: "/api/mojing/auth/verification-codes/send",
			Body: `{"target_type":"phone","target":"` + authPhone + `"}`, Ignore: verificationVolatile},
		{Name: "phone login missing code", Method: "POST", Path: "/api/mojing/auth/phone-code-login",
			Body: `{"phone":"` + authPhone + `"}`},
		{Name: "phone login wrong code", Method: "POST", Path: "/api/mojing/auth/phone-code-login",
			Body: `{"phone":"` + authPhone + `","code":"000000"}`},
		{Name: "phone login", Method: "POST", Path: "/api/mojing/auth/phone-code-login",
			Body: `{"phone":"` + authPhone + `","code":"123456","nickname":"手机用户"}`, Ignore: issuedAccount},
		{Name: "phone login replayed", Method: "POST", Path: "/api/mojing/auth/phone-code-login",
			Body: `{"phone":"` + authPhone + `","code":"123456"}`},

		{Name: "me without token", Method: "GET", Path: "/api/mojing/auth/me"},
		{Name: "me expired token", Method: "GET", Path: "/api/mojing/auth/me", Token: "expired"},
		{Name: "me unknown token", Method: "GET", Path: "/api/mojing/auth/me", Token: "not-a-token"},
		{Name: "me", Method: "GET", Path: "/api/mojing/auth/me", Token: "a"},
		{Name: "profile get", Method: "GET", Path: "/api/mojing/user/profile", Token: "a"},
		{Name: "profile update", Method: "POST", Path: "/api/mojing/user/profile", Token: "a",
			Body: `{"nickname":"新昵称","locale":"zh-CN"}`},
		{Name: "profile after update", Method: "GET", Path: "/api/mojing/user/profile", Token: "a"},
		{Name: "avatar without file", Method: "POST", Path: "/api/mojing/user/avatar", Token: "a"},
		{Name: "logout", Method: "POST", Path: "/api/mojing/auth/logout", Token: "a"},
		{Name: "me after logout", Method: "GET", Path: "/api/mojing/auth/me", Token: "a"},
	},
}

// SeedAuth resets the fixture users and a refresh token for user A, and drops
// accounts earlier runs created with the contract username or phone.
func SeedAuth(ctx context.Context, db *pgxpool.Pool) error {
	if _, err := db.Exec(ctx, `
		delete from backend.auth_tokens where user_id in (
			select id from backend.users where username = $1 or mobile = $2
		)`, authUsername, authPhone); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `
		delete from backend.auth_identities
		where subject in ($1, $2)
		   or user_id in (select id from backend.users where username = $1 or mobile = $2)`, authUsername, authPhone); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.auth_verification_events where target = $1`, authPhone); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.users where username = $1 or mobile = $2`, authUsername, authPhone); err != nil {
		return err
	}
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.auth_identities where id = $1 or user_id = $2`, authIdentityID, UserA); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `
		insert into backend.auth_identities (id, user_id, provider, identity_type, subject)
		values ($1, $2, 'password', 'username', 'contract-a')`, authIdentityID, UserA); err != nil {
		return err
	}
	_, err := db.Exec(ctx, `
		insert into backend.auth_tokens
		  (id, user_id, identity_id, client_platform, access_token_hash, refresh_token_hash, access_expires_at, refresh_expires_at)
		values ($1, $2, $3, 'app', $4, $5, '2099-01-01T00:00:00Z', '2099-01-01T00:00:00Z')`,
		authRefreshRow, UserA, authIdentityID, hash("contract-refresh-row-access"), hash(authRefresh))
	return err
}
