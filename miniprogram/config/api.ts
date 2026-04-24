/**
 * 小程序访问后端的 **HTTPS 根地址**（不含 `/app-api`）。
 *
 * **正式 / 体验：走 onrun 公网** —— 保持 `USE_NGROK_TUNNEL === false`，全局使用下方 `HTTP_BASE_URL_REMOTE`。
 * 需与 Nginx 反代到 `yudao-server` 的站点一致，并在微信公众平台配置「request 合法域名」。
 *
 * 联调 ngrok：将 `USE_NGROK_TUNNEL` 设为 `true`，并填写隧道域名。
 */
export const HTTP_BASE_URL_REMOTE = 'https://www.onrunlab.com/mojing/'
//export const HTTP_BASE_URL_REMOTE = 'http://127.0.0.1:48080'

/** 为 true 时全局走下方 ngrok，便于本地 Java 联调（体验版/正式版一般应为 false） */
export const USE_NGROK_TUNNEL = false

/** 仅当 `USE_NGROK_TUNNEL === true` 时生效；onrun 线上环境请保持为 false，不必改此项 */
export const HTTP_BASE_URL_NGROK = 'https://kolby-palaeontologic-fuzzily.ngrok-free.dev'

export function resolveHttpBaseUrl(): string {
  const raw = USE_NGROK_TUNNEL ? HTTP_BASE_URL_NGROK : HTTP_BASE_URL_REMOTE
  return raw.replace(/\/$/, '')
}
