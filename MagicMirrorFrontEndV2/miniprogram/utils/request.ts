/**
 * HTTP API client built on `miniprogram-request` (`Http` over native `wx.request`).
 *
 * - URL normalization: dynamic `HTTP_BASE_URL` + `HTTP_API_PATH` + business path + query params
 * - Headers: Authorization (`Bearer`), `terminal`, `tenant-id`, `platform`, ngrok bypass
 * - Auth lifecycle: persists tokens on `/mojing/auth/*`, single-flight refresh + replay on 401/61
 * - Local private offline fixtures isolated cleanly under `mocks/local-private-mock.ts`
 */

import type {
  Http,
  HttpResponse,
} from 'miniprogram-request'
import { resolveHttpBaseUrl, USE_LOCAL_PRIVATE_MODE } from '../config/api'
import { shouldRefreshAccessToken } from './auth-response'
import { persistUserInfoFromAuthData } from './user-info'

export { shouldRefreshAccessToken }

export const TERMINAL_WECHAT_MINI_PROGRAM = 10
export const PLATFORM_HEADER = 'WechatMiniProgram'
export let HTTP_BASE_URL = resolveHttpBaseUrl()
export const HTTP_API_PATH = '/api'
export let DEFAULT_TENANT_ID = '1'

const TOKEN_KEY = 'token'
const TOKEN_KEY_ALT = 'accessToken'
const REFRESH_TOKEN_KEY = 'refresh-token'
const TENANT_STORAGE_KEY = 'tenant-id'
const AUTH_LOCK_KEY = 'auth-lock'
const AUTH_LOCK_TTL_MS = 1200
const DEFAULT_TIMEOUT_MS = 8000

export interface ApiResponse<T = unknown> {
  code: number
  msg: string
  message?: string
  data: T
  traceId?: string
  trace_id?: string
}

export interface RequestCustom {
  showSuccess?: boolean
  successMsg?: string
  showError?: boolean
  errorMsg?: string
  showLoading?: boolean
  loadingMsg?: string
  auth?: boolean
  isToken?: boolean
  refreshOnAuthFailure?: boolean
}

export interface RequestOptions {
  url: string
  method?: WechatMiniprogram.RequestOption['method']
  data?: Record<string, unknown> | unknown[] | string | ArrayBuffer
  params?: Record<string, string | number | boolean | undefined | null>
  header?: Record<string, string>
  custom?: RequestCustom
  timeout?: number
}

export interface RequestAuthHooks {
  isLogin?: () => boolean
  setToken?: (accessToken: string, refreshToken?: string) => void
  logout?: (silent?: boolean) => void
  navigateToLogin?: (redirectFullPath: string) => void
  loginPagePath?: string
}

interface InternalRequestExt {
  _custom?: Required<RequestCustom>
  _extraHeaders?: Record<string, string>
  _queryParams?: RequestOptions['params']
}

/** Error raised by `transformResponse` when HTTP status >= 400. */
export class HttpStatusError extends Error {
  readonly statusCode: number
  readonly data: unknown
  readonly response: HttpResponse

  constructor(statusCode: number, data: unknown, response: HttpResponse) {
    super(`HTTP ${statusCode}`)
    this.name = 'HttpStatusError'
    this.statusCode = statusCode
    this.data = data
    this.response = response
  }
}

let authHooks: RequestAuthHooks = {}

export function configureRequestAuth(hooks: RequestAuthHooks): void {
  authHooks = { ...authHooks, ...hooks }
}

export function setHttpBaseUrl(baseUrl: string): void {
  HTTP_BASE_URL = baseUrl.replace(/\/$/, '')
}

export function setDefaultTenantId(tenantId: string): void {
  DEFAULT_TENANT_ID = tenantId
}

export function getNgrokInterstitialBypassHeaders(): Record<string, string> {
  if (/\bngrok\b/i.test(HTTP_BASE_URL)) {
    return { 'ngrok-skip-browser-warning': 'true' }
  }
  return {}
}

