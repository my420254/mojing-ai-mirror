/**
 * TCP 客户端 —— 与魔镜硬件通信
 * 协议参考 docs/miniprogram-logic/old-uniapp-bind-flow.md
 */

import { normalizeDeviceEndpoint } from './device-endpoint'
import { getSafeDeviceInfo } from './window-metrics'

export interface WifiItem {
  ssid: string
  rssi: number
  encrypted: boolean
}

interface PendingCommand {
  resolve: (value: TcpResponse) => void
  reject: (reason: Error) => void
  cmd: string
}

interface TcpResponse {
  status: string
  message: string
  result: unknown
  timestamp: number
}

const CONNECT_TIMEOUT = 15000
const COMMAND_TIMEOUT_DEFAULT = 10000
// 板端单次扫描最多 30 秒，首次拉起扫描服务还可能有约 2 秒开销；
// 小程序预留到 45 秒，避免在设备回包前提前判定失败。
const SCAN_WIFI_TIMEOUT = 45000
const SET_WIFI_TIMEOUT = 30000
const POST_CONNECT_DELAY = 1000

function tcpRuntime(): string {
  try {
    const info = getSafeDeviceInfo()
    return `平台 ${info.platform || '未知'}，微信 ${info.version || '未知'}，基础库 ${info.SDKVersion || '未知'}`
  } catch {
    return '运行环境版本未知'
  }
}

function isAndroidRuntime(): boolean {
  try {
    return getSafeDeviceInfo().platform.toLowerCase() === 'android'
  } catch {
    return false
  }
}

/** 保留创建失败的真实原因；不能把真机上的异常一律解释成开发者工具限制。 */
function createTcpSocket(): WechatMiniprogram.TCPSocket {
  const runtime = tcpRuntime()
  const fn = wx.createTCPSocket
  if (typeof fn !== 'function') {
    throw new Error(`当前微信环境未提供 TCP Socket 接口（${runtime}）。请更新微信后重试；如仍失败，请将版本信息反馈客服`)
  }
  let socket: WechatMiniprogram.TCPSocket | undefined
  try {
    socket = fn.call(wx)
  } catch (error) {
    throw new Error(`创建 TCP Socket 失败：${errorMessage(error, '微信接口调用异常')}（${runtime}）`)
  }
  if (!socket || typeof socket.onConnect !== 'function') {
    throw new Error(`微信未返回可用的 TCP Socket（${runtime}）。请更新微信后重试；如仍失败，请将版本信息反馈客服`)
  }
  return socket
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message
  if (error && typeof error === 'object') {
    const row = error as Record<string, unknown>
    const message = String(row.errMsg || row.message || '').trim()
    if (message) return message
  }
  return fallback
}

function utf8Encode(str: string): Uint8Array {
  const arr: number[] = []
  for (let i = 0; i < str.length; i++) {
    let code = str.charCodeAt(i)
    if (code >= 0xD800 && code <= 0xDBFF && i + 1 < str.length) {
      const low = str.charCodeAt(i + 1)
      if (low >= 0xDC00 && low <= 0xDFFF) {
        code = ((code - 0xD800) << 10) + (low - 0xDC00) + 0x10000
        i++
      }
    }
    if (code < 0x80) {
      arr.push(code)
    } else if (code < 0x800) {
      arr.push(0xC0 | (code >> 6), 0x80 | (code & 0x3F))
    } else if (code < 0x10000) {
      arr.push(0xE0 | (code >> 12), 0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F))
    } else {
      arr.push(0xF0 | (code >> 18), 0x80 | ((code >> 12) & 0x3F), 0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F))
    }
  }
  return new Uint8Array(arr)
}

function redactSensitiveValue(value: unknown): unknown {
  if (!value || typeof value !== 'object') return value
  if (Array.isArray(value)) return value.map(redactSensitiveValue)
  const out: Record<string, unknown> = {}
  for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
    if (key === 'psk' || key === 'password' || key === 'pairing_token' || key === 'token') {
      out[key] = typeof val === 'string' && val ? '***REDACTED***' : val
    } else {
      out[key] = redactSensitiveValue(val)
    }
  }
  return out
}

