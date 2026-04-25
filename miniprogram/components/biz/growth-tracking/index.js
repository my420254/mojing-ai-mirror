// 状态 → 颜色映射（前端静态）
const STATUS_COLOR_MAP = {
  '超棒':  { color: '#90c4a9', bgColor: 'rgba(144,196,169,0.08)', statusColor: '#90c4a9' },
  '稳定':  { color: '#5ba8c8', bgColor: 'rgba(91,168,200,0.08)',  statusColor: '#5ba8c8' },
  '需留意': { color: '#f8d29d', bgColor: 'rgba(248,210,157,0.08)', statusColor: '#f8d29d' },
  '待提升': { color: '#f5a6a6', bgColor: 'rgba(245,166,166,0.08)', statusColor: '#f5a6a6' },
}
const TALENT_COLORS = [
  { color: '#90c4a9', bgColor: 'rgba(144,196,169,0.08)', borderColor: 'rgba(144,196,169,0.14)' },
  { color: '#5ba8c8', bgColor: 'rgba(91,168,200,0.08)',  borderColor: 'rgba(91,168,200,0.14)' },
  { color: '#d4b06a', bgColor: 'rgba(212,176,106,0.08)', borderColor: 'rgba(212,176,106,0.14)' },
]

// 折线图 Y 轴级别
const STATUS_LEVEL = { '超棒': 4, '稳定': 3, '需留意': 2, '待提升': 1 }
const LEVEL_LABELS = ['待提升', '需留意', '稳定', '超棒']
const LEVEL_COLORS = { '超棒': '#90c4a9', '稳定': '#5ba8c8', '需留意': '#f8d29d', '待提升': '#f5a6a6' }
const CHART_LINE_COLOR = '#c4917e'

function scoreToStatus(score) {
  if (score >= 75) return '超棒'
  if (score >= 50) return '稳定'
  if (score >= 25) return '需留意'
  return '待提升'
}