const defaultCustom: Required<RequestCustom> = {
  showSuccess: false,
  successMsg: '',
  showError: true,
  errorMsg: '',
  showLoading: true,
  loadingMsg: '加载中',
  auth: false,
  isToken: true,
  refreshOnAuthFailure: true,
}

function mergeCustom(custom?: RequestCustom): Required<RequestCustom> {
  return { ...defaultCustom, ...custom }
}

let loadingCount = 0

function closeLoading(): void {
  if (loadingCount > 0) loadingCount--
  if (loadingCount === 0) {
    wx.hideLoading()
  }
}

function showLoadingOnce(title: string): void {
  loadingCount++
  if (loadingCount === 1) {
    wx.showLoading({ title, mask: true, fail: () => wx.hideLoading() })
  }
}

function shouldBlockAuthRedirect(): boolean {
  try {
    const last = Number(wx.getStorageSync(AUTH_LOCK_KEY) || 0)
    return Date.now() - last < AUTH_LOCK_TTL_MS
  } catch {
    return false
  }
}

function setAuthRedirectLock(): void {
  try {
    wx.setStorageSync(AUTH_LOCK_KEY, Date.now())
  } catch (err) { console.debug('[request]', err) }
}

function getCurrentFullPath(): string {
  try {
    const pages = getCurrentPages()
    const cur = pages[pages.length - 1] as WechatMiniprogram.Page.TrivialInstance | undefined
    const route = cur?.route
    const options = (cur?.options || {}) as Record<string, string>
    const query = Object.keys(options)
      .map((k) => `${k}=${options[k]}`)
      .join('&')
    if (!route) return '/pages/chat-detail/index'
    return '/' + route + (query ? `?${query}` : '')
  } catch {
    return '/pages/chat-detail/index'
  }
}

function navigateToLoginDefault(redirectFullPath: string): void {
  if (shouldBlockAuthRedirect()) return
  setAuthRedirectLock()
  const path = authHooks.loginPagePath ?? '/pages/phone-login/index'
  const redirect = encodeURIComponent(redirectFullPath || getCurrentFullPath())
  const targetUrl = `${path}?redirect=${redirect}`
  wx.navigateTo({
    url: targetUrl,
    fail: () => wx.redirectTo({ url: targetUrl }),
  })
}

function gotoLoginWithRedirect(redirectTarget = ''): void {
  const target = redirectTarget || getCurrentFullPath()
  const fn = authHooks.navigateToLogin ?? navigateToLoginDefault
  fn(target)
}

function isUserLoggedIn(): boolean {
  if (USE_LOCAL_PRIVATE_MODE) return true
  if (authHooks.isLogin) return authHooks.isLogin()
  return Boolean(getAccessToken())
}

export function normalizeBearer(token: string): string {
  const trimmed = token.trim()
  if (!trimmed) return ''
  return trimmed.startsWith('Bearer ') ? trimmed : `Bearer ${trimmed}`
}

export function getAccessToken(): string {
  if (USE_LOCAL_PRIVATE_MODE) {
    try {
      const raw = wx.getStorageSync(TOKEN_KEY)
      if (typeof raw === 'string' && raw.trim()) return raw.trim()
    } catch (err) { console.debug('[request]', err) }
    return 'local_private_token'
  }
  try {
    const raw = wx.getStorageSync(TOKEN_KEY)
    if (typeof raw === 'string' && raw.trim()) return raw.trim()
    const alt = wx.getStorageSync(TOKEN_KEY_ALT)
    if (typeof alt === 'string' && alt.trim()) return alt.trim()
    if (raw !== undefined && raw !== null && raw !== '') return String(raw).trim()
    return ''
  } catch {
    return ''
  }
}

export function getRefreshToken(): string {
  try {
    const t = wx.getStorageSync(REFRESH_TOKEN_KEY)
    return typeof t === 'string' ? t : ''
  } catch {
    return ''
  }
}

