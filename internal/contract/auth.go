package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

// RealtimeHMAC 是 scripts/contract/record_self.sh 注入给 POST /realtime/token 的 Centrifugo 签名密钥。
// 该常量仅作为契约测试的固定夹具使用，严禁用于生产环境。
const RealtimeHMAC = "contract-realtime-hmac"

// Auth 模块专用的确定性夹具常量，确保注册、刷新、验证码登录用例与数据库初始状态可重复对齐。
const (
	authIdentityID = "cccccccc-0000-4000-8000-00000000000c" // UserA 的密码身份记录固定 UUID
	authRefreshRow = "ffffffff-0000-4000-8000-00000000000f" // UserA 预置 Refresh Token 行固定 UUID
	authRefresh    = "contract-refresh-user-a"              // UserA 预置 Refresh Token 明文
	authPhone      = "13900001111"                          // 手机验证码登录契约测试号
	authUsername   = "contractuser"                         // 密码注册/登录契约测试用户名
)

// 认证接口响应中的随机动态字段忽略清单：
//   - issuedAccount: 注册/密码登录/手机登录会随机生成新令牌、过期时间以及新用户 user_id；
//   - issuedRefresh: 刷新预置用户令牌时 user_id 保持不变，仅令牌与过期时间会更新；
//   - verificationVolatile: 发送验证码接口生成的事件 UUID 与过期时间。
var issuedAccount = []string{"access_token", "refresh_token", "access_expires_at", "refresh_expires_at", "user_id"}
var issuedRefresh = []string{"access_token", "refresh_token", "access_expires_at", "refresh_expires_at"}
var verificationVolatile = []string{"event_id", "expires_at"}

// Auth 定义认证与用户资料域（/api/mojing/auth/* 与 /api/mojing/user/*）的黄金契约模块。
// 覆盖范围：
//   - 密码注册参数校验与大小写归一化登录（"ContractUser" -> "contractuser"）；
//   - Refresh Token 轮换与重复使用拒绝（refresh again 检验旧 Refresh Token 作废）；
//   - 短信验证码发送与默认测试 OTP（123456）登录、验证码防重放；
//   - /auth/me 鉴权边界（无令牌/过期/未知/有效/登出后失效）；
//   - 用户资料查询与修改持久化（/user/profile）及无文件上传头像报错（/user/avatar）。
//
// 说明：微信登录（wechat-login）需调用微信外部换码接口，故未纳入本纯离线契约集。
var Auth = Module{
	Name: "auth",
	Seed: SeedAuth,
	Cases: []Case{
		// 1. 密码注册与登录：覆盖缺参、短密码、空白用户名校验，及注册后大小写归一化登录与错密拦截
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

		// 2. 令牌刷新：验证合法刷新成功及单次刷新令牌轮换后不可二次重放
		{Name: "refresh missing", Method: "POST", Path: "/api/mojing/auth/refresh", Body: `{}`},
		{Name: "refresh unknown", Method: "POST", Path: "/api/mojing/auth/refresh", Body: `{"refresh_token":"nope"}`},
		{Name: "refresh", Method: "POST", Path: "/api/mojing/auth/refresh",
			Body: `{"refresh_token":"` + authRefresh + `"}`, Ignore: issuedRefresh},
		{Name: "refresh again", Method: "POST", Path: "/api/mojing/auth/refresh",
			Body: `{"refresh_token":"` + authRefresh + `"}`},

		// 3. 手机验证码发送与登录：验证场景校验、错误验证码、默认 OTP 123456 登录及一次性消费防重放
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

		// 4. 当前身份、资料读写与登出吊销闭环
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

// SeedAuth 清理上一轮契约运行中动态注册产生的用户名（authUsername）与手机号（authPhone）相关记录，
// 重置标准夹具用户 UserA/UserB，并为 UserA 植入一条绑定到密码身份的长期有效 Refresh Token。
func SeedAuth(ctx context.Context, db *pgxpool.Pool) error {
	// 按外键依赖逆序清理动态创建的测试账号令牌、认证身份、验证码事件及用户主表行。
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
