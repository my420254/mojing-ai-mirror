package auth

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

var (
	// wechatHTTP 复用长连接池与统一 10 秒超时客户端，防止微信接口抖动导致后端 Goroutine 长时间阻塞泄漏。
	wechatHTTP = resty.New().SetTimeout(10 * time.Second)
)

// lookupWechatPhone 执行微信小程序手机号授权码换绑手机号的两步外部 HTTP 调用：
// 1. 校验配置中的 WechatMiniAppID 与 WechatMiniAppSecret 非空；
// 2. 调用 fetchWechatAccessToken 获取微信接口调用凭据；
// 3. POST 请求微信 `wxa/business/getuserphonenumber` 接口用 phoneCode 换取纯手机号（优先取 purePhoneNumber，兜底取 phoneNumber）。
// 任一步骤失败或微信返回 errcode != 0，均统一对外收敛为业务错误 AUTH_WECHAT_PHONE_LOOKUP_FAILED，避免泄漏微信内部秘钥或细节。
func (a *Authenticator) lookupWechatPhone(ctx context.Context, phoneCode string) (string, error) {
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
