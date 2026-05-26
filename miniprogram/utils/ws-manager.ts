import { getAccessToken } from './request'
import { getStoredUserId } from './user-info'

/** WebSocket 消息类型 */
export type WsMessageType = 'NEW_MESSAGE'

export interface WsMessage {
  type: WsMessageType
  sessionId: string
  messageId: string
  senderType: 'user' | 'ai'
  content?: string
}

/** 新消息回调 */
export type OnNewMessageCallback = (msg: WsMessage) => void

/** WebSocket 连接管理器（单例） */
class WsManager {
  private socket: WechatMiniprogram.SocketTask | null = null
  private connected = false
  private connecting = false
  private reconnectTimer: number | null = null
  private heartbeatTimer: number | null = null
  private reconnectAttempts = 0
  private readonly maxReconnectDelay = 30000
  private readonly heartbeatInterval = 30000
  private readonly baseReconnectDelay = 1000

  /** 新消息监听器集合 */
  private listeners = new Set<OnNewMessageCallback>()

  /** 是否已手动关闭（手动关闭后不自动重连） */
  private manuallyClosed = false

  /** 连接成功时间戳，用于判断快速断开（疑似认证失败） */
  private lastConnectAt = 0

  /** 连续疑似认证失败次数 */
  private authFailStreak = 0
  private readonly maxAuthFailStreak = 3

  /** 获取 WebSocket 连接 URL */
  private getWsUrl(): string | null {
    const token = getAccessToken()
    const userId = getStoredUserId()
    console.log('[WsManager] getWsUrl token存在=', !!token, 'userId=', userId)
    if (!token || !userId) {
      console.warn('[WsManager] 缺少 token 或 userId，无法连接 WebSocket')
      return null
    }

    // 与 HTTP Authorization 头保持一致：统一加 Bearer 前缀
    const bearerToken = token.startsWith('Bearer ') ? token : `Bearer ${token}`

    // 生产环境 wss
    const isDev = /ngrok|localhost|127\.0\.0\.1/.test(
      (wx.getAccountInfoSync()?.miniProgram?.envVersion) || '',
    )
    const protocol = isDev ? 'ws' : 'wss'
    const host = isDev ? 'kolby-palaeontologic-fuzzily.ngrok-free.dev' : 'www.onrunlab.com'
    const pathPrefix = isDev ? '' : '/mojing'
    return `${protocol}://${host}${pathPrefix}/ws/chat/${userId}?token=${encodeURIComponent(bearerToken)}`
  }

  /** 连接 WebSocket */
  connect() {
    if (this.connected || this.connecting) return
    if (this.socket) {
      this.cleanup()
    }
    // 外部主动调用 connect 时重置认证失败计数，允许重新尝试
    this.authFailStreak = 0
    const url = this.getWsUrl()
    if (!url) {
      console.log('[WsManager] 无 token 或 userId，跳过连接')
      return
    }

    this.manuallyClosed = false
    this.connecting = true
    console.log('[WsManager] 连接中...', url.replace(/token=[^&]+/, 'token=***'))

    this.socket = wx.connectSocket({ url })

    this.socket.onOpen(() => {
      console.log('[WsManager] 连接成功')
      this.connected = true
      this.connecting = false
      this.reconnectAttempts = 0
      this.authFailStreak = 0
      this.lastConnectAt = Date.now()
      this.startHeartbeat()
    })

    this.socket.onMessage((res) => {
      try {
        const data = JSON.parse(String(res.data || '{}')) as WsMessage
        if (data.type === 'NEW_MESSAGE') {
          this.listeners.forEach((cb) => {
            try {
              cb(data)
            } catch (e) {
              console.error('[WsManager]  listener 异常', e)
            }
          })
        }
      } catch {
        // 非 JSON 消息忽略（如心跳响应）
      }
    })

    this.socket.onClose(() => {
      const connectedMs = this.lastConnectAt ? Date.now() - this.lastConnectAt : 0
      const quickClose = this.connected && connectedMs < 2000
      console.log('[WsManager] 连接断开', quickClose ? `（存活 ${connectedMs}ms，疑似认证失败）` : '')
      this.cleanup()
      if (!this.manuallyClosed) {
        if (quickClose) {
          this.authFailStreak++
          console.warn(`[WsManager] 疑似认证失败 ${this.authFailStreak}/${this.maxAuthFailStreak}`)
          if (this.authFailStreak >= this.maxAuthFailStreak) {
            console.error('[WsManager] 连续认证失败，暂停自动重连。请检查 token 与 userId 是否匹配。')
            return
          }
        }
        this.scheduleReconnect()
      }
    })

    this.socket.onError((err) => {
      console.error('[WsManager] 连接错误', err)
      this.cleanup()
      if (!this.manuallyClosed) {
        this.scheduleReconnect()
      }
    })
  }

  /** 断开连接 */
  disconnect() {
    this.manuallyClosed = true
    this.cleanup()
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }

  /** 注册新消息监听器 */
  onNewMessage(callback: OnNewMessageCallback): () => void {
    this.listeners.add(callback)
    return () => {
      this.listeners.delete(callback)
    }
  }

  /** 启动心跳 */
  private startHeartbeat() {
    this.stopHeartbeat()
    this.heartbeatTimer = setInterval(() => {
      if (this.connected && this.socket) {
        try {
          this.socket.send({ data: JSON.stringify({ type: 'ping' }) })
        } catch {
          this.cleanup()
          this.scheduleReconnect()
        }
      }
    }, this.heartbeatInterval) as unknown as number
  }

  /** 停止心跳 */
  private stopHeartbeat() {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
  }

  /** 清理连接状态 */
  private cleanup() {
    this.connected = false
    this.connecting = false
    this.stopHeartbeat()
    if (this.socket) {
      try {
        this.socket.close({})
      } catch {
        /* ignore */
      }
      this.socket = null
    }
  }

  /** 计划重连（指数退避） */
  private scheduleReconnect() {
    if (this.reconnectTimer) return
    const delay = Math.min(
      this.baseReconnectDelay * Math.pow(2, this.reconnectAttempts),
      this.maxReconnectDelay,
    )
    this.reconnectAttempts++
    console.log(`[WsManager] ${delay}ms 后重连 (第 ${this.reconnectAttempts} 次)`)
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, delay) as unknown as number
  }

  /** 是否已有可复用连接或正在握手 */
  isActive(): boolean {
    return this.connected || this.connecting
  }
}

/** WebSocket 管理器单例 */
export const wsManager = new WsManager()
