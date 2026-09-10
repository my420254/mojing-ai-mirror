import SkinDiaryApi, {
  toHistoryListItem,
  type HistoryListItem,
  type StepVO,
} from '../../../api/skin-diary'
import {
  takePendingSkinDiaryHistoryRecord,
} from '../../../utils/skin-diary-history-selection'

type TabKey = 'morning' | 'evening'
type ViewState = 'loading' | 'success' | 'error'
type ProgressState = 'done' | 'active' | 'pending'

interface TaskStepView {
  order: number
  title: string
  usage: string
  effect: string
  focusArea: string
}

interface ProgressItem {
  order: number
  state: ProgressState
}

interface PageData {
  statusBarHeight: number
  headerRightInset: number
  viewState: ViewState
  errorMessage: string
  historyRecordId: string
  record: HistoryListItem | null
  activeTab: TabKey
  taskTitle: string
  taskSteps: TaskStepView[]
  currentStep: TaskStepView | null
  currentStepIndex: number
  totalSteps: number
  progressItems: ProgressItem[]
  progressPercent: number
  taskHeadline: string
  taskDescription: string
  focusText: string
  amountText: string
  methodText: string
  showCheekFocus: boolean
  canGoPrevious: boolean
  canGoNext: boolean
  isFinished: boolean
}

function normalizeSteps(steps: StepVO[]): TaskStepView[] {
  return [...steps]
    .sort((left, right) => left.order - right.order)
    .map((step) => ({
      order: step.order,
      title: step.title || '温和护理',
      usage: step.usage || '取适量产品，避开不适区域后轻柔带开。',
      effect: step.effect || '帮助维持当前肌肤状态，减少额外刺激。',
      focusArea: (step.focus_area || '').trim(),
    }))
}