function utf8Decode(buf: ArrayBuffer | Uint8Array): string {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf)
  let result = ''
  let i = 0
  while (i < bytes.length) {
    const b = bytes[i]
    if (b < 0x80) {
      result += String.fromCharCode(b); i++
    } else if (b < 0xE0) {
      if (i + 1 >= bytes.length) { result += '\uFFFD'; break }
      result += String.fromCharCode(((b & 0x1F) << 6) | (bytes[i + 1] & 0x3F)); i += 2
    } else if (b < 0xF0) {
      if (i + 2 >= bytes.length) { result += '\uFFFD'; break }
      result += String.fromCharCode(((b & 0x0F) << 12) | ((bytes[i + 1] & 0x3F) << 6) | (bytes[i + 2] & 0x3F)); i += 3
    } else {
      if (i + 3 >= bytes.length) { result += '\uFFFD'; break }
      const cp = ((b & 0x07) << 18) | ((bytes[i + 1] & 0x3F) << 12) | ((bytes[i + 2] & 0x3F) << 6) | (bytes[i + 3] & 0x3F)
      const s = cp - 0x10000
      result += String.fromCharCode(0xD800 + (s >> 10), 0xDC00 + (s & 0x3FF)); i += 4
    }
  }
  return result
}

class TcpClient {
  private socketTask: WechatMiniprogram.TCPSocket | null = null
  private isConnected = false
  private host = ''
  private port = 9999
  private pendingCommands = new Map<string, PendingCommand>()
  private messageBuffer = ''
  private timeoutIds = new Map<string, ReturnType<typeof setTimeout>>()

  private generateCommandId(): string {
    return `cmd_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`
  }

  /* ---------- 连接 / 断开 ---------- */

