/**
 * 小程序访问 HotGo 的根地址（不含 `/api`）。
 *
 * 前端测试环境请求地址：`https://test.onrunlab.com/api/...`。
 * 对应实时连接地址：`wss://test.onrunlab.com/connection/websocket`。
 *
 * 本地开发：将 `USE_LOCAL_HOTGO` 设为 `true`，请求会发送到
 * `http://127.0.0.1:8000/api/...`。
 *
 * 远端环境：保持 `USE_LOCAL_HOTGO === false` 且 `USE_NGROK_TUNNEL === false`。
 * `HTTP_API_PATH` 会在请求时补上 `/api`，微信公众平台需配置对应的
 * request/socket/uploadFile/downloadFile 合法域名。
 *
 * 正式版切换：HTTP 改为 `https://hotgo.onrunlab.com`，实时通道改为
 * `wss://hotgo.onrunlab.com/connection/websocket`，并在微信公众平台同时配置正式域名。
 *
 * 本机 HotGo：`USE_LOCAL_HOTGO = true`（开发者工具关闭合法域名 / TLS 校验）。
 * 联调 ngrok：将 `USE_NGROK_TUNNEL` 设为 `true`，并填写隧道域名。
 */
/**
 * 纯本地私密直连模式（仅免网关调试 Python Agent 时手动开启；对接 mojing-backend/网关时必须为 false）
 */
export const USE_LOCAL_PRIVATE_MODE = false
export const LOCAL_AGENT_INGRESS_URL = 'http://127.0.0.1:8003/agent/ingress'

/** 前端测试环境根地址；请求层会继续拼接 `/api` 和具体业务路径。 */
export const HTTP_BASE_URL_REMOTE = 'https://test.onrunlab.com'

/** 本地网关地址（转发到 mojing-backend）；仅开发者工具访问本机时可用，真机不能解析 127.0.0.1。 */
export const HTTP_BASE_URL_LOCAL = 'http://127.0.0.1:8000'

/** 本地联调强制开关；一般保持 false，改由下方 `PREFER_LOCAL_IN_DEVTOOLS` 按环境自动优先本地。 */
export const USE_LOCAL_HOTGO = false

/** 微信开发者工具模拟器中优先走本机 `:8000` 网关；真机与未模拟环境自动走云端 HTTPS。 */
export const PREFER_LOCAL_IN_DEVTOOLS = true

/** 为 true 时全局走下方 ngrok，便于本地 Java 联调（体验版/正式版一般应为 false） */
export const USE_NGROK_TUNNEL = false

/** Batch-upload app behavior events to POST /api/v1/app-events/batch. */
export const BEHAVIOR_EVENT_UPLOAD_ENABLED = true

/** 仅当 `USE_NGROK_TUNNEL === true` 时生效；onrun 线上环境请保持为 false，不必改此项 */
export const HTTP_BASE_URL_NGROK = 'https://kolby-palaeontologic-fuzzily.ngrok-free.dev'

let localGatewayUnavailableFallback = false

export function setLocalGatewayUnavailableFallback(unavailable: boolean): void {
  localGatewayUnavailableFallback = Boolean(unavailable)
}

export function isWechatDevtoolsSimulator(): boolean {
  try {
    if (typeof wx === 'undefined') return false
    const wxWithDeviceInfo = wx as typeof wx & {
      getDeviceInfo?: () => { platform?: string }
      getAppBaseInfo?: () => { platform?: string }
    }
    const platform =
      typeof wxWithDeviceInfo.getDeviceInfo === 'function' ||
      typeof wxWithDeviceInfo.getAppBaseInfo === 'function'
        ? (wxWithDeviceInfo.getDeviceInfo?.()?.platform ?? wxWithDeviceInfo.getAppBaseInfo?.()?.platform)
        : (typeof wx.getSystemInfoSync === 'function' ? wx.getSystemInfoSync()?.platform : undefined)
    return String(platform || '').toLowerCase() === 'devtools'
  } catch {
    return false
  }
}

export function getManualApiEnvOverride(): 'local' | 'remote' | '' {
  try {
    if (typeof wx === 'undefined' || typeof wx.getStorageSync !== 'function') return ''
    const raw = String(wx.getStorageSync('MOJING_API_ENV') || '').trim().toLowerCase()
    return raw === 'local' || raw === 'remote' ? raw : ''
  } catch {
    return ''
  }
}

export function shouldUseLocalGateway(): boolean {
  if (USE_LOCAL_PRIVATE_MODE) return false
  if (USE_LOCAL_HOTGO) return true
  if (USE_NGROK_TUNNEL) return false
  const override = getManualApiEnvOverride()
  if (override === 'local') return true
  if (override === 'remote') return false
  return PREFER_LOCAL_IN_DEVTOOLS && isWechatDevtoolsSimulator() && !localGatewayUnavailableFallback
}

export function resolveHttpBaseUrl(): string {
  if (USE_LOCAL_PRIVATE_MODE) {
    return 'http://127.0.0.1:8003'
  }
  const raw = shouldUseLocalGateway()
    ? HTTP_BASE_URL_LOCAL
    : USE_NGROK_TUNNEL
      ? HTTP_BASE_URL_NGROK
      : HTTP_BASE_URL_REMOTE
  return raw.replace(/\/$/, '')
}

export function resolveRealtimeWebsocketUrl(): string {
  if (USE_LOCAL_PRIVATE_MODE) {
    return ''
  }
  if (shouldUseLocalGateway()) {
    return 'ws://127.0.0.1:8000/connection/websocket'
  }
  if (USE_NGROK_TUNNEL) {
    return `${HTTP_BASE_URL_NGROK.replace(/^http/i, 'ws').replace(/\/$/, '')}/connection/websocket`
  }
  return 'wss://test.onrunlab.com/connection/websocket'
}

/**
 * 实时通道 WebSocket 入口（Centrifuge）。
 * 开发者工具内默认指向本地网关 `ws://127.0.0.1:8000/connection/websocket`，真机指向云端 WSS。
 */
export const DEVICE_REALTIME_WEBSOCKET_URL = resolveRealtimeWebsocketUrl()