Component({
  options: {
    addGlobalClass: true,
    pureDataPattern: /^_/,
  },

  properties: {
    reportDate:   { type: String, value: '' },
    dimensions:   { type: Array,  value: [] },
    talentTags:   { type: Array,  value: [] },
    signalItems:  { type: Array,  value: [] },
    chartPoints:  { type: Array,  value: [] },
    dayNumber:    { type: Number, value: 1 },
    isFirstReport: { type: Boolean, value: true },
  },

  observers: {
    'dimensions': function(dims) {
      if (!dims || dims.length === 0) {
        this.setData({ viewDimensions: [], legendItems: [] })
        return
      }
      const enriched = dims.map(d => ({
        wide: d.status === '需留意' || d.status === '待提升',
        ...(STATUS_COLOR_MAP[d.status] || {}),
        ...d,
      }))
      const legendItems = enriched.map(d => ({ label: d.name.slice(0, 3), color: d.color }))
      this.setData({ viewDimensions: enriched, legendItems })
    },
    'talentTags': function(tags) {
      if (!tags || tags.length === 0) {
        this.setData({ viewTalentTags: [] })
        return
      }
      const enriched = tags.map((t, i) => ({
        ...(TALENT_COLORS[i % TALENT_COLORS.length]),
        ...t,
      }))
      this.setData({ viewTalentTags: enriched })
    },
    'signalItems': function(items) {
      if (!items || items.length === 0) {
        this.setData({ viewSignalItems: [] })
        return
      }
      this.setData({ viewSignalItems: items })
    },
    'reportDate': function(date) {
      if (!date) return
      const short = date.replace(/(\d+)年(\d+)月(\d+)日/, (_, y, m, d) =>
        `${y}-${String(m).padStart(2,'0')}-${String(d).padStart(2,'0')}`)
      this.setData({ reportDateShort: short })
    },
    'chartPoints': function(points) {
      if (!points || points.length < 2) return
      // Build dim tabs from first point
      const firstDims = points[0].radarDimensions || []
      const dimNames = firstDims.map(d => d.name).filter(Boolean)
      const dimTabs = ['综合', ...dimNames]
      this.setData({ dimTabs })
      // Defer canvas draw until next tick so canvas node is rendered
      setTimeout(() => this._drawChart(), 60)
    },
    'activeChartDim': function() {
      if ((this.data.chartPoints || []).length >= 2) {
        setTimeout(() => this._drawChart(), 60)
      }
    },
  },

  data: {
    reportDateShort: '',
    viewDimensions: [],
    viewTalentTags: [],
    viewSignalItems: [],
    legendItems: [],
    activeChartDim: '综合',
    dimTabs: ['综合'],

    circleIconUrl: 'https://www.figma.com/api/mcp/asset/962174ad-563a-4dc3-95ce-dd4d8cd102ff',
    fiveDimIconUrl: 'https://www.figma.com/api/mcp/asset/f574d2d2-15bd-42b4-bf2e-385bef442aab',
    talentIconUrl: 'https://www.figma.com/api/mcp/asset/83f04d2a-9b1c-49cf-b088-e7a99f1247c6',
    signalIconUrl: 'https://www.figma.com/api/mcp/asset/a853f357-d32f-4a8a-af16-12d418d7a668',
    trackingIconUrl: 'https://www.figma.com/api/mcp/asset/9bb2d824-4bca-454d-879e-5f89bf43ac32',
    chartBgUrl: 'https://www.figma.com/api/mcp/asset/a2747521-463a-4614-95dc-ac38409a3b0c',
    cornerTlUrl: 'https://www.figma.com/api/mcp/asset/7c5653bc-9b61-4819-9d29-45d2f04d8995',
    cornerTrUrl: 'https://www.figma.com/api/mcp/asset/f132429f-43e0-4737-bcca-0d439d503b1f',
    cornerBlUrl: 'https://www.figma.com/api/mcp/asset/8ea226b1-7943-47ec-8210-2cbdd4d394ba',
    cornerBrUrl: 'https://www.figma.com/api/mcp/asset/52b5f26a-9f1e-4cac-9b07-e3f8de956ed3',
    overlayCornerTlUrl: 'https://www.figma.com/api/mcp/asset/bd83901a-4835-4381-b0b7-f25b63fb8a1b',
    overlayCornerBrUrl: 'https://www.figma.com/api/mcp/asset/3d0c066a-9392-4aa0-baff-499dca32b1e4',
  },

  methods: {
    handleGoOverview() {
      this.triggerEvent('gooverview')
    },

    handleGoSecret() {
      this.triggerEvent('gosecret')
    },

    handleDimSwitch(e) {
      const dim = e.currentTarget.dataset.dim
      this.setData({ activeChartDim: dim })
    },

    _drawChart() {
      const points = this.data.chartPoints
      const activeDim = this.data.activeChartDim
      if (!points || points.length < 2) return

      wx.createSelectorQuery().in(this).select('#growth-chart').fields({ node: true, size: true }, (res) => {
        if (!res || !res.node) return
        const canvas = res.node
        const dpr = wx.getSystemInfoSync().pixelRatio
        const w = res.width || 300
        const h = res.height || 160
        canvas.width  = w * dpr
        canvas.height = h * dpr
        const ctx = canvas.getContext('2d')
        ctx.scale(dpr, dpr)
        ctx.clearRect(0, 0, w, h)

        const padL = 36, padR = 16, padT = 12, padB = 32
        const chartW = w - padL - padR
        const chartH = h - padT - padB

        // Y-axis: 4 levels (1-4), draw grid lines and labels
        const yLevels = 4
        for (let i = 0; i < yLevels; i++) {
          const y = padT + chartH - (i / (yLevels - 1)) * chartH
          ctx.beginPath()
          ctx.strokeStyle = 'rgba(196,145,126,0.12)'
          ctx.lineWidth = 1
          ctx.moveTo(padL, y)
          ctx.lineTo(w - padR, y)
          ctx.stroke()
          ctx.fillStyle = '#c4917e'
          ctx.font = `${9 * dpr / dpr}px sans-serif`
          ctx.textAlign = 'right'
          ctx.fillText(LEVEL_LABELS[i].slice(0, 2), padL - 4, y + 3)
        }

        // Compute Y values for active dimension
        const yValues = points.map((pt) => {
          if (activeDim === '综合') {
            const dims = pt.radarDimensions || []
            if (dims.length === 0) return null
            const avgScore = dims.reduce((s, d) => s + (d.score || 0), 0) / dims.length
            return STATUS_LEVEL[scoreToStatus(avgScore)] || null
          } else {
            const dim = (pt.radarDimensions || []).find(d => d.name === activeDim)
            return dim ? (STATUS_LEVEL[dim.status] || null) : null
          }
        })

        // X values: evenly spaced
        const n = points.length
        const xStep = chartW / Math.max(n - 1, 1)

        // Draw line
        ctx.beginPath()
        ctx.strokeStyle = CHART_LINE_COLOR
        ctx.lineWidth = 2
        ctx.lineJoin = 'round'
        let firstPoint = true
        for (let i = 0; i < n; i++) {
          if (yValues[i] == null) continue
          const x = padL + i * xStep
          const y = padT + chartH - ((yValues[i] - 1) / (yLevels - 1)) * chartH
          if (firstPoint) { ctx.moveTo(x, y); firstPoint = false }
          else ctx.lineTo(x, y)
        }
        ctx.stroke()

        // Draw dots + X labels
        for (let i = 0; i < n; i++) {
          const x = padL + i * xStep
          const d = new Date(points[i].createTime.replace(' ', 'T'))
          const label = `${d.getMonth() + 1}/${d.getDate()}`
          // X label
          ctx.fillStyle = '#bbb'
          ctx.font = `${9 * dpr / dpr}px sans-serif`
          ctx.textAlign = 'center'
          ctx.fillText(label, x, h - padB + 12)

          if (yValues[i] == null) continue
          const y = padT + chartH - ((yValues[i] - 1) / (yLevels - 1)) * chartH
          const status = activeDim === '综合'
            ? scoreToStatus((points[i].radarDimensions || []).reduce((s, d) => s + (d.score || 0), 0) / Math.max((points[i].radarDimensions || []).length, 1))
            : ((points[i].radarDimensions || []).find(d => d.name === activeDim) || {}).status
          ctx.beginPath()
          ctx.arc(x, y, 4, 0, Math.PI * 2)
          ctx.fillStyle = LEVEL_COLORS[status] || CHART_LINE_COLOR
          ctx.fill()
          ctx.strokeStyle = '#fff'
          ctx.lineWidth = 1.5
          ctx.stroke()
        }
      }).exec()
    },
  },
})
