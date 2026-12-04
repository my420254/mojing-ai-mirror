/**
 * 深度报告 API —— HotGo `/api/mojing/deep-reports*`
 * 页面内容保持不变，本文件只负责把 HotGo DTO 适配成现有页面使用的字段。
 */

import request, {
  type ApiResponse,
  type RequestCustom,
} from '../utils/request'
import { ChatApi, type SseStreamHandlers } from './chat'
import { isDismissedFailureRecord } from '../utils/task-model'
import { normalizeDeepReport } from '../utils/deep-report-payload'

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
  overallScore?: number
  signalNames?: string[]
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
  card?: Record<string, unknown>
  cardDismissed?: boolean
  progressPercent?: number
  taskId?: string
  taskType?: string
  status?: 'requested' | 'accepted' | 'progress' | 'completed' | 'failed' | 'cancelled' | string
  stageCode?: string
  stageName?: string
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

function normalizeTaskProgress(raw: unknown): DeepReportProgressRespVO | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const task = (obj.task && typeof obj.task === 'object' ? obj.task : obj) as Record<string, unknown>
  const taskId = String(task.taskId || task.task_id || '').trim()
  if (!taskId) return null
  const stageCode = String(task.stageCode || task.stage || '').trim()
  const stageName = String(task.stageName || task.stage_label || '').trim()
  const message = String(task.message || '').trim()
  const contentId = String(task.contentId || task.content_id || '').trim()
  return {
    taskId,
    cardDismissed: Boolean(task.card_dismissed || task.cardDismissed) || undefined,
    card: task.card && typeof task.card === 'object' && !Array.isArray(task.card)
      ? task.card as Record<string, unknown> : undefined,
    progressPercent: typeof task.progress_percent === 'number' ? task.progress_percent : undefined,
    taskType: String(task.taskType || task.task_type || '').trim(),
    status: String(task.status || '').trim(),
    stageCode,
    stageName,
    reportId: contentId || String(task.reportId || '').trim(),
    resultId: contentId,
    errorCode: String(task.errorCode || task.failure_code || '').trim(),
    errorMessage: String(task.errorMessage || task.failure_message || '').trim(),
    title: String(task.title || '').trim(),
    statusLabel: String(task.statusLabel || task.status_label || '').trim(),
    currentTitle: stageName || message,
    tipLines: message ? [message] : undefined,
    createdAt: String(task.createdAt || task.created_at || '').trim(),
    updatedAt: String(task.updatedAt || task.updated_at || '').trim(),
  }
}

