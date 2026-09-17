const { getReportList } = require('../../../services/deepreport')

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

function scoreToColor(score: number | null | undefined): string {
  if (score === null || score === undefined) return '#d0c9c5'
  if (score >= 75) return '#7cc48a'
  if (score >= 55) return '#e8ae72'
  return '#e88080'
}

function scoreToLabel(score: number | null | undefined): string {
  if (score === null || score === undefined) return ''
  if (score >= 85) return '优秀'
  if (score >= 70) return '良好'
  if (score >= 55) return '稳定'
  if (score >= 35) return '一般'
  return '较差'
}

function formatDate(createTime: string): {
  dayStr: string; weekdayStr: string; monthKey: string; monthLabel: string
} {
  const d = new Date(createTime.replace(' ', 'T'))
  const year = d.getFullYear()
  const month = d.getMonth() + 1
  const day = d.getDate()
  const weekday = WEEKDAYS[d.getDay()]
  const monthKey = `${year}-${String(month).padStart(2, '0')}`
  const monthLabel = `${year}年${month}月`
  const dayStr = `${month}月${day}日`
  const weekdayStr = `周${weekday}`
  return { dayStr, weekdayStr, monthKey, monthLabel }
}

interface ReportItem {
  reportId: string
  summary: string
  readStatus: number
  createTime: string
  overallScore: number | null
  signalNames: string[]
  skinImageUrl: string | null
  dayStr: string
  weekdayStr: string
  monthKey: string
  monthLabel: string
  scoreColor: string
  scoreBadgeText: string
}

interface ReportGroup {
  monthLabel: string
  monthKey: string
  items: ReportItem[]
}

Page({
  data: {
    statusBarHeight: 0,
    totalCount: 0,
    reportGroups: [] as ReportGroup[],
    showEmpty: false,
    loading: true,
  },

  onLoad() {
    const sys = wx.getSystemInfoSync()
    this.setData({ statusBarHeight: sys.statusBarHeight })
    this._loadData()
  },

  _loadData() {
    getReportList(20).then((list: ReportItem[]) => {
      if (!list || list.length === 0) {
        this.setData({ totalCount: 0, showEmpty: true, loading: false })
        return
      }

      const enriched: ReportItem[] = list.map((r: ReportItem) => {
        const { dayStr, weekdayStr, monthKey, monthLabel } = formatDate(r.createTime)
        const score = r.overallScore
        const label = scoreToLabel(score)
        const scoreBadgeText = score !== null ? `${score} · ${label}` : ''
        return Object.assign({}, r, {
          dayStr, weekdayStr, monthKey, monthLabel,
          scoreColor: scoreToColor(score),
          scoreBadgeText,
        })
      })

      const groupMap: Record<string, ReportGroup> = {}
      const groupOrder: string[] = []
      enriched.forEach((item: ReportItem) => {
        if (!groupMap[item.monthKey]) {
          groupMap[item.monthKey] = { monthLabel: item.monthLabel, monthKey: item.monthKey, items: [] }
          groupOrder.push(item.monthKey)
        }
        groupMap[item.monthKey].items.push(item)
      })
      const reportGroups = groupOrder.map((k) => groupMap[k])

      this.setData({ totalCount: list.length, reportGroups, showEmpty: false, loading: false })
    }).catch(() => {
      this.setData({ showEmpty: true, loading: false })
    })
  },

  handleCardTap(e: WechatMiniprogram.BaseEvent) {
    const reportId = (e.currentTarget.dataset as { reportId: string }).reportId
    wx.navigateTo({ url: `/package-report/pages/deep-report/index?reportId=${reportId}` })
  },

  goBack() {
    wx.navigateBack()
  },
})
