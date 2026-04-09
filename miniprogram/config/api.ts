/**
 * 小程序访问后端的 **HTTPS 根地址**（不含 `/app-api`）。
 *
 * 服务器上代码放在 `/work/projects/mojing-project` 只是部署路径；小程序只能访问 **公网域名**，
 * 需与 Nginx / 反代到 `yudao-server` 的站点一致，并在微信公众平台配置「request 合法域名」。
 *
 * 联调 ngrok：将 `USE_NGROK_TUNNEL` 设为 `true`，并填写隧道域名。
 */
 export const HTTP_BASE_URL_REMOTE = 'https://www.onrunlab.com/mojing/'
//export const HTTP_BASE_URL_REMOTE = 'http://127.0.0.1:48080'

/** 为 true 时全局走下方 ngrok，便于本地 Java 联调（体验版/正式版一般应为 false） */
export const USE_NGROK_TUNNEL = false

export const HTTP_BASE_URL_NGROK = 'https://kolby-palaeontologic-fuzzily.ngrok-free.dev'

export function resolveHttpBaseUrl(): string {
  const raw = USE_NGROK_TUNNEL ? HTTP_BASE_URL_NGROK : HTTP_BASE_URL_REMOTE
  return raw.replace(/\/$/, '')
}
