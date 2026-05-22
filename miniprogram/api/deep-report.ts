/**
 * 深度报告 API —— 对齐 AppReportController（@RequestMapping("/report")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /report/...
 *
 * 说明：ui-merge 分支里 `services/deepreport.js` 曾使用 `/report/list`、`/report/:id`，
 * 与当前后端不一致；请统一使用本文件的 `/report/*`。
 */

import request, {
  HTTP_API_PATH,
  HTTP_BASE_URL,
  getAccessToken,
  getTenantId,
  getNgrokInterstitialBypassHeaders,
  PLATFORM_HEADER,
  TERMINAL_WECHAT_MINI_PROGRAM,
  type RequestCustom,
} from '../utils/request'
import { parseAndEmitSse, createUtf8StreamDecoder, type SseStreamHandlers } from './chat'

// ---------------------------------------------------------------------------
// Response VO（与 Java DeepReportSimpleVO / DeepReportRespVO 字段名一致）
// ---------------------------------------------------------------------------

export interface DeepReportSimpleVO {
  reportId: string
  summary?: string
  /** 0-未读 1-已读 */
  readStatus?: number
  /** LocalDateTime → ISO 字符串 */
  createTime?: string
}

export interface DeepReportRespVO {
  reportId: string
  summary?: string
  /** 后端为 Markdown；若实际存 JSON 字符串，页面侧可自行 JSON.parse */
  content: string
  readStatus?: number
  createTime?: string
}

export interface DeepReportProgressStepVO {
  stageCode: string
  label: string
  state: 'done' | 'active' | 'pending'
  statusText?: string
}

export interface DeepReportProgressRespVO {
  taskId?: string
  taskType?: string
  status?: 'running' | 'completed' | 'failed' | string
  stageCode?: string
  stageName?: string
  progress?: number
  progressPercent?: number
  estimatedSeconds?: number
  remainingSeconds?: number
  reportId?: string
  resultId?: string
  errorCode?: string
  errorMessage?: string
  title?: string
  statusLabel?: string
  currentTitle?: string
  eta?: string
  tipLines?: string[]
  steps?: DeepReportProgressStepVO[]
  createdAt?: string
  updatedAt?: string
}

const defaultCustom: Partial<RequestCustom> = {
  showLoading: true,
  loadingMsg: '加载中',
}

export const DeepReportApi = {
  /** GET /report/list?limit= */
  getReportList(limit = 1, custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO[]>({
      url: '/report/list',
      method: 'GET',
      params: { limit },
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/{reportId} */
  getReport(reportId: string, custom?: Partial<RequestCustom>) {
    return request<DeepReportRespVO>({
      url: `/report/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/unread */
  getUnreadReports(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO[]>({
      url: '/report/unread',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/latest — 最新未读（弹窗等） */
  getLatestUnreadReport(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO | null>({
      url: '/report/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** PUT /report/{reportId}/read */
  markAsRead(reportId: string, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: `/report/${encodeURIComponent(reportId)}/read`,
      method: 'PUT',
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        ...custom,
      },
    })
  },

  /** GET /report/progress — 当前用户最新深度报告生成进度 */
  getProgress(reportIdOrCustom?: string | Partial<RequestCustom>, custom?: Partial<RequestCustom>) {
    const reportId = typeof reportIdOrCustom === 'string' ? reportIdOrCustom.trim() : ''
    const customOptions = typeof reportIdOrCustom === 'string' ? custom : reportIdOrCustom
    return request<DeepReportProgressRespVO | null>({
      url: '/report/progress',
      method: 'GET',
      params: reportId ? { reportId } : undefined,
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        ...customOptions,
      },
    })
  },
}

export default DeepReportApi

// ---------------------------------------------------------------------------
// Deep Report Chat API
// ---------------------------------------------------------------------------

export interface DeepReportChatMessage {
  role: string
  content: string
}

export interface DeepReportChatInitRespVO {
  conversationId: string
  recentMessages: DeepReportChatMessage[]
}

const DEEP_REPORT_CHAT_INIT_PATH = '/deep-report/chat/init'
const DEEP_REPORT_CHAT_SEND_PATH = '/deep-report/chat/message/send'
const DEEP_REPORT_SSE_TIMEOUT_MS = 300_000

function buildDeepReportApiUrl(path: string): string {
  return `${HTTP_BASE_URL.replace(/\/$/, '')}${HTTP_API_PATH}${path}`
}

function buildDeepReportSseHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    ...getNgrokInterstitialBypassHeaders(),
    Accept: 'text/event-stream, */*',
    'Content-Type': 'application/json;charset=UTF-8',
    platform: PLATFORM_HEADER,
    terminal: String(TERMINAL_WECHAT_MINI_PROGRAM),
    'tenant-id': getTenantId(),
  }
  const token = getAccessToken()
  if (token) {
    headers.Authorization = token.startsWith('Bearer ') ? token : `Bearer ${token}`
  }
  return headers
}

export const DeepReportChatApi = {
  /** GET /deep-report/chat/init — 返回 conversationId 和历史消息 */
  init(): Promise<DeepReportChatInitRespVO> {
    return request<DeepReportChatInitRespVO>({
      url: DEEP_REPORT_CHAT_INIT_PATH,
      method: 'GET',
      custom: { showLoading: false, showError: false },
    }).then((res) => (res as { data: DeepReportChatInitRespVO }).data)
  },

  /**
   * POST /deep-report/chat/message/send — SSE 流式
   * @param message  用户消息文本
   * @param options  可选项；传入 reportId 时 Agent 只解读这一份报告，不传则读最新一份
   * @param handlers SSE 事件回调
   */
  sendMessageStream(
    message: string,
    options: { reportId?: string } = {},
    handlers: SseStreamHandlers = {},
  ): Promise<void> {
    const { reportId } = options
    const { onData, onDone, onError } = handlers
    const url = buildDeepReportApiUrl(DEEP_REPORT_CHAT_SEND_PATH)
    const headers = buildDeepReportSseHeaders()
    const payload: Record<string, string> = { message }
    if (reportId && reportId.trim()) {
      payload.reportId = reportId.trim()
    }

    return new Promise((resolve, reject) => {
      try {
        const utf8 = createUtf8StreamDecoder()
        let buf = ''
        const task = wx.request({
          url,
          method: 'POST',
          data: payload,
          header: headers,
          enableChunked: true,
          enableHttp2: false,
          enableQuic: false,
          responseType: 'arraybuffer',
          timeout: DEEP_REPORT_SSE_TIMEOUT_MS,
          success(res) {
            try {
              if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
                const err = new Error(`HTTP ${res.statusCode}`)
                onError?.(err); reject(err); return
              }
              if (res?.data) {
                const all = typeof res.data === 'string'
                  ? res.data : utf8.decode(res.data as ArrayBuffer, true)
                buf += all
                buf = parseAndEmitSse(buf, onData, onDone, undefined)
              }
            } catch (e) { onError?.(e) }
            onDone?.(); resolve()
          },
          fail(err) { onError?.(err); reject(err) },
        })
        task.onChunkReceived((res) => {
          buf += utf8.decode(res.data, false)
          buf = parseAndEmitSse(buf, onData, onDone, undefined)
        })
      } catch (e) { onError?.(e); reject(e) }
    })
  },
}

export type { ApiResponse } from '../utils/request'
