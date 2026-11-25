import dayjs = require('dayjs')

export function cleanReportPreview(raw?: string): string {
  const text = String(raw || '')
    .replace(/\[\^\d+\]/g, '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/#{1,6}\s*/g, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*\d+\.\s+/gm, '')
    .replace(/^[-*_]{3,}$/gm, ' ')
    .replace(/\|\s*信号名称\s*\|\s*分布区域\s*\|\s*核心机制\s*\|/g, ' ')
    .replace(/\|[-:\s|]+\|/g, ' ')
    .replace(/\|/g, ' ')
    .replace(/(\*\*|__|~~|`|\*)/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (!text) return '已完成五维肤质评估、成因解析与分阶护理方案。'
  return text.length > 72 ? `${text.slice(0, 72)}…` : text
}

export function formatReportTime(raw?: string): string {
  const clean = String(raw || '').trim()
  if (!clean) return ''
  const parsed = dayjs(clean)
  return parsed.isValid() ? parsed.format('YYYY年M月D日 HH:mm') : clean
}

function parseTimestampMs(raw?: string): number {
  const clean = String(raw || '').trim()
  if (!clean) return Number.NaN
  // mojing-backend tasks.created_at uses Asia/Shanghai "YYYY-MM-DD HH:mm:ss" without offset
  const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(clean)
    ? `${clean.replace(' ', 'T')}+08:00`
    : clean
  return new Date(normalized).getTime()
}

export function isDeepReportTaskSuperseded(
  taskCreatedAt?: string,
  latestReportCreatedAt?: string,
): boolean {
  const taskMs = parseTimestampMs(taskCreatedAt)
  const reportMs = parseTimestampMs(latestReportCreatedAt)
  if (Number.isNaN(taskMs) || Number.isNaN(reportMs)) return false
  return reportMs >= taskMs
}

export interface DeepReportRadarBar {
  name: string
  score: number
  percent: number
}

export interface DeepReportTabHighlights {
  overallScore: number | null
  skinType: string
  radarDimensions: DeepReportRadarBar[]
  signalTags: string[]
}

export function buildDeepReportTabHighlights(source?: {
  overallScore?: number
  signalNames?: string[]
  pageData?: Record<string, unknown>
} | null): DeepReportTabHighlights {
  const pageData = (source?.pageData || {}) as Record<string, unknown>
  const overview = (pageData.overview || {}) as Record<string, unknown>
  const decode = (pageData.decode || {}) as Record<string, unknown>
  const skinAttr = (overview.skinAttribute || {}) as Record<string, unknown>
  const coreMetric = (overview.coreMetric || {}) as Record<string, unknown>

  const rawRadar = Array.isArray(overview.radarDimensions) ? overview.radarDimensions : []
  const radarDimensions: DeepReportRadarBar[] = rawRadar
    .slice(0, 5)
    .map((item) => {
      const row = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>
      const name = String(row.name || row.label || '').trim()
      const rawVal = Number(row.value ?? row.score ?? 0)
      const score = Number.isFinite(rawVal) ? Math.max(0, Math.min(100, Math.round(rawVal))) : 0
      return { name, score, percent: score }
    })
    .filter((item) => Boolean(item.name))

  const explicitScore = Number(source?.overallScore ?? coreMetric.score ?? 0)
  let overallScore: number | null =
    Number.isFinite(explicitScore) && explicitScore > 0 ? Math.round(explicitScore) : null
  if (overallScore === null && radarDimensions.length > 0) {
    const sum = radarDimensions.reduce((acc, d) => acc + d.score, 0)
    overallScore = Math.round(sum / radarDimensions.length)
  }

  const skinType = String(skinAttr.skinType || skinAttr.label || skinAttr.type || '').trim()

  const rawSignals: unknown[] = Array.isArray(source?.signalNames) && source.signalNames.length
    ? source.signalNames
    : (Array.isArray(decode.signals)
        ? decode.signals.map((s) => (s && typeof s === 'object' ? (s as Record<string, unknown>).name : ''))
        : [])
  const signalTags = rawSignals
    .map((s) => String(s || '').trim())
    .filter((s) => Boolean(s) && s !== '大美女' && s !== '大帅哥')
    .slice(0, 6)

  return {
    overallScore,
    skinType,
    radarDimensions,
    signalTags,
  }
}
