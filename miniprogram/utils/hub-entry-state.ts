import type { MojingTask } from './task-model'

export type HubEntryState = 'daily' | 'mirror_handoff' | 'result_ready'
export type HubDeviceStatus = 'online' | 'offline' | 'unbound'

export const MIRROR_HANDOFF_MAX_AGE_MS = 24 * 60 * 60 * 1000
export const HUB_VIEWED_TASK_IDS_KEY = 'mojing-hub-viewed-task-ids'
export const HUB_RELATION_COPY = '一直在这里 · 与卧室魔镜已同步'
export const HUB_DAILY_GREETING = '你好，今天想从哪件事聊起？'

const DEFAULT_SUGGESTIONS = [
  '用现有产品',
  '控制在5分钟',
  '不要用酸',
]

export interface HubPreamble {
  kind: HubEntryState
  title: string
  body: string
  hint?: string
  primaryLabel: string
  taskId: string
  taskType: string
  contentId: string
  renderViewId: string
  detailUrl: string
  openAction: 'navigate' | 'switchTab' | ''
  expandable: boolean
}

export interface HubResultOpenTarget {
  action: 'navigate' | 'switchTab'
  url: string
}

export interface HubEntryResolveInput {
  tasksOk: boolean
  tasks: MojingTask[]
  viewedTaskIds: string[]
  mirrorOk: boolean
  mirrorPreview: string
  mirrorActivityMs: number
  nowMs: number
  dailyGreeting: string
}

export interface HubEntryResolveResult {
  entryState: HubEntryState
  preamble: HubPreamble | null
  suggestions: string[]
  composeFailed: boolean
}

export function taskTimestampMs(task: MojingTask): number {
  const raw = task.updatedAt || task.createdAt
  const ms = Date.parse(raw)
  return Number.isFinite(ms) ? ms : Number.NEGATIVE_INFINITY
}

export function hasDisplayableResult(task: MojingTask): boolean {
  return Boolean(task.title || task.message || task.contentId || task.detailUrl)
}

export function pickUnreadCompletedTask(
  tasks: MojingTask[],
  viewedTaskIds: string[],
): MojingTask | null {
  const viewed = new Set(viewedTaskIds.filter(Boolean))
  let latest: MojingTask | null = null
  let latestTs = Number.NEGATIVE_INFINITY
  for (const task of tasks) {
    if (task.status !== 'completed') continue
    if (!hasDisplayableResult(task)) continue
    if (viewed.has(task.taskId)) continue
    const ts = taskTimestampMs(task)
    if (!latest || ts >= latestTs) {
      latest = task
      latestTs = ts
    }
  }
  return latest
}

export function isFreshMirrorHandoff(
  preview: string,
  activityMs: number,
  nowMs: number,
  maxAgeMs: number = MIRROR_HANDOFF_MAX_AGE_MS,
): boolean {
  if (!preview.trim()) return false
  if (!Number.isFinite(activityMs) || activityMs <= 0) return false
  return nowMs - activityMs <= maxAgeMs
}

export function hubDeviceStatusFromList(
  devices: Array<{ status?: number }> | null | undefined,
  fetchFailed: boolean,
): HubDeviceStatus {
  if (fetchFailed) return 'unbound'
  const list = Array.isArray(devices) ? devices : []
  if (!list.length) return 'unbound'
  if (list.some((item) => Number(item.status) === 1)) return 'online'
  return 'offline'
}

export function hubDeviceStatusLabel(status: HubDeviceStatus): string {
  if (status === 'online') return '魔镜在线'
  if (status === 'offline') return '魔镜离线'
  return '未绑定'
}

export function isMiniProgramPagePath(url: string): boolean {
  const trimmed = String(url || '').trim()
  return trimmed.startsWith('/pages/')
}

export function formatHubRelativeTime(activityMs: number, nowMs: number): string {
  if (!Number.isFinite(activityMs) || activityMs <= 0) return ''
  const delta = Math.max(0, nowMs - activityMs)
  const minutes = Math.round(delta / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes}分钟前`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours}小时前`
  return '今天早些时候'
}

export function hubMirrorHandoffTitle(preview: string): string {
  const text = String(preview || '').trim()
  if (/\[图片\]/.test(text) || /检测|分析|拍照/.test(text)) return '镜端刚做过检测'
  return '镜端刚聊过'
}