export function getTenantId(): string {
  try {
    const id = wx.getStorageSync(TENANT_STORAGE_KEY)
    if (id !== undefined && id !== null && id !== '') return String(id)
  } catch (err) { console.debug('[request]', err) }
  return DEFAULT_TENANT_ID
}

import { unwrapHotGoResult } from './type-guards'

function normalizeApiResponse(body: ApiResponse): ApiResponse {
  if (body && typeof body === 'object' && body.msg === undefined && typeof body.message === 'string') {
    return { ...body, msg: body.message }
  }
  return body
}

function trySaveTokenFromLoginResponse(url: string, body: ApiResponse): void {
  if (body.code !== 0 || !body.data || typeof body.data !== 'object' || body.data === null) return
  if (!url.includes('/member/auth/') && !url.includes('/mojing/auth/')) return

  const d = unwrapHotGoResult(body.data)
  const accessToken = d.accessToken ?? d.access_token
  if (typeof accessToken !== 'string' || !accessToken) return

  const refreshTokenRaw = d.refreshToken ?? d.refresh_token
  const refreshToken = typeof refreshTokenRaw === 'string' ? refreshTokenRaw : undefined
  try {
    wx.setStorageSync(TOKEN_KEY, accessToken)
    if (refreshToken) {
      wx.setStorageSync(REFRESH_TOKEN_KEY, refreshToken)
    }
    persistUserInfoFromAuthData(d)
  } catch (err) { console.debug('[request]', err) }
  authHooks.setToken?.(accessToken, refreshToken)
}

function mapHttpStatusToMessage(statusCode: number, loggedIn: boolean): string {
  switch (statusCode) {
    case 400:
      return '请求错误'
    case 401:
      return loggedIn ? '您的登陆已过期' : '请先登录'
    case 403:
      return '拒绝访问'
    case 404:
      return '请求出错'
    case 408:
      return '请求超时'
    case 429:
      return '请求频繁, 请稍后再访问'
    case 500:
      return '服务器开小差啦,请稍后再试~'
    case 501:
      return '服务未实现'
    case 502:
      return '网络错误'
    case 503:
      return '服务不可用'
    case 504:
      return '网络超时'
    case 505:
      return 'HTTP 版本不受支持'
    default:
      return '网络请求出错'
  }
}

function handleAuthorized(): Promise<never> {
  const loggedIn = isUserLoggedIn()
  authHooks.logout?.(true)
  gotoLoginWithRedirect(getCurrentFullPath())
  const err = new Error(loggedIn ? '您的登陆已过期' : '请先登录') as Error & ApiResponse
  err.code = 401
  err.msg = err.message
  return Promise.reject(err)
}

