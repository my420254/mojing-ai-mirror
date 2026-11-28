/**
 * End-to-end request correlation ID (`X-Trace-Id`) generator & header normalizer.
 *
 * Contract (`G-DATA-03`):
 * - Matches gateway regex `^[A-Za-z0-9_-]{1,64}$` and Go `httpx.Trace` ASCII rule.
 * - Preserves caller-supplied valid `X-Trace-Id` / `x-trace-id` 100% verbatim.
 * - Generates a unique 36-char UUIDv4 when none is provided.
 */

const VALID_TRACE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/
let fallbackSeq = 0

function randomByte(): number {
  const cryptoObj = (globalThis as { crypto?: { getRandomValues?: (arr: Uint8Array) => Uint8Array } }).crypto
  if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
    const buf = new Uint8Array(1)
    cryptoObj.getRandomValues(buf)
    return buf[0]
  }
  fallbackSeq = (fallbackSeq + 1) & 0xffff
  return ((Math.random() * 256) ^ (Date.now() & 0xff) ^ fallbackSeq) & 0xff
}

export function isValidTraceId(value: unknown): value is string {
  return typeof value === 'string' && VALID_TRACE_ID_RE.test(value.trim())
}

export function generateTraceId(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    const candidate = cryptoObj.randomUUID()
    if (isValidTraceId(candidate)) {
      return candidate
    }
  }
  const bytes = new Uint8Array(16)
  for (let i = 0; i < 16; i += 1) {
    bytes[i] = randomByte()
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`
}

export function readTraceIdHeader(headers?: Record<string, string> | null): string {
  if (!headers || typeof headers !== 'object') return ''
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === 'x-trace-id' && isValidTraceId(v)) {
      return v.trim()
    }
  }
  return ''
}

export function ensureTraceIdHeader(
  headers?: Record<string, string> | null,
  preferredTraceId?: string,
): { headers: Record<string, string>; traceId: string } {
  const out: Record<string, string> = {}
  let existing = ''
  if (headers && typeof headers === 'object') {
    for (const [k, v] of Object.entries(headers)) {
      if (k.toLowerCase() === 'x-trace-id') {
        if (!existing && isValidTraceId(v)) {
          existing = v.trim()
        }
        continue
      }
      out[k] = v
    }
  }
  const traceId = existing || (isValidTraceId(preferredTraceId) ? preferredTraceId.trim() : generateTraceId())
  out['X-Trace-Id'] = traceId
  return { headers: out, traceId }
}
