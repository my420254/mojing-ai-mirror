/**
 * 肌肤日记 API —— HotGo `/api/mojing/skin-diaries*`
 * 页面内容保持不变，本文件只负责把 HotGo DTO 适配成现有页面使用的字段。
 *
 * 注意：chips[].image_url 和 steps[].focus_area 在后端以 snake_case 返回
 * （JacksonTypeHandler 原样返回 DB JSON 键名，不会转 camelCase）
 */

import request, {
  type ApiResponse,
  type RequestCustom,
} from '../utils/request'
import { latestRawTaskForType } from '../utils/task-model'

import {
  ChatApi,
  type SseStreamHandlers,
} from './chat'

// ---------------------------------------------------------------------------
// Response VO
// ---------------------------------------------------------------------------

export interface StepVO {
  order: number
  title: string
  usage: string
  effect: string
  focus_area?: string
}

export interface ChipVO {
  label: string
  isNew: boolean
  severity?: string
  image_urls?: string[]
  analysis?: string
  suggestion?: string
  care_suggestions?: string[]
}

export interface SkinDiaryRespVO {
  id?: string | number
  state: 'concern' | 'fluctuating' | 'stable' | 'improving' | 'excellent'
  stateLabel: string
  summary: string
  isYesterday: boolean
  analyzedAt: string
  chips: ChipVO[]
  morningSteps: StepVO[]
  eveningSteps: StepVO[]
}

/** GET /skin-diary/chat/init 响应 VO */
export interface SkinDiaryChatInitRespVO {
  conversationId: string
  recentMessages: Array<{
    role: string   // 'user' | 'assistant'
    content: string
  }>
}

const SKIN_DIARY_CHAT_SESSION_STORAGE_KEY = 'mojing-skin-diary-chat-session'

export interface SkinDiaryHistoryQuery {
  pageNo?: number
  pageSize?: number
}

export interface PageResult<T> {
  list: T[]
  total: number
}

export interface SkinDiaryHistoryItemRespVO {
  id: string | number
  analyzedAt: string | number
  state: SkinDiaryRespVO['state']
  stateLabel?: string | null
  summary?: string | null
  chips?: ChipVO[] | null
  morningSteps?: StepVO[] | null
  eveningSteps?: StepVO[] | null
}

export interface HistoryListItem {
  historyRecordId: string | number
  diaryDate: string
  generatedAt: string
  generatedTimeLabel: string
  skinStatus: SkinDiaryRespVO['state']
  stateLabel: string
  summary: string
  chips: ChipVO[]
  morningSteps: StepVO[]
  eveningSteps: StepVO[]
}

export interface SkinDiaryProgressStepVO {
  stageCode: string
  label: string
  state: 'done' | 'active' | 'pending'
  statusText?: string
}

export interface SkinDiaryProgressRespVO {
  progressPercent?: number
  taskId?: string
  taskType?: string
  status?: 'requested' | 'accepted' | 'progress' | 'completed' | 'failed' | 'cancelled' | string
  stageCode?: string
  stageName?: string
  resultId?: string
  contentId?: string
  renderViewId?: string
  errorCode?: string
  errorMessage?: string
  title?: string
  statusLabel?: string
  currentTitle?: string
  eta?: string
  tipLines?: string[]
  steps?: SkinDiaryProgressStepVO[]
  createdAt?: string
  updatedAt?: string
}

const HISTORY_STATE_LABELS: Record<SkinDiaryRespVO['state'], string> = {
  concern: '今日有情况！',
  fluctuating: '今日出现波动～',
  stable: '今日状态稳定！',
  improving: '解锁好皮肤！',
  excellent: '皮肤状态太棒啦！',
}

const ZONE_NAMES = [
  '左面颊', '右面颊', '左眼周', '右眼周',
  '鼻子', '额头', '下巴', '眼周', '唇周',
  '全脸', '鼻部', '鼻翼', '鼻头', '发际线', '眼下', '脸颊', '嘴角',
] as const

type ZoneName = (typeof ZONE_NAMES)[number]

