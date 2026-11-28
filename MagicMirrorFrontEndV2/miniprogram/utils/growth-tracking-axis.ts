export interface RadarDimensionPoint {
  name?: string
  score?: number
  status?: string
}

export interface GrowthChartPoint {
  createTime?: string
  radarDimensions?: RadarDimensionPoint[]
}

export interface SelectVisibleDateLabelOptions {
  count: number
  chartW: number
  labelWidths?: number[]
  minGapPx?: number
}

export interface ChartPointTooltip {
  date: string
  dim: string
  status: string
  score: number | '-'
  detailText: string
}

const DEFAULT_LABEL_WIDTH_PX = 32
const DEFAULT_MIN_GAP_PX = 10

export function scoreToGrowthStatus(score: number): string {
  if (score >= 75) return '超棒'
  if (score >= 50) return '稳定'
  if (score >= 25) return '需留意'
  return '待提升'
}

function parseBeijingYmd(raw: unknown): { year: number; month: number; day: number } | null {
  const s = String(raw || '').trim()
  if (!s) return null
  const naiveMatch = s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?$/)
  if (naiveMatch) {
    return {
      year: Number(naiveMatch[1]),
      month: Number(naiveMatch[2]),
      day: Number(naiveMatch[3]),
    }
  }
  const dt = new Date(s.includes(' ') && !s.includes('T') ? s.replace(' ', 'T') : s)
  if (Number.isNaN(dt.getTime())) return null
  // Shift UTC epoch to Asia/Shanghai (+08:00) for deterministic calendar date
  const bj = new Date(dt.getTime() + 8 * 3600 * 1000)
  return {
    year: bj.getUTCFullYear(),
    month: bj.getUTCMonth() + 1,
    day: bj.getUTCDate(),
  }
}

export function formatShortAxisDate(raw: unknown): string {
  const ymd = parseBeijingYmd(raw)
  if (!ymd) return ''
  return `${ymd.month}/${ymd.day}`
}

export function formatExactChartDate(raw: unknown): string {
  const ymd = parseBeijingYmd(raw)
  if (!ymd) return ''
  const mm = String(ymd.month).padStart(2, '0')
  const dd = String(ymd.day).padStart(2, '0')
  return `${ymd.year}-${mm}-${dd}`
}

export function estimateDateLabelWidthPx(label: string): number {
  const text = String(label || '').trim()
  if (!text) return DEFAULT_LABEL_WIDTH_PX
  return Math.max(24, Math.ceil(text.length * 6.6))
}

/**
 * Compute visible X-axis label indices so rendered date labels never overlap,
 * while preserving index 0 (earliest) and count - 1 (latest) whenever chartW allows.
 */
export function selectVisibleDateLabelIndices(opts: SelectVisibleDateLabelOptions): number[] {
  const count = Math.floor(Number(opts.count) || 0)
  const chartW = Number(opts.chartW) || 0
  const minGapPx = typeof opts.minGapPx === 'number' && opts.minGapPx >= 0 ? opts.minGapPx : DEFAULT_MIN_GAP_PX

  if (count <= 0) return []
  if (count === 1 || chartW <= 0) return [0]

  const widths: number[] = Array.from({ length: count }, (_, idx) => {
    const rawW = opts.labelWidths && typeof opts.labelWidths[idx] === 'number' ? opts.labelWidths[idx] : DEFAULT_LABEL_WIDTH_PX
    return rawW > 0 ? rawW : DEFAULT_LABEL_WIDTH_PX
  })

  const xStep = chartW / (count - 1)
  const fitsWithoutOverlap = (indices: number[]): boolean => {
    for (let j = 1; j < indices.length; j++) {
      const a = indices[j - 1]
      const b = indices[j]
      if (b <= a) return false
      const pixelDelta = (b - a) * xStep
      const minRequired = (widths[a] + widths[b]) / 2 + minGapPx
      if (pixelDelta + 1e-6 < minRequired) return false
    }
    return true
  }

  const allIndices = Array.from({ length: count }, (_, i) => i)
  if (fitsWithoutOverlap(allIndices)) {
    return allIndices
  }

  const minWidth = Math.min(...widths)
  const maxIntervals = Math.min(
    count - 1,
    Math.max(1, Math.floor(chartW / Math.max(1, minWidth + minGapPx))),
  )

  for (let k = maxIntervals; k >= 1; k--) {
    const candidate: number[] = []
    for (let j = 0; j <= k; j++) {
      const idx = Math.round((j * (count - 1)) / k)
      if (candidate.length === 0 || candidate[candidate.length - 1] !== idx) {
        candidate.push(idx)
      }
    }
    if (candidate[0] !== 0) candidate.unshift(0)
    if (candidate[candidate.length - 1] !== count - 1) candidate.push(count - 1)
    if (fitsWithoutOverlap(candidate)) {
      return candidate
    }
  }

  return [count - 1]
}

export function buildChartPointTooltip(
  point: GrowthChartPoint | null | undefined,
  activeDim: string,
): ChartPointTooltip {
  const pt = point || {}
  const date = formatExactChartDate(pt.createTime) || formatShortAxisDate(pt.createTime) || '-'
  const dimName = String(activeDim || '综合')
  const dims = Array.isArray(pt.radarDimensions) ? pt.radarDimensions : []

  let score: number | '-' = '-'
  let status = ''

  if (dimName === '综合') {
    if (dims.length > 0) {
      const avg = Math.round(
        dims.reduce((sum, item) => sum + (typeof item.score === 'number' ? item.score : 0), 0) / dims.length,
      )
      score = avg
      status = scoreToGrowthStatus(avg)
    }
  } else {
    const matched = dims.find((d) => d && d.name === dimName)
    if (matched) {
      if (typeof matched.score === 'number') {
        score = matched.score
      }
      status = String(matched.status || (typeof score === 'number' ? scoreToGrowthStatus(score) : '')).trim()
    }
  }

  const metricParts: string[] = []
  if (status) metricParts.push(status)
  if (typeof score === 'number') metricParts.push(`${score}分`)
  const metricSuffix = metricParts.length > 0 ? metricParts.join(' ') : '-'

  return {
    date,
    dim: dimName,
    status,
    score,
    detailText: `${date} · ${dimName} · ${metricSuffix}`,
  }
}
