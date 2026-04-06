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
      // "2026年3月14日" → "2026-03-14"
      const short = date.replace(/(\d+)年(\d+)月(\d+)日/, (_, y, m, d) =>
        `${y}-${String(m).padStart(2,'0')}-${String(d).padStart(2,'0')}`)
      this.setData({ reportDateShort: short })
    },
  },

  data: {
    reportDateShort: '',
    viewDimensions: [],
    viewTalentTags: [],
    viewSignalItems: [],
    legendItems: [],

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
  },
})
