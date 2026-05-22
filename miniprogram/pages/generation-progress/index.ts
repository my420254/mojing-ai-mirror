import { SKIN_DIARY_SPRITE_ELF } from '../../constants/ui-assets'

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
    progress: 69,
    statusLabel: '生成中',
    currentTitle: '深层内容生成',
    eta: '约 4 分钟',
    tipLines: [
      '报告生成大约需要 10 分钟，你可以先去做别的事',
      '完成后结果会帮你保留，随时可以回来查看',
    ],
    steps: DEEP_REPORT_STEPS,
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

Page({
  data: {
    statusBarHeight: 0,
    isDone: false,
    doneImageSrc: SKIN_DIARY_SPRITE_ELF,
    ...MOCK_PROGRESS_CONFIG['skin-diary'],
    steps: cloneSteps(MOCK_PROGRESS_CONFIG['skin-diary'].steps),
  } as PageData,

  onLoad(options: Record<string, string | undefined>) {
    const sys = wx.getSystemInfoSync()
    const kind = normalizeKind(options.kind)
    const status = normalizeStatus(options.status)
    const config = MOCK_PROGRESS_CONFIG[kind]
    const isDone = status === 'done' || config.progress >= 100
    this.setData({
      statusBarHeight: sys.statusBarHeight || 0,
      isDone,
      ...config,
      steps: isDone ? markAllStepsDone(config.steps) : cloneSteps(config.steps),
      doneImageSrc: SKIN_DIARY_SPRITE_ELF,
    })
  },

  goBack() {
    wx.navigateBack({
      fail: () => {
        wx.redirectTo({ url: '/pages/chat-detail/index?type=genie' })
      },
    })
  },
})
