interface StoredProgressDisplay {
  progress?: unknown
  updatedAt?: unknown
}

export interface DeepReportDisplayIdentity {
  taskId?: string
  reportId?: string
  resultId?: string
  stageCode?: string
  surface?: string
}

export type GenerationProgressDisplayKind = 'deep-report' | 'skin-diary'

const DEEP_REPORT_DISPLAY_STORAGE_PREFIX = 'generation_progress_display:deep-report'
const SKIN_DIARY_DISPLAY_STORAGE_PREFIX = 'generation_progress_display:skin-diary'
const DISPLAY_PROGRESS_MAX_AGE_MS = 24 * 60 * 60 * 1000

function normalizePercent(raw: unknown): number {
  const value = typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
  return Math.max(0, Math.min(100, Math.round(value)))
}

function normalizeKeyPart(raw: unknown): string {
  const value = typeof raw === 'string' ? raw.trim() : ''
  return value ? encodeURIComponent(value) : ''
}

export function getDeepReportDisplayStorageKey(identity: DeepReportDisplayIdentity): string {
  return getGenerationProgressDisplayStorageKey('deep-report', identity)
}

export function getGenerationProgressDisplayStorageKey(
  kind: GenerationProgressDisplayKind,
  identity: DeepReportDisplayIdentity,
): string {
  const taskKey = normalizeKeyPart(identity.taskId || identity.reportId || identity.resultId)
  if (!taskKey) return ''
  const stageKey = normalizeKeyPart(identity.stageCode) || 'unknown'
  const surfaceKey = normalizeKeyPart(identity.surface) || 'default'
  const prefix = kind === 'skin-diary'
    ? SKIN_DIARY_DISPLAY_STORAGE_PREFIX
    : DEEP_REPORT_DISPLAY_STORAGE_PREFIX
  return `${prefix}:${surfaceKey}:${taskKey}:${stageKey}`
}

export function readDeepReportDisplayProgress(storageKey: string): number {
  if (!storageKey) return 0
  try {
    const stored = wx.getStorageSync(storageKey) as StoredProgressDisplay | undefined
    if (!stored || typeof stored !== 'object') return 0
    const updatedAt = typeof stored.updatedAt === 'number' ? stored.updatedAt : 0
    if (updatedAt > 0 && Date.now() - updatedAt > DISPLAY_PROGRESS_MAX_AGE_MS) {
      wx.removeStorageSync(storageKey)
      return 0
    }
    return normalizePercent(stored.progress)
  } catch (err) {
    console.warn('[generation-progress-display] read failed', err)
    return 0
  }
}

export function saveDeepReportDisplayProgress(
  storageKey: string,
  progress: number,
  maxProgress = 100,
): number {
  const cappedMax = normalizePercent(maxProgress)
  const boundedProgress = Math.min(cappedMax, normalizePercent(progress))
  if (!storageKey) return boundedProgress
  const nextProgress = Math.min(
    cappedMax,
    Math.max(readDeepReportDisplayProgress(storageKey), boundedProgress),
  )
  try {
    wx.setStorageSync(storageKey, {
      progress: nextProgress,
      updatedAt: Date.now(),
    })
  } catch (err) {
    console.warn('[generation-progress-display] save failed', err)
  }
  return nextProgress
}
