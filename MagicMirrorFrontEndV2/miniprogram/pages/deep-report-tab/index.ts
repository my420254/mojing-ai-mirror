import { DeepReportApi, DeepReportService } from '../../api/deep-report'
import {
  buildDeepReportTabHighlights,
  cleanReportPreview,
  formatReportTime,
  isDeepReportTaskSuperseded,
  type DeepReportTabHighlights,
} from '../../utils/deep-report-tab-view'
import { externalTaskProgressTarget } from '../../utils/external-task-progress'
import { localizeGenerationProgressMessage } from '../../utils/generation-progress-card'
import {
  GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
  GENERATION_PROGRESS_DISPLAY_SURFACE,
  getGenerationProgressDisplayStorageKey,
  readDeepReportDisplayProgress,
} from '../../utils/generation-progress-display'
import { getAccessToken } from '../../utils/request'
import { syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { getSafeWindowInfo } from '../../utils/window-metrics'

interface ActiveProgressSummary {
  taskId: string
  reportId: string
  progress: number
  stageName: string
  status: string
}

interface LatestReportView {
  reportId: string
  title: string
  preview: string
  formattedTime: string
  highlights: DeepReportTabHighlights
}

Page({
  data: {
    statusBarHeight: 0,
    loading: true,
    loggedIn: false,
    activeTask: null as ActiveProgressSummary | null,
    latestReport: null as LatestReportView | null,
    error: '',
  },

  onLoad() {
    const sys = getSafeWindowInfo()
    this.setData({ statusBarHeight: sys.statusBarHeight || 0 })
  },

  onShow() {
    syncCustomTabBarForPage(this, 'report')
    void this._refreshTabState()
  },

  async _refreshTabState() {
    const loggedIn = Boolean(getAccessToken())
    if (!loggedIn) {
      this.setData({
        loading: false,
        loggedIn: false,
        activeTask: null,
        latestReport: null,
        error: '',
      })
      return
    }
    this.setData({ loading: true, loggedIn: true, error: '' })
    try {
      const [progressRes, latest] = await Promise.all([
        DeepReportApi.getProgress({ showLoading: false, showError: false }).catch((err: unknown) => {
          console.warn('[deep-report-tab] getProgress failed', err)
          return null
        }),
        DeepReportService.getLatestReport(),
      ])
      const task = progressRes?.code === 0 ? progressRes.data : null
      const isTaskSuperseded = Boolean(
        latest && isDeepReportTaskSuperseded(task?.createdAt, latest.createTime),
      )
      const activeTask: ActiveProgressSummary | null =
        !isTaskSuperseded && task && (task.status === 'requested' || task.status === 'accepted' || task.status === 'progress')
          ? (() => {
              const taskId = task.taskId || ''
              const reportId = task.reportId || ''
              const stageCode = task.stageCode || ''
              const status = task.status || 'progress'
              const rawPercent = typeof task.progressPercent === 'number' ? task.progressPercent : 2
              const displayKey = getGenerationProgressDisplayStorageKey('deep-report', {
                taskId,
                reportId,
                stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
                surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
              })
              const cachedProgress = readDeepReportDisplayProgress(displayKey)
              const stageTarget = externalTaskProgressTarget('deep-report', stageCode, status)
              const rawStage = task.currentTitle || task.stageName || ''
              return {
                taskId,
                reportId,
                progress: Math.max(rawPercent, cachedProgress, stageTarget),
                stageName: localizeGenerationProgressMessage('deep-report', rawStage, '正在生成深度报告'),
                status,
              }
            })()
          : null

      const detail = latest?.reportId
        ? await DeepReportService.getReport(latest.reportId).catch((err: unknown) => {
            console.warn('[deep-report-tab] getReport highlights failed', err)
            return null
          })
        : null

      const latestReport: LatestReportView | null = latest
        ? {
            reportId: latest.reportId,
            title: '最新深度肌肤分析报告',
            preview: cleanReportPreview(latest.summary),
            formattedTime: formatReportTime(latest.createTime),
            highlights: buildDeepReportTabHighlights({
              overallScore: latest.overallScore,
              signalNames: latest.signalNames,
              pageData: detail?.pageData,
            }),
          }
        : null

      this.setData({
        loading: false,
        loggedIn: true,
        activeTask,
        latestReport,
        error: '',
      })
    } catch (err) {
      console.warn('[deep-report-tab] refreshTabState failed', err)
      this.setData({
        loading: false,
        error: '报告状态加载失败，请稍后重试',
      })
    }
  },

  handleRetry() {
    void this._refreshTabState()
  },

  handleOpenProgress() {
    const reportId = this.data.activeTask?.reportId || this.data.activeTask?.taskId || ''
    const url = reportId
      ? `/pages/generation-progress/index?kind=deep-report&reportId=${encodeURIComponent(reportId)}`
      : '/pages/generation-progress/index?kind=deep-report'
    wx.navigateTo({ url })
  },

  handleOpenLatestReport() {
    const reportId = this.data.latestReport?.reportId || ''
    const url = reportId
      ? `/package-report/pages/deep-report/index?reportId=${encodeURIComponent(reportId)}`
      : '/package-report/pages/deep-report/index'
    wx.navigateTo({ url })
  },

  handleOpenHistory() {
    wx.navigateTo({
      url: '/package-report/pages/deep-report-history/index',
    })
  },

  handleGoAgent() {
    wx.switchTab({ url: '/pages/chat-detail/index' })
  },

  handleGoLogin() {
    wx.reLaunch({ url: '/pages/onboard/index' })
  },
})