export const DeepReportApi = {
  /** GET /mojing/deep-reports?limit= */
  getReportList(limit = 1, custom?: Partial<RequestCustom>) {
    return request<{ reports?: DeepReportSimpleVO[]; total?: number }>({
      url: '/mojing/deep-reports',
      method: 'GET',
      params: { limit },
      custom: { ...defaultCustom, ...custom },
    }).then((resp) => ({
      ...resp,
      data: Array.isArray(resp.data?.reports) ? resp.data.reports : [],
    }))
  },

  /** GET /mojing/deep-reports/{reportId} */
  getReport(reportId: string, custom?: Partial<RequestCustom>) {
    return request<DeepReportRespVO>({
      url: `/mojing/deep-reports/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /mojing/tasks/{taskId} — 当前深度报告生成进度 */
  getProgress(reportIdOrCustom?: string | Partial<RequestCustom>, custom?: Partial<RequestCustom>) {
    const taskId = typeof reportIdOrCustom === 'string' ? reportIdOrCustom.trim() : ''
    const customOptions = typeof reportIdOrCustom === 'string' ? custom : reportIdOrCustom
    return request<Record<string, unknown>>({
      url: taskId ? `/mojing/tasks/${encodeURIComponent(taskId)}` : '/mojing/tasks',
      method: 'GET',
      params: taskId ? undefined : { limit: 20, task_type: 'deep_report' },
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        ...customOptions,
      },
    }).then((resp) => {
      const taskEnvelope = resp.data as { task?: unknown; tasks?: Array<Record<string, unknown>> } | undefined
      const raw = taskId
        ? (taskEnvelope?.task || resp.data)
        : (taskEnvelope?.tasks || []).find((item) => {
          const type = String(item.task_type || item.taskType || '').trim()
          return (type === 'deep_report' || type === 'deep_research') && !isDismissedFailureRecord(item)
        })
      return {
        ...resp,
        data: normalizeTaskProgress(raw),
      }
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

const DEEP_REPORT_CHAT_SESSION_STORAGE_PREFIX = 'mojing-deep-report-chat-session:'

function deepReportChatSessionStorageKey(reportId?: string): string {
  return `${DEEP_REPORT_CHAT_SESSION_STORAGE_PREFIX}${reportId?.trim() || 'latest'}`
}

async function ensureDeepReportConversation(reportId?: string): Promise<string> {
  const key = deepReportChatSessionStorageKey(reportId)
  try {
    const existing = wx.getStorageSync(key)
    if (typeof existing === 'string' && existing.trim()) return existing.trim()
  } catch (err) { console.debug('[deep-report]', err) }

  const createRes = await ChatApi.createSession(
    { type: 2, title: reportId ? '深度报告对话' : '最新深度报告对话' },
    { showLoading: false, showError: false, auth: true },
  )
  const sessionId = createRes.code === 0 ? createRes.data?.sessionId || '' : ''
  if (!sessionId) {
    throw new Error(createRes.msg || '创建深度报告对话失败')
  }
  try {
    wx.setStorageSync(key, sessionId)
  } catch (err) { console.debug('[deep-report]', err) }
  return sessionId
}

export const DeepReportChatApi = {
  /** 复用 HotGo deep_report 会话，返回 conversationId 和历史消息 */
  async init(options: { reportId?: string } = {}): Promise<DeepReportChatInitRespVO> {
    const conversationId = await ensureDeepReportConversation(options.reportId)
    const histRes = await ChatApi.getHistory(
      { sessionId: conversationId, pageNo: 1, pageSize: 40 },
      { showLoading: false, showError: false, auth: true },
    )
    const recentMessages = histRes.code === 0 && Array.isArray(histRes.data?.list)
      ? histRes.data.list.map((item) => ({
          role: item.senderType === 'user' ? 'user' : 'assistant',
          content: item.content || '',
        })).filter((item) => item.content)
      : []
    return { conversationId, recentMessages }
  },

  /**
   * POST /mojing/chat/sessions/{sessionId}/send — SSE 流式
   * @param message  用户消息文本
   * @param options  可选项；传入 reportId 时 Agent 只解读这一份报告，不传则读最新一份
   * @param handlers SSE 事件回调
   */
  async sendMessageStream(
    message: string,
    options: { reportId?: string } = {},
    handlers: SseStreamHandlers = {},
  ): Promise<void> {
    const conversationId = await ensureDeepReportConversation(options.reportId)
    return ChatApi.sendMessageStream({
      sessionId: conversationId,
      messageType: 'text',
      content: message,
      reportId: options.reportId,
    }, handlers)
  },
}

export type { ApiResponse } from '../utils/request'

function assertDeepReportOk<T>(res: ApiResponse<T> | undefined | null, fallbackMsg: string): ApiResponse<T> {
  if (!res || res.code !== 0) {
    const msg = res?.msg || res?.message || fallbackMsg || '请求失败'
    const err = new Error(msg) as Error & { code?: number }
    if (res && typeof res.code === 'number') err.code = res.code
    throw err
  }
  return res
}

/**
 * 统一深度报告页面服务（整合原 services/deepreport.js）：严格校验业务码 code === 0，防止失败伪成功。
 */
export const DeepReportService = {
  getLatestReport() {
    return request<{ reports?: DeepReportSimpleVO[] }>({
      url: '/mojing/deep-reports',
      method: 'GET',
      params: { limit: 1 },
      custom: { showLoading: false },
    }).then((res) => {
      assertDeepReportOk(res, '获取最新深度报告失败')
      const list = Array.isArray(res.data?.reports) ? res.data.reports : []
      return list.length > 0 ? list[0] : null
    })
  },

  getReport(reportId: string) {
    return request<Record<string, unknown>>({
      url: `/mojing/deep-reports/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { showLoading: false },
    }).then((res) => {
      assertDeepReportOk(res, '获取深度报告详情失败')
      return normalizeDeepReport(res.data)
    })
  },

  getReportOverview(reportId: string) {
    return request<Record<string, unknown>>({
      url: `/mojing/deep-reports/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { showLoading: false },
    }).then((res) => {
      assertDeepReportOk(res, '获取深度报告总览失败')
      return normalizeDeepReport(res.data)
    })
  },

  markRead(reportId: string) {
    return request<unknown>({
      url: `/mojing/deep-reports/${encodeURIComponent(reportId)}/read`,
      method: 'POST',
      custom: { showLoading: false, showError: false },
    }).then((res) => {
      assertDeepReportOk(res, '标记已读失败')
      return res.data
    })
  },

  getReportList(limit = 20) {
    return request<{ reports?: DeepReportSimpleVO[] }>({
      url: '/mojing/deep-reports',
      method: 'GET',
      params: { limit },
      custom: { showLoading: false },
    }).then((res) => {
      assertDeepReportOk(res, '获取深度报告列表失败')
      return Array.isArray(res.data?.reports) ? res.data.reports : []
    })
  },

  getGrowthChart(reportId?: string, limit = 50) {
    const params: Record<string, string | number> = { limit }
    if (reportId) params.reportId = reportId
    return request<{
      points?: unknown[]
      dayNumber?: number
      isFirstReport?: boolean
      firstDeepReportTime?: string
    }>({
      url: `/mojing/deep-reports/${encodeURIComponent(reportId || 'latest')}/growth-chart`,
      method: 'GET',
      params,
      custom: { showLoading: false },
    }).then((res) => {
      assertDeepReportOk(res, '获取成长趋势失败')
      const data = res.data || {}
      return {
        points: Array.isArray(data.points) ? data.points : [],
        dayNumber: typeof data.dayNumber === 'number' ? data.dayNumber : 1,
        isFirstReport: data.isFirstReport === true,
        firstDeepReportTime: data.firstDeepReportTime || '',
      }
    })
  },
}
