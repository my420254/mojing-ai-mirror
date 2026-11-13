package auth

import (
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
)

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

func (a *Authenticator) phoneCodeLogin(c *gin.Context) {
	a.otpLogin(c, "phone")
}

func (a *Authenticator) emailCodeLogin(c *gin.Context) {
	a.otpLogin(c, "email")
}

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
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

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
	if err := a.verifyCode(c.Request.Context(), "phone", phone, body.Code, "bind"); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := a.applyMobileRebind(c.Request.Context(), user.UserID, phone); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

func firstText(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
