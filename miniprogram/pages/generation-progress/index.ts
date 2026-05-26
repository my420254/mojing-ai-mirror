import { SKIN_DIARY_SPRITE_ELF } from '../../constants/ui-assets'
import DeepReportApi, {
  type DeepReportProgressRespVO,
  type DeepReportProgressStepVO,
} from '../../api/deep-report'
import SkinDiaryApi, {
  type SkinDiaryProgressRespVO,
  type SkinDiaryProgressStepVO,
} from '../../api/skin-diary'
import {
  getDeepReportDisplayStorageKey,
  readDeepReportDisplayProgress,
  saveDeepReportDisplayProgress,
} from '../../utils/generation-progress-display'

type GenerationKind = 'deep-report' | 'skin-diary'
type GenerationStatus = 'progress' | 'done'
type StepState = 'done' | 'active' | 'pending'
type ThemeTone = 'deep' | 'diary'

interface GenerationStep {
  label: string
  state: StepState
  statusText: string
}

interface ProgressConfig {
  kind: GenerationKind
  theme: ThemeTone
  title: string
  progress: number
  statusLabel: string
  currentTitle: string
  eta: string
  tipLines: string[]
  steps: GenerationStep[]
  doneTitle: string
}

interface PageData extends ProgressConfig {
  statusBarHeight: number
  isDone: boolean
  doneImageSrc: string
  reportId: string
}

interface DeepProgressBounds {
  min: number
  max: number
}

const DEEP_PROGRESS_BOUNDS: Record<string, DeepProgressBounds> = {
  task_created: { min: 0, max: 5 },
  image_analysis: { min: 5, max: 25 },
  profile_merge: { min: 25, max: 45 },
  deep_content: { min: 45, max: 75 },
  care_plan: { min: 75, max: 90 },
  formatting: { min: 90, max: 94 },
}

const DEEP_REPORT_STEPS: GenerationStep[] = [
  { label: '任务创建', state: 'done', statusText: '已完成' },
  { label: '肌肤图片分析', state: 'done', statusText: '已完成' },
  { label: '用户画像整合', state: 'done', statusText: '已完成' },
  { label: '深层内容生成', state: 'active', statusText: '进行中' },
  { label: '护理方案生成', state: 'pending', statusText: '' },
  { label: '报告排版完成', state: 'pending', statusText: '' },
]

const SKIN_DIARY_STEPS: GenerationStep[] = [
  { label: '任务创建', state: 'done', statusText: '已完成' },
  { label: '当日状态分析', state: 'done', statusText: '已完成' },
  { label: '关注点整理', state: 'active', statusText: '进行中' },
  { label: '护肤路径生成', state: 'pending', statusText: '' },
  { label: '日记内容整理', state: 'pending', statusText: '' },
]

const DEFAULT_PROGRESS_CONFIG: Record<GenerationKind, ProgressConfig> = {
  'deep-report': {
    kind: 'deep-report',
    theme: 'deep',
    title: '深度报告',
    progress: 0,
    statusLabel: '生成中',
    currentTitle: '加载中',
    eta: '',
    tipLines: [
      '报告生成大约需要 10 分钟，你可以先去做别的事',
      '完成后结果会帮你保留，随时可以回来查看',
    ],
    steps: DEEP_REPORT_STEPS.map((step) => ({ ...step, state: 'pending', statusText: '' })),
    doneTitle: '深度报告已生成完成',
  },
  'skin-diary': {
    kind: 'skin-diary',
    theme: 'diary',
    title: '今日肌肤日记',
    progress: 0,
    statusLabel: '生成中',
    currentTitle: '加载中',
    eta: '',
    tipLines: [
      '今天的日记正在生成，只需几分钟',
      '你可以先去做别的事，完成后可以随时回来查看',
    ],
    steps: SKIN_DIARY_STEPS,
    doneTitle: '今日肌肤日记已生成完成',
  },
}

function normalizeKind(raw: string | undefined): GenerationKind {
  return raw === 'deep-report' ? 'deep-report' : 'skin-diary'
}

function normalizeStatus(raw: string | undefined): GenerationStatus {
  return raw === 'done' ? 'done' : 'progress'
}

function cloneSteps(steps: GenerationStep[]): GenerationStep[] {
  return steps.map((step) => ({ ...step }))
}

function markAllStepsDone(steps: GenerationStep[]): GenerationStep[] {
  return steps.map((step) => ({
    ...step,
    state: 'done',
    statusText: '已完成',
  }))
}

function normalizePercent(raw: unknown): number {
  const value = typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
  return Math.max(0, Math.min(100, Math.round(value)))
}

