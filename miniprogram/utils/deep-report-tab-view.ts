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