  connect(host: string, port: number | string = 9999): Promise<boolean> {
    this.close()

    return new Promise((resolve, reject) => {
      const portInput = typeof port === 'number' ? port : parseInt(String(port), 10) || 9999
      const ep = normalizeDeviceEndpoint(host, portInput)
      this.host = ep.ip
      const portNum = ep.port
      this.port = portNum

      console.log('[TCP] connect 开始（已规范化端点）', { host: ep.ip, port: portNum, rawHost: host })

      if (portNum >= 8000 && portNum <= 8100) {
        console.warn(`[TCP] 端口 ${portNum} 在 8000-8100 范围内，微信可能禁止连接`)
      }

      let settled = false
      const connectTimer = setTimeout(() => {
        if (!settled) {
          settled = true
          console.error(`[TCP] 连接超时 (${CONNECT_TIMEOUT}ms)`)
          try {
            tcpRef?.close()
          } catch (err) { console.debug('[tcp-client]', err) }
          reject(new Error(`TCP 连接超时（${CONNECT_TIMEOUT / 1000}秒），请确认已连接魔镜热点`))
        }
      }, CONNECT_TIMEOUT)

      let tcp: WechatMiniprogram.TCPSocket
      try {
        tcp = createTcpSocket()
      } catch (error) {
        settled = true
        clearTimeout(connectTimer)
        console.error('[TCP] 创建 Socket 失败', error)
        reject(error)
        return
      }
      const tcpRef = tcp
      let connectStarted = false
      const rejectConnection = (message: string) => {
        if (settled) return
        settled = true
        clearTimeout(connectTimer)
        this.isConnected = false
        try {
          tcp.close()
        } catch (err) { console.debug('[tcp-client]', err) }
        reject(new Error(message))
      }

      const beginConnect = () => {
        if (settled || connectStarted) return
        connectStarted = true
        console.log('[TCP] tcpSocket.connect 调用:', { address: ep.ip, port: Number(portNum) })
        try {
          tcp.connect({ address: ep.ip, port: Number(portNum) })
        } catch (error) {
          rejectConnection(errorMessage(error, 'TCP 连接调用失败'))
        }
      }

      tcp.onConnect(() => {
        if (settled) return
        settled = true
        clearTimeout(connectTimer)
        console.log('[TCP] 连接成功')
        this.socketTask = tcp
        this.isConnected = true
        resolve(true)
      })

      tcp.onMessage((res) => {
        const data = res.message
        let str = ''
        if (typeof data === 'string') {
          str = data
        } else {
          try {
            str = utf8Decode(data as ArrayBuffer)
          } catch {
            console.error('[TCP] 消息解码失败')
            return
          }
        }
        console.log('[TCP] 收到原始数据:', str.substring(0, 200))
        this.handleMessage(str)
      })

      tcp.onError((err) => {
        console.error('[TCP] 连接错误', err)
        this.isConnected = false
        rejectConnection(err.errMsg || 'TCP 连接错误')
      })

      tcp.onClose(() => {
        console.log('[TCP] 连接关闭')
        this.isConnected = false
        this.rejectAllPending('TCP 连接已关闭')
      })

      if (!isAndroidRuntime()) {
        beginConnect()
        return
      }

      // Android 在同时开启移动网络、VPN 或连接无公网设备热点时，默认路由不一定落到当前 WiFi。
      // 必须先按 BSSID 绑定魔镜热点，收到 onBindWifi 后才能访问设备 AP 网关。
      const bindWifi = tcp.bindWifi
      const onBindWifi = tcp.onBindWifi
      if (typeof bindWifi !== 'function' || typeof onBindWifi !== 'function') {
        rejectConnection('当前微信版本不支持将 TCP 绑定到魔镜 WiFi，请升级微信后重试')
        return
      }

      try {
        wx.getConnectedWifi({
          partialInfo: false,
          success: (res) => {
            const ssid = String(res.wifi?.SSID || '').trim()
            const bssid = String(res.wifi?.BSSID || '').trim()
            if (!ssid.startsWith('MoJing_') || !bssid) {
              rejectConnection('无法获取当前魔镜 WiFi 信息，请重新连接魔镜热点后重试')
              return
            }

            onBindWifi.call(tcp, () => {
              console.log('[TCP] 已绑定当前魔镜 WiFi:', { ssid, bssid })
              beginConnect()
            })
            console.log('[TCP] 绑定当前魔镜 WiFi:', { ssid, bssid })
            try {
              bindWifi.call(tcp, { BSSID: bssid })
            } catch (error) {
              rejectConnection(`绑定魔镜 WiFi 失败：${errorMessage(error, '未知错误')}`)
            }
          },
          fail: (error) => {
            rejectConnection(`无法获取当前魔镜 WiFi 信息：${errorMessage(error, '未知错误')}`)
          },
        })
      } catch (error) {
        rejectConnection(`无法获取当前魔镜 WiFi 信息：${errorMessage(error, '未知错误')}`)
      }
    })
  }

  close(reason = 'TCP连接已关闭'): void {
    if (this.socketTask) {
      try { this.socketTask.close() } catch (err) { console.debug('[tcp-client]', err) }
      this.socketTask = null
    }
    this.isConnected = false
    const error = new Error(reason)
    this.pendingCommands.forEach(({ reject }, commandId) => {
      this.clearCommandTimeout(commandId)
      reject(error)
    })
    this.timeoutIds.clear()
    this.pendingCommands.clear()
    this.messageBuffer = ''
  }

  getConnected(): boolean {
    return this.isConnected
  }

  /* ---------- 消息处理 ---------- */

