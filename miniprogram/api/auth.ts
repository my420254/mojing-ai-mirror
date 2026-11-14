/**
 * 魔镜认证相关 API
 * 使用 miniprogram/utils/request.ts
 *
 * - 请求路径：`/mojing/auth/*`
 * - 登录成功后令牌为 `result.data.accessToken`，当 `result.code === 0` 时由 `request.ts` 自动写入 storage。
 */

import request, { type ApiResponse, type RequestCustom } from '../utils/request'

export interface AppAuthLoginRespData {
  userId: number
  accessToken: string
  refreshToken: string
  expiresTime: string
  openid?: string
}

export interface MojingAuthLoginRespData extends AppAuthLoginRespData {
  idCode?: string
  infoCompleted?: boolean
  isGuest?: boolean
  nickname?: string
  avatar?: string
  mobile?: string
}

// ---------------------------------------------------------------------------
// /mojing/auth —— Request 体
// ---------------------------------------------------------------------------

export interface MojingAuthLoginBySmsReq {
  mobile: string
  code: string
}

/** 与 AppAuthWeixinMiniAppLoginReq 字段一致，魔镜业务线 */
export interface MojingAuthWeixinMiniAppLoginReq {
  phoneCode: string
  loginCode: string
  state: string
}

export interface MojingAuthSendVerificationCodeRespData {
  eventId?: string
  targetType?: string
  target?: string
  scene?: string
  expiresAt?: string
}

type AnyRecord = Record<string, unknown>

function asRecord(value: unknown): AnyRecord {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as AnyRecord
    : {}
}

function unwrapHotGoResult(value: unknown): AnyRecord {
  const root = asRecord(value)
  const result = asRecord(root.result)
  return Object.keys(result).length > 0 ? result : root
}

function stringValue(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function normalizeMojingAuthLoginResponse(
  resp: ApiResponse<unknown>,
): ApiResponse<MojingAuthLoginRespData> {
  const result = unwrapHotGoResult(resp.data)
  const user = asRecord(result.user)
  const profile = asRecord(user.profile)
  const identity = asRecord(user.identity_summary)
  const accessToken = stringValue(result.accessToken) || stringValue(result.access_token) || ''
  const refreshToken = stringValue(result.refreshToken) || stringValue(result.refresh_token) || ''
  return {
    ...resp,
    data: {
      userId: Number(user.user_id) || 0,
      accessToken,
      refreshToken,
      expiresTime: stringValue(result.access_expires_at) || stringValue(result.expiresTime) || '',
      nickname: stringValue(profile.nickname),
      avatar: stringValue(profile.avatar_url),
      mobile: stringValue(identity.mobile_masked),
    },
  }
}

function normalizeSendVerificationResponse(
  resp: ApiResponse<unknown>,
): ApiResponse<MojingAuthSendVerificationCodeRespData> {
  const result = unwrapHotGoResult(resp.data)
  return {
    ...resp,
    data: {
      eventId: stringValue(result.event_id),
      targetType: stringValue(result.target_type),
      target: stringValue(result.target),
      scene: stringValue(result.scene),
      expiresAt: stringValue(result.expires_at),
    },
  }
}

// ---------------------------------------------------------------------------
// /mojing/auth 映射（魔镜验证码登录 / 小程序一键登录 / 退出）
// ---------------------------------------------------------------------------

export const MojingAuth = {
  /** POST /mojing/auth/logout */
  logout() {
    return request<unknown>({
      url: '/mojing/auth/logout',
      method: 'POST',
      data: {},
      custom: {
        auth: true,
        showLoading: false,
        showError: false,
        showSuccess: false,
      },
    })
  },

  /** POST /mojing/auth/refresh */
  refreshToken(refreshTokenValue: string) {
    return request<unknown>({
      url: '/mojing/auth/refresh',
      method: 'POST',
      data: { refresh_token: refreshTokenValue },
      custom: {
        showLoading: false,
        showError: false,
        showSuccess: false,
      },
    }).then(normalizeMojingAuthLoginResponse)
  },

  /** POST /mojing/user/mobile */
  rebindMobile(phone: string, code: string) {
    return request<unknown>({
      url: '/mojing/user/mobile',
      method: 'POST',
      data: { phone, code },
      custom: {
        auth: true,
        showLoading: false,
        showError: false,
        showSuccess: false,
      },
    })
  },

  /** POST /mojing/auth/verification-codes/send */
  sendVerificationCode(mobile: string, scene = 'login', customOverrides?: Partial<RequestCustom>) {
    return request<unknown>({
      url: '/mojing/auth/verification-codes/send',
      method: 'POST',
      data: {
        target_type: 'phone',
        target: mobile,
        scene,
      },
      custom: {
        loadingMsg: '发送中',
        showSuccess: true,
        successMsg: '验证码已发送',
        ...customOverrides,
      },
    }).then(normalizeSendVerificationResponse)
  },

  /**
   * POST /mojing/auth/login-by-sms — 验证码登录（自动注册）
   * @param customOverrides 页面自行 showLoading/toast 时可传 { showLoading: false, showError: false, showSuccess: false }
   */
  loginBySms(data: MojingAuthLoginBySmsReq, customOverrides?: Partial<RequestCustom>) {
    return request<unknown>({
      url: '/mojing/auth/phone-code-login',
      method: 'POST',
      data: {
        phone: data.mobile,
        code: data.code,
        client_platform: 'wechat_miniprogram',
      },
      custom: {
        showLoading: true,
        loadingMsg: '登录中',
        showSuccess: true,
        successMsg: '登录成功',
        ...customOverrides,
      },
    }).then(normalizeMojingAuthLoginResponse)
  },

  /**
   * POST /mojing/auth/weixin-mini-app-login — 微信小程序一键登录（自动注册）
   * 旧版为对象入参；字段与 Member 侧一致
   * 成功时令牌在返回值的 `data.accessToken`；Storage 由 request 层在 code===0 时自动写入。
   * @param customOverrides 页面自行 showLoading/toast 时可传 { showLoading: false, showError: false, showSuccess: false }
   */
  weixinMiniAppLogin(
    data: MojingAuthWeixinMiniAppLoginReq,
    customOverrides?: Partial<RequestCustom>,
  ) {
    return request<unknown>({
      url: '/mojing/auth/wechat-miniprogram-login',
      method: 'POST',
      data: {
        code: data.loginCode,
        phone_code: data.phoneCode,
        client_platform: 'wechat_miniprogram',
        client_id: data.state,
      },
      custom: {
        showLoading: true,
        loadingMsg: '登录中',
        showSuccess: true,
        successMsg: '登录成功',
        ...customOverrides,
      },
    }).then(normalizeMojingAuthLoginResponse)
  },
}

const authApi = {
  mojing: MojingAuth,
}

export default authApi

export type { ApiResponse } from '../utils/request'
