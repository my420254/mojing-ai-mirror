/**
 * 会员用户个人中心：
 * - GET `/mojing/user/profile`
 * - POST `/mojing/user/profile`
 * - POST `/mojing/user/avatar` — multipart `file`，上传后写入用户头像
 * - POST `/mojing/media/assets/upload` — 护肤柜上传
 */

import request, {
  PLATFORM_HEADER,
  TERMINAL_WECHAT_MINI_PROGRAM,
  getAccessToken,
  getNgrokInterstitialBypassHeaders,
  getTenantId,
  normalizeBearer,
  resolveRequestUrl,
  type ApiResponse,
} from '../utils/request'
import { mergeStoredUserProfile } from '../utils/user-info'
import { stripClientTraceHeader } from '../utils/trace-id'
import {
  asRecord,
  optionalTrimmedString as stringValue,
  unwrapHotGoResult,
} from '../utils/type-guards'

/** 与 `AppMemberUserInfoRespVO` 字段一致 */
export interface AppMemberUserInfoRespVO {
  id?: number | string
  nickname?: string
  avatar?: string
  mobile?: string
  sex?: number
  /**
   * 芋道 Jackson：`LocalDateTime` 默认序列化为**毫秒时间戳**（见 `TimestampLocalDateTimeSerializer`）
   */
  birthday?: string | number
  point?: number
  experience?: number
  /** 与后端 `AppMemberUserInfoRespVO.subscribeMessageNotify` 一致 */
  subscribeMessageNotify?: boolean
  /**
   * 账号状态（后端需在 VO 中返回；当前仓库 Java VO 可能尚未加字段，小程序侧先做兼容）。
   * 冷静期示例：`canceling`
   */
  status?: string | number
}

/** 与 `AppMemberUserUpdateReqVO` 一致；未修改的字段可不传（由服务端/MP 更新策略处理） */
export interface AppMemberUserUpdateReq {
  nickname?: string
  /** 须为可访问的 http(s) URL，与上传接口返回一致 */
  avatar?: string
  sex?: number
  /** 须为毫秒时间戳，与后端 `AppMemberUserUpdateReqVO` 说明一致 */
  birthday?: number
}

/** `yyyy-MM-dd` → 当日 0 点本地时区的毫秒时间戳，供更新生日 */
function memberBirthdayIsoToApiMillis(isoDate: string): number {
  const m = isoDate.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!m) {
    throw new Error('生日格式无效')
  }
  const y = Number(m[1])
  const mo = Number(m[2])
  const d = Number(m[3])
  return new Date(y, mo - 1, d, 0, 0, 0, 0).getTime()
}

const INFRA_FILE_UPLOAD_PATH = '/mojing/media/assets/upload'

function normalizeMojingProfileResponse(resp: ApiResponse<unknown>): ApiResponse<AppMemberUserInfoRespVO> {
  const result = unwrapHotGoResult(resp.data)
  const profile = asRecord(result.profile)
  const identity = asRecord(result.identity_summary)
  const data: AppMemberUserInfoRespVO = {
    id: stringValue(result.user_id),
    nickname: stringValue(profile.nickname),
    avatar: stringValue(profile.avatar_url),
    mobile: stringValue(identity.mobile_masked),
    subscribeMessageNotify:
      typeof profile.subscribe_message_notify === 'boolean'
        ? profile.subscribe_message_notify
        : undefined,
  }
  mergeStoredUserProfile({
    nickname: data.nickname,
    avatar: data.avatar,
  })
  return { ...resp, data }
}

function buildUploadHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    ...getNgrokInterstitialBypassHeaders(),
    Accept: '*/*',
    platform: PLATFORM_HEADER,
    terminal: String(TERMINAL_WECHAT_MINI_PROGRAM),
    'tenant-id': getTenantId(),
  }
  const token = getAccessToken()
  if (token) {
    headers.Authorization = normalizeBearer(token)
  }
  return stripClientTraceHeader(headers)
}

function parseUploadFileBodyAsJson<T>(res: WechatMiniprogram.UploadFileSuccessCallbackResult): ApiResponse<T> {
  const sc = res.statusCode
  if (typeof sc === 'number' && (sc < 200 || sc >= 300)) {
    const body = String(res.data ?? '')
    const isHtml = body.trimStart().startsWith('<')
    throw new Error(
      isHtml ? `上传失败（HTTP ${sc}，服务返回了错误页）` : `上传失败（HTTP ${sc}）`,
    )
  }
  const raw = res.data
  if (typeof raw !== 'string') {
    throw new Error('上传失败：响应类型异常')
  }
  const trimmed = raw.trim()
  if (!trimmed) {
    throw new Error('上传失败：响应为空')
  }
  if (trimmed.startsWith('<')) {
    throw new Error('上传失败：服务返回了 HTML 而非 JSON')
  }
  try {
    return JSON.parse(trimmed) as ApiResponse<T>
  } catch {
    throw new Error('上传失败：无法解析 JSON')
  }
}

/** GET /mojing/user/profile */
export function getMemberUserInfo() {
  return request<Record<string, unknown>>({
    url: '/mojing/user/profile',
    method: 'GET',
    custom: {
      auth: true,
      showLoading: false,
      showError: false,
    },
  }).then(normalizeMojingProfileResponse)
}

/** POST /mojing/user/profile */
function updateMemberUser(data: AppMemberUserUpdateReq) {
  return request<Record<string, unknown>>({
    url: '/mojing/user/profile',
    method: 'POST',
    data: {
      nickname: data.nickname,
      avatar_url: data.avatar,
    },
    custom: {
      auth: true,
      showLoading: false,
      showError: false,
    },
  }).then((resp) => {
    const normalized = normalizeMojingProfileResponse(resp)
    return {
      ...normalized,
      data: normalized.code === 0,
    } as ApiResponse<boolean>
  })
}

