
import { DeepReportService } from '../../../api/deep-report'
import { getSafeWindowInfo } from '../../../utils/window-metrics'

const REPORT_ICON_SRC = '/assets/images/profile_menu_report.svg'
const NAV_SUBTITLE_BASE = '阶段性完整分析'

function parseReportDate(createTime?: string): Date | null {
  const raw = (createTime || '').trim()
  if (!raw) return null
  const date = new Date(raw.includes('T') ? raw : raw.replace(' ', 'T'))
  return Number.isNaN(date.getTime()) ? null : date
}

function formatDateLabel(createTime?: string): string {
  const date = parseReportDate(createTime)
  if (!date) return '深度报告'
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`
}

function formatSubLabel(item: { overallScore?: number; signalNames?: string[] }): string {
  const parts: string[] = []
  if (typeof item.overallScore === 'number' && item.overallScore > 0) parts.push(`综合 ${item.overallScore} 分`)
  const names = Array.isArray(item.signalNames) ? item.signalNames.filter(Boolean).slice(0, 3) : []
  if (names.length) parts.push(names.join(' · '))
  return parts.join('  |  ')
}

interface ReportRow {
  reportId: string
  monthLabel: string
  subLabel: string
  featured: boolean
}

Page({
  data: {
    statusBarHeight: 0,
    navRightPadding: 24,
    reportIconSrc: REPORT_ICON_SRC,
    navSubtitle: NAV_SUBTITLE_BASE,
    reports: [] as ReportRow[],
    showEmpty: false,
    loading: true,
  },
  _navigating: false,
  _unloaded: false,

  onLoad() {
    this._unloaded = false
    const win = getSafeWindowInfo()
    const menu = wx.getMenuButtonBoundingClientRect()
    const windowWidth = typeof win.windowWidth === 'number' ? win.windowWidth : 375
    this.setData({
      statusBarHeight: win.statusBarHeight,
      navRightPadding: Math.max(
        24,
        Math.round(windowWidth - (menu?.left || windowWidth) + 8),
      ),
      loading: true,
    })
    void this._loadData(true)
  },

  onShow() {
    this._navigating = false
  },

  onUnload() {
    this._unloaded = true
  },

  _loadData(skipLoadingSet = false) {
    if (!skipLoadingSet && !this.data.loading) {
      this.setData({ loading: true })
    }
    DeepReportService.getReportList(50).then((list) => {
      if (this._unloaded) return
      if (!list || list.length === 0) {
        this.setData({
          reports: [],
          navSubtitle: NAV_SUBTITLE_BASE,
          showEmpty: true,
          loading: false,
        })
        return
      }

      const reports: ReportRow[] = list.map((item, index) => {
        const featured = index === 0
        return {
          reportId: String(item.reportId || ''),
          monthLabel: formatDateLabel(item.createTime),
          subLabel: formatSubLabel(item),
          featured,
        }
      }).filter((item) => item.reportId)

      this.setData({
        reports,
        navSubtitle: `${NAV_SUBTITLE_BASE} · 共${reports.length}份`,
        showEmpty: reports.length === 0,
        loading: false,
      })
    }).catch((err: unknown) => {
      if (this._unloaded) return
      console.error('[deep-report-history] load failed', err)
      wx.showToast({ title: '加载深度报告列表失败，请重试', icon: 'none' })
      this.setData({
        reports: [],
        navSubtitle: '加载失败',
        showEmpty: true,
        loading: false,
      })
    })
  },

  handleCardTap(e: WechatMiniprogram.BaseEvent) {
    const reportId = (e.currentTarget.dataset as { reportId: string }).reportId
    if (!reportId || this._navigating) return
    this._navigating = true
    wx.navigateTo({
      url: `/package-report/pages/deep-report/index?reportId=${encodeURIComponent(reportId)}`,
      fail: () => {
        this._navigating = false
      },
    })
  },

  goBack() {
    wx.navigateBack()
  },
})
