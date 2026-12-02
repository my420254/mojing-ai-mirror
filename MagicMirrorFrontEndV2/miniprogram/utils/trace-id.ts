/**
 * Server-authoritative `X-Trace-Id` reader & outbound header sanitizer.
 *
 * The Go gateway (`mojing-backend`) is the single authority that mints a unique
 * RFC 9562 UUIDv7 `X-Trace-Id` on every public request. The mini-program never
 * fabricates or sends client `X-Trace-Id` headers; it only reads the echoed
 * response header or envelope `trace_id` for diagnostics.
 */

const VALID_TRACE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/

export function isValidTraceId(value: unknown): value is string {
  return typeof value === 'string' && VALID_TRACE_ID_RE.test(value.trim())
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

export function stripClientTraceHeader(
  headers?: Record<string, string> | null,
): Record<string, string> {
  const out: Record<string, string> = {}
  if (!headers || typeof headers !== 'object') return out
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === 'x-trace-id') continue
    if (v !== undefined && v !== null) {
      out[k] = String(v)
    }
  }
  return out
}