Page({
  data: {
    statusBarHeight: 0,
    headerRightInset: 110,
    viewState: 'loading',
    errorMessage: '',
    historyRecordId: '',
    record: null,
    activeTab: 'evening',
    taskTitle: '今晚护理',
    taskSteps: [],
    currentStep: null,
    currentStepIndex: 0,
    totalSteps: 0,
    progressItems: [],
    progressPercent: 0,
    taskHeadline: '',
    taskDescription: '',
    focusText: '重点区域',
    amountText: '按产品说明',
    methodText: '按步骤说明操作',
    showCheekFocus: false,
    canGoPrevious: false,
    canGoNext: false,
    isFinished: false,
  } as PageData,

  onLoad(options) {
    const system = wx.getSystemInfoSync()
    const menu = wx.getMenuButtonBoundingClientRect()
    const historyRecordId = String(options?.historyRecordId || '').trim()
    const activeTab: TabKey = options?.tab === 'morning' ? 'morning' : 'evening'
    this.setData({
      statusBarHeight: system.statusBarHeight || 0,
      headerRightInset: menu && menu.left > 0 ? system.windowWidth - menu.left + 12 : 110,
      historyRecordId,
      activeTab,
      taskTitle: activeTab === 'morning' ? '晨间护理' : '今晚护理',
    })

    const pendingRecord = takePendingSkinDiaryHistoryRecord(historyRecordId)
    if (pendingRecord) {
      this._applyRecord(pendingRecord, activeTab)
      return
    }
    if (!historyRecordId) {
      this._showError('缺少本次护理任务的信息，请返回后重试。')
      return
    }
    void this._fetchRecord(historyRecordId, activeTab)
  },

  async _fetchRecord(historyRecordId: string, activeTab: TabKey) {
    this.setData({ viewState: 'loading', errorMessage: '' })
    try {
      const response = await SkinDiaryApi.getDetail(historyRecordId, { showLoading: false, showError: false })
      if (response.code !== 0 || !response.data) throw new Error('skin diary record is unavailable')
      const record = toHistoryListItem({
        id: response.data.id || historyRecordId,
        analyzedAt: response.data.analyzedAt,
        state: response.data.state,
        stateLabel: response.data.stateLabel,
        summary: response.data.summary,
        chips: response.data.chips,
        morningSteps: response.data.morningSteps,
        eveningSteps: response.data.eveningSteps,
      })
      if (!record) throw new Error('skin diary record is invalid')
      this._applyRecord(record, activeTab)
    } catch (error) {
      console.error('[skin-diary/task] 加载失败', error)
      this._showError('护理任务暂时无法加载，请稍后重试。')
    }
  },

  _applyRecord(record: HistoryListItem, activeTab: TabKey) {
    const preferredSteps = activeTab === 'morning' ? record.morningSteps : record.eveningSteps
    const fallbackSteps = activeTab === 'morning' ? record.eveningSteps : record.morningSteps
    const taskSteps = normalizeSteps(preferredSteps.length > 0 ? preferredSteps : fallbackSteps)
    if (taskSteps.length === 0) {
      this._showError('本次检测暂未生成可执行的护理步骤。')
      return
    }
    this.setData({
      viewState: 'success',
      errorMessage: '',
      record,
      taskSteps,
      totalSteps: taskSteps.length,
      isFinished: false,
    })
    this._setCurrentStep(0)
  },

  _setCurrentStep(nextIndex: number) {
    const steps = this.data.taskSteps
    const safeIndex = Math.max(0, Math.min(nextIndex, steps.length - 1))
    const currentStep = steps[safeIndex]
    if (!currentStep) return
    const progressItems: ProgressItem[] = steps.map((_, index) => ({
      order: index + 1,
      state: index < safeIndex ? 'done' : index === safeIndex ? 'active' : 'pending',
    }))
    const focusText = currentStep.focusArea || '按本步说明护理'
    this.setData({
      currentStepIndex: safeIndex,
      currentStep,
      progressItems,
      progressPercent: Math.round(((safeIndex + 1) / steps.length) * 100),
      taskHeadline: currentStep.focusArea ? `${currentStep.title} · 重点${currentStep.focusArea}` : currentStep.title,
      amountText: currentStep.usage.match(/(?:[一二三四五六七八九十两\d]+(?:[–—~～至到-][一二三四五六七八九十两\d]+)?\s*(?:泵|滴|毫升|ml|克)|[一两]?(?:颗|粒)?(?:黄豆|豌豆|米粒)大小|适量)/i)?.[0] || '按产品说明',
      methodText: /不要|避免|切勿|不可|不宜|不能|勿/.test(currentStep.usage) ? '按步骤说明操作' : currentStep.usage.match(/(?:从[^，。；]{1,12})?(?:轻柔|轻轻)?(?:按压|拍打|推开|涂抹|按摩|冲洗)[^，。；]{0,8}/)?.[0] || '按步骤说明操作',
      showCheekFocus: /两颊|双颊|面颊|脸颊/.test(currentStep.focusArea),
      focusText,
      taskDescription: currentStep.effect,
      canGoPrevious: safeIndex > 0,
      canGoNext: safeIndex < steps.length - 1,
    })
  },

  onPrevious() {
    if (!this.data.canGoPrevious || this.data.isFinished) return
    this._setCurrentStep(this.data.currentStepIndex - 1)
  },

  onNext() {
    if (!this.data.canGoNext || this.data.isFinished) return
    this._setCurrentStep(this.data.currentStepIndex + 1)
  },

  onCompleteCurrentStep() {
    if (this.data.viewState !== 'success' || !this.data.currentStep) return
    if (this.data.isFinished) {
      this.onBack()
      return
    }
    if (this.data.canGoNext) {
      this._setCurrentStep(this.data.currentStepIndex + 1)
      wx.showToast({ title: '已完成，继续下一步', icon: 'none' })
      return
    }
    const completedItems = this.data.taskSteps.map((_, index) => ({
      order: index + 1,
      state: 'done' as ProgressState,
    }))
    this.setData({
      isFinished: true,
      progressItems: completedItems,
      progressPercent: 100,
      taskHeadline: '本次护理已完成',
      taskDescription: '已完成全部护理步骤，后续可继续在肌肤日记查看检测结果。',
    })
  },

  onMoreTap() {
    if (this.data.isFinished) return
    wx.showActionSheet({
      itemList: ['跳过当前步骤', '退出任务'],
      success: ({ tapIndex }) => {
        if (tapIndex === 0) {
          if (this.data.canGoNext) {
            this._setCurrentStep(this.data.currentStepIndex + 1)
            wx.showToast({ title: '已跳过当前步骤', icon: 'none' })
          } else {
            wx.showToast({ title: '当前已是最后一步', icon: 'none' })
          }
          return
        }
        this.onBack()
      },
    })
  },

  onRetry() {
    if (this.data.historyRecordId) void this._fetchRecord(this.data.historyRecordId, this.data.activeTab)
  },

  onBack() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack()
      return
    }
    wx.switchTab({ url: '/pages/skin-diary/index' })
  },

  _showError(errorMessage: string) {
    this.setData({ viewState: 'error', errorMessage, taskSteps: [], currentStep: null, progressItems: [] })
  },
})
