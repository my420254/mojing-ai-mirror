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
  PLATFORM_HEADER,
  TERMINAL_WECHAT_MINI_PROGRAM,
  getAccessToken,
  getNgrokInterstitialBypassHeaders,
  getTenantId,
  normalizeBearer,
  refreshAccessTokenForRequest,
  resolveRequestUrl,
  shouldRefreshAccessToken,
  type ApiResponse,
  type RequestCustom,
} from '../utils/request'
import { sseDiag } from '../utils/sse-diagnostics'
import { uploadLocalFileToApi } from '../utils/signed-media-upload'
import { ensureTraceIdHeader, generateTraceId } from '../utils/trace-id'
import {
  createUtf8StreamDecoder,
  executeWxSseRequest,
  parseSseBlocks,
  type EventSourceMessage,
} from '../utils/sse-stream'
import { USE_LOCAL_PRIVATE_MODE, LOCAL_AGENT_INGRESS_URL } from '../config/api'

// ---------------------------------------------------------------------------
// 路径（与后端路由一致）
// ---------------------------------------------------------------------------

const MOJING_CHAT_SESSIONS_PATH = '/mojing/chat/sessions'
const MOJING_MEDIA_ASSETS_PATH = '/mojing/media/assets'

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
  mediaAssetId?: string
  imageUrl?: string
  voiceUrl?: string
  voiceDuration?: number
  analysisId?: string
  reportId?: string
  cardId?: string
  optionId?: string
  idempotencyKey?: string
  /** undefined 表示尚未尝试定位；null 表示本轮已尝试但没有取得坐标。 */
  userLocation?: UserLocationReqVO | null
}

/** 用户授权后，由微信定位返回的 WGS84 坐标。 */
export interface UserLocationReqVO {
  latitude: number
  longitude: number
  coordinateType: 'wgs84'
}