function deepProgressBounds(stageCode: string | undefined): DeepProgressBounds {
  return DEEP_PROGRESS_BOUNDS[stageCode || ''] || DEEP_PROGRESS_BOUNDS.deep_content
}

function deepProgressCap(stageCode: string | undefined): number {
  return deepProgressBounds(stageCode).max
}

function displayStartPercent(
  current: number,
  target: number,
  stageCode: string | undefined,
  previousStageCode: string,
): number {
  const bounds = deepProgressBounds(stageCode)
  if (target >= 100) return 100
  if (current > 0 && previousStageCode === stageCode) {
    return Math.min(Math.max(current, bounds.min), bounds.max)
  }
  if (current > 0 && current >= bounds.min && current <= bounds.max) {
    return current
  }
  return Math.min(Math.max(bounds.min, Math.min(target, bounds.min + 1)), bounds.max)
}

function normalizeSteps(raw: DeepReportProgressStepVO[] | undefined): GenerationStep[] {
  if (!raw || !raw.length) return cloneSteps(DEEP_REPORT_STEPS)
  return raw.map((step) => ({
    label: step.label,
    state: step.state === 'done' || step.state === 'active' || step.state === 'pending'
      ? step.state
      : 'pending',
    statusText: step.statusText || '',
  }))
}

function normalizeSkinSteps(raw: SkinDiaryProgressStepVO[] | undefined): GenerationStep[] {
  if (!raw || !raw.length) return cloneSteps(SKIN_DIARY_STEPS)
  return raw.map((step) => ({
    label: step.label,
    state: step.state === 'done' || step.state === 'active' || step.state === 'pending'
      ? step.state
      : 'pending',
    statusText: step.statusText || '',
  }))
}

function etaFromSeconds(seconds: number | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return '约 4 分钟'
  if (seconds <= 0) return '已完成'
  return `约 ${Math.max(1, Math.ceil(seconds / 60))} 分钟`
}

function configFromDeepProgress(progress: DeepReportProgressRespVO): ProgressConfig {
  const percent = normalizePercent(progress.progressPercent ?? progress.progress)
  const isDone = progress.status === 'completed' || percent >= 100
  const steps = normalizeSteps(progress.steps)
  return {
    kind: 'deep-report',
    theme: 'deep',
    title: progress.title || '深度报告',
    progress: percent,
    statusLabel: progress.statusLabel || (isDone ? '已完成' : '生成中'),
    currentTitle: progress.currentTitle || progress.stageName || '深层内容生成',
    eta: progress.eta || etaFromSeconds(progress.remainingSeconds),
    tipLines: progress.tipLines?.length
      ? progress.tipLines
      : DEFAULT_PROGRESS_CONFIG['deep-report'].tipLines,
    steps: isDone ? markAllStepsDone(steps) : steps,
    doneTitle: '深度报告已生成完成',
  }
}

function configFromSkinProgress(progress: SkinDiaryProgressRespVO): ProgressConfig {
  const percent = normalizePercent(progress.progressPercent ?? progress.progress)
  const isDone = progress.status === 'completed'
  const isFailed = progress.status === 'failed'
  const steps = normalizeSkinSteps(progress.steps)
  return {
    kind: 'skin-diary',
    theme: 'diary',
    title: progress.title || '今日肌肤日记',
    progress: isDone ? 100 : Math.min(percent, 99),
    statusLabel: progress.statusLabel || (isDone ? '已完成' : isFailed ? '生成失败' : '生成中'),
    currentTitle: progress.currentTitle || progress.stageName || (isFailed ? '生成失败' : '当日状态分析'),
    eta: progress.eta || (isFailed ? '' : etaFromSeconds(progress.remainingSeconds)),
    tipLines: progress.tipLines?.length
      ? progress.tipLines
      : DEFAULT_PROGRESS_CONFIG['skin-diary'].tipLines,
    steps: isDone ? markAllStepsDone(steps) : steps,
    doneTitle: '今日肌肤日记已生成完成',
  }
}

