/**
 * Production SSE & UTF-8 stream utilities backed by `eventsource-parser` and `text-encoding-utf-8`.
 */
import { createParser, type ParseEvent, type ParsedEvent } from 'eventsource-parser'
import { TextDecoder as TextDecoderPolyfill } from 'text-encoding-utf-8'
import { readTraceIdHeader, stripClientTraceHeader } from './trace-id'

export type EventSourceMessage = ParsedEvent

export interface Utf8StreamDecoder {
  decode: (ab: ArrayBuffer | Uint8Array | null | undefined, final?: boolean) => string
}

export interface WxSseStreamOptions {
  url: string
  data: Record<string, unknown> | WechatMiniprogram.IAnyObject
  getHeaders: () => Record<string, string>
  timeoutMs: number
  onMessage: (message: EventSourceMessage) => void
  onFallbackPlainText?: (rawText: string) => void
  shouldRefreshErrorBody?: (body: Record<string, unknown>) => boolean
  formatApiError?: (body: Record<string, unknown>) => Error
  onHttpError?: (statusCode: number) => boolean
  onFirstChunk?: () => void
  onTask?: (task: WechatMiniprogram.RequestTask) => void
  onChunkBytes?: (byteLength: number) => void
  onDoneFallback?: () => void
  onError?: (err: unknown) => void
  onTraceId?: (traceId: string) => void
  canRetryAuth?: () => boolean
  refreshAuth?: () => Promise<boolean>
}

function resolveTextDecoderCtor(): typeof TextDecoderPolyfill {
  if (typeof TextDecoder === 'function') {
    return TextDecoder as unknown as typeof TextDecoderPolyfill
  }
  return TextDecoderPolyfill
}

/** Create a streaming UTF-8 decoder using native `TextDecoder` or `text-encoding-utf-8`. */
export function createUtf8StreamDecoder(): Utf8StreamDecoder {
  const Ctor = resolveTextDecoderCtor()
  const decoder = new Ctor('utf-8')
  return {
    decode(ab, final = false) {
      if (ab == null) {
        return decoder.decode(new Uint8Array(0), { stream: !final })
      }
      const bytes = ab instanceof Uint8Array ? ab : new Uint8Array(ab)
      return decoder.decode(bytes, { stream: !final })
    },
  }
}

/**
 * Split a buffer after its final complete blank-line SSE block separator,
 * leaving any partial trailing frame intact for subsequent chunks.
 */
function splitCompleteSseBlocks(buffer: string): { complete: string; tail: string } {
  const input = String(buffer || '')
  const crlfEnd = input.lastIndexOf('\r\n\r\n')
  const lfEnd = input.lastIndexOf('\n\n')
  const crEnd = input.lastIndexOf('\r\r')
  const splitAt = Math.max(
    crlfEnd >= 0 ? crlfEnd + 4 : 0,
    lfEnd >= 0 ? lfEnd + 2 : 0,
    crEnd >= 0 ? crEnd + 2 : 0,
  )
  return {
    complete: splitAt > 0 ? input.slice(0, splitAt) : '',
    tail: input.slice(splitAt),
  }
}

/**
 * Stateless helper for buffered SSE payloads; returns un-terminated trailing text.
 */
export function parseSseBlocks(
  buffer: string,
  onMessage: (message: EventSourceMessage) => void,
): string {
  const { complete, tail } = splitCompleteSseBlocks(buffer)
  if (!complete) return tail
  const parser = createParser((event: ParseEvent) => {
    if (event.type === 'event') {
      onMessage(event)
    }
  })
  parser.feed(complete)
  return tail
}

/**
 * Try parsing a plain non-SSE CommonResult JSON error object (`{"code": ...}`).
 */
function tryParseJsonObjectWithCode(text: string): Record<string, unknown> | null {
  const trimmed = String(text || '').trim()
  if (!trimmed || !trimmed.startsWith('{') || !trimmed.endsWith('}')) return null
  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>
    return parsed && typeof parsed.code === 'number' ? parsed : null
  } catch {
    return null
  }
}

/**
 * Execute a WeChat `wx.request` chunked SSE request with stateful `eventsource-parser`,
 * UTF-8 boundary decoding, plain-text/JSON error fallback, and optional 401/61 retry.
 */
