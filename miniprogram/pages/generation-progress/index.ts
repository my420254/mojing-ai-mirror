import { SKIN_DIARY_SPRITE_ELF } from '../../constants/ui-assets'
import DeepReportApi, {
  type DeepReportProgressRespVO,
  type DeepReportProgressStepVO,
} from '../../api/deep-report'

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

const MOCK_PROGRESS_CONFIG: Record<GenerationKind, ProgressConfig> = {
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
    progress: 39,
    statusLabel: '生成中',
    currentTitle: '关注点整理',
    eta: '约 2 分钟',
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
      : MOCK_PROGRESS_CONFIG['deep-report'].tipLines,
    steps: isDone ? markAllStepsDone(steps) : steps,
    doneTitle: '深度报告已生成完成',
  }
}

Page({
  _progressTimer: 0,
  _kind: 'skin-diary' as GenerationKind,
  _reportId: '',

  data: {
    statusBarHeight: 0,
    isDone: false,
    doneImageSrc: SKIN_DIARY_SPRITE_ELF,
    reportId: '',
    ...MOCK_PROGRESS_CONFIG['skin-diary'],
    steps: cloneSteps(MOCK_PROGRESS_CONFIG['skin-diary'].steps),
  } as PageData,

  onLoad(options: Record<string, string | undefined>) {
    const sys = wx.getSystemInfoSync()
    const kind = normalizeKind(options.kind)
    const status = normalizeStatus(options.status)
    this._kind = kind
    this._reportId = String(options.reportId || '').trim()
    const config = MOCK_PROGRESS_CONFIG[kind]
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
    }
  },

  onUnload() {
    this.stopDeepReportPolling()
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

  async refreshDeepReportProgress() {
    if (this._kind !== 'deep-report') return
    try {
      const res = await DeepReportApi.getProgress(this._reportId, { showLoading: false, showError: false })
      if (res.code !== 0 || !res.data) {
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
      this.setData({
        ...config,
        isDone,
        steps: isDone ? markAllStepsDone(config.steps) : config.steps,
        reportId: res.data.reportId || res.data.resultId || this._reportId,
      })
      if (isDone || res.data.status === 'failed') {
        this.stopDeepReportPolling()
      }
    } catch (err) {
      console.warn('[generation-progress] refresh deep report failed', err)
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

  goBack() {
    wx.navigateBack({
      fail: () => {
        wx.redirectTo({ url: '/pages/chat-detail/index?type=genie' })
      },
    })
  },
})
