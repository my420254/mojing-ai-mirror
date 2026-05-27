/**
 * Event Hub SSE 连接管理器（单例）
 *
 * 后端 Agent Event Hub 通过 GET /events/stream?tenant_key=&session_key= 主动推送事件。
 * 前端需要订阅对应 session_key 的 SSE 流才能消费事件。
 *
 * session_key 规则:
 *   main:{tenant_key}       — 主 agent 会话事件
 *   deep_report:{tenant_key} — 深度报告相关事件
 *   skin_diary:{tenant_key}  — 肌肤日记相关事件
 */

import {
  getAccessToken, getTenantId,
  HTTP_BASE_URL, HTTP_API_PATH,
  PLATFORM_HEADER, TERMINAL_WECHAT_MINI_PROGRAM,
  getNgrokInterstitialBypassHeaders,
} from './request'
import { createUtf8StreamDecoder } from '../api/chat'
import { getStoredUserId } from './user-info'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface EventHubEvent {
  type: string
  sessionKey?: string
  data?: Record<string, unknown>
  raw?: string
}

export type EventHubCallback = (event: EventHubEvent) => void

// ---------------------------------------------------------------------------
// Session key helpers
// ---------------------------------------------------------------------------

function tenantKey(): string {
  return String(getStoredUserId() || '1')
}

export const EventHubSession = {
  main: () => `main:${tenantKey()}`,
  deepReport: () => `deep_report:${tenantKey()}`,
  skinDiary: () => `skin_diary:${tenantKey()}`,
}

// ---------------------------------------------------------------------------
// URL & headers
// ---------------------------------------------------------------------------

function buildUrl(sessionKey: string): string {
  const base = HTTP_BASE_URL.replace(/\/$/, '')
  const tk = encodeURIComponent(tenantKey())
  const sk = encodeURIComponent(sessionKey)
  return `${base}${HTTP_API_PATH}/events/stream?tenant_key=${tk}&session_key=${sk}`
}

function buildHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    ...getNgrokInterstitialBypassHeaders(),
    Accept: 'text/event-stream, */*',
    platform: PLATFORM_HEADER,
    terminal: String(TERMINAL_WECHAT_MINI_PROGRAM),
    'tenant-id': getTenantId(),
  }
  const token = getAccessToken()
  if (token) {
    headers.Authorization = token.startsWith('Bearer ') ? token : `Bearer ${token}`
  }
  return headers
}

// ---------------------------------------------------------------------------
// SSE parser
// ---------------------------------------------------------------------------

function parseSseEvents(buffer: string): { events: EventHubEvent[]; remaining: string } {
  const buf = String(buffer).replace(/\r\n/g, '\n')
  const parts = buf.split('\n\n')
  const remaining = parts.pop() || ''
  const events: EventHubEvent[] = []

  for (const part of parts) {
    const lines = part.split('\n')
    let eventType = ''
    const dataLines: string[] = []

    for (const raw of lines) {
      const line = raw.trimEnd()
      if (!line) continue
      if (line.startsWith('event:')) {
        eventType = line.slice('event:'.length).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice('data:'.length).trimStart())
      }
    }

    if (dataLines.length === 0) continue
    const joined = dataLines.join('\n')

    let parsed: Record<string, unknown> | undefined
    try {
      parsed = JSON.parse(joined)
    } catch {
      /* 非 JSON，保持 raw */
    }

    events.push({
      type: eventType || (parsed && typeof parsed === 'object' && (parsed as Record<string, unknown>).type as string) || '',
      data: parsed,
      raw: joined,
    })
  }

  return { events, remaining }
}

// ---------------------------------------------------------------------------
// Per-session SSE connection
// ---------------------------------------------------------------------------

interface SessionState {
  task: WechatMiniprogram.RequestTask | null
  listeners: Set<EventHubCallback>
  connected: boolean
  reconnectTimer: ReturnType<typeof setTimeout> | null
  reconnectAttempts: number
}

const MAX_RECONNECT_DELAY_MS = 30_000
const BASE_RECONNECT_DELAY_MS = 2_000
const SSE_TIMEOUT_MS = 600_000 // 10 min, wx.request 上限

class EventHubManager {
  private sessions = new Map<string, SessionState>()
  private pauseDepth = 0

  /** 订阅指定 session_key 的事件流，返回取消订阅函数 */
  subscribe(sessionKey: string, callback: EventHubCallback): () => void {
    let s = this.sessions.get(sessionKey)
    if (!s) {
      s = { task: null, listeners: new Set(), connected: false, reconnectTimer: null, reconnectAttempts: 0 }
      this.sessions.set(sessionKey, s)
    }
    s.listeners.add(callback)

    if (!getAccessToken()) return () => { s!.listeners.delete(callback) }

    this._startConnection(sessionKey)
    return () => {
      s!.listeners.delete(callback)
      if (s!.listeners.size === 0) {
        this._teardown(sessionKey)
      }
    }
  }