export function executeWxSseRequest(options: WxSseStreamOptions): Promise<void> {
  const MAX_FALLBACK_CAPTURE_CHARS = 16384
  let firstChunkNotified = false
  let reportedTraceId = ''

  const notifyFirstChunk = () => {
    if (firstChunkNotified) return
    firstChunkNotified = true
    options.onFirstChunk?.()
  }

  const reportResponseTraceId = (headers?: Record<string, string> | null) => {
    const tid = readTraceIdHeader(headers)
    if (tid && tid !== reportedTraceId) {
      reportedTraceId = tid
      options.onTraceId?.(tid)
    }
  }

  const runAttempt = (allowAuthRetry: boolean): Promise<void> =>
    new Promise((resolve, reject) => {
      const rejectWithError = (err: unknown) => {
        options.onError?.(err)
        reject(err)
      }

      const retryAfterAuthRefresh = (err: unknown) => {
        if (!options.refreshAuth) {
          rejectWithError(err)
          return
        }
        options
          .refreshAuth()
          .then((ok) => {
            if (!ok) {
              rejectWithError(err)
              return
            }
            runAttempt(false).then(resolve).catch(reject)
          })
          .catch(() => rejectWithError(err))
      }

      try {
        const utf8 = createUtf8StreamDecoder()
        let receivedChunkData = false
        let dispatchedAnySseEvent = false
        let nonSseCapture = ''

        const parser = createParser((event: ParseEvent) => {
          if (event.type !== 'event') return
          dispatchedAnySseEvent = true
          nonSseCapture = ''
          options.onMessage(event)
        })

        const captureNonSseText = (text: string) => {
          if (dispatchedAnySseEvent || !text) return
          if (nonSseCapture.length < MAX_FALLBACK_CAPTURE_CHARS) {
            nonSseCapture += text.slice(0, MAX_FALLBACK_CAPTURE_CHARS - nonSseCapture.length)
          }
        }

        const requestHeaders = stripClientTraceHeader(options.getHeaders())

        const task = wx.request({
          url: options.url,
          method: 'POST',
          data: options.data as WechatMiniprogram.IAnyObject,
          header: requestHeaders,
          enableChunked: true,
          enableHttp2: false,
          enableQuic: false,
          responseType: 'arraybuffer',
          timeout: options.timeoutMs,
          success(res) {
            try {
              reportResponseTraceId((res as unknown as { header?: Record<string, string> })?.header)
              if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
                const err = new Error(`HTTP ${res.statusCode}`)
                if (
                  res.statusCode === 401
                  && allowAuthRetry
                  && (!options.canRetryAuth || options.canRetryAuth())
                  && options.refreshAuth
                ) {
                  retryAfterAuthRefresh(err)
                  return
                }
                if (options.onHttpError?.(res.statusCode)) return
                rejectWithError(err)
                return
              }

              const handlePossibleErrorBody = (apiErr: Record<string, unknown> | null): boolean => {
                if (!apiErr || Number(apiErr.code) === 0) return false
                const err = options.formatApiError
                  ? options.formatApiError(apiErr)
                  : new Error(
                      typeof apiErr.msg === 'string'
                        ? apiErr.msg
                        : (typeof apiErr.message === 'string'
                            ? apiErr.message
                            : `业务错误（code=${String(apiErr.code)}）`),
                    )
                if (
                  allowAuthRetry
                  && options.shouldRefreshErrorBody?.(apiErr)
                  && (!options.canRetryAuth || options.canRetryAuth())
                  && options.refreshAuth
                ) {
                  retryAfterAuthRefresh(err)
                  return true
                }
                rejectWithError(err)
                return true
              }

              // With enableChunked, some WeChat runtimes replay the full payload in success.res.data.
              if (res?.data && !receivedChunkData) {
                const all =
                  typeof res.data === 'string' ? res.data : utf8.decode(res.data as ArrayBuffer, true)
                const apiErr = tryParseJsonObjectWithCode(nonSseCapture + all)
                if (handlePossibleErrorBody(apiErr)) return
                notifyFirstChunk()
                captureNonSseText(all)
                parser.feed(all)
                if (!dispatchedAnySseEvent && nonSseCapture) {
                  options.onFallbackPlainText?.(nonSseCapture)
                }
              }

              const flushed = utf8.decode(undefined, true)
              if (flushed) {
                captureNonSseText(flushed)
                parser.feed(flushed)
              }

              if (!dispatchedAnySseEvent && nonSseCapture) {
                const apiErr = tryParseJsonObjectWithCode(nonSseCapture)
                if (handlePossibleErrorBody(apiErr)) return
              }
            } catch (err) {
              rejectWithError(err)
              return
            }

            options.onDoneFallback?.()
            resolve()
          },
          fail(err) {
            rejectWithError(err)
          },
        })

        options.onTask?.(task)
        if (typeof task?.onHeadersReceived === 'function') {
          task.onHeadersReceived((hdrRes) => {
            reportResponseTraceId((hdrRes as unknown as { header?: Record<string, string> })?.header)
          })
        }
        if (typeof task?.onChunkReceived !== 'function') {
          rejectWithError(new Error('当前运行环境不支持 SSE 分片监听'))
          return
        }
        task.onChunkReceived((res) => {
          try {
            const rawData = res?.data
            if (!(rawData instanceof ArrayBuffer)) {
              throw new Error('SSE 响应分片不是有效的 ArrayBuffer')
            }
            receivedChunkData = true
            notifyFirstChunk()
            options.onChunkBytes?.(rawData.byteLength)
            const chunk = utf8.decode(rawData, false)
            captureNonSseText(chunk)
            parser.feed(chunk)
          } catch (err) {
            rejectWithError(err)
          }
        })
      } catch (err) {
        rejectWithError(err)
      }
    })

  return runAttempt(true)
}
