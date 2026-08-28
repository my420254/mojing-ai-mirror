/**
 * 小程序访问 HotGo 的 **HTTPS 根地址**（不含 `/api`）。
 *
 * **当前真机 / 预览 / 体验：走 HotGo 测试公网** —— 保持 `USE_NGROK_TUNNEL === false`，
 * 并在微信公众平台配置 `https://test.onrunlab.com` 为 request/socket/uploadFile/downloadFile 合法域名。
 *
 * 正式版切换：HTTP 改为 `https://hotgo.onrunlab.com`，实时通道改为
 * `wss://hotgo.onrunlab.com/connection/websocket`，并在微信公众平台同时配置正式域名。
 *
 * 联调 ngrok：将 `USE_NGROK_TUNNEL` 设为 `true`，并填写隧道域名。
 */
export const HTTP_BASE_URL_REMOTE = 'https://test.onrunlab.com'
// 正式版：export const HTTP_BASE_URL_REMOTE = 'https://hotgo.onrunlab.com'

/** 验收环境由 HotGo acceptance provider 保存的固定验证码。 */
export const ACCEPTANCE_VERIFICATION_CODE = '1234'

/** 为 true 时全局走下方 ngrok，便于本地 Java 联调（体验版/正式版一般应为 false） */
export const USE_NGROK_TUNNEL = false

/** Batch-upload app behavior events to POST /api/v1/app-events/batch. */
export const BEHAVIOR_EVENT_UPLOAD_ENABLED = true

/** 仅当 `USE_NGROK_TUNNEL === true` 时生效；onrun 线上环境请保持为 false，不必改此项 */
export const HTTP_BASE_URL_NGROK = 'https://kolby-palaeontologic-fuzzily.ngrok-free.dev'

export function resolveHttpBaseUrl(): string {
  const raw = USE_NGROK_TUNNEL ? HTTP_BASE_URL_NGROK : HTTP_BASE_URL_REMOTE
  return raw.replace(/\/$/, '')
}

/**
 * HotGo 用户实时消息入口。设备 MQTT 回执由 HotGo 消费后，通过此 WSS 地址推送给小程序。
 * 复用 HotGo 已有 HTTPS 域名和证书；HotGo 将该路径代理到集群内 Centrifuge。
 */
export const DEVICE_REALTIME_WEBSOCKET_URL =
  'wss://test.onrunlab.com/connection/websocket'
// 正式版：export const DEVICE_REALTIME_WEBSOCKET_URL =
//   'wss://hotgo.onrunlab.com/connection/websocket'
