package auth

import (
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
)

// sendVerificationCode 下发/记录一次性验证码事件（当前验收环境默认码 "123456" 或自定义 code）：
// 1. 校验目标类型（phone/email）与目标值合法性并规范化；
// 2. 校验业务场景白名单（login/bind/reset_password）；
// 3. 写入 backend.auth_verification_events 并重置该目标在 Redis 中的历史试错计数。
func (a *Authenticator) sendVerificationCode(c *gin.Context) {
	var body struct {
		TargetType string `json:"target_type" binding:"required,oneof=phone email"`
		Target     string `json:"target" binding:"required"`
		Scene      string `json:"scene"`
		Code       string `json:"code"`
		TTLSeconds int    `json:"ttl_seconds"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	targetType := strings.ToLower(body.TargetType)
	target := normalizeIdentityKey(targetType, body.Target)
	if target == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_TARGET_INVALID"))
		return
	}
	scene := normalizeScene(body.Scene)
	if !validScene(scene) {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_SCENE_INVALID"))
		return
	}
	code := strings.TrimSpace(body.Code)
	if code == "" {
		code = "123456"
	}
	out, err := a.storeVerificationCode(c.Request.Context(), targetType, target, scene, code, body.TTLSeconds)
	httpx.AppJSON(c, out, err)
}

// wechatMiniProgramLogin 处理微信小程序一键手机号登录：
// 1. 校验平台仅允许 wechat_miniprogram / wechat_miniapp（默认 wechat_miniprogram）；
// 2. 使用微信前端获取的 phone_code 调用 lookupWechatPhone 向微信服务器换取真实手机号；
// 3. 调用 enterAccountByPhone（带手机号维度 PostgreSQL 咨询锁）查找或自动创建手机号账号；
// 4. 签发新令牌对并返回完整用户画像。
func (a *Authenticator) wechatMiniProgramLogin(c *gin.Context) {
	var body struct {
		Code           string `json:"code"`
		PhoneCode      string `json:"phone_code"`
		ClientPlatform string `json:"client_platform"`
		ClientID       string `json:"client_id"`
		Nickname       string `json:"nickname"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	platform := firstText(body.ClientPlatform, "wechat_miniprogram")
	if platform != "wechat_miniprogram" && platform != "wechat_miniapp" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_PLATFORM_INVALID"))
		return
	}
	if strings.TrimSpace(body.PhoneCode) == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_WECHAT_PHONE_REQUIRED"))
		return
	}
	// 通过微信小程序服务端接口换取纯手机号
	mobile, err := a.lookupWechatPhone(c.Request.Context(), body.PhoneCode)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	mobile = normalizeIdentityKey("phone", mobile)
	if mobile == "" {
		httpx.AppJSON(c, nil, httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED"))
		return
	}
	// 统一手机号入户路径：串行化同号并发建号并同步 users + auth_identities
	userID, identityID, err := a.enterAccountByPhone(c.Request.Context(), identityIn{
		identityType: "phone",
		subject:      mobile,
		provider:     "phone",
		channel:      channelFromPlatform(platform),
		subjectType:  "mobile",
		mobile:       mobile,
		nickname:     body.Nickname,
		rawProfile:   map[string]any{"login_method": "wechat_miniprogram"},
	})
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := a.issueToken(c.Request.Context(), userID, identityID, platform, body.ClientID,
		"wechat_miniprogram", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

// phoneCodeLogin 手机验证码登录入口，复用通用 otpLogin 流程。
func (a *Authenticator) phoneCodeLogin(c *gin.Context) {
	a.otpLogin(c, "phone")
}

// emailCodeLogin 邮箱验证码登录入口，复用通用 otpLogin 流程。
func (a *Authenticator) emailCodeLogin(c *gin.Context) {
	a.otpLogin(c, "email")
}

// otpLogin 处理手机号/邮箱一次性验证码（OTP）登录或自动注册：
// 1. 绑定参数并按 targetType 规范化目标键（邮箱转小写）；
// 2. 调用 verifyCode 核销 scene="login" 的最新验证码（含防重放与 5 次试错熔断）；
// 3. phone 走带咨询锁的 enterAccountByPhone，email 走 upsertIdentityUser；
// 4. 签发令牌并返回用户画像。
func (a *Authenticator) otpLogin(c *gin.Context, targetType string) {
	var body struct {
		Phone          string `json:"phone"`
		Email          string `json:"email"`
		Code           string `json:"code" binding:"required"`
		ClientPlatform string `json:"client_platform"`
		ClientID       string `json:"client_id"`
		Nickname       string `json:"nickname"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	target := body.Phone
	if targetType == "email" {
		target = body.Email
	}
	target = normalizeIdentityKey(targetType, target)
	if target == "" || strings.TrimSpace(body.Code) == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_OTP_REQUIRED"))
		return
	}
	// 核销 login 场景验证码
	if err := a.verifyCode(c.Request.Context(), targetType, target, body.Code, "login"); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	in := identityIn{
		identityType: targetType,
		subject:      target,
		provider:     targetType,
		channel:      channelFromPlatform(body.ClientPlatform),
		subjectType:  mapSubjectType(targetType),
		nickname:     body.Nickname,
		rawProfile:   map[string]any{"login_method": targetType + "_otp"},
	}
	if targetType == "phone" {
		in.mobile = target
	} else {
		in.email = target
	}
	var userID, identityID string
	var err error
	if targetType == "phone" {
		userID, identityID, err = a.enterAccountByPhone(c.Request.Context(), in)
	} else {
		userID, identityID, err = a.upsertIdentityUser(c.Request.Context(), in)
	}
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	platform := normalizePlatform(body.ClientPlatform)
	out, err := a.issueToken(c.Request.Context(), userID, identityID, platform, body.ClientID,
		targetType+"_otp", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

// uploadAvatar 处理当前登录用户的头像上传（受 Require 保护）：
// 1. 检查 AvatarUploader（即 media.Handler）是否注入；
// 2. 读取 multipart/form-data 中的 "file" 文件流并流式上传至火山引擎 TOS（获取稳定代理地址 stableURL）；
// 3. 校验返回 URL 协议合法（http/https）后更新 backend.users.avatar_url；
// 4. 清理用户画像缓存并返回最新用户资料。
func (a *Authenticator) uploadAvatar(c *gin.Context) {
	if a.avatar == nil {
		httpx.AppJSON(c, nil, httpx.Business("MEDIA_UPLOAD_UNAVAILABLE"))
		return
	}
	file, header, err := c.Request.FormFile("file")
	if err != nil {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AVATAR_FILE_REQUIRED"))
		return
	}
	defer file.Close()
	stableURL, err := a.avatar.UploadUserImage(c.Request.Context(), Current(c).UserID, file, header.Size, "user_avatar", "avatars")
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if !strings.HasPrefix(stableURL, "http://") && !strings.HasPrefix(stableURL, "https://") {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AVATAR_URL_INVALID"))
		return
	}
	user := Current(c)
	if _, err := a.pool.Exec(c.Request.Context(), `
		update backend.users
		set avatar_url = $2, updated_at = now()
		where id = $1 and deleted = false`, user.UserID, stableURL); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	a.invalidateUserProfile(c.Request.Context(), user.UserID)
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

// rebindMobile 处理已登录用户的手机号绑定/换绑请求（受 Require 保护）：
// 1. 校验并规范化新手机号；
// 2. 核销 scene="bind" 场景的短信验证码（与登录场景严格隔离，防止跨场景复用）；
// 3. 调用 applyMobileRebind 在咨询锁与数据库事务中检查冲突并原子更新；
// 4. 淘汰用户画像缓存并返回更新后的脱敏手机号等资料。
func (a *Authenticator) rebindMobile(c *gin.Context) {
	var body struct {
		Phone string `json:"phone" binding:"required"`
		Code  string `json:"code" binding:"required"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := Current(c)
	phone := normalizeIdentityKey("phone", body.Phone)
	if phone == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_OTP_REQUIRED"))
		return
	}
	// 必须使用 bind 场景验证码，避免与 login 场景混用
	if err := a.verifyCode(c.Request.Context(), "phone", phone, body.Code, "bind"); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := a.applyMobileRebind(c.Request.Context(), user.UserID, phone); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	a.invalidateUserProfile(c.Request.Context(), user.UserID)
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

// firstText 返回参数列表中第一个去除首尾空白后非空的字符串。
func firstText(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