  private handleMessage(data: string): void {
    this.messageBuffer += data
    const lines = this.messageBuffer.split('\n')

    for (let i = 0; i < lines.length - 1; i++) {
      const line = lines[i].trim()
      if (!line) continue
      try {
        const cleaned = line.replace(/[\x00-\x08\x0B-\x0C\x0E-\x1F]/g, '')
        const response = JSON.parse(cleaned) as Record<string, unknown>
        console.log('[TCP] 解析到响应:', JSON.stringify(response).substring(0, 300))
        this.handleResponse(response)
      } catch {
        this.tryParseByBraces(line)
      }
    }
    this.messageBuffer = lines[lines.length - 1]

    if (lines.length === 1 && this.messageBuffer.length > 0) {
      if (this.messageBuffer.includes('"command_id"') || this.messageBuffer.startsWith('{')) {
        this.tryParseByBraces(this.messageBuffer)
      }
    }
  }

  private tryParseByBraces(buffer: string): void {
    let braceCount = 0
    let inString = false
    let endIndex = 0

    for (let i = 0; i < buffer.length; i++) {
      const ch = buffer[i]
      if (ch === '"' && (i === 0 || buffer[i - 1] !== '\\')) {
        inString = !inString
      } else if (!inString) {
        if (ch === '{') braceCount++
        if (ch === '}') {
          braceCount--
          if (braceCount === 0) { endIndex = i + 1; break }
        }
      }
    }

    if (endIndex > 0) {
      try {
        const cleaned = buffer.substring(0, endIndex).replace(/[\x00-\x08\x0B-\x0C\x0E-\x1F]/g, '')
        const response = JSON.parse(cleaned) as Record<string, unknown>
        console.log('[TCP] 大括号匹配解析到响应:', JSON.stringify(response).substring(0, 300))
        this.handleResponse(response)
        this.messageBuffer = buffer.substring(endIndex).trim()
      } catch (err) { console.debug('[tcp-client]', err) }
    }
  }

  private handleResponse(response: Record<string, unknown>): void {
    const { command_id, status, message, result, timestamp, type } = response as {
      command_id?: string; status?: string; message?: string
      result?: unknown; timestamp?: number; type?: string
    }

    console.log('[TCP] handleResponse:', { command_id, status, type, pendingCount: this.pendingCommands.size })

    if (type === 'heartbeat') {
      const entry = Array.from(this.pendingCommands.entries()).find(([, v]) => v.cmd === 'heartbeat')
      if (entry) {
        const [cid, { resolve }] = entry
        this.clearCommandTimeout(cid)
        this.pendingCommands.delete(cid)
        resolve({ status: 'success', message: 'heartbeat_ack', result: null, timestamp: timestamp ?? Date.now() })
      }
      return
    }

    if (command_id && this.pendingCommands.has(command_id)) {
      const { resolve, reject } = this.pendingCommands.get(command_id)!
      this.clearCommandTimeout(command_id)
      this.pendingCommands.delete(command_id)
      if (status === 'success') {
        resolve({ status, message: message ?? '', result: result ?? null, timestamp: timestamp ?? Date.now() })
      } else {
        reject(new Error(message || '指令执行失败'))
      }
    } else {
      console.warn('[TCP] 收到未匹配的响应:', { command_id, status, pendingKeys: Array.from(this.pendingCommands.keys()) })
    }
  }

  private clearCommandTimeout(commandId: string): void {
    const tid = this.timeoutIds.get(commandId)
    if (tid) {
      clearTimeout(tid)
      this.timeoutIds.delete(commandId)
    }
  }

  private rejectAllPending(reason: string): void {
    for (const [commandId, entry] of this.pendingCommands.entries()) {
      this.clearCommandTimeout(commandId)
      this.pendingCommands.delete(commandId)
      entry.reject(new Error(reason))
    }
  }

  /* ---------- 发送指令 ---------- */