/**
 * 撤销注销申请（冷静期内）。
 * 后端需在 `AppMemberUserController` 等增加对应 POST/PUT 后，将 url 改为实际路径。
 * 未实现时请求会失败，弹窗内会提示用户。
 */
export function revokeMemberAccountCancellation() {
  return request<boolean>({
    url: '/member/user/cancel-revoke',
    method: 'POST',
    data: {},
    custom: {
      auth: true,
      showLoading: true,
      showError: false,
    },
  })
}

/**
 * POST /mojing/user/cancel — 一键账号注销与隐私清零（G-SEC-03）
 */
export function cancelMemberAccount() {
  return request<{ cancelled?: boolean; deleted?: boolean }>({
    url: '/mojing/user/cancel',
    method: 'POST',
    data: {},
    timeout: 15000,
    custom: {
      auth: true,
      showLoading: true,
      loadingMsg: '正在注销账号',
      showError: false,
    },
  })
}

/**
 * 先 GET 当前会员资料，再带上 patch 中未出现的 avatar/sex/birthday，避免 `updateById` 把未传字段写成 null。
 */
export async function updateMemberUserPreservingFields(patch: AppMemberUserUpdateReq) {
  const body: AppMemberUserUpdateReq = { ...patch }
  try {
    const cur = await getMemberUserInfo()
    if (cur.code === 0 && cur.data) {
      const u = cur.data
      if (body.nickname === undefined) {
        const n = (u.nickname || '').trim()
        if (n) body.nickname = n
      }
      if (body.avatar === undefined) {
        const av = (u.avatar || '').trim()
        if (/^https?:\/\//i.test(av)) body.avatar = av
      }
      if (body.sex === undefined && u.sex != null) body.sex = u.sex
      if (body.birthday === undefined && u.birthday != null && u.birthday !== '') {
        if (typeof u.birthday === 'number' && Number.isFinite(u.birthday)) {
          body.birthday = u.birthday
        } else {
          const s = String(u.birthday).trim()
          if (/^\d{10,}$/.test(s)) {
            body.birthday = Number(s)
          } else {
            const iso = s.match(/^(\d{4}-\d{2}-\d{2})/)
            if (iso) body.birthday = memberBirthdayIsoToApiMillis(iso[1])
          }
        }
      }
    }
  } catch (err) { console.debug('[member-user]', err) }
  return updateMemberUser(body)
}

/**
 * POST /mojing/user/avatar — 上传图片并保存为当前用户头像。
 * 成功时 data 为可展示的 https 头像地址。
 */
export function uploadMemberAvatar(filePath: string): Promise<ApiResponse<string>> {
  if (!filePath) {
    return Promise.reject(new Error('filePath is required'))
  }
  if (!getAccessToken()) {
    return Promise.reject(new Error('未登录，无法上传'))
  }
  const url = resolveRequestUrl('/mojing/user/avatar')
  const header = buildUploadHeaders()
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url,
      filePath,
      name: 'file',
      header,
      success(res) {
        try {
          const body = parseUploadFileBodyAsJson<unknown>(res)
          const avatarURL = avatarURLFromUploadBody(body)
          if (body.code !== 0) {
            resolve({ ...body, data: avatarURL, msg: body.msg || body.message || '上传失败' })
            return
          }
          if (!avatarURL) {
            resolve({ ...body, code: body.code === 0 ? -1 : body.code, data: '', msg: '头像地址无效' })
            return
          }
          resolve({ ...body, data: avatarURL })
        } catch (e) {
          reject(e)
        }
      },
      fail: reject,
    })
  })
}

function extractUploadMediaUrl(body: ApiResponse<unknown>): string {
  if (typeof body.data === 'string' && /^https?:\/\//i.test(body.data.trim())) {
    return body.data.trim()
  }
  const root = asRecord(body.data)
  const result = unwrapHotGoResult(body.data)
  const asset = asRecord(result.asset ?? root.asset)
  const profile = asRecord(result.profile)
  const candidates = [
    asset.media_url,
    asset.stable_url,
    profile.avatar_url,
    result.avatar_url,
    result.stable_url,
    result.media_url,
    result.url,
    root.stable_url,
    root.avatar_url,
    root.media_url,
    root.url,
  ]
  for (const value of candidates) {
    if (typeof value === 'string' && /^https?:\/\//i.test(value.trim())) {
      return value.trim()
    }
  }
  return ''
}

function avatarURLFromUploadBody(body: ApiResponse<unknown>): string {
  return extractUploadMediaUrl(body)
}

/**
 * POST /mojing/media/assets/upload — `wx.uploadFile`，字段名 `file`
 */
export function uploadInfraFile(options: { filePath: string; directory?: string }): Promise<ApiResponse<string>> {
  const { filePath, directory } = options
  if (!filePath) {
    return Promise.reject(new Error('filePath is required'))
  }
  if (!getAccessToken()) {
    return Promise.reject(new Error('未登录，无法上传'))
  }
  const url = resolveRequestUrl(INFRA_FILE_UPLOAD_PATH)
  const header = buildUploadHeaders()

  const formData: Record<string, string> = {
    source_type: directory === 'skincare' ? 'app_cabinet_upload' : (directory || 'app_cabinet_upload'),
  }
  if (directory) {
    formData.directory = directory
  }

  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url,
      filePath,
      name: 'file',
      formData,
      header,
      success(res) {
        try {
          const parsed = parseUploadFileBodyAsJson<unknown>(res)
          const uploadedUrl = extractUploadMediaUrl(parsed)
          resolve({
            ...parsed,
            data: uploadedUrl,
          })
        } catch (e) {
          reject(e)
        }
      },
      fail: reject,
    })
  })
}
