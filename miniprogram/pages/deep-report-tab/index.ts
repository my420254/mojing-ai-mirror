import { DeepReportApi, DeepReportService, type DeepReportSimpleVO } from '../../api/deep-report'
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

Page({
  data: {
    statusBarHeight: 0,
    loading: true,
    loggedIn: false,
    activeTask: null as ActiveProgressSummary | null,
    latestReport: null as DeepReportSimpleVO | null,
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
        DeepReportApi.getProgress({ showLoading: false, showError: false }).catch(() => null),
        DeepReportService.getLatestReport().catch(() => null),
      ])
      const task = progressRes?.code === 0 ? progressRes.data : null
      const activeTask: ActiveProgressSummary | null =
        task && (task.status === 'requested' || task.status === 'accepted' || task.status === 'progress')
          ? {
              taskId: task.taskId || '',
              reportId: task.reportId || '',
              progress: typeof task.progressPercent === 'number' ? task.progressPercent : 2,
              stageName: task.currentTitle || task.stageName || '正在生成深度报告',
              status: task.status || 'progress',
            }
          : null

      this.setData({
        loading: false,
        loggedIn: true,
        activeTask,
        latestReport: latest || null,
        error: '',
      })
    } catch {
      this.setData({
        loading: false,
        error: '报告状态加载失败，请稍后重试',
      })
    }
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