  sendCommand(cmd: string, data: Record<string, unknown> = {}, timeout = COMMAND_TIMEOUT_DEFAULT): Promise<TcpResponse> {
    return new Promise((resolve, reject) => {
      if (!this.isConnected || !this.socketTask) {
        reject(new Error('TCP连接未建立'))
        return
      }

      const commandId = this.generateCommandId()
      const msg: Record<string, unknown> = { cmd, timestamp: Date.now(), command_id: commandId }
      if (Object.keys(data).length > 0) msg.data = data

      this.pendingCommands.set(commandId, { resolve, reject, cmd })

      const tid = setTimeout(() => {
        if (this.pendingCommands.has(commandId)) {
          this.pendingCommands.delete(commandId)
          this.timeoutIds.delete(commandId)
          console.error(`[TCP] 指令 ${cmd} 超时 (${timeout}ms), commandId: ${commandId}`)
          reject(new Error(`指令超时（${cmd}，${timeout / 1000}秒）`))
        }
      }, timeout)
      this.timeoutIds.set(commandId, tid)

      try {
        const jsonStr = JSON.stringify(msg)
        const safeLogObj = redactSensitiveValue(msg)
        console.log(`[TCP] 发送指令: ${cmd}, commandId: ${commandId}, payload: ${JSON.stringify(safeLogObj).substring(0, 200)}`)
        const bytes = utf8Encode(jsonStr + '\n')
        this.socketTask.write(bytes)
      } catch (err) {
        this.clearCommandTimeout(commandId)
        this.pendingCommands.delete(commandId)
        reject(err instanceof Error ? err : new Error(String(err)))
      }
    })
  }

  /* ---------- 业务指令 ---------- */

  async scanWifi(): Promise<WifiItem[]> {
    const res = await this.sendCommand('scan_wifi', {}, SCAN_WIFI_TIMEOUT)
    console.log('[TCP] scanWifi response', JSON.stringify(res).substring(0, 500))
    return this.normalizeWifiList(res.result)
  }

  /**
   * 下发局域网 WiFi 配网。用户归属由 App 后续绑定，设备只接收本次 Pairing 材料。
   */
  async setWifi(
    ssid: string,
    password: string,
    pairingSessionId: string,
    pairingToken: string,
  ): Promise<TcpResponse> {
    if (!this.isConnected) {
      console.log('[TCP] setWifi: 未连接，尝试重连', this.host, this.port)
      await this.connect(this.host || '192.168.10.1', this.port || 9999)
      await this.delay(POST_CONNECT_DELAY)
    }
    return this.sendCommand(
      'set_wifi',
      {
        ssid,
        psk: password,
        pairing_session_id: pairingSessionId,
        pairing_token: pairingToken,
      },
      SET_WIFI_TIMEOUT,
    )
  }

  async heartbeat(): Promise<TcpResponse> {
    return this.sendCommand('heartbeat')
  }

  delay(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms))
  }

  /* ---------- WiFi 列表规范化 ---------- */

  private normalizeWifiList(raw: unknown): WifiItem[] {
    if (!raw) return []
    let parsed = raw
    if (typeof raw === 'string') {
      try { parsed = JSON.parse(raw) } catch { return [] }
    }

    let arr: Array<Record<string, unknown>> = []
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const obj = parsed as Record<string, unknown>
      if (Array.isArray(obj.wifi_hot_list)) arr = obj.wifi_hot_list as Array<Record<string, unknown>>
    } else if (Array.isArray(parsed)) {
      arr = parsed as Array<Record<string, unknown>>
    }

    const isEncrypted = (flags: unknown): boolean => {
      if (!flags) return false
      const s = Array.isArray(flags) ? flags.join(' ') : String(flags)
      return /WPA|WEP|PSK|CCMP|TKIP/i.test(s)
    }

    const cleanSsid = (s: unknown): string => String(s ?? '').replace(/\0/g, '').trim()

    return arr
      .map((item) => ({
        ssid: cleanSsid(item.ssid ?? item.name ?? ''),
        rssi: Number(item.rssi ?? item.signal_level ?? 0),
        encrypted: 'encrypted' in item ? !!item.encrypted : isEncrypted(item.flags),
      }))
      .filter((w) => w.ssid !== '')
  }
}

const tcpClient = new TcpClient()
export default tcpClient