export function resolveHubResultOpenTarget(task: {
  taskType?: string
  detailUrl?: string
  contentId?: string
  renderViewId?: string
  taskId?: string
}): HubResultOpenTarget | null {
  const type = normalizeTaskType(String(task.taskType || ''))
  const detail = String(task.detailUrl || '').trim()
  const id = String(task.renderViewId || task.contentId || task.taskId || '').trim()
  if (type === 'skincare_cabinet') {
    return { action: 'switchTab', url: '/pages/skincare-cabinet/index' }
  }
  if (isMiniProgramPagePath(detail)) {
    if (detail.includes('?') || !id) return { action: 'navigate', url: detail }
    if (detail.includes('deep-report')) {
      return { action: 'navigate', url: `${detail.split('?')[0]}?reportId=${encodeURIComponent(id)}` }
    }
    if (detail.includes('skin-diary')) {
      return { action: 'navigate', url: `${detail.split('?')[0]}?historyRecordId=${encodeURIComponent(id)}` }
    }
    return { action: 'navigate', url: detail }
  }
  if (type === 'deep_report' || type === 'deep_research') {
    if (!id) return null
    return { action: 'navigate', url: `/pages/deep-report/index?reportId=${encodeURIComponent(id)}` }
  }
  if (type === 'skin_diary' || type === 'skin_analysis') {
    if (!id) return null
    return {
      action: 'navigate',
      url: `/pages/skin-diary-history-detail/index?historyRecordId=${encodeURIComponent(id)}`,
    }
  }
  return null
}

export function hubTaskSourceKind(
  taskType: string,
): 'deep-report' | 'skin-diary' | 'skincare-cabinet' {
  const type = normalizeTaskType(taskType)
  if (type === 'skincare_cabinet') return 'skincare-cabinet'
  if (type === 'deep_report' || type === 'deep_research') return 'deep-report'
  return 'skin-diary'
}

/** 中枢首屏只露出最近一轮；更早的留给上拉。 */
export function sliceHubEntryVisibleMessages<T extends { role?: string }>(
  messages: T[] | undefined,
): { visible: T[]; deferred: T[] } {
  const list = [...(messages || [])]
  if (!list.length) return { visible: list, deferred: [] }
  let lastResult = -1
  let lastTurn = -1
  let lastUser = -1
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const role = list[i].role
    if (lastTurn < 0 && role === 'hub_turn') lastTurn = i
    if (lastResult < 0 && role === 'hub_result') lastResult = i
    if (lastUser < 0 && role === 'user') lastUser = i
    if (lastTurn >= 0 && lastResult >= 0 && lastUser >= 0) break
  }
  // 进入页和对话中的窗口必须使用同一套边界：新轮优先，其次是已完成
  // 结果，最后才退回“最近一条用户消息”。
  let start = lastTurn > lastResult
    ? Math.min(list.length, lastTurn + 1)
    : lastResult >= 0
      ? lastResult
      : lastUser
  if (start < 0) {
    let count = 0
    start = list.length
    for (let i = list.length - 1; i >= 0; i -= 1) {
      if (list[i].role === 'time') continue
      start = i
      count += 1
      if (count >= 2) break
    }
  }
  if (start > 0 && list[start - 1].role === 'time') start -= 1
  if (start <= 0) return { visible: list, deferred: [] }
  return { visible: list.slice(start), deferred: list.slice(0, start) }
}

export function buildHubSuggestions(primaryLabel: string): string[] {
  const skip = primaryLabel.trim()
  return DEFAULT_SUGGESTIONS.filter((item) => item !== skip).slice(0, 3)
}

const RESULT_READY_TITLE_BY_TYPE: Record<string, string> = {
  skin_analysis: '肤况分析已完成',
  skin_diary: '今日肌肤日记',
  deep_report: '深度报告已完成',
  deep_research: '深度报告已完成',
  skincare_cabinet: '护肤品识别已完成',
}

const RESULT_READY_BODY_BY_TYPE: Record<string, string> = {
  deep_report: '深度报告已生成，可查看完整内容。',
  deep_research: '深度报告已生成，可查看完整内容。',
}

function hasChineseText(value: string): boolean {
  return /[\u3400-\u9fff]/.test(value)
}

function hasEnglishText(value: string): boolean {
  return /[A-Za-z]/.test(value)
}

function normalizeTaskType(taskType: string): string {
  return String(taskType || '').trim().toLowerCase().replace(/-/g, '_')
}

/** 接口常把工人内部名（如 Skin analysis task）写进 title，中枢前置改成中文结果说明。 */
export function hubResultReadyTitle(task: Pick<MojingTask, 'title' | 'taskType'>): string {
  const raw = String(task.title || '').trim()
  if (raw && hasChineseText(raw) && !hasEnglishText(raw)) return raw
  const mapped = RESULT_READY_TITLE_BY_TYPE[normalizeTaskType(task.taskType)]
  if (mapped) return mapped
  if (/skin analysis/i.test(raw)) return RESULT_READY_TITLE_BY_TYPE.skin_analysis
  if (/deep\s*research/i.test(raw)) return RESULT_READY_TITLE_BY_TYPE.deep_research
  if (raw && hasChineseText(raw)) return raw
  return '有新的结果可以查看'
}

