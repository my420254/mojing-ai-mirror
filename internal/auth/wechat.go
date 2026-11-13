package auth

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

type wechatPhoneLookup func(ctx context.Context, phoneCode string) (string, error)

var (
	wechatPhoneLookupMu       sync.RWMutex
	wechatPhoneLookupOverride wechatPhoneLookup
	wechatHTTP                = resty.New().SetTimeout(10 * time.Second)
)

// SetWechatPhoneLookupForTest overrides WeChat phone API for tests.
func SetWechatPhoneLookupForTest(lookup wechatPhoneLookup) func() {
	wechatPhoneLookupMu.Lock()
	prev := wechatPhoneLookupOverride
	wechatPhoneLookupOverride = lookup
	wechatPhoneLookupMu.Unlock()
	return func() {
		wechatPhoneLookupMu.Lock()
		wechatPhoneLookupOverride = prev
		wechatPhoneLookupMu.Unlock()
	}
}

func (a *Authenticator) lookupWechatPhone(ctx context.Context, phoneCode string) (string, error) {
	wechatPhoneLookupMu.RLock()
	override := wechatPhoneLookupOverride
	wechatPhoneLookupMu.RUnlock()
	if override != nil {
		return override(ctx, phoneCode)
	}
	appID := strings.TrimSpace(a.cfg.WechatMiniAppID)
	secret := strings.TrimSpace(a.cfg.WechatMiniAppSecret)
	if appID == "" || secret == "" {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	token, err := a.fetchWechatAccessToken(ctx, appID, secret)
	if err != nil {
		return "", err
	}
	resp, err := wechatHTTP.R().
		SetContext(ctx).
		SetHeader("Content-Type", "application/json").
		SetBody(map[string]string{"code": phoneCode}).
		Post("https://api.weixin.qq.com/wxa/business/getuserphonenumber?access_token=" + token)
	if err != nil {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	body := string(resp.Body())
	if gjson.Get(body, "errcode").Int() != 0 {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	mobile := strings.TrimSpace(gjson.Get(body, "phone_info.purePhoneNumber").String())
	if mobile == "" {
		mobile = strings.TrimSpace(gjson.Get(body, "phone_info.phoneNumber").String())
	}
	if mobile == "" {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	return mobile, nil
}

func (a *Authenticator) fetchWechatAccessToken(ctx context.Context, appID, secret string) (string, error) {
	url := fmt.Sprintf(
		"https://api.weixin.qq.com/cgi-bin/token?grant_type=client_credential&appid=%s&secret=%s",
		appID, secret,
	)
	resp, err := wechatHTTP.R().SetContext(ctx).Get(url)
	if err != nil {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	body := string(resp.Body())
	if gjson.Get(body, "errcode").Int() != 0 {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	token := strings.TrimSpace(gjson.Get(body, "access_token").String())
	if token == "" {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	return token, nil
}
