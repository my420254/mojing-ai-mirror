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

// wechatPhoneLookup 定义根据微信小程序一次性 phone_code 换取用户手机号的抽象函数类型，
// 便于单元测试通过钩子注入 Mock 实现而不依赖外部微信开放平台网络调用。
type wechatPhoneLookup func(ctx context.Context, phoneCode string) (string, error)

var (
	// wechatPhoneLookupMu 保护全局测试钩子 wechatPhoneLookupOverride 的并发读写安全。
	wechatPhoneLookupMu       sync.RWMutex
	wechatPhoneLookupOverride wechatPhoneLookup
	// wechatHTTP 复用长连接池与统一 10 秒超时客户端，防止微信接口抖动导致后端 Goroutine 长时间阻塞泄漏。
	wechatHTTP = resty.New().SetTimeout(10 * time.Second)
)

// SetWechatPhoneLookupForTest overrides WeChat phone API for tests.
// SetWechatPhoneLookupForTest 在测试期间替换微信手机号查询实现，并返回用于恢复原状态的清理函数（通常配合 defer 使用）。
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

// lookupWechatPhone 执行微信小程序手机号授权码换绑手机号的两步外部 HTTP 调用：
// 1. 先检查测试钩子是否激活（读锁快速路径）；
// 2. 校验配置中的 WechatMiniAppID 与 WechatMiniAppSecret 非空；
// 3. 调用 fetchWechatAccessToken 获取微信接口调用凭据；
// 4. POST 请求微信 `wxa/business/getuserphonenumber` 接口用 phoneCode 换取纯手机号（优先取 purePhoneNumber，兜底取 phoneNumber）。
// 任一步骤失败或微信返回 errcode != 0，均统一对外收敛为业务错误 AUTH_WECHAT_PHONE_LOOKUP_FAILED，避免泄漏微信内部秘钥或细节。
func (a *Authenticator) lookupWechatPhone(ctx context.Context, phoneCode string) (string, error) {
	// 使用 RLock 读锁读取测试桩，支持多协程并发执行测试或线上查询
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
	// 第一步：换取小程序全局接口调用凭证 access_token
	token, err := a.fetchWechatAccessToken(ctx, appID, secret)
	if err != nil {
		return "", err
	}
	// 第二步：携带 access_token 与前端 wx.getPhoneNumber 返回的动态令牌 code 调用微信换号接口
	resp, err := wechatHTTP.R().
		SetContext(ctx).
		SetHeader("Content-Type", "application/json").
		SetBody(map[string]string{"code": phoneCode}).
		Post("https://api.weixin.qq.com/wxa/business/getuserphonenumber?access_token=" + token)
	if err != nil {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	body := string(resp.Body())
	// 微信 API 习惯 HTTP 返回 200 但在 JSON body 的 errcode 字段指示业务失败
	if gjson.Get(body, "errcode").Int() != 0 {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	// 优先取不带区号前缀的纯手机号，若为空则回退取带区号的 phoneNumber
	mobile := strings.TrimSpace(gjson.Get(body, "phone_info.purePhoneNumber").String())
	if mobile == "" {
		mobile = strings.TrimSpace(gjson.Get(body, "phone_info.phoneNumber").String())
	}
	if mobile == "" {
		return "", httpx.Business("AUTH_WECHAT_PHONE_LOOKUP_FAILED")
	}
	return mobile, nil
}

// fetchWechatAccessToken 使用 client_credential 授权模式向微信开放平台换取小程序 access_token。
// 传入请求级 ctx 以支持上游超时取消传播，并通过 gjson 轻量解析响应 JSON，避免定义冗余临时结构体。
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