  /** 断开所有 session 并清空监听器 */
  disconnectAll() {
    for (const [key] of this.sessions) {
      this._teardown(key)
    }
  }

  /**
   * 聊天发送、上传等关键请求期间临时释放 Event Hub 长连接，避免小程序请求并发槽被 SSE 占住。
   * 返回的 release 可重复调用；所有暂停释放后，会自动恢复仍有监听者的连接。
   */
  pauseConnections(): () => void {
    this.pauseDepth += 1
    for (const [, s] of this.sessions) {
      if (s.reconnectTimer) {
        clearTimeout(s.reconnectTimer)
        s.reconnectTimer = null
      }
      if (s.task) {
        try { s.task.abort() } catch { /* ignore */ }
        s.task = null
      }
      s.connected = false
    }

    let released = false
    return () => {
      if (released) return
      released = true
      this.pauseDepth = Math.max(0, this.pauseDepth - 1)
      if (this.pauseDepth === 0) {
        this._resumeConnections()
      }
    }
  }

  // -----------------------------------------------------------------------
  // Internal
  // -----------------------------------------------------------------------

  private _startConnection(sessionKey: string) {
    const s = this.sessions.get(sessionKey)
    if (!s || s.connected || s.task) return
    if (this.pauseDepth > 0) return
    if (!getAccessToken()) return

    const url = buildUrl(sessionKey)
    const headers = buildHeaders()
    const utf8 = createUtf8StreamDecoder()
    let buf = ''

    console.log('[EventHub] connecting', sessionKey)
    s.reconnectAttempts = 0

    const self = this
    const task = wx.request({
      url,
      method: 'GET',
      header: headers,
      enableChunked: true,
      enableHttp2: false,
      enableQuic: false,
      responseType: 'arraybuffer',
      timeout: SSE_TIMEOUT_MS,
      success(res) {
        try {
          if (res?.data) {
            const all = typeof res.data === 'string'
              ? res.data
              : utf8.decode(res.data as ArrayBuffer, true)
            buf += all
            const { events } = parseSseEvents(buf)
            for (const ev of events) {
              self._broadcast(sessionKey, ev)
            }
          }
          // 处理 decoder 残留
          const rest = utf8.decode(undefined, true)
          if (rest) {
            buf += rest
            const { events } = parseSseEvents(buf)
            for (const ev of events) {
              self._broadcast(sessionKey, ev)
            }
          }
        } catch {
          /* ignore */
        }
        self._onConnectionClosed(sessionKey)
      },
      fail(err) {
        console.warn('[EventHub] request failed', sessionKey, err)
        self._onConnectionClosed(sessionKey)
      },
    })

    task.onChunkReceived((res) => {
      const chunk = utf8.decode(res.data as ArrayBuffer, false)
      buf += chunk
      const { events, remaining } = parseSseEvents(buf)
      buf = remaining
      for (const ev of events) {
        self._broadcast(sessionKey, ev)
      }
    })

    s.task = task
    s.connected = true
  }

  private _broadcast(sessionKey: string, event: EventHubEvent) {
    event.sessionKey = sessionKey
    const s = this.sessions.get(sessionKey)
    if (!s) return
    // 心跳/注释行（空 data 或无实际内容）不广播
    if (!event.type && !event.data && (!event.raw || event.raw.startsWith(':'))) return
    s.listeners.forEach((cb) => {
      try { cb(event) } catch (e) {
        console.error('[EventHub] listener error', e)
      }
    })
  }

  private _onConnectionClosed(sessionKey: string) {
    const s = this.sessions.get(sessionKey)
    if (!s) return
    s.connected = false
    s.task = null

    if (this.pauseDepth > 0) return

    if (s.listeners.size > 0 && getAccessToken()) {
      const delay = Math.min(
        BASE_RECONNECT_DELAY_MS * Math.pow(2, s.reconnectAttempts),
        MAX_RECONNECT_DELAY_MS,
      )
      s.reconnectAttempts++
      console.log(`[EventHub] reconnect in ${delay}ms (attempt ${s.reconnectAttempts})`, sessionKey)
      s.reconnectTimer = setTimeout(() => {
        s.reconnectTimer = null
        this._startConnection(sessionKey)
      }, delay)
    }
  }

  private _teardown(sessionKey: string) {
    const s = this.sessions.get(sessionKey)
    if (!s) return
    if (s.reconnectTimer) {
      clearTimeout(s.reconnectTimer)
      s.reconnectTimer = null
    }
    if (s.task) {
      try { s.task.abort() } catch { /* ignore */ }
      s.task = null
    }
    s.connected = false
    s.reconnectAttempts = 0
    this.sessions.delete(sessionKey)
  }

  private _resumeConnections() {
    if (!getAccessToken()) return
    for (const [key, s] of this.sessions) {
      if (s.listeners.size > 0) {
        this._startConnection(key)
      }
    }
  }
}

export const eventHubManager = new EventHubManager()