Page({
  _progressTimer: 0,
  _displayProgressTimer: 0,
  _kind: 'skin-diary' as GenerationKind,
  _reportId: '',
  _deepDisplayStageCode: '',
  _deepDisplayCap: 0,
  _deepDisplayStorageKey: '',
  _skinEmptyProgressPollCount: 0,
  _hasShownOnce: false,
  _isPageActive: false,

  data: {
    statusBarHeight: 0,
    isDone: false,
    doneImageSrc: SKIN_DIARY_SPRITE_ELF,
    reportId: '',
    ...DEFAULT_PROGRESS_CONFIG['skin-diary'],
    steps: cloneSteps(DEFAULT_PROGRESS_CONFIG['skin-diary'].steps),
  } as PageData,

  onLoad(options: Record<string, string | undefined>) {
    const sys = wx.getSystemInfoSync()
    const kind = normalizeKind(options.kind)
    const status = normalizeStatus(options.status)
    this._isPageActive = true
    this._kind = kind
    this._reportId = String(options.reportId || '').trim()
    const config = DEFAULT_PROGRESS_CONFIG[kind]
    const isDone = status === 'done' || config.progress >= 100
    this.setData({
      statusBarHeight: sys.statusBarHeight || 0,
      isDone,
      ...config,
      steps: isDone ? markAllStepsDone(config.steps) : cloneSteps(config.steps),
      doneImageSrc: SKIN_DIARY_SPRITE_ELF,
      reportId: this._reportId,
    })
    if (kind === 'deep-report') {
      void this.refreshDeepReportProgress()
      this.startDeepReportPolling()
    } else {
      this._skinEmptyProgressPollCount = 0
      void this.refreshSkinDiaryProgress()
      this.startSkinDiaryPolling()
    }
  },

  onShow() {
    this._isPageActive = true
    if (!this._hasShownOnce) {
      this._hasShownOnce = true
      return
    }
    this.resumeProgressPolling()
  },

  onHide() {
    this._isPageActive = false
    this.pauseProgressPolling()
  },

  onUnload() {
    this._isPageActive = false
    this.pauseProgressPolling()
  },

  pauseProgressPolling() {
    this.stopDeepReportPolling()
    this.stopDeepReportDisplayTicker()
  },

  resumeProgressPolling() {
    if (this.data.isDone) return
    if (this._kind === 'deep-report') {
      void this.refreshDeepReportProgress()
      this.startDeepReportPolling()
      return
    }
    void this.refreshSkinDiaryProgress()
    this.startSkinDiaryPolling()
  },

  startDeepReportPolling() {
    this.stopDeepReportPolling()
    this._progressTimer = setInterval(() => {
      void this.refreshDeepReportProgress()
    }, 10000) as unknown as number
  },

  stopDeepReportPolling() {
    if (this._progressTimer) {
      clearInterval(this._progressTimer)
      this._progressTimer = 0
    }
  },

  startSkinDiaryPolling() {
    this.stopDeepReportPolling()
    this._progressTimer = setInterval(() => {
      void this.refreshSkinDiaryProgress()
    }, 10000) as unknown as number
  },

  startDeepReportDisplayTicker() {
    if (this._displayProgressTimer) return
    this._displayProgressTimer = setInterval(() => {
      if (!this._isPageActive || this._kind !== 'deep-report' || this.data.isDone) {
        this.stopDeepReportDisplayTicker()
        return
      }
      const cap = this._deepDisplayCap || deepProgressCap(this._deepDisplayStageCode)
      const current = normalizePercent(this.data.progress)
      if (current >= cap) return
      const nextProgress = saveDeepReportDisplayProgress(
        this._deepDisplayStorageKey,
        Math.min(cap, current + 1),
        cap,
      )
      this.setData({ progress: nextProgress })
    }, 5000) as unknown as number
  },

  stopDeepReportDisplayTicker() {
    if (this._displayProgressTimer) {
      clearInterval(this._displayProgressTimer)
      this._displayProgressTimer = 0
    }
  },

  async refreshDeepReportProgress() {
    if (this._kind !== 'deep-report' || !this._isPageActive) return
    try {
      const res = await DeepReportApi.getProgress(this._reportId, { showLoading: false, showError: false })
      if (!this._isPageActive) return
      if (res.code !== 0 || !res.data) {
        this.stopDeepReportDisplayTicker()
        this._deepDisplayStageCode = ''
        this._deepDisplayCap = 0
        this._deepDisplayStorageKey = ''
        this.setData({
          progress: 0,
          statusLabel: '暂无任务',
          currentTitle: '暂无生成任务',
          eta: '',
          steps: cloneSteps(DEEP_REPORT_STEPS).map((step) => ({
            ...step,
            state: 'pending',
            statusText: '',
          })),
          tipLines: ['当前没有正在生成的深度报告', '你可以回到魔镜精灵继续触发生成'],
          isDone: false,
        })
        this.stopDeepReportPolling()
        return
      }
      if (this._reportId && res.data.reportId && res.data.reportId !== this._reportId) {
        this.stopDeepReportDisplayTicker()
        this._deepDisplayStageCode = ''
        this._deepDisplayCap = 0
        this._deepDisplayStorageKey = ''
        this.setData({
          progress: 0,
          statusLabel: '暂无任务',
          currentTitle: '暂无生成任务',
          eta: '',
          steps: cloneSteps(DEEP_REPORT_STEPS).map((step) => ({
            ...step,
            state: 'pending',
            statusText: '',
          })),
          tipLines: ['当前报告暂无生成进度', '你可以回到魔镜精灵查看最新任务'],
          isDone: false,
        })
        this.stopDeepReportPolling()
        return
      }
      const config = configFromDeepProgress(res.data)
      const isDone = res.data.status === 'completed' || config.progress >= 100
      const stageCode = res.data.stageCode || ''
      const displayStorageKey = getDeepReportDisplayStorageKey({
        taskId: res.data.taskId,
        reportId: res.data.reportId || this._reportId,
        resultId: res.data.resultId,
        stageCode,
      })
      const cap = isDone ? 100 : deepProgressCap(stageCode)
      const storedProgress = Math.min(cap, readDeepReportDisplayProgress(displayStorageKey))
      const currentProgress = this._deepDisplayStageCode === stageCode
        ? normalizePercent(this.data.progress)
        : 0
      const displayProgress = isDone
        ? 100
        : displayStartPercent(
          Math.max(currentProgress, storedProgress),
          config.progress,
          stageCode,
          this._deepDisplayStageCode,
        )
      const persistedDisplayProgress = saveDeepReportDisplayProgress(displayStorageKey, displayProgress, cap)
      this._deepDisplayStageCode = stageCode
      this._deepDisplayCap = cap
      this._deepDisplayStorageKey = displayStorageKey
      this.setData({
        ...config,
        progress: persistedDisplayProgress,
        isDone,
        steps: isDone ? markAllStepsDone(config.steps) : config.steps,
        reportId: res.data.reportId || res.data.resultId || this._reportId,
      })
      if (isDone || res.data.status === 'failed') {
        this.stopDeepReportPolling()
        this.stopDeepReportDisplayTicker()
      } else {
        this.startDeepReportDisplayTicker()
      }
    } catch (err) {
      if (!this._isPageActive) return
      console.warn('[generation-progress] refresh deep report failed', err)
      this.stopDeepReportDisplayTicker()
      this._deepDisplayStorageKey = ''
      this.setData({
        progress: 0,
        statusLabel: '暂时无法获取',
        currentTitle: '进度加载失败',
        eta: '',
        steps: cloneSteps(DEEP_REPORT_STEPS).map((step) => ({
          ...step,
          state: 'pending',
          statusText: '',
        })),
        tipLines: ['当前网络不稳定，稍后回来会继续同步结果'],
        isDone: false,
      })
    }
  },

  async refreshSkinDiaryProgress() {
    if (this._kind !== 'skin-diary' || !this._isPageActive) return
    try {
      const res = await SkinDiaryApi.getProgress({ showLoading: false, showError: false })
      if (!this._isPageActive) return
      if (res.code !== 0 || !res.data) {
        this._skinEmptyProgressPollCount += 1
        this.setData({
          progress: 0,
          statusLabel: '暂无任务',
          currentTitle: '暂无生成任务',
          eta: '',
          steps: cloneSteps(SKIN_DIARY_STEPS).map((step) => ({
            ...step,
            state: 'pending',
            statusText: '',
          })),
          tipLines: ['当前没有正在生成的肌肤日记', '你可以回到魔镜精灵继续触发生成'],
          isDone: false,
        })
        if (this._skinEmptyProgressPollCount >= 3) {
          this.stopDeepReportPolling()
        }
        return
      }

      this._skinEmptyProgressPollCount = 0
      const config = configFromSkinProgress(res.data)
      const isDone = res.data.status === 'completed'
      this.setData({
        ...config,
        isDone,
        steps: isDone ? markAllStepsDone(config.steps) : config.steps,
      })
      if (isDone || res.data.status === 'failed') {
        this.stopDeepReportPolling()
      }
    } catch (err) {
      if (!this._isPageActive) return
      console.warn('[generation-progress] refresh skin diary failed', err)
      this.setData({
        progress: 0,
        statusLabel: '暂时无法获取',
        currentTitle: '进度加载失败',
        eta: '',
        steps: cloneSteps(SKIN_DIARY_STEPS).map((step) => ({
          ...step,
          state: 'pending',
          statusText: '',
        })),
        tipLines: ['当前网络不稳定，稍后回来会继续同步结果'],
        isDone: false,
      })
    }
  },

  goBack() {
    wx.navigateBack({
      fail: () => {
        wx.redirectTo({ url: '/pages/chat-detail/index?type=genie' })
      },
    })
  },
})