export function hubResultReadyBody(task: Pick<MojingTask, 'title' | 'message' | 'taskType'>): string {
  const mapped = RESULT_READY_BODY_BY_TYPE[normalizeTaskType(task.taskType)]
  if (mapped) return mapped
  if (/深度报告|deep\s*(?:report|research)/i.test(String(task.title || ''))) {
    return RESULT_READY_BODY_BY_TYPE.deep_report
  }
  const message = String(task.message || '').trim()
  if (message && hasChineseText(message)) return message
  const rawTitle = String(task.title || '').trim()
  if (rawTitle && hasChineseText(rawTitle) && !hasEnglishText(rawTitle)) return rawTitle
  return '结果已经准备好'
}

export function resolveHubEntry(input: HubEntryResolveInput): HubEntryResolveResult {
  const composeFailed = !input.tasksOk && !input.mirrorOk
  if (composeFailed) {
    return {
      entryState: 'daily',
      preamble: null,
      suggestions: buildHubSuggestions(''),
      composeFailed: true,
    }
  }

  if (input.tasksOk) {
    const unread = pickUnreadCompletedTask(input.tasks, input.viewedTaskIds)
    if (unread) {
      const open = resolveHubResultOpenTarget(unread)
      const preamble: HubPreamble = {
        kind: 'result_ready',
        title: hubResultReadyTitle(unread),
        body: hubResultReadyBody(unread),
        primaryLabel: '查看',
        taskId: unread.taskId,
        taskType: unread.taskType || '',
        contentId: unread.contentId || '',
        renderViewId: unread.renderViewId || '',
        detailUrl: open?.url || unread.detailUrl || '',
        openAction: open?.action || '',
        expandable: false,
      }
      return {
        entryState: 'result_ready',
        preamble,
        suggestions: buildHubSuggestions(preamble.primaryLabel),
        composeFailed: false,
      }
    }
  }

  if (
    input.mirrorOk &&
    isFreshMirrorHandoff(input.mirrorPreview, input.mirrorActivityMs, input.nowMs)
  ) {
    const body = input.mirrorPreview.trim()
    const preamble: HubPreamble = {
      kind: 'mirror_handoff',
      title: hubMirrorHandoffTitle(body),
      body,
      hint: formatHubRelativeTime(input.mirrorActivityMs, input.nowMs),
      primaryLabel: '',
      taskId: '',
      taskType: '',
      contentId: '',
      renderViewId: '',
      detailUrl: '',
      openAction: '',
      expandable: body.length > 36,
    }
    return {
      entryState: 'mirror_handoff',
      preamble,
      suggestions: buildHubSuggestions(''),
      composeFailed: false,
    }
  }

  const greeting = String(input.dailyGreeting || '').trim()
  if (!greeting) {
    return {
      entryState: 'daily',
      preamble: null,
      suggestions: buildHubSuggestions(''),
      composeFailed: false,
    }
  }
  return {
    entryState: 'daily',
    preamble: {
      kind: 'daily',
      title: '',
      body: greeting,
      primaryLabel: '',
      taskId: '',
      taskType: '',
      contentId: '',
      renderViewId: '',
      detailUrl: '',
      openAction: '',
      expandable: false,
    },
    suggestions: buildHubSuggestions(''),
    composeFailed: false,
  }
}

function readViewedIdsRaw(): string[] {
  try {
    const raw = wx.getStorageSync(HUB_VIEWED_TASK_IDS_KEY)
    if (Array.isArray(raw)) {
      return raw.map((item) => String(item || '').trim()).filter(Boolean)
    }
    if (typeof raw === 'string' && raw) {
      return raw.split(',').map((item) => item.trim()).filter(Boolean)
    }
  } catch {
    /* ignore */
  }
  return []
}

export function readHubViewedTaskIds(): string[] {
  return readViewedIdsRaw()
}

export function markHubTaskViewed(taskId: string): void {
  const id = String(taskId || '').trim()
  if (!id) return
  const next = [id, ...readViewedIdsRaw().filter((item) => item !== id)].slice(0, 50)
  try {
    wx.setStorageSync(HUB_VIEWED_TASK_IDS_KEY, next)
  } catch {
    /* ignore */
  }
}
