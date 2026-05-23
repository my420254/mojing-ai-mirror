/**
 * 肌肤日记 API —— 对齐 AppSkinDiaryController（@RequestMapping("/skin-diary")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skin-diary/...
 *
 * 注意：chips[].image_url 和 steps[].focus_area 在后端以 snake_case 返回
 * （JacksonTypeHandler 原样返回 DB JSON 键名，不会转 camelCase）
 */

import request, {
  HTTP_BASE_URL,
  HTTP_API_PATH,
  type RequestCustom,
} from '../utils/request'

import {
  buildSseOrUploadHeaders,
  createUtf8StreamDecoder,
  parseAndEmitSse,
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
  id?: number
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

export interface SkinDiaryHistoryQuery {
  pageNo?: number
  pageSize?: number
}

export interface PageResult<T> {
  list: T[]
  total: number
}

export interface SkinDiaryHistoryItemRespVO {
  id: number
  analyzedAt: string | number
  state: SkinDiaryRespVO['state']
  stateLabel?: string | null
  summary?: string | null
  chips?: ChipVO[] | null
  morningSteps?: StepVO[] | null
  eveningSteps?: StepVO[] | null
}

export interface HistoryListItem {
  historyRecordId: number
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
  taskId?: string
  taskType?: string
  status?: 'running' | 'completed' | 'failed' | string
  stageCode?: string
  stageName?: string
  progress?: number
  progressPercent?: number
  estimatedSeconds?: number
  remainingSeconds?: number
  resultId?: string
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
  if (!item || typeof item.id !== 'number' || !item.analyzedAt || !item.state) {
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

export const SkinDiaryApi = {
  /** GET /skin-diary/latest */
  getLatest(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryRespVO | null>({
      url: '/skin-diary/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    }).then((resp) => ({
      ...resp,
      data: normalizeSkinDiaryResp(resp.data),
    }))
  },

  /** GET /skin-diary/progress — 当前用户最新肌肤日记生成进度 */
  getProgress(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryProgressRespVO | null>({
      url: '/skin-diary/progress',
      method: 'GET',
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /** GET /skin-diary/history?pageNo=&pageSize= */
  listHistory(params: SkinDiaryHistoryQuery = {}, custom?: Partial<RequestCustom>) {
    return request<PageResult<SkinDiaryHistoryItemRespVO>>({
      url: '/skin-diary/history',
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

  /** GET /skin-diary/chat/init — 初始化对话，返回 conversationId 和历史消息 */
  chatInit(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryChatInitRespVO>({
      url: '/skin-diary/chat/init',
      method: 'GET',
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /**
   * POST /skin-diary/chat/message/send — SSE 流式对话
   * 复用 api/chat.ts 中已导出的 SSE 工具函数
   */
  skinDiaryChat(message: string, handlers: SseStreamHandlers): void {
    const base = HTTP_BASE_URL.replace(/\/$/, '')
    const url = `${base}${HTTP_API_PATH}/skin-diary/chat/message/send`
    const headers = buildSseOrUploadHeaders({ includeAuth: true })
    const utf8 = createUtf8StreamDecoder()
    let buf = ''
    let doneFired = false

    const safeOnDone = () => {
      if (!doneFired) {
        doneFired = true
        handlers.onDone?.()
      }
    }

    const safeOnError = (err: unknown) => {
      if (!doneFired) {
        doneFired = true
        handlers.onError?.(err)
      }
    }

    /** 自定义 buffer 处理：先检测 event: error，再调用 parseAndEmitSse */
    const processBuf = (buffer: string): string => {
      // 完整事件块以 \n\n 分隔，找到 event: error 时触发 onError
      const parts = buffer.replace(/\r\n/g, '\n').split('\n\n')
      const tail = parts.pop() ?? ''
      let errorFound = false
      const normalParts: string[] = []

      for (const part of parts) {
        const trimmedPart = part.trimEnd()
        if (/(?:^|\n)event:\s*error(?:\s|$)/.test(trimmedPart)) {
          const dataMatch = trimmedPart.match(/\ndata:\s*(.*)/) ?? trimmedPart.match(/^data:\s*(.*)/)
          const msg = dataMatch?.[1]?.trim() || '服务异常'
          safeOnError(new Error(msg))
          errorFound = true
          break
        }
        normalParts.push(part)
      }

      if (errorFound) return ''
      // 重组非错误的完整事件块 + 未完整的尾部
      const reassembled = normalParts.length > 0 ? normalParts.join('\n\n') + '\n\n' + tail : tail
      return parseAndEmitSse(reassembled, handlers.onData, safeOnDone, undefined)
    }

    const task = wx.request({
      url,
      method: 'POST',
      data: { message },
      header: headers,
      enableChunked: true,
      enableHttp2: false,
      enableQuic: false,
      responseType: 'arraybuffer',
      timeout: 600000,
      success(res) {
        try {
          if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
            safeOnError(new Error(`HTTP ${res.statusCode}`))
            return
          }
          if (res?.data) {
            const all =
              typeof res.data === 'string'
                ? res.data
                : utf8.decode(res.data as ArrayBuffer, true)
            buf += all
            buf = processBuf(buf)
          }
          const rest = utf8.decode(undefined, true)
          if (rest) {
            buf += rest
            buf = processBuf(buf)
          }
        } catch (e) {
          safeOnError(e)
          return
        }
        safeOnDone()
      },
      fail(err) {
        safeOnError(err)
      },
    })

    task.onChunkReceived((res) => {
      const chunk = utf8.decode(res.data, false)
      buf += chunk
      buf = processBuf(buf)
    })
  },
}

export default SkinDiaryApi