function appendQueryParams(
  url: string,
  params?: RequestOptions['params'],
): string {
  if (!params) return url
  const entries: string[] = []
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue
    entries.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`)
  }
  if (entries.length === 0) return url
  return `${url}${url.includes('?') ? '&' : '?'}${entries.join('&')}`
}

export function resolveRequestUrl(url: string, params?: RequestOptions['params']): string {
  const raw = String(url || '')
  let resolved = raw
  if (!/^https?:\/\//i.test(raw)) {
    const base = `${HTTP_BASE_URL.replace(/\/$/, '')}${HTTP_API_PATH}`
    const normalizedPath = raw.startsWith('/') ? raw : `/${raw}`
    resolved = `${base}${normalizedPath}`
  }
  return appendQueryParams(resolved, params)
}

function buildRequestHeaders(
  custom: Required<RequestCustom>,
  extra?: Record<string, string>,
): Record<string, string> {
  const extraSafe = { ...(extra || {}) }
  delete extraSafe.Authorization
  delete extraSafe.authorization

  const header: Record<string, string> = {
    Accept: '*/*',
    'Content-Type': 'application/json;charset=UTF-8',
    platform: PLATFORM_HEADER,
    ...extraSafe,
  }

  if (custom.isToken) {
    const rawToken = getAccessToken()
    if (rawToken) {
      header.Authorization = normalizeBearer(rawToken)
    }
  }

  header.terminal = String(TERMINAL_WECHAT_MINI_PROGRAM)
  header['tenant-id'] = getTenantId()
  Object.assign(header, getNgrokInterstitialBypassHeaders())
  return header
}

function parseJsonResponse(data: unknown): ApiResponse {
  if (typeof data === 'object' && data !== null && 'code' in (data as Record<string, unknown>)) {
    return normalizeApiResponse(data as ApiResponse)
  }

  if (typeof data === 'object' && data !== null) {
    try {
      return normalizeApiResponse(JSON.parse(JSON.stringify(data)) as ApiResponse)
    } catch (err) { console.debug('[request]', err) }
  }

  const raw = typeof data === 'string' ? data.trim() : String(data ?? '')
  if (!raw) {
    throw new Error('响应体为空，无法解析为 JSON')
  }
  if (raw.startsWith('<') || /<!DOCTYPE/i.test(raw)) {
    throw new Error(
      '响应为 HTML 而非 JSON（常见于 ngrok 免费域名验证页、网关错误页或反代未指到后端）',
    )
  }
  if (raw === '[object Object]') {
    throw new Error('响应格式异常（缺少业务 code 字段）')
  }

  try {
    return normalizeApiResponse(JSON.parse(raw) as ApiResponse)
  } catch {
    throw new Error(`响应非合法 JSON，片段：${raw.slice(0, 120)}`)
  }
}

let cachedHttpClient: Http<InternalRequestExt> | null = null

/** Lazily instantiate `miniprogram-request` `Http` client on first HTTP call. */
export function getHttpClient(): Http<InternalRequestExt> {
  if (cachedHttpClient) return cachedHttpClient
  const { Http: HttpCtor } = require('miniprogram-request') as typeof import('miniprogram-request')
  cachedHttpClient = new HttpCtor<InternalRequestExt>(
    {
      retry: 0,
      disableOnline: true,
      responseType: 'text',
      transformSend(options) {
        const ext = options as typeof options & InternalRequestExt
        const custom = ext._custom || mergeCustom()
        const method = String(options.method || 'GET').toUpperCase() as NonNullable<WechatMiniprogram.RequestOption['method']>
        const data =
          method === 'GET' || method === 'HEAD' || method === 'OPTIONS'
            ? undefined
            : options.data
        return {
          url: resolveRequestUrl(options.url, ext._queryParams),
          method,
          data: data as string | object | ArrayBuffer,
          header: buildRequestHeaders(custom, ext._extraHeaders),
          dataType: '其他',
          responseType: 'text',
          timeout: options.timeout ?? DEFAULT_TIMEOUT_MS,
        } as ReturnType<Http<InternalRequestExt>['Defaults']['transformSend']>
      },
      transformResponse(res) {
        const statusCode = typeof res.statusCode === 'number' ? res.statusCode : 200
        if (statusCode >= 400) {
          throw new HttpStatusError(statusCode, res.data, res)
        }
        return res
      },
    },
    ((wxOpts) => wx.request(wxOpts as unknown as WechatMiniprogram.RequestOption)) as ConstructorParameters<typeof Http<InternalRequestExt>>[1],
  )
  return cachedHttpClient
}

let inFlightRefreshPromise: Promise<boolean> | null = null

async function executeRefreshTokenApi(refreshTokenValue: string): Promise<boolean> {
  try {
    const custom = mergeCustom({ showLoading: false, showError: false, isToken: false })
    const res = await getHttpClient().request<HttpResponse>({
      url: '/mojing/auth/refresh',
      method: 'POST',
      data: { refresh_token: refreshTokenValue },
      timeout: DEFAULT_TIMEOUT_MS,
      _custom: custom,
    })
    const body = parseJsonResponse(res.data)
    trySaveTokenFromLoginResponse('/mojing/auth/refresh', body)
    return body.code === 0 && Boolean(getAccessToken())
  } catch (err) {
    console.warn('[request] refreshAccessToken failed', err)
    return false
  }
}

/**
 * Single-flight token refresh shared by HTTP requests, SSE chat streams, and file uploads.
 */
export async function refreshAccessTokenForRequest(): Promise<boolean> {
  if (inFlightRefreshPromise) {
    return inFlightRefreshPromise
  }
  const rt = getRefreshToken()
  if (!rt) return false

  inFlightRefreshPromise = executeRefreshTokenApi(rt).finally(() => {
    inFlightRefreshPromise = null
  })
  return inFlightRefreshPromise
}

/**
 * 统一的带单飞 401/61 Token 刷新重放的 wx.uploadFile 包装器。
 */
export async function uploadFileWithAuthRefresh(options: {
  url: string
  filePath: string
  name?: string
  formData?: Record<string, string>
  timeout?: number
  buildHeaders: () => Record<string, string>
  shouldRefreshBody?: (res: WechatMiniprogram.UploadFileSuccessCallbackResult) => boolean
}): Promise<WechatMiniprogram.UploadFileSuccessCallbackResult> {
  const execOnce = () =>
    new Promise<WechatMiniprogram.UploadFileSuccessCallbackResult>((resolve, reject) => {
      wx.uploadFile({
        url: options.url,
        filePath: options.filePath,
        name: options.name || 'file',
        formData: options.formData,
        timeout: options.timeout,
        header: options.buildHeaders(),
        success: resolve,
        fail: reject,
      })
    })

  const first = await execOnce()
  const needRefresh =
    first.statusCode === 401
    || (options.shouldRefreshBody ? options.shouldRefreshBody(first) : false)
  if (needRefresh) {
    const refreshed = await refreshAccessTokenForRequest()
    if (refreshed && getAccessToken()) {
      return execOnce()
    }
  }
  return first
}

function isRefreshEndpoint(url: string): boolean {
  return url.includes('/member/auth/refresh-token') || url.includes('/mojing/auth/refresh')
}

async function applyBusinessCodeHandling<T>(
  body: ApiResponse<T>,
  custom: Required<RequestCustom>,
  options: RequestOptions,
  allowAuthReplay: boolean,
  onBeforeToast?: () => void,
): Promise<ApiResponse<T>> {
  if (body.code !== 0) {
    if (
      allowAuthReplay
      && custom.refreshOnAuthFailure
      && !isRefreshEndpoint(options.url)
      && shouldRefreshAccessToken(body.code, body.msg ?? body.message)
    ) {
      const ok = await refreshAccessTokenForRequest()
      if (!ok) return handleAuthorized()
      return executeHttpRequest<T>(options, custom, false, onBeforeToast)
    }
    if (custom.showError) {
      onBeforeToast?.()
      wx.showToast({
        title: body.msg || custom.errorMsg || '服务器开小差啦,请稍后再试~',
        icon: 'none',
        mask: true,
      })
    }
  } else if (custom.showSuccess && custom.successMsg !== '') {
    onBeforeToast?.()
    wx.showToast({ title: custom.successMsg, icon: 'none' })
  }
  return body
}

async function executeHttpRequest<T>(
  options: RequestOptions,
  custom: Required<RequestCustom>,
  allowAuthReplay: boolean,
  onBeforeToast?: () => void,
): Promise<ApiResponse<T>> {
  const method = String(options.method || 'GET').toUpperCase() as NonNullable<WechatMiniprogram.RequestOption['method']>
  const requestBody =
    method === 'GET' || method === 'HEAD' || method === 'OPTIONS'
      ? undefined
      : (options.data !== undefined ? options.data : {})

  try {
    const res = await getHttpClient().request<HttpResponse>({
      url: options.url,
      method,
      data: requestBody,
      timeout: options.timeout ?? DEFAULT_TIMEOUT_MS,
      _custom: custom,
      _extraHeaders: options.header,
      _queryParams: options.params,
    })
    const body = parseJsonResponse(res.data) as ApiResponse<T>
    body.traceId = typeof body.trace_id === 'string' ? body.trace_id.trim() : ''
    trySaveTokenFromLoginResponse(options.url, body)
    return applyBusinessCodeHandling(body, custom, options, allowAuthReplay, onBeforeToast)
  } catch (err) {
    if (err instanceof HttpStatusError) {
      const sc = err.statusCode
      if (
        sc === 401
        && allowAuthReplay
        && custom.refreshOnAuthFailure
        && !isRefreshEndpoint(options.url)
      ) {
        const ok = await refreshAccessTokenForRequest()
        if (ok) {
          return executeHttpRequest<T>(options, custom, false, onBeforeToast)
        }
        return handleAuthorized()
      }
      const msg = mapHttpStatusToMessage(sc, isUserLoggedIn())
      if (custom.showError) {
        let serverMsg = ''
        try {
          serverMsg = parseJsonResponse(err.data).msg
        } catch {
          serverMsg = ''
        }
        onBeforeToast?.()
        wx.showToast({ title: serverMsg || msg, icon: 'none', mask: true })
      }
      throw new Error(`${msg}（HTTP ${sc}）`)
    }

    if (err && typeof err === 'object' && ('errMsg' in err || 'timeout' in err)) {
      const record = err as { errMsg?: unknown; timeout?: unknown }
      const errMsg = typeof record.errMsg === 'string' && record.errMsg ? record.errMsg : '网络请求出错'
      const isTimeout = record.timeout === true || errMsg.toLowerCase().includes('timeout')
      const toastMsg = isTimeout ? '请求超时' : '网络请求出错'
      if (custom.showError) {
        onBeforeToast?.()
        wx.showToast({ title: toastMsg, icon: 'none', mask: true })
      }
      throw new Error(errMsg)
    }

    const detail = err instanceof Error ? err.message : '响应解析失败'
    console.error('[request] 解析失败', method, options.url, detail)
    throw err
  }
}

export default function request<T = unknown>(options: RequestOptions): Promise<ApiResponse<T>> {
  if (USE_LOCAL_PRIVATE_MODE) {
    return import('../mocks/local-private-mock').then((mod) =>
      mod.handleLocalPrivateMockRequest<T>(options),
    )
  }

  const custom = mergeCustom(options.custom)

  if (custom.auth && !isUserLoggedIn()) {
    gotoLoginWithRedirect(getCurrentFullPath())
    return Promise.reject(new Error('需要登录'))
  }

  let loadingClosed = false
  const ensureLoadingClosed = () => {
    if (!custom.showLoading || loadingClosed) return
    loadingClosed = true
    closeLoading()
  }

  if (custom.showLoading) {
    showLoadingOnce(custom.loadingMsg)
  }

  return executeHttpRequest<T>(options, custom, true, ensureLoadingClosed).finally(() => {
    ensureLoadingClosed()
  })
}

export function isLikelyNetworkFailure(err: unknown): boolean {
  if (!err) return false
  const raw =
    err instanceof Error
      ? `${err.message} ${err.name}`
      : typeof err === 'string'
        ? err
        : JSON.stringify(err)
  const msg = raw.toLowerCase()
  return (
    msg.includes('request:fail')
    || msg.includes('err_network')
    || msg.includes('econnaborted')
    || msg.includes('fail net')
    || msg.includes('offline')
    || msg.includes('network')
    || msg.includes('timeout')
    || msg.includes('超时')
    || msg.includes('网络')
  )
}

export function toastNetworkUnavailable(): void {
  wx.showToast({ title: '网络不可用', icon: 'none' })
}

export function isDeviceOfflineNetworkType(networkType: string): boolean {
  return networkType === 'none' || networkType === 'offline'
}