/** 从图片 URL 文件名中提取分区标签，如 "xxx_左面颊.jpg" → "左面颊" */
export function extractZoneLabel(url: string): string {
  if (!url) return ''
  const filename = url.replace(/[?#].*$/, '').split('/').pop() ?? ''
  const match = filename.match(/_([^_.]+)\.\w+$/)
  if (!match) return ''
  const candidate = match[1]
  return ZONE_NAMES.includes(candidate as ZoneName) ? candidate : ''
}

function hasText(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

function normalizeStringArray(value: unknown): string[] | undefined {
  if (Array.isArray(value)) {
    const list = value.filter((item): item is string => hasText(item))
    return list.length > 0 ? list : undefined
  }
  if (!hasText(value)) {
    return undefined
  }

  const trimmed = value.trim()
  if (trimmed.startsWith('[')) {
    try {
      const parsed = JSON.parse(trimmed)
      if (Array.isArray(parsed)) {
        const list = parsed.filter((item): item is string => hasText(item))
        return list.length > 0 ? list : undefined
      }
    } catch {
      // ignore malformed JSON-ish strings and fall back to treating them as a single URL
    }
  }
  return [trimmed]
}

function normalizeChip(chip: unknown): ChipVO | null {
  if (!chip || typeof chip !== 'object') {
    return null
  }

  const raw = chip as Record<string, unknown>
  const label = hasText(raw.label) ? raw.label.trim() : ''
  if (!label) {
    return null
  }
  const rawIsNew = raw.isNew

  const normalized: ChipVO = {
    label,
    isNew: rawIsNew === true || rawIsNew === 'true' || rawIsNew === 1 || rawIsNew === '1',
    ...(hasText(raw.severity) ? { severity: raw.severity.trim() } : {}),
  }

  const imageUrls = normalizeStringArray(raw.image_urls)
  if (imageUrls) {
    normalized.image_urls = imageUrls
  }
  if (hasText(raw.analysis)) {
    normalized.analysis = raw.analysis
  }
  if (hasText(raw.suggestion)) {
    normalized.suggestion = raw.suggestion
  }
  const careSuggestions = normalizeStringArray(raw.care_suggestions)
  if (careSuggestions) {
    normalized.care_suggestions = careSuggestions
  }

  return normalized
}

function normalizeStep(step: unknown): StepVO | null {
  if (!step || typeof step !== 'object') {
    return null
  }

  const raw = step as Partial<StepVO> & { order?: unknown }
  const order =
    typeof raw.order === 'number' ? raw.order
    : typeof raw.order === 'string' && /^\d+$/.test(raw.order) ? Number(raw.order)
    : NaN

  if (!Number.isFinite(order) || !hasText(raw.title) || !hasText(raw.usage) || !hasText(raw.effect)) {
    return null
  }

  return {
    order,
    title: raw.title.trim(),
    usage: raw.usage.trim(),
    effect: raw.effect.trim(),
    ...(hasText(raw.focus_area) ? { focus_area: raw.focus_area.trim() } : {}),
  }
}

function normalizeChips(chips: unknown): ChipVO[] {
  return Array.isArray(chips)
    ? chips.map((chip) => normalizeChip(chip)).filter((chip): chip is ChipVO => Boolean(chip))
    : []
}

function normalizeSteps(steps: unknown): StepVO[] {
  return Array.isArray(steps)
    ? steps.map((step) => normalizeStep(step)).filter((step): step is StepVO => Boolean(step))
    : []
}

function normalizeHistoryRespItem(item: SkinDiaryHistoryItemRespVO): SkinDiaryHistoryItemRespVO {
  return {
    ...item,
    chips: normalizeChips(item.chips),
    morningSteps: normalizeSteps(item.morningSteps),
    eveningSteps: normalizeSteps(item.eveningSteps),
  }
}

export function normalizeSkinDiaryResp(record: SkinDiaryRespVO | null | undefined): SkinDiaryRespVO | null {
  if (!record) {
    return null
  }

  return {
    ...record,
    chips: normalizeChips(record.chips),
    morningSteps: normalizeSteps(record.morningSteps),
    eveningSteps: normalizeSteps(record.eveningSteps),
  }
}

function parseDiaryDate(input: string | number | null | undefined): Date | null {
  if (input === null || input === undefined || input === '') return null
  if (typeof input === 'number') {
    const parsed = new Date(input)
    return Number.isNaN(parsed.getTime()) ? null : parsed
  }

  const normalized = input.includes('T') ? input : input.replace(' ', 'T')
  const parsed = new Date(normalized)
  if (!Number.isNaN(parsed.getTime())) {
    return parsed
  }

  if (/^\d+$/.test(input)) {
    const timestamp = Number(input)
    const timestampDate = new Date(timestamp)
    if (!Number.isNaN(timestampDate.getTime())) {
      return timestampDate
    }
  }

  return null
}

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

export function toHistoryListItem(item: SkinDiaryHistoryItemRespVO): HistoryListItem | null {
  if (!item || (typeof item.id !== 'number' && typeof item.id !== 'string') || !String(item.id).trim() || !item.analyzedAt || !item.state) {
    return null
  }
  if (!(item.state in HISTORY_STATE_LABELS)) {
    return null
  }

  const parsed = parseDiaryDate(item.analyzedAt)
  if (!parsed) {
    return null
  }

  const diaryDate = `${parsed.getFullYear()}-${pad2(parsed.getMonth() + 1)}-${pad2(parsed.getDate())}`
  const generatedTimeLabel = `${pad2(parsed.getHours())}:${pad2(parsed.getMinutes())}`

  return {
    historyRecordId: item.id,
    diaryDate,
    generatedAt: parsed.toISOString(),
    generatedTimeLabel,
    skinStatus: item.state,
    stateLabel: item.stateLabel?.trim() || HISTORY_STATE_LABELS[item.state],
    summary: item.summary?.trim() || '这次记录已生成，点击可查看详细内容。',
    chips: normalizeChips(item.chips),
    morningSteps: normalizeSteps(item.morningSteps),
    eveningSteps: normalizeSteps(item.eveningSteps),
  }
}

const defaultCustom: Partial<RequestCustom> = {
  showLoading: true,
  loadingMsg: '加载中',
}

function normalizeTaskProgress(raw: unknown): SkinDiaryProgressRespVO | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const task = (obj.task && typeof obj.task === 'object' ? obj.task : obj) as Record<string, unknown>
  const taskId = String(task.taskId || task.task_id || '').trim()
  if (!taskId) return null
  const stageName = String(task.stageName || task.stage_label || '').trim()
  const message = String(task.message || '').trim()
  const contentId = String(task.contentId || task.content_id || '').trim()
  const renderViewId = String(task.renderViewId || task.render_view_id || '').trim()
  return {
    progressPercent: typeof task.progress_percent === 'number' ? task.progress_percent : undefined,
    taskId,
    taskType: String(task.taskType || task.task_type || '').trim(),
    status: String(task.status || '').trim(),
    stageCode: String(task.stageCode || task.stage || '').trim(),
    stageName,
    resultId: renderViewId || contentId,
    contentId,
    renderViewId,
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

async function ensureSkinDiaryConversation(): Promise<string> {
  try {
    const existing = wx.getStorageSync(SKIN_DIARY_CHAT_SESSION_STORAGE_KEY)
    if (typeof existing === 'string' && existing.trim()) return existing.trim()
  } catch {
    /* ignore */
  }

  const createRes = await ChatApi.createSession(
    { type: 3, title: '肌肤日记助手' },
    { showLoading: false, showError: false, auth: true },
  )
  const sessionId = createRes.code === 0 ? createRes.data?.sessionId || '' : ''
  if (!sessionId) {
    throw new Error(createRes.msg || '创建肌肤日记对话失败')
  }
  try {
    wx.setStorageSync(SKIN_DIARY_CHAT_SESSION_STORAGE_KEY, sessionId)
  } catch {
    /* ignore */
  }
  return sessionId
}

export const SkinDiaryApi = {
  /** GET /mojing/skin-diaries/latest */
  getLatest(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryRespVO | null>({
      url: '/mojing/skin-diaries/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    }).then((resp) => ({
      ...resp,
      data: normalizeSkinDiaryResp(resp.data),
    }))
  },

  /** GET /skin-diary/progress — 当前用户最新肌肤日记生成进度 */
  getProgress(custom?: Partial<RequestCustom>) {
    return request<unknown>({
      url: '/mojing/tasks',
      method: 'GET',
      params: { limit: 20, task_type: 'skin_diary' },
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        auth: true,
        ...custom,
      },
    }).then((resp) => {
      const raw = latestRawTaskForType(resp.data, 'skin_diary')
      return {
        ...resp,
        data: normalizeTaskProgress(raw),
      }
    })
  },

  /** GET /mojing/skin-diaries/history?pageNo=&pageSize= */
  listHistory(params: SkinDiaryHistoryQuery = {}, custom?: Partial<RequestCustom>) {
    return request<PageResult<SkinDiaryHistoryItemRespVO>>({
      url: '/mojing/skin-diaries/history',
      method: 'GET',
      params: {
        pageNo: params.pageNo ?? 1,
        pageSize: params.pageSize ?? 100,
      },
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    }).then((resp) => ({
      ...resp,
      data: resp.data ? {
        ...resp.data,
        list: Array.isArray(resp.data.list) ? resp.data.list.map((item) => normalizeHistoryRespItem(item)) : [],
      } : resp.data,
    }))
  },

  /** GET /mojing/skin-diaries/{id} */
  getDetail(id: string | number, custom?: Partial<RequestCustom>) {
    return request<SkinDiaryRespVO | null>({
      url: `/mojing/skin-diaries/${encodeURIComponent(String(id))}`,
      method: 'GET',
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    }).then((resp) => ({
      ...resp,
      data: normalizeSkinDiaryResp(resp.data),
    }))
  },

  /** 复用 HotGo skin_diary 会话，返回 conversationId 和历史消息 */
  async chatInit(custom?: Partial<RequestCustom>): Promise<ApiResponse<SkinDiaryChatInitRespVO>> {
    const conversationId = await ensureSkinDiaryConversation()
    const histRes = await ChatApi.getHistory(
      { sessionId: conversationId, pageNo: 1, pageSize: 40 },
      { showLoading: false, showError: false, auth: true, ...custom },
    )
    const recentMessages = histRes.code === 0 && Array.isArray(histRes.data?.list)
      ? histRes.data.list.map((item) => ({
          role: item.senderType === 'user' ? 'user' : 'assistant',
          content: item.content || '',
        })).filter((item) => item.content)
      : []
    return {
      code: histRes.code,
      msg: histRes.msg,
      data: { conversationId, recentMessages },
    }
  },

  /**
   * POST /mojing/chat/sessions/{sessionId}/send — SSE 流式对话
   */
  skinDiaryChat(message: string, handlers: SseStreamHandlers): void {
    ensureSkinDiaryConversation()
      .then((sessionId) => ChatApi.sendMessageStream({
        sessionId,
        messageType: 'text',
        content: message,
      }, handlers))
      .catch((err) => handlers.onError?.(err))
  },
}

export default SkinDiaryApi
