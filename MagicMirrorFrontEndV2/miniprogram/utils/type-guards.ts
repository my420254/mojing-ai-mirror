export function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function stringValue(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

export function booleanValue(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

export function trimmedString(value: unknown): string {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

export function optionalTrimmedString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

export function looseBooleanValue(value: unknown): boolean {
  return value === true || value === 1 || value === '1' || value === 'true'
}

export function unwrapHotGoResult(value: unknown): Record<string, unknown> {
  const root = asRecord(value)
  const result = asRecord(root.result)
  return Object.keys(result).length > 0 ? result : root
}

export function pad2(n: number): string {
  return String(n).padStart(2, '0')
}
