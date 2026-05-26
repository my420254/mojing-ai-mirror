/**
 * 对话 API —— yudao-module-mojing 中与「小程序 AI 聊天」相关的 Controller 与约定
 *
 * ## 本模块内 Chat 相关 Controller（仅 app 包）
 * - {@link cn.iocoder.yudao.module.mojing.controller.app.chat.AppChatController} → `/chat`
 * - {@link cn.iocoder.yudao.module.mojing.controller.app.chat.AppGuestChatController} → `/guest/chat`
 *
 * ## 另：与「大模型聊天」转发相关（火山 → Agent，非小程序会话 VO）
 * - {@link cn.iocoder.yudao.module.mojing.controller.app.agent.AppAgentForwardController} → `/agent/forward/v1/chat/completions`（SSE）
 *
 * ## 接口清单（均再加前缀 HTTP_API_PATH，一般为 `/app-api`）
 *
 * **已登录 `/chat`**
 * - POST `/chat/message/send` — SSE 流式（见下）
 * - POST `/chat/quick-question`
 * - POST `/chat/image/upload` — multipart `file`，可选 query/form `sessionId`
 * - POST `/chat/voice/upload` — multipart `file`，可选 `duration`、`sessionId`
 * - GET `/chat/history` — query: `sessionId`, `pageNo`, `pageSize`
 * - POST `/chat/session/create`
 * - GET `/chat/session/list` — query: `pageNo`, `pageSize`, `type`
 * - DELETE `/chat/session/delete` — query: `sessionId`
 *
 * **游客 `/guest/chat`**（游客发送需请求头 `X-Guest-Id`）
 * - POST `/guest/chat/session/create`
 * - POST `/guest/chat/message/send` — SSE
 * - GET `/guest/chat/history`
 *
 * ## send（发送）接口形态说明
 * - Controller 使用 `produces = "text/event-stream"`，`HttpServletResponse` 写入流，**不是** `CommonResult` JSON。
 * - 实现类 `ChatMessageServiceImpl#sendMessageViaAgentStreaming` 直接向 `OutputStream` 写 SSE 数据；**代码库中未使用** `SseEmitter` **或** `Flux`（Reactive）。
 * - 因此：前端需按 **Server-Sent Events (SSE)** 解析，而非期待单次 JSON body。
 *
 * ## 请求封装
 * - JSON：使用 `../utils/request` 的 `request()`
 * - SSE：`wx.request` + `enableChunked` + `arraybuffer`（与旧版 uniapp 一致）
 * - 上传：`wx.uploadFile`
 */

import request, {
  HTTP_API_PATH,
  HTTP_BASE_URL,
  PLATFORM_HEADER,
  TERMINAL_WECHAT_MINI_PROGRAM,
  getAccessToken,
  getNgrokInterstitialBypassHeaders,
  getTenantId,
  refreshAccessTokenForRequest,
  type ApiResponse,
  type RequestCustom,
} from '../utils/request'
import { sseDiag } from '../utils/sse-diagnostics'

// ---------------------------------------------------------------------------
// 路径（与后端 @RequestMapping + 方法映射一致）
// ---------------------------------------------------------------------------

/** POST /chat/message/send — produces text/event-stream */
export const CHAT_MESSAGE_SEND_PATH = '/chat/message/send'

/** POST /guest/chat/message/send — produces text/event-stream */
export const GUEST_CHAT_MESSAGE_SEND_PATH = '/guest/chat/message/send'

/**
 * POST `/agent/forward/v1/chat/completions` — AppAgentForwardController，SSE；
 * 请求体为火山/第三方 OpenAI 形态 JSON，**非** ChatAgentMessageSendReqVO。
 */
export const AGENT_FORWARD_V1_CHAT_COMPLETIONS_PATH = '/agent/forward/v1/chat/completions'

const CHAT_IMAGE_UPLOAD_PATH = '/chat/image/upload'
const CHAT_VOICE_UPLOAD_PATH = '/chat/voice/upload'

/**
 * `wx.uploadFile` 的 success 回调里，**必须先看 statusCode** 再 `JSON.parse`：
 * 网关 503/502 等常返回 HTML，解析会得到 `Unexpected token <`。
 */