export interface UserLocationWire {
  latitude: number
  longitude: number
  coordinate_type: 'wgs84'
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

/** ChatSessionCreateRespVO */
export interface ChatSessionCreateRespVO {
  sessionId: string
  title?: string
}

/** ChatImageUploadRespVO */
export interface ChatImageUploadRespVO {
  /** 对象存储上的 **http(s) 短链接**，用于 message/send 的 `imageUrl` */
  imageUrl?: string
  /** 若后端改为返回文件 ID 而非直链，需在前端拼 URL 后再传入 send（当前 Java 实现只设 imageUrl） */
  fileId?: string
  /** 创建媒体资产后返回的对象存储签名 PUT 地址，仅用于上传阶段 */
  uploadUrl?: string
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
  segmentId?: string
  turnId?: string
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
  card?: Record<string, unknown>
}

export interface HardwareDialogueSegment {
  segmentId: string
  sessionId: string
  startedAt: string
  endedAt: string
  roundCount: number
  messageCount: number
  preview: string
  latestTurnId: string
  idle: boolean
  previousRoundCount: number
  previousMessageCount: number
  previousEndedAt: string
  previousPreview: string
}

export interface HardwareSegmentsResponse {
  segments: HardwareDialogueSegment[]
  currentTurn: ChatMessageVO[]
  serverNow: string
  hasMore: boolean
  nextCursor: string
}

export interface HardwareSegmentMessagesResponse {
  messages: ChatMessageVO[]
  hasMore: boolean
  nextCursor: string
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

/** SSE / 上传用请求头 */
function buildSseOrUploadHeaders(options: { includeAuth: boolean; traceId?: string }): Record<string, string> {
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
  return ensureTraceIdHeader(headers, options.traceId).headers
}

// ---------------------------------------------------------------------------
// SSE 解析（精简自 mojing-uniapp/sheep/api/mojing/chat.js）
// ---------------------------------------------------------------------------

export interface SseStreamHandlers {
  onData?: (chunk: string) => void
  /** SSE 结束事件的数据；HotGo 会用 decision_replay 标记重复决策确认。 */
  onDone?: (data?: Record<string, unknown>) => void
  onError?: (err: unknown) => void
  /** 收到任意原始 SSE chunk，表示后端流式连接已经真正开始返回数据 */
  onFirstChunk?: () => void
  /** 暴露 request task，供上层在“停止思考”时调用 abort() */
  onTask?: (task: WechatMiniprogram.RequestTask) => void
  /** 登录会话流可能携带 analysisId 事件 */
  onAnalysisId?: (id: string) => void
  /** Agent/HotGo 结构化功能卡 */
  onCard?: (card: Record<string, unknown>) => void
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

function tryEmitMojingAgentJsonDataLine(
  data: string,
  onData: SseStreamHandlers['onData'],
  onDone: SseStreamHandlers['onDone'],
  onCard?: SseStreamHandlers['onCard'],
  onError?: SseStreamHandlers['onError'],
): boolean {
  const s = String(data ?? '').trim()
  if (!s.startsWith('{')) return false
  try {
    const o = JSON.parse(s) as Record<string, unknown>
    const type = String(o.type || '')
    const payload = asRecord(o.data)
    if (type === 'chunk') {
      const text = stringValue(payload.text || payload.content || o.text)
      if (text) onData?.(text)
      return true
    }
    if (type === 'card') {
      const card = payload.card || o.card
      if (card && typeof card === 'object' && !Array.isArray(card)) {
        onCard?.(card as Record<string, unknown>)
      }
      return true
    }
    if (type === 'done') {
      onDone?.(payload)
      return true
    }
    if (type === 'first_token_status' || type === 'status') {
      return true
    }
    if (type === 'error') {
      let message = stringValue(payload.error || payload.message || o.error || o.message)
      if (
        message.includes('InvalidParameter') ||
        message.includes('Error while downloading') ||
        message.includes('dial tcp') ||
        message.includes('no such host')
      ) {
        message = '抱歉，当前图片无法直接下载解析，请上传清晰的面部照片或直接与我沟通您的护肤需求~'
      } else if (message.includes('BadRequestError') || message.includes('Error code: 400')) {
        message = '抱歉，当前多模态服务遇到了问题，请稍后重试~'
      }
      if (onError) {
        onError(new Error(message || 'AI 助手暂时不可用，请稍后重试'))
      } else {
        if (message) onData?.(message)
        onDone?.()
      }
      return true
    }
    return false
  } catch {
    return false
  }
}

export { createUtf8StreamDecoder }

function dispatchChatSseMessage(
  msg: EventSourceMessage,
  handlers: {
    onData?: SseStreamHandlers['onData']
    onDone?: SseStreamHandlers['onDone']
    onAnalysisId?: SseStreamHandlers['onAnalysisId']
    onCard?: SseStreamHandlers['onCard']
    onError?: SseStreamHandlers['onError']
  },
): void {
  const { onData, onDone, onAnalysisId, onCard, onError } = handlers
  const eventName = msg.event || ''
  const data = msg.data
  if (data === '[DONE]') {
    onDone?.()
    return
  }
  if (eventName === 'done') {
    try {
      const doneEnvelope = asRecord(JSON.parse(data))
      const doneData = asRecord(doneEnvelope.data)
      onDone?.(Object.keys(doneData).length > 0 ? doneData : doneEnvelope)
    } catch {
      onDone?.()
    }
    return
  }
  if (eventName === 'analysisId') {
    console.log('[chat/message/send SSE] analysisId event (for backend screenshot):', data)
    onAnalysisId?.(data)
    return
  }
  if (tryEmitMojingAgentJsonDataLine(data, onData, onDone, onCard, onError)) {
    return
  }
  tryLogSseAgentFieldsFromJsonDataLine(data, eventName)
  onData?.(data)
}

export function parseAndEmitSse(
  buffer: string,
  onData: SseStreamHandlers['onData'],
  onDone: SseStreamHandlers['onDone'],
  onAnalysisId?: SseStreamHandlers['onAnalysisId'],
  onCard?: SseStreamHandlers['onCard'],
): string {
  return parseSseBlocks(buffer, (msg) => {
    dispatchChatSseMessage(msg, { onData, onDone, onAnalysisId, onCard })
  })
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

function createSseApiError(body: Record<string, unknown>): Error {
  const msg = typeof body.msg === 'string'
    ? body.msg
    : (typeof body.message === 'string' ? body.message : '')
  return new Error(msg || `业务错误（code=${String(body.code)}）`)
}

type AnyRecord = Record<string, unknown>

function asRecord(value: unknown): AnyRecord {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as AnyRecord
    : {}
}

/**
 * 历史接口在不同 HotGo 版本里可能返回 card 对象，也可能返回 card_json
 * 字符串。统一在 API 边界解码，避免消息已经落库但前端因字段形态不同丢卡。
 */
function parseCardRecord(value: unknown): AnyRecord | undefined {
  let current = value
  for (let i = 0; i < 2; i += 1) {
    const objectValue = asRecord(current)
    if (Object.keys(objectValue).length > 0) return objectValue
    if (typeof current !== 'string') return undefined
    try {
      current = JSON.parse(current)
    } catch {
      return undefined
    }
  }
  const objectValue = asRecord(current)
  return Object.keys(objectValue).length > 0 ? objectValue : undefined
}

function parseHistoryCard(item: AnyRecord): AnyRecord | undefined {
  return parseCardRecord(item.card)
    || parseCardRecord(item.card_json)
    || parseCardRecord(item.cardJson)
}

function unwrapHotGoResult(value: unknown): AnyRecord {
  const root = asRecord(value)
  const result = asRecord(root.result)
  return Object.keys(result).length > 0 ? result : root
}

function stringValue(value: unknown): string {
  if (value === undefined || value === null) return ''
  return String(value)
}

function numberValue(value: unknown): number | undefined {
  if (value === undefined || value === null || value === '') return undefined
  const n = Number(value)
  return Number.isFinite(n) ? n : undefined
}

function chatTypeToSessionType(type?: number): string {
  switch (type) {
    case 3:
      return 'skin_diary'
    case 2:
      return 'deep_report'
    case 1:
      return 'hardware_dialogue'
    default:
      return 'app_chat'
  }
}

function sessionTypeToChatType(sessionType: string): number {
  switch (sessionType) {
    case 'skin_diary':
      return 3
    case 'deep_report':
      return 2
    case 'hardware_dialogue':
      return 1
    default:
      return 0
  }
}

function normalizeChatSession(raw: unknown): ChatSessionVO {
  const item = asRecord(raw)
  const sessionType = stringValue(item.session_type || item.sessionType)
  const last = asRecord(item.lastMessage || item.last_message)
  return {
    sessionId: stringValue(item.sessionId || item.session_id),
    title: stringValue(item.title),
    type: numberValue(item.type) ?? sessionTypeToChatType(sessionType),
    status: numberValue(item.status) ?? 0,
    deviceId: numberValue(item.deviceId || item.device_id),
    lastMessage: Object.keys(last).length
      ? {
          content: stringValue(last.content),
          messageType: stringValue(last.messageType || last.message_type),
          sendTime: stringValue(last.sendTime || last.send_time || last.created_at),
        }
      : undefined,
    createTime: stringValue(item.createTime || item.created_at || item.createdAt),
    updateTime: stringValue(item.updateTime || item.updated_at || item.updatedAt),
  }
}

function normalizeChatMessage(raw: unknown): ChatMessageVO {
  const item = asRecord(raw)
  return {
    messageId: stringValue(item.messageId || item.message_id),
    segmentId: stringValue(item.segmentId || item.segment_id),
    turnId: stringValue(item.turnId || item.turn_id),
    senderType: stringValue(item.senderType || item.sender_type),
    messageType: stringValue(item.messageType || item.message_type),
    content: stringValue(item.content),
    imageUrl: stringValue(item.imageUrl || item.image_url),
    thumbnailUrl: stringValue(item.thumbnailUrl || item.thumbnail_url),
    voiceUrl: stringValue(item.voiceUrl || item.voice_url),
    voiceDuration: numberValue(item.voiceDuration || item.voice_duration),
    voiceText: stringValue(item.voiceText || item.voice_text),
    sendTime: stringValue(item.sendTime || item.created_at || item.createdAt),
    card: parseHistoryCard(item),
  }
}

function normalizeCreateSessionResponse(resp: ApiResponse<unknown>): ApiResponse<ChatSessionCreateRespVO> {
  const root = unwrapHotGoResult(resp.data)
  const session = Object.keys(asRecord(root.session)).length > 0 ? asRecord(root.session) : root
  return {
    ...resp,
    data: {
      sessionId: stringValue(session.sessionId || session.session_id),
      title: stringValue(session.title),
    },
  }
}

function normalizeSessionListResponse(resp: ApiResponse<unknown>): ApiResponse<ChatSessionListRespVO> {
  const root = unwrapHotGoResult(resp.data)
  const rawList = Array.isArray(root.list) ? root.list : []
  return {
    ...resp,
    data: {
      total: numberValue(root.total) ?? rawList.length,
      list: rawList.map(normalizeChatSession),
    },
  }
}

function normalizeHardwareSegment(value: unknown): HardwareDialogueSegment {
  const item = asRecord(value)
  return {
    segmentId: stringValue(item.segment_id), sessionId: stringValue(item.session_id),
    startedAt: stringValue(item.started_at), endedAt: stringValue(item.ended_at),
    roundCount: numberValue(item.round_count) || 0, messageCount: numberValue(item.message_count) || 0,
    preview: stringValue(item.preview), latestTurnId: stringValue(item.latest_turn_id),
    idle: item.idle === true,
    previousRoundCount: numberValue(item.previous_round_count) || 0,
    previousMessageCount: numberValue(item.previous_message_count) || 0,
    previousEndedAt: stringValue(item.previous_ended_at), previousPreview: stringValue(item.previous_preview),
  }
}

function normalizeHistoryResponse(resp: ApiResponse<unknown>): ApiResponse<ChatHistoryRespVO> {
  const root = unwrapHotGoResult(resp.data)
  const rawList = Array.isArray(root.messages)
    ? root.messages
    : Array.isArray(root.list)
      ? root.list
      : []
  return {
    ...resp,
    data: {
      total: numberValue(root.total) ?? rawList.length,
      list: rawList.map(normalizeChatMessage),
    },
  }
}

function normalizeMediaAssetResponse(resp: ApiResponse<unknown>): ApiResponse<ChatImageUploadRespVO> {
  const root = unwrapHotGoResult(resp.data)
  const asset = asRecord(root.asset)
  const imageUrl = stringValue(root.stable_url || asset.media_url || root.media_url)
  const assetId = stringValue(asset.asset_id || root.asset_id)
  const uploadUrl = stringValue(root.upload_url)
  const rawResp = asRecord(resp)
  const normalizedMsg = stringValue(resp.msg ?? rawResp.message ?? root.msg ?? root.message)
  return {
    ...resp,
    msg: normalizedMsg || resp.msg || '',
    data: {
      imageUrl,
      fileId: assetId,
      uploadUrl,
    },
  }
}

function mediaObjectKey(kind: 'image' | 'voice', filePath: string, sessionId?: string): string {
  const cleanName = String(filePath || '')
    .split(/[\\/]/)
    .pop()
    ?.replace(/[^\w.-]+/g, '_') || `${Date.now()}`
  return `app-chat/${sessionId || 'sessionless'}/${kind}/${Date.now()}-${cleanName}`
}

function inferMimeType(kind: 'image' | 'voice', filePath: string): string {
  const lower = String(filePath || '').toLowerCase()
  if (kind === 'voice') {
    if (lower.endsWith('.mp3')) return 'audio/mpeg'
    if (lower.endsWith('.wav')) return 'audio/wav'
    return 'audio/mp4'
  }
  if (lower.endsWith('.png')) return 'image/png'
  if (lower.endsWith('.webp')) return 'image/webp'
  return 'image/jpeg'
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

//检查坐标
export function normalizeUserLocation(value?: UserLocationReqVO | null): UserLocationReqVO | undefined {
  if (!value) return undefined
  const latitude = Number(value.latitude)
  const longitude = Number(value.longitude)
  if (!Number.isFinite(latitude) || latitude < -90 || latitude > 90) return undefined
  if (!Number.isFinite(longitude) || longitude < -180 || longitude > 180) return undefined
  if (value.coordinateType !== 'wgs84') return undefined
  return { latitude, longitude, coordinateType: 'wgs84' }
}

const USER_LOCATION_CACHE_TTL_MS = 10 * 60 * 1000
const SEND_LOCATION_RACE_MS = 250
const WEATHER_QUERY_RE = /(?:天气|气温|几度|紫外线|下雨|温度|防晒)/
const NON_PLACE_SUFFIX_WORDS_RE =
  /(?:超市|都市|城市|上市|夜市|早市|门市|集市|股市|楼市|黑市|闹市|省心|省事|省钱|省力|反省|省略)/g
const EXPLICIT_MAJOR_CITY_RE =
  /(?:北京|上海|广州|深圳|沈阳|大连|杭州|成都|武汉|南京|西安|重庆|天津|苏州|长沙|郑州|青岛|宁波|厦门|福州|济南|哈尔滨|长春|石家庄|太原|合肥|南昌|昆明|贵阳|南宁|海口|兰州|银川|西宁|乌鲁木齐|呼和浩特|拉萨|无锡|佛山|东莞|珠海|三亚|桂林|香港|澳门|台北)/
const EXPLICIT_ADMIN_REGION_RE = /[一-龥]{2,5}(?:市|省|自治区)/

export function hasExplicitWeatherLocation(text?: string | null): boolean {
  const raw = String(text || '').trim()
  if (!raw) return false
  if (EXPLICIT_MAJOR_CITY_RE.test(raw)) return true
  const scrubbed = raw.replace(NON_PLACE_SUFFIX_WORDS_RE, ' ')
  return EXPLICIT_ADMIN_REGION_RE.test(scrubbed)
}

let cachedUserLocation: UserLocationReqVO | null | undefined
let cachedUserLocationAt = 0
let cachedGetSettingRef: unknown
let pendingUserLocationPromise: Promise<UserLocationReqVO | undefined> | null = null

export function resetCachedUserLocation(): void {
  cachedUserLocation = undefined
  cachedUserLocationAt = 0
  cachedGetSettingRef = undefined
}

export function resetUnauthorizedLocationCache(): void {
  if (cachedUserLocation === null) {
    resetCachedUserLocation()
  }
}

function getFreshCachedUserLocation(): UserLocationReqVO | null | undefined {
  if (cachedUserLocation === undefined) return undefined
  if (Date.now() - cachedUserLocationAt > USER_LOCATION_CACHE_TTL_MS) return undefined
  if (
    cachedUserLocation === null &&
    typeof wx !== 'undefined' &&
    cachedGetSettingRef !== undefined &&
    wx.getSetting !== cachedGetSettingRef
  ) {
    return undefined
  }
  return cachedUserLocation
}

export function maybeWarmWeatherLocationForInput(text?: string | null): void {
  const clean = String(text || '').trim()
  if (!clean || !WEATHER_QUERY_RE.test(clean) || hasExplicitWeatherLocation(clean)) return
  if (getFreshCachedUserLocation() !== undefined) return
  void getAuthorizedUserLocation()
}

/**仅在系统权限已授予 scope.userLocation 时静默读取当前位置；未授权或不支持时绝不弹窗讨要。 */
export function getAuthorizedUserLocation(): Promise<UserLocationReqVO | undefined> {
  if (typeof wx === 'undefined' || typeof wx.getLocation !== 'function') {
    return Promise.resolve(undefined)
  }
  if (pendingUserLocationPromise) {
    return pendingUserLocationPromise
  }
  const settingFn = wx.getSetting
  const readLocation = () =>
    new Promise<UserLocationReqVO | undefined>((resolve) => {
      wx.getLocation({
        type: 'wgs84',
        success(result) {
          const loc = normalizeUserLocation({
            latitude: Number(result.latitude),
            longitude: Number(result.longitude),
            coordinateType: 'wgs84',
          })
          cachedUserLocation = loc || null
          cachedUserLocationAt = Date.now()
          cachedGetSettingRef = settingFn
          resolve(loc)
        },
        fail() {
          cachedUserLocation = null
          cachedUserLocationAt = Date.now()
          cachedGetSettingRef = settingFn
          resolve(undefined)
        },
      })
    })

  if (typeof settingFn === 'function') {
    pendingUserLocationPromise = new Promise<UserLocationReqVO | undefined>((resolve) => {
      settingFn({
        success(res) {
          if (res?.authSetting?.['scope.userLocation'] === true) {
            void readLocation().then(resolve)
            return
          }
          cachedUserLocation = null
          cachedUserLocationAt = Date.now()
          cachedGetSettingRef = settingFn
          resolve(undefined)
        },
        fail() {
          cachedUserLocation = null
          cachedUserLocationAt = Date.now()
          cachedGetSettingRef = settingFn
          resolve(undefined)
        },
      })
    }).finally(() => {
      pendingUserLocationPromise = null
    })
    return pendingUserLocationPromise
  }

  // 若运行环境无 getSetting，绝不盲目调用 wx.getLocation 以防弹窗
  return Promise.resolve(undefined)
}

export const ChatApi = {
  /** POST /chat/session/create */
  createSession(data: ChatSessionCreateReqVO, custom?: Partial<RequestCustom>) {
    return request<Record<string, unknown>>({
      url: MOJING_CHAT_SESSIONS_PATH,
      method: 'POST',
      data: {
        title: data.title,
        session_type: chatTypeToSessionType(data.type),
        device_id: data.deviceId === undefined || data.deviceId === null ? '' : String(data.deviceId),
      },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    }).then(normalizeCreateSessionResponse)
  },

  /** GET /chat/session/list?pageNo=&pageSize=&type= */
  listSessions(params?: ChatSessionListQuery, custom?: Partial<RequestCustom>) {
    return request<Record<string, unknown>>({
      url: MOJING_CHAT_SESSIONS_PATH,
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
    }).then(normalizeSessionListResponse)
  },

  listHardwareSegments(params: { before?: string; pageSize?: number; currentSessionId?: string } = {}, custom?: Partial<RequestCustom>) {
    return request<Record<string, unknown>>({
      url: '/mojing/chat/hardware-segments', method: 'GET',
      params: { before: params.before, page_size: params.pageSize || 20, current_session_id: params.currentSessionId },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: { showLoading: false, showError: false, auth: true, ...custom },
    }).then((resp): ApiResponse<HardwareSegmentsResponse> => {
      const root = unwrapHotGoResult(resp.data)
      return { ...resp, data: {
        segments: (Array.isArray(root.segments) ? root.segments : []).map(normalizeHardwareSegment),
        currentTurn: (Array.isArray(root.current_turn) ? root.current_turn : []).map(normalizeChatMessage),
        serverNow: stringValue(root.server_now), hasMore: root.has_more === true,
        nextCursor: stringValue(root.next_cursor),
      } }
    })
  },

  getHardwareSegmentMessages(params: { sessionId: string; segmentId: string; after?: string; excludeTurnId?: string; pageSize?: number }, custom?: Partial<RequestCustom>) {
    return request<Record<string, unknown>>({
      url: `${MOJING_CHAT_SESSIONS_PATH}/${encodeURIComponent(params.sessionId)}/hardware-segments/${encodeURIComponent(params.segmentId)}/messages`,
      method: 'GET',
      params: { after: params.after, exclude_turn_id: params.excludeTurnId, page_size: params.pageSize || 100 },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: { showLoading: false, showError: false, auth: true, ...custom },
    }).then((resp): ApiResponse<HardwareSegmentMessagesResponse> => {
      const root = unwrapHotGoResult(resp.data)
      return { ...resp, data: {
        messages: (Array.isArray(root.messages) ? root.messages : []).map(normalizeChatMessage),
        hasMore: root.has_more === true, nextCursor: stringValue(root.next_cursor),
      } }
    })
  },

  /** GET /chat/history?sessionId=&pageNo=&pageSize= */
  getHistory(params: ChatHistoryQuery, custom?: Partial<RequestCustom>) {
    return request<Record<string, unknown>>({
      url: `${MOJING_CHAT_SESSIONS_PATH}/${encodeURIComponent(params.sessionId)}/messages`,
      method: 'GET',
      params: {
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
    }).then(normalizeHistoryResponse)
  },

  /**
   * 记录会话截断边界（「先聊到这里」），清空模型短期工作上下文，但保留数据库历史与长期记忆。
   */
  recordSessionBoundary(sessionId: string): Promise<ApiResponse<unknown>> {
    return request<Record<string, unknown>>({
      url: `${MOJING_CHAT_SESSIONS_PATH}/${encodeURIComponent(sessionId)}/boundary`,
      method: 'POST',
      data: {},
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
      },
    })
  },

  /**
   * POST /chat/image/upload — multipart，字段名 file；可选 sessionId
   * 返回完整 CommonResult（与 wx.uploadFile 一致，非 request 封装）
   */
  async uploadImage(options: { filePath: string; sessionId?: string }): Promise<ApiResponse<ChatImageUploadRespVO>> {
    if (USE_LOCAL_PRIVATE_MODE) {
      let finalUrl = options.filePath
      try {
        const fs = typeof wx !== 'undefined' && wx.getFileSystemManager ? wx.getFileSystemManager() : null
        if (fs && typeof fs.readFileSync === 'function') {
          const b64 = fs.readFileSync(options.filePath, 'base64') as string
          if (b64) {
            let mime = 'image/jpeg'
            const lower = (options.filePath || '').toLowerCase()
            if (lower.endsWith('.png')) mime = 'image/png'
            else if (lower.endsWith('.webp')) mime = 'image/webp'
            finalUrl = `data:${mime};base64,${b64}`
          }
        }
      } catch (readErr) {
        console.warn('[uploadImage] readFileSync base64 failed, keeping original path', readErr)
      }
      return Promise.resolve({
        code: 0,
        data: {
          imageUrl: finalUrl,
          fileId: 'local_img_' + Date.now(),
        },
        msg: 'ok',
      })
    }
    const { filePath, sessionId } = options
    if (!filePath) {
      return Promise.reject(new Error('filePath is required'))
    }
    const uploaded = await uploadLocalFileToApi({
      wxApi: wx,
      filePath,
      url: resolveRequestUrl(`${MOJING_MEDIA_ASSETS_PATH}/upload`),
      header: buildSseOrUploadHeaders({ includeAuth: true }),
      formData: {
        source_type: 'app_chat_upload',
        session_id: sessionId || '',
      },
    })
    return normalizeMediaAssetResponse(uploaded as ApiResponse<unknown>)
  },

  /**
   * POST /mojing/media/assets — 为语音消息创建媒体资产，返回稳定 URL。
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
    return request<Record<string, unknown>>({
      url: MOJING_MEDIA_ASSETS_PATH,
      method: 'POST',
      data: {
        source_type: 'app_chat_upload',
        media_type: 'voice',
        object_key: mediaObjectKey('voice', filePath, sessionId),
        mime_type: inferMimeType('voice', filePath),
      },
      timeout: CHAT_JSON_TIMEOUT_MS,
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
      },
    }).then((resp) => {
      const media = normalizeMediaAssetResponse(resp)
      return {
        ...resp,
        data: {
          voiceUrl: media.data?.imageUrl || '',
          duration,
        },
      }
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
    const hasCardId = Boolean(String(payload.cardId || '').trim())
    const hasOptionId = Boolean(String(payload.optionId || '').trim())
    // 决策确认不能降级成普通文字。否则页面会先显示用户气泡，
    // 但服务端不会执行卡片对应的业务动作。
    if (hasCardId !== hasOptionId) {
      const err = new Error('CARD_OPTION_INVALID')
      handlers.onError?.(err)
      return Promise.reject(err)
    }
    if (payload.userLocation === undefined && typeof wx !== 'undefined' && typeof wx.getLocation === 'function') {
      const text = String(payload.content || '').trim()
      const isWeatherQuery = WEATHER_QUERY_RE.test(text)
      if (!isWeatherQuery || hasExplicitWeatherLocation(text)) {
        return ChatApi.sendMessageStream({ ...payload, userLocation: null }, handlers)
      }
      const cachedLocation = getFreshCachedUserLocation()
      if (cachedLocation !== undefined) {
        return ChatApi.sendMessageStream({ ...payload, userLocation: cachedLocation ?? null }, handlers)
      }
      // 仅在问及本地天气且尚未缓存定位时，静默检查已授权定位（最多等 250ms），未授权绝不弹窗
      return Promise.race([
        getAuthorizedUserLocation(),
        new Promise<undefined>((resolve) => setTimeout(() => resolve(undefined), SEND_LOCATION_RACE_MS)),
      ]).then((loc) => ChatApi.sendMessageStream({ ...payload, userLocation: loc ?? null }, handlers))
    }
    const { onData, onDone, onError, onFirstChunk, onTask, onAnalysisId, onCard } = handlers
    const streamTraceId = generateTraceId()
    let url = resolveRequestUrl(`${MOJING_CHAT_SESSIONS_PATH}/${encodeURIComponent(payload.sessionId)}/send`)
    let data: Record<string, unknown> = {}
    let getHeaders: () => Record<string, string>

    if (USE_LOCAL_PRIVATE_MODE) {
      url = LOCAL_AGENT_INGRESS_URL
      getHeaders = () =>
        ensureTraceIdHeader(
          {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream',
          },
          streamTraceId,
        ).headers
      data = {
        message_type: 'user_message',
        source: 'app',
        tenant_key: 'local_user',
        session_key: 'main:' + (payload.sessionId || 'local_session'),
        message: payload.content || '',
        delivery: { mode: 'sse', format: 'mojing' },
        prompt_surface: 'app',
      }
      if (payload.imageUrl) {
        let finalImageRef = payload.imageUrl
        if (finalImageRef.startsWith('http://tmp/') || finalImageRef.startsWith('wxfile://')) {
          try {
            const fs = typeof wx !== 'undefined' && wx.getFileSystemManager ? wx.getFileSystemManager() : null
            if (fs && typeof fs.readFileSync === 'function') {
              const b64 = fs.readFileSync(finalImageRef, 'base64') as string
              if (b64) {
                let mime = 'image/jpeg'
                const lower = finalImageRef.toLowerCase()
                if (lower.endsWith('.png')) mime = 'image/png'
                else if (lower.endsWith('.webp')) mime = 'image/webp'
                finalImageRef = `data:${mime};base64,${b64}`
              }
            }
          } catch (e) {
            console.warn('[sendMessageStream] convert tmp to base64 failed', e)
          }
        }
        data.media = [finalImageRef]
        data.image_url = finalImageRef
      }
      if (payload.idempotencyKey) {
        data.idempotency_key = payload.idempotencyKey
      }
      if (payload.cardId && payload.optionId) {
        data.card_id = payload.cardId
        data.option_id = payload.optionId
      }
    } else {
      const userLocation = normalizeUserLocation(payload.userLocation)
      data = {
        content: payload.content || '',
        message_type: payload.messageType || 'text',
        media_asset_id: payload.mediaAssetId || '',
        image_url: payload.imageUrl || '',
        voice_url: payload.voiceUrl || '',
        analysis_id: payload.analysisId || '',
        report_id: payload.reportId || '',
      }
      if (payload.idempotencyKey) {
        data.idempotency_key = payload.idempotencyKey
      }
      if (userLocation) {
        data.user_location = {
          latitude: userLocation.latitude,
          longitude: userLocation.longitude,
          coordinate_type: userLocation.coordinateType,
        }
      }
      if (payload.cardId && payload.optionId) {
        data.card_id = payload.cardId
        data.option_id = payload.optionId
      }
      getHeaders = () => buildSseOrUploadHeaders({ includeAuth: true, traceId: streamTraceId })
    }

    let doneEmitted = false
    const emitDoneOnce = (doneData?: Record<string, unknown>) => {
      if (doneEmitted) return
      doneEmitted = true
      onDone?.(doneData)
    }

    return executeWxSseRequest({
      url,
      data,
      getHeaders,
      timeoutMs: CHAT_SSE_TIMEOUT_MS,
      onFirstChunk,
      onTask,
      onError,
      onTraceId(traceId) {
        sseDiag.recordTraceId?.(traceId)
      },
      onChunkBytes(byteLength) {
        sseDiag.recordRawChunk(byteLength)
        sseDiag.markFirstRawChunk()
      },
      onMessage(message) {
        dispatchChatSseMessage(message, {
          onData,
          onDone: emitDoneOnce,
          onAnalysisId,
          onCard,
        })
      },
      onFallbackPlainText(rawText) {
        emitPlainTextFallback(rawText, onData, emitDoneOnce)
      },
      formatApiError: createSseApiError,
      shouldRefreshErrorBody(body) {
        if (USE_LOCAL_PRIVATE_MODE) return false
        const code = typeof body.code === 'number' ? body.code : Number(body.code || 0)
        const msg = typeof body.msg === 'string'
          ? body.msg
          : (typeof body.message === 'string' ? body.message : '')
        return shouldRefreshAccessToken(code, msg)
      },
      canRetryAuth: () => !USE_LOCAL_PRIVATE_MODE,
      refreshAuth: refreshAccessTokenForRequest,
      onDoneFallback: () => emitDoneOnce(),
    })
  },
}

const chatApi = {
  chat: ChatApi,
}

export default chatApi

export type { ApiResponse }
