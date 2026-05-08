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
const LEVEL_LABELS = ['待提升', '需留意', '稳定', '超棒']  // 索引 = level - 1
const LEVEL_COLORS = { '超棒': '#90c4a9', '稳定': '#5ba8c8', '需留意': '#f8d29d', '待提升': '#f5a6a6' }
const CHART_LINE_COLOR = '#c4917e'

// 维度切换 tabs：顺序锁定，与五维基准状态保持一致
const DIM_TABS = ['综合', '匀净度', '水油平衡', '纹理细腻', '紧致抗老', '健康度']

// 命中检测半径（CSS 像素）
const HIT_RADIUS = 24
const CHART_TIP_HALF_WIDTH = 96
const CHART_TIP_HEIGHT = 36
const CHART_TIP_GAP = 12
const CHART_TIP_TOP_SAFE = 8
const CHART_TIP_BOTTOM_SAFE = 8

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
    chartTick:    { type: Number, value: 0 },
    isPageScrolling: { type: Boolean, value: false },
    dayNumber:    { type: Number, value: 1 },
    isFirstReport: { type: Boolean, value: true },
  },

  observers: {
    'dimensions': function(dims) {
      if (!dims || dims.length === 0) {
        this.setData({ viewDimensions: [] })
        return
      }
      const enriched = dims.map(d => ({
        wide: d.status === '需留意' || d.status === '待提升',
        ...(STATUS_COLOR_MAP[d.status] || {}),
        ...d,
      }))
      this.setData({ viewDimensions: enriched })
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
      // 切到新报告时关闭悬浮 tooltip 并清空命中上下文
      if (this.data.tipVisible) this.setData({ tipVisible: false })
      this._chartCtx = null
      if (!points || points.length < 2) return
      // Defer canvas draw until next tick so canvas node is rendered
      setTimeout(() => this._drawChart(), 60)
    },
    'activeChartDim': function() {
      if (this.data.tipVisible) this.setData({ tipVisible: false })
      // 立即清空命中上下文，避免 60ms 重绘窗口内触摸命中旧维度坐标
      this._chartCtx = null
      if ((this.data.chartPoints || []).length >= 2) {
        setTimeout(() => this._drawChart(), 60)
      }
    },
    // 页面滚动结束触发：bump chartTick → 重绘 canvas，解决 scroll-view enhanced 内
    // type="2d" canvas 滚动后位置不更新（原生层脱层）的问题。
    'chartTick': function(t) {
      if (t > 0 && (this.data.chartPoints || []).length >= 2) {
        if (this.data.tipVisible) this.setData({ tipVisible: false })
        this._chartCtx = null
        setTimeout(() => this._drawChart(), 30)
      }
    },
  },

  data: {
    reportDateShort: '',
    viewDimensions: [],
    viewTalentTags: [],
    viewSignalItems: [],
    activeChartDim: '综合',
    dimTabs: DIM_TABS,

    // 画布快照：滚动时用 image 占位，避免 wx canvas type="2d" 在 scroll-view 内
    // 的"原生层脱层"问题（官方已知 bug，社区推荐方案）
    chartImageUrl: '',

    // tooltip 状态
    tipVisible: false,
    tipIdx: -1,
    tipX: 0,
    tipY: 0,
    tipDate: '',
    tipDim: '',
    tipScore: '',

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
      this.setData({ activeChartDim: dim, tipVisible: false })
    },

    /**
     * Canvas 触摸命中检测：距最近数据点 < HIT_RADIUS 命中 → 显示 tooltip；否则关闭。
     * 二次点击同一点亦关闭。
     */
    handleCanvasTouch(e) {
      const cc = this._chartCtx
      if (!cc) return
      const points = this.data.chartPoints || []
      if (points.length < 2) return
      const t = e.touches && e.touches[0]
      if (!t) return
      // wx canvas touch event 提供 x/y（CSS 像素，相对 canvas 左上角）
      const tx = t.x
      const ty = t.y

      let bestIdx = -1, bestDist = Infinity
      for (let i = 0; i < cc.yValues.length; i++) {
        const yLevel = cc.yValues[i]
        if (yLevel == null) continue
        const px = cc.padL + i * cc.xStep
        const py = cc.padT + cc.chartH - ((yLevel - 0.5) / 4) * cc.chartH
        const d = Math.hypot(tx - px, ty - py)
        if (d < bestDist) { bestDist = d; bestIdx = i }
      }

      if (bestIdx < 0 || bestDist >= HIT_RADIUS) {
        if (this.data.tipVisible) this.setData({ tipVisible: false })
        return
      }
      // 同点二次触摸 → 关闭
      if (this.data.tipVisible && this.data.tipIdx === bestIdx) {
        this.setData({ tipVisible: false })
        return
      }

      const pt = points[bestIdx]
      const dt = new Date(pt.createTime.replace(' ', 'T'))
      const date = `${dt.getMonth() + 1}/${dt.getDate()}`
      const activeDim = this.data.activeChartDim
      let score = '-'
      if (activeDim === '综合') {
        const dims = pt.radarDimensions || []
        if (dims.length) {
          score = Math.round(dims.reduce((s, x) => s + (x.score || 0), 0) / dims.length)
        }
      } else {
        const dim = (pt.radarDimensions || []).find(d => d.name === activeDim)
        if (dim && typeof dim.score === 'number') score = dim.score
      }

      const yLevel = cc.yValues[bestIdx]
      const px = cc.padL + bestIdx * cc.xStep
      const py = cc.padT + cc.chartH - ((yLevel - 0.5) / 4) * cc.chartH
      // 横向收口到画布内，纵向则在“点上方 / 点下方”之间切换，避免顶部数据被裁掉。
      const clampedX = Math.max(
        CHART_TIP_HALF_WIDTH,
        Math.min(cc.canvasW - CHART_TIP_HALF_WIDTH, px)
      )
      const preferredTipBottom = py - CHART_TIP_GAP
      const minTipBottom = CHART_TIP_HEIGHT + CHART_TIP_TOP_SAFE
      const maxTipBottom = cc.canvasH - CHART_TIP_BOTTOM_SAFE
      const clampedY = preferredTipBottom >= minTipBottom
        ? Math.min(maxTipBottom, preferredTipBottom)
        : Math.min(maxTipBottom, py + CHART_TIP_GAP + CHART_TIP_HEIGHT)

      this.setData({
        tipVisible: true,
        tipIdx: bestIdx,
        tipX: clampedX,
        tipY: clampedY,
        tipDate: date,
        tipDim: activeDim,
        tipScore: score,
      })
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

        // padL 加宽至 56：给"待提升"3 字标签完整空间
        const padL = 56, padR = 16, padT = 12, padB = 32
        const chartW = w - padL - padR
        const chartH = h - padT - padB

        // Y 轴：5 条等距网格线（划成 4 个区间），4 个标签居中放在每个区间中央
        const gridCount = 5
        for (let i = 0; i < gridCount; i++) {
          const y = padT + chartH - (i / (gridCount - 1)) * chartH
          ctx.beginPath()
          ctx.strokeStyle = 'rgba(196,145,126,0.12)'
          ctx.lineWidth = 1
          ctx.moveTo(padL, y)
          ctx.lineTo(w - padR, y)
          ctx.stroke()
        }
        ctx.fillStyle = '#c4917e'
        ctx.font = '11px sans-serif'
        ctx.textAlign = 'right'
        for (let i = 0; i < 4; i++) {
          // 区间 i（自下往上）中央：(i + 0.5) / 4 of chartH from bottom
          const yCenter = padT + chartH - ((i + 0.5) / 4) * chartH
          ctx.fillText(LEVEL_LABELS[i], padL - 6, yCenter + 4)
        }

        // 每点 Y level（按当前维度）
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

        const n = points.length
        const xStep = chartW / Math.max(n - 1, 1)

        // 折线
        ctx.beginPath()
        ctx.strokeStyle = CHART_LINE_COLOR
        ctx.lineWidth = 2
        ctx.lineJoin = 'round'
        let firstPoint = true
        for (let i = 0; i < n; i++) {
          if (yValues[i] == null) continue
          const x = padL + i * xStep
          const y = padT + chartH - ((yValues[i] - 0.5) / 4) * chartH
          if (firstPoint) { ctx.moveTo(x, y); firstPoint = false }
          else ctx.lineTo(x, y)
        }
        ctx.stroke()

        // 数据点 + X 轴日期标签
        for (let i = 0; i < n; i++) {
          const x = padL + i * xStep
          const d = new Date(points[i].createTime.replace(' ', 'T'))
          const label = `${d.getMonth() + 1}/${d.getDate()}`
          ctx.fillStyle = '#bbb'
          ctx.font = '11px sans-serif'
          ctx.textAlign = 'center'
          ctx.fillText(label, x, h - padB + 14)

          if (yValues[i] == null) continue
          const y = padT + chartH - ((yValues[i] - 0.5) / 4) * chartH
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

        // 命中检测所需上下文（CSS 像素）
        this._chartCtx = { padL, padT, chartW, chartH, xStep, yValues, canvasW: w, canvasH: h }

        // 画布转临时图片：滚动期间用此 image 占位，避免原生 canvas 层脱层
        wx.canvasToTempFilePath({
          canvas: canvas,
          success: (r) => {
            if (r && r.tempFilePath) {
              this.setData({ chartImageUrl: r.tempFilePath })
            }
          },
          fail: (err) => {
            console.warn('[growth-tracking] canvasToTempFilePath failed:', err)
          },
        }, this)
      }).exec()
    },
  },
})