function parseUploadFileSuccessBodyAsJson<T>(res: WechatMiniprogram.UploadFileSuccessCallbackResult): ApiResponse<T> {
  const sc = res.statusCode
  if (typeof sc === 'number' && (sc < 200 || sc >= 300)) {
    const body = String(res.data ?? '')
    const isHtml = body.trimStart().startsWith('<')
    throw new Error(
      isHtml
        ? `上传失败（HTTP ${sc}，服务返回了错误页）`
        : `上传失败（HTTP ${sc}）`,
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

/** 后端 `LocalDateTime` JSON 序列化一般为 ISO-8601 字符串 */
export type JsonLocalDateTime = string

// ---------------------------------------------------------------------------
// ReqVO / RespVO（与 `controller/app/chat/vo/*.java` 字段名一致）
// ---------------------------------------------------------------------------

/**
 * ChatAgentMessageSendReqVO —— POST `/chat/message/send`、POST `/guest/chat/message/send` 的 JSON body
 * （当前流式发送均使用该 VO；旧版 ChatMessageSendReqVO 字段更多，见下）
 */
export interface ChatAgentMessageSendReqVO {
  sessionId: string
  messageType: string
  content?: string
  imageUrl?: string
  voiceUrl?: string
  voiceDuration?: number
  analysisId?: string
}

/**
 * ChatMessageSendReqVO —— 早期「发送消息」VO，当前 AppChatController 流式接口已改用 ChatAgentMessageSendReqVO；
 * 保留类型供兼容或其它调用场景。
 */
export interface ChatMessageSendReqVO {
  sessionId: string
  messageType: string
  content?: string
  imageUrl?: string
  thumbnailUrl?: string
  width?: number
  height?: number
  voiceUrl?: string
  voiceDuration?: number
  voiceText?: string
}

/**
 * ChatMessageSendRespVO —— 对应非流式 JSON 返回形态；**流式 send 不使用此结构**（响应体为 SSE 文本流）。
 */
export interface ChatMessageSendRespVO {
  messageId?: string
  sessionId?: string
  senderType?: string
  messageType?: string
  content?: string
  sendTime?: JsonLocalDateTime
}

/** ChatSessionCreateReqVO */
export interface ChatSessionCreateReqVO {
  deviceId?: number | null
  type?: number
  title?: string
}

/** AppGuestChatController.GuestChatSessionCreateReqVO —— 仅 `title` 可选 */
export interface GuestChatSessionCreateReqVO {
  title?: string
}

/** ChatSessionCreateRespVO */
export interface ChatSessionCreateRespVO {
  sessionId: string
  title?: string
}

/** QuickQuestionReqVO */
export interface QuickQuestionReqVO {
  sessionId: string
  questionId: string
}

/** QuickQuestionRespVO */
export interface QuickQuestionRespVO {
  messageId?: string
  content?: string
}

/** ChatImageUploadRespVO —— 与 `AppChatController#uploadImage` / `ChatMessageServiceImpl#uploadImage` 一致 */
export interface ChatImageUploadRespVO {
  /** 对象存储上的 **http(s) 短链接**，用于 message/send 的 `imageUrl` */
  imageUrl?: string
  /** 若后端改为返回文件 ID 而非直链，需在前端拼 URL 后再传入 send（当前 Java 实现只设 imageUrl） */
  fileId?: string
  thumbnailUrl?: string
  width?: number
  height?: number
}

/** ChatVoiceUploadRespVO */
export interface ChatVoiceUploadRespVO {
  voiceUrl: string
  duration?: number
  voiceText?: string
}

/** ChatMessageVO */
export interface ChatMessageVO {
  messageId?: string
  senderType?: string
  messageType?: string
  content?: string
  imageUrl?: string
  thumbnailUrl?: string
  voiceUrl?: string
  voiceDuration?: number
  voiceText?: string
  width?: number
  height?: number
  sendTime?: JsonLocalDateTime
  isStructured?: boolean
}

/** ChatHistoryRespVO */
export interface ChatHistoryRespVO {
  total?: number
  list?: ChatMessageVO[]
}

/** ChatSessionVO.LastMessageVO */
export interface ChatSessionLastMessageVO {
  content?: string
  messageType?: string
  sendTime?: JsonLocalDateTime
}

/** ChatSessionVO */
export interface ChatSessionVO {
  sessionId?: string
  title?: string
  type?: number
  status?: number
  deviceId?: number
  deviceName?: string
  lastMessage?: ChatSessionLastMessageVO
  createTime?: JsonLocalDateTime
  updateTime?: JsonLocalDateTime
}

/** ChatSessionListRespVO */
export interface ChatSessionListRespVO {
  total?: number
  list?: ChatSessionVO[]
}

/** GET `/chat/history`、`/guest/chat/history` query（字段名与 @RequestParam 一致） */
export interface ChatHistoryQuery {
  sessionId: string
  pageNo?: number
  pageSize?: number
}

/** GET `/chat/session/list` query */
export interface ChatSessionListQuery {
  pageNo?: number
  pageSize?: number
  type?: number
}

// ---------------------------------------------------------------------------
// 兼容旧命名（与本文件此前导出名一致）
// ---------------------------------------------------------------------------

/** @deprecated 请优先使用 ChatAgentMessageSendReqVO */
export type ChatAgentMessageSendReq = ChatAgentMessageSendReqVO
/** @deprecated 请优先使用 ChatSessionCreateReqVO */
export type ChatSessionCreateReq = ChatSessionCreateReqVO
/** @deprecated 请优先使用 QuickQuestionReqVO */
export type QuickQuestionReq = QuickQuestionReqVO
/** @deprecated 请优先使用 QuickQuestionRespVO */
export type QuickQuestionRespData = QuickQuestionRespVO
/** @deprecated 请优先使用 ChatSessionCreateRespVO */
export type ChatSessionCreateRespData = ChatSessionCreateRespVO
/** @deprecated 请优先使用 ChatImageUploadRespVO */
export type ChatImageUploadRespData = ChatImageUploadRespVO
/** @deprecated 请优先使用 ChatVoiceUploadRespVO */
export type ChatVoiceUploadRespData = ChatVoiceUploadRespVO
/** @deprecated 请优先使用 ChatHistoryRespVO */
export type ChatHistoryData = ChatHistoryRespVO
/** @deprecated 请优先使用 ChatSessionListRespVO */
export type ChatSessionListData = ChatSessionListRespVO

// ---------------------------------------------------------------------------
// 游客：X-Guest-Id（与 AppGuestChatController.HEADER_GUEST_ID 一致）
// ---------------------------------------------------------------------------

export const GUEST_ID_STORAGE_KEY = 'mojing-guest-id'

export function getOrCreateGuestId(): string {
  try {
    const existing = wx.getStorageSync(GUEST_ID_STORAGE_KEY)
    if (existing && typeof existing === 'string') return existing
  } catch {
    /* ignore */
  }
  const id = `guest_${Date.now()}_${Math.random().toString(16).slice(2)}`
  try {
    wx.setStorageSync(GUEST_ID_STORAGE_KEY, id)
  } catch {
    /* ignore */
  }
  return id
}

function buildApiUrl(path: string): string {
  const base = `${HTTP_BASE_URL.replace(/\/$/, '')}${HTTP_API_PATH}`
  const p = path.startsWith('/') ? path : `/${path}`
  return `${base}${p}`
}

function normalizeBearer(token: string): string {
  return token.startsWith('Bearer ') ? token : `Bearer ${token}`
}

/** SSE / 上传用请求头（对齐旧版 MojingChatApi.buildHeaders） */
export function buildSseOrUploadHeaders(options: { includeAuth: boolean; guestId?: string }): Record<string, string> {
  const headers: Record<string, string> = {
    ...getNgrokInterstitialBypassHeaders(),
    Accept: 'text/event-stream, */*',
    'Content-Type': 'application/json;charset=UTF-8',
    platform: PLATFORM_HEADER,
    terminal: String(TERMINAL_WECHAT_MINI_PROGRAM),
    'tenant-id': getTenantId(),
  }
  if (options.includeAuth) {
    const token = getAccessToken()
    if (token) {
      headers.Authorization = normalizeBearer(token)
    }
  }
  if (options.guestId) {
    headers['X-Guest-Id'] = options.guestId
  }
  return headers
}

// ---------------------------------------------------------------------------
// SSE 解析（精简自 mojing-uniapp/sheep/api/mojing/chat.js）
// ---------------------------------------------------------------------------

export interface SseStreamHandlers {
  onData?: (chunk: string) => void
  onDone?: () => void
  onError?: (err: unknown) => void
  /** 收到任意原始 SSE chunk，表示后端流式连接已经真正开始返回数据 */
  onFirstChunk?: () => void
  /** 暴露 request task，供上层在“停止思考”时调用 abort() */
  onTask?: (task: WechatMiniprogram.RequestTask) => void
  /** 登录会话流可能携带 analysisId 事件 */
  onAnalysisId?: (id: string) => void
}

/**
 * 若后端在 SSE 的某行 `data:` 里直接返回 JSON（且含 agent 相关字段），打印出来便于联调截图。
 * 当前 Java 实现多数情况只把 **文本片段** 写入 data，不含整段 JSON；此函数在无 JSON 时静默。
 */
function tryLogSseAgentFieldsFromJsonDataLine(data: string, eventName: string) {
  const s = String(data ?? '').trim()
  if (!s.startsWith('{')) return
  try {
    const o = JSON.parse(s) as Record<string, unknown>
    const keys = ['agentId', 'agent_id', 'botId', 'bot_id', 'agent', 'agentName', 'role'] as const
    const found: Record<string, unknown> = {}
    for (const k of keys) {
      if (k in o) found[k] = o[k]
    }
    if (Object.keys(found).length > 0) {
      console.log('[chat/message/send SSE] agent-related fields (JSON data line):', found, {
        eventName: eventName || '(default)',
        full: o,
      })
    }
  } catch {
    /* 非 JSON */
  }
}

export function parseAndEmitSse(
  buffer: string,
  onData: SseStreamHandlers['onData'],
  onDone: SseStreamHandlers['onDone'],
  onAnalysisId: SseStreamHandlers['onAnalysisId'],
): string {
  let buf = String(buffer).replace(/\r\n/g, '\n')
  const parts = buf.split('\n\n')
  const tail = parts.pop() || ''
  for (const part of parts) {
    const lines = part.split('\n')
    let eventName = ''
    const dataLines: string[] = []
    for (const raw of lines) {
      const line = raw.trimEnd()
      if (!line) continue
      if (line.startsWith('event:')) {
        eventName = line.slice('event:'.length).trim()
        continue
      }
      if (line.startsWith('data:')) {
        dataLines.push(line.slice('data:'.length).trimStart())
      }
    }
    if (dataLines.length === 0) continue
    const joinedData = dataLines.join('\n')
    // [DIAG] 每条 SSE 事件都打日志，确认解析器在运行
    console.log('[chat.ts][DIAG-v2] SSE event, dataLines=', dataLines.length,
      'joinedLen=', joinedData.length,
      'joinedPreview=', JSON.stringify(joinedData).slice(0, 120))
    // [DIAG] 多行 data (SSE 中的换行) 或单行含 \n 时输出日志
    if (dataLines.length > 1) {
      console.log('[chat.ts][DIAG] parseAndEmitSse 多行 data 拼接, 行数=', dataLines.length,
        'joinedData=', JSON.stringify(joinedData).slice(0, 300))
    }
    if (joinedData === '[DONE]' || eventName === 'done') {
      onDone?.()
      continue
    }
    if (eventName === 'analysisId') {
      console.log('[chat/message/send SSE] analysisId event (for backend screenshot):', joinedData)
      onAnalysisId?.(joinedData)
      continue
    }
    tryLogSseAgentFieldsFromJsonDataLine(joinedData, eventName)
    onData?.(joinedData)
  }
  return tail
}

export function createUtf8StreamDecoder(): {
  decode: (ab: ArrayBuffer | Uint8Array | null | undefined, final?: boolean) => string
} {
  try {
    if (typeof TextDecoder !== 'undefined') {
      const decoder = new TextDecoder('utf-8')
      return {
        decode(ab, final = false) {
          if (ab == null) return decoder.decode()
          const u8 = ab instanceof Uint8Array ? ab : new Uint8Array(ab)
          return decoder.decode(u8, { stream: !final })
        },
      }
    }
  } catch {
    /* fallback below */
  }
  let pending: Uint8Array<ArrayBufferLike> = new Uint8Array(0)
  function concatBytes(a: Uint8Array, b: Uint8Array): Uint8Array<ArrayBufferLike> {
    if (!a.length) return b
    if (!b.length) return a
    const out = new Uint8Array(a.length + b.length)
    out.set(a, 0)
    out.set(b, a.length)
    return out
  }
  function utf8BytesToString(bytes: Uint8Array): string {
    let out = ''
    let i = 0
    while (i < bytes.length) {
      const c = bytes[i++]
      if (c < 0x80) {
        out += String.fromCharCode(c)
      } else if (c < 0xe0) {
        const c2 = bytes[i++] & 0x3f
        out += String.fromCharCode(((c & 0x1f) << 6) | c2)
      } else if (c < 0xf0) {
        const c2 = bytes[i++] & 0x3f
        const c3 = bytes[i++] & 0x3f
        out += String.fromCharCode(((c & 0x0f) << 12) | (c2 << 6) | c3)
      } else {
        const c2 = bytes[i++] & 0x3f
        const c3 = bytes[i++] & 0x3f
        const c4 = bytes[i++] & 0x3f
        let u = ((c & 0x07) << 18) | (c2 << 12) | (c3 << 6) | c4
        u -= 0x10000
        out += String.fromCharCode(0xd800 + (u >> 10))
        out += String.fromCharCode(0xdc00 + (u & 0x3ff))
      }
    }
    return out
  }
  function calcIncompleteTailLen(bytes: Uint8Array): number {
    const len = bytes.length
    if (len === 0) return 0
    let cont = 0
    for (let i = len - 1; i >= 0; i--) {
      const v = bytes[i]
      if ((v & 0xc0) === 0x80) cont += 1
      else break
      if (cont >= 3) break
    }
    const startIndex = len - 1 - cont
    if (startIndex < 0) return len
    const start = bytes[startIndex]
    let expected = 1
    if ((start & 0x80) === 0x00) expected = 1
    else if ((start & 0xe0) === 0xc0) expected = 2
    else if ((start & 0xf0) === 0xe0) expected = 3
    else if ((start & 0xf8) === 0xf0) expected = 4
    else return 0
    const actual = cont + 1
    if (expected > actual) return actual
    return 0
  }
  return {
    decode(ab, final = false) {
      if (ab != null) {
        const u8 = ab instanceof Uint8Array ? ab : new Uint8Array(ab)
        pending = concatBytes(pending, u8)
      }
      if (pending.length === 0) return ''
      const tailLen = final ? 0 : calcIncompleteTailLen(pending)
      const bodyLen = pending.length - tailLen
      const body = bodyLen > 0 ? pending.slice(0, bodyLen) : new Uint8Array(0)
      const tail = tailLen > 0 ? pending.slice(bodyLen) : new Uint8Array(0)
      pending = tail
      if (body.length === 0) return ''
      return utf8BytesToString(body)
    },
  }
}

function emitPlainTextFallback(
  text: string,
  onData: SseStreamHandlers['onData'],
  onDone: SseStreamHandlers['onDone'],
): boolean {
  const s = String(text ?? '')
  if (!s) return false
  if (s.includes('data:')) return false
  const t = s.trim()
  if (!t) return false
  if ((t.startsWith('{') && t.endsWith('}')) || (t.startsWith('[') && t.endsWith(']'))) {
    return false
  }
  onData?.(s)
  onDone?.()
  return true
}

function tryParseCommonResultText(text: string): ApiResponse | null {
  const trimmed = String(text || '').trim()
  if (!trimmed || !trimmed.startsWith('{') || !trimmed.endsWith('}')) return null
  try {
    const body = JSON.parse(trimmed) as ApiResponse
    return typeof body.code === 'number' ? body : null
  } catch {
    return null
  }
}

function createSseApiError(body: ApiResponse): Error {
  return new Error(body.msg || `业务错误（code=${body.code}）`)
}

// ---------------------------------------------------------------------------
// 已登录用户 — ChatApi
// ---------------------------------------------------------------------------

/** `request.ts` 默认 8s，ngrok/冷启动下 chat 接口易 timeout；会话类 JSON 用 60s */
const CHAT_JSON_TIMEOUT_MS = 60000
/**
 * SSE（文本/图片共用 `/chat/message/send`）：`wx.request` + `enableChunked`。
 * 图片链路后端可能长时间下载/转码无首包，易触发 `request:fail`；需显著大于默认 60s。
 * 建议不低于 **120000（120s）**；此处取 **600000（10min）** 作长空闲容忍（可按项目改为 120000～600000）。
 * 请与 `app.json` 的 `networkTimeout.request` 保持同量级。
 */
const CHAT_SSE_TIMEOUT_MS = 600000

export const ChatApi = {
  /** POST /chat/session/create */
  createSession(data: ChatSessionCreateReqVO, custom?: Partial<RequestCustom>) {
    return request<ChatSessionCreateRespVO>({
      url: '/chat/session/create',
      method: 'POST',
      data: { ...data },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /** GET /chat/session/list?pageNo=&pageSize=&type= */
  listSessions(params?: ChatSessionListQuery, custom?: Partial<RequestCustom>) {
    return request<ChatSessionListRespVO>({
      url: '/chat/session/list',
      method: 'GET',
      params: {
        pageNo: params?.pageNo,
        pageSize: params?.pageSize,
        type: params?.type,
      },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /** DELETE /chat/session/delete?sessionId= */
  deleteSession(sessionId: string, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: '/chat/session/delete',
      method: 'DELETE',
      params: { sessionId },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /** GET /chat/history?sessionId=&pageNo=&pageSize= */
  getHistory(params: ChatHistoryQuery, custom?: Partial<RequestCustom>) {
    return request<ChatHistoryRespVO>({
      url: '/chat/history',
      method: 'GET',
      params: {
        sessionId: params.sessionId,
        pageNo: params.pageNo,
        pageSize: params.pageSize,
      },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /** POST /chat/quick-question */
  sendQuickQuestion(data: QuickQuestionReqVO, custom?: Partial<RequestCustom>) {
    return request<QuickQuestionRespVO>({
      url: '/chat/quick-question',
      method: 'POST',
      data: { ...data },
      custom: { auth: true, ...custom },
    })
  },

  /**
   * POST /chat/image/upload — multipart，字段名 file；可选 sessionId
   * 返回完整 CommonResult（与 wx.uploadFile 一致，非 request 封装）
   */
  uploadImage(options: { filePath: string; sessionId?: string }): Promise<ApiResponse<ChatImageUploadRespVO>> {
    const { filePath, sessionId } = options
    if (!filePath) {
      return Promise.reject(new Error('filePath is required'))
    }
    /** 真机 wx.uploadFile 不会走 request 封装；无 token 时后端 401，提前提示便于排查 */
    if (!getAccessToken()) {
      return Promise.reject(new Error('未登录，无法上传图片'))
    }
    const url = buildApiUrl(CHAT_IMAGE_UPLOAD_PATH)
    const header = buildSseOrUploadHeaders({ includeAuth: true })
    delete header['Content-Type']

    return new Promise((resolve, reject) => {
      wx.uploadFile({
        url,
        filePath,
        name: 'file',
        formData: sessionId ? { sessionId } : {},
        header,
        success(res) {
          try {
            resolve(parseUploadFileSuccessBodyAsJson<ChatImageUploadRespVO>(res))
          } catch (e) {
            reject(e)
          }
        },
        fail: reject,
      })
    })
  },

  /**
   * POST /chat/voice/upload — multipart：file；可选 duration、sessionId
   */
  uploadVoice(options: {
    filePath: string
    duration?: number
    sessionId?: string
  }): Promise<ApiResponse<ChatVoiceUploadRespVO>> {
    const { filePath, duration, sessionId } = options
    if (!filePath) {
      return Promise.reject(new Error('filePath is required'))
    }
    const url = buildApiUrl(CHAT_VOICE_UPLOAD_PATH)
    const header = buildSseOrUploadHeaders({ includeAuth: true })
    delete header['Content-Type']

    const formData: Record<string, string | number> = {}
    if (duration !== undefined && duration !== null) {
      formData.duration = duration
    }
    if (sessionId) {
      formData.sessionId = sessionId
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
            resolve(parseUploadFileSuccessBodyAsJson<ChatVoiceUploadRespVO>(res))
          } catch (e) {
            reject(e)
          }
        },
        fail: reject,
      })
    })
  },

  /**
   * POST /chat/message/send — SSE 流式（非 WebSocket）
   * 必须使用 wx.request + enableChunked；无法走 request() 的 JSON 封装
   *
   * **ngrok / 部分网关**：若出现 `net::ERR_HTTP2_PROTOCOL_ERROR` 且 payload 已是短 `imageUrl`，
   * 多为边缘 HTTP/2 与 chunked/SSE 不兼容。此处显式 `enableHttp2: false`、`enableQuic: false`，
   * 尽量走 HTTP/1.1；仍失败时请在本机反代上对 `/chat/message/send` 关闭 HTTP/2 或 `proxy_buffering off`。
   */
  sendMessageStream(payload: ChatAgentMessageSendReqVO, handlers: SseStreamHandlers = {}): Promise<void> {
    const { onData, onDone, onError, onFirstChunk, onTask, onAnalysisId } = handlers
    const url = buildApiUrl(CHAT_MESSAGE_SEND_PATH)
    let firstChunkNotified = false
    let doneEmitted = false
    const notifyFirstChunk = () => {
      if (firstChunkNotified) return
      firstChunkNotified = true
      onFirstChunk?.()
    }
    const emitDoneOnce = () => {
      if (doneEmitted) return
      doneEmitted = true
      onDone?.()
    }

    const requestOnce = (allowAuthRetry: boolean): Promise<void> => new Promise((resolve, reject) => {
      try {
        const utf8 = createUtf8StreamDecoder()
        let buf = ''
        const headers = buildSseOrUploadHeaders({ includeAuth: true })
        const rejectWithError = (err: unknown) => {
          onError?.(err)
          reject(err)
        }
        const refreshAndRetry = (err: unknown) => {
          refreshAccessTokenForRequest()
            .then((ok) => {
              if (!ok) {
                rejectWithError(err)
                return
              }
              requestOnce(false).then(resolve).catch(reject)
            })
            .catch(() => {
              rejectWithError(err)
            })
        }
        const handleApiErrorBody = (body: ApiResponse): boolean => {
          if (body.code === 0) return false
          const err = createSseApiError(body)
          if (body.code === 401 && allowAuthRetry) {
            refreshAndRetry(err)
            return true
          }
          rejectWithError(err)
          return true
        }
        const task = wx.request({
          url,
          method: 'POST',
          data: payload,
          header: headers,
          enableChunked: true,
          /** 流式 SSE：避免 HTTP/2 帧与 chunked 在 ngrok 等链路上触发 PROTOCOL_ERROR */
          enableHttp2: false,
          enableQuic: false,
          responseType: 'arraybuffer',
          timeout: CHAT_SSE_TIMEOUT_MS,
          success(res) {
            try {
              if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
                const err = new Error(`HTTP ${res.statusCode}`)
                if (res.statusCode === 401 && allowAuthRetry) {
                  refreshAndRetry(err)
                  return
                }
                rejectWithError(err)
                return
              }
              if (res?.data) {
                const all =
                  typeof res.data === 'string' ? res.data : utf8.decode(res.data as ArrayBuffer, true)
                const body = tryParseCommonResultText(buf + all)
                if (body && handleApiErrorBody(body)) return
                notifyFirstChunk()
                buf += all
                const before = buf
                buf = parseAndEmitSse(buf, onData, emitDoneOnce, onAnalysisId)
                if (before === buf) {
                  emitPlainTextFallback(buf, onData, emitDoneOnce)
                }
              }
              const rest = utf8.decode(undefined, true)
              if (rest) {
                buf += rest
                buf = parseAndEmitSse(buf, onData, emitDoneOnce, onAnalysisId)
              }
              const body = tryParseCommonResultText(buf)
              if (body && handleApiErrorBody(body)) {
                return
              }
            } catch (e) {
              rejectWithError(e)
              return
            }
            emitDoneOnce()
            resolve()
          },
          fail(err) {
            rejectWithError(err)
          },
        })
        onTask?.(task)
        task.onChunkReceived((res) => {
          // TCP 层诊断：记录原始 chunk 大小和首字节到达时间
          const rawData = res.data as ArrayBuffer
          notifyFirstChunk()
          sseDiag.recordRawChunk(rawData.byteLength)
          sseDiag.markFirstRawChunk()
          const chunk = utf8.decode(rawData, false)
          buf += chunk
          buf = parseAndEmitSse(buf, onData, emitDoneOnce, onAnalysisId)
        })
      } catch (e) {
        onError?.(e)
        reject(e)
      }
    })

    return requestOnce(true)
  },
}

// ---------------------------------------------------------------------------
// 游客 — GuestChatApi（X-Guest-Id）
// ---------------------------------------------------------------------------

export const GuestChatApi = {
  /** POST /guest/chat/session/create — body 仅 title 可选 */
  createGuestSession(data: GuestChatSessionCreateReqVO = {}, custom?: Partial<RequestCustom>) {
    const gid = getOrCreateGuestId()
    return request<ChatSessionCreateRespVO>({
      url: '/guest/chat/session/create',
      method: 'POST',
      data: { ...data },
      header: { 'X-Guest-Id': gid },
      custom: {
        showLoading: false,
        showError: false,
        ...custom,
      },
    })
  },

  /** GET /guest/chat/history?sessionId=&pageNo=&pageSize= */
  getGuestHistory(params: ChatHistoryQuery, custom?: Partial<RequestCustom>) {
    const gid = getOrCreateGuestId()
    return request<ChatHistoryRespVO>({
      url: '/guest/chat/history',
      method: 'GET',
      params: {
        sessionId: params.sessionId,
        pageNo: params.pageNo,
        pageSize: params.pageSize,
      },
      header: { 'X-Guest-Id': gid },
      custom: {
        showLoading: false,
        showError: false,
        ...custom,
      },
    })
  },

  /**
   * POST /guest/chat/message/send — SSE；请求头需 X-Guest-Id
   */
  sendGuestMessageStream(payload: ChatAgentMessageSendReqVO, handlers: SseStreamHandlers = {}): Promise<void> {
    const { onData, onDone, onError } = handlers
    const guestId = getOrCreateGuestId()
    const url = buildApiUrl(GUEST_CHAT_MESSAGE_SEND_PATH)
    const headers = buildSseOrUploadHeaders({ includeAuth: false, guestId })

    return new Promise((resolve, reject) => {
      try {
        const utf8 = createUtf8StreamDecoder()
        let buf = ''
        let doneEmitted = false
        const emitDoneOnce = () => {
          if (doneEmitted) return
          doneEmitted = true
          onDone?.()
        }
        const rejectWithError = (err: unknown) => {
          onError?.(err)
          reject(err)
        }
        const task = wx.request({
          url,
          method: 'POST',
          data: payload,
          header: headers,
          enableChunked: true,
          enableHttp2: false,
          enableQuic: false,
          responseType: 'arraybuffer',
          timeout: CHAT_SSE_TIMEOUT_MS,
          success(res) {
            try {
              if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
                const err = new Error(`HTTP ${res.statusCode}`)
                rejectWithError(err)
                return
              }
              if (res?.data) {
                const all =
                  typeof res.data === 'string' ? res.data : utf8.decode(res.data as ArrayBuffer, true)
                const body = tryParseCommonResultText(buf + all)
                if (body && body.code !== 0) {
                  rejectWithError(createSseApiError(body))
                  return
                }
                buf += all
                const before = buf
                buf = parseAndEmitSse(buf, onData, emitDoneOnce, undefined)
                if (before === buf && buf) {
                  onData?.(String(buf))
                }
              }
              const body = tryParseCommonResultText(buf)
              if (body && body.code !== 0) {
                rejectWithError(createSseApiError(body))
                return
              }
            } catch (e) {
              rejectWithError(e)
              return
            }
            emitDoneOnce()
            resolve()
          },
          fail(err) {
            rejectWithError(err)
          },
        })
        task.onChunkReceived((res) => {
          const chunk = utf8.decode(res.data, false)
          buf += chunk
          buf = parseAndEmitSse(buf, onData, emitDoneOnce, undefined)
        })
      } catch (e) {
        onError?.(e)
        reject(e)
      }
    })
  },
}

const chatApi = {
  chat: ChatApi,
  guest: GuestChatApi,
}

export default chatApi

export type { ApiResponse }
