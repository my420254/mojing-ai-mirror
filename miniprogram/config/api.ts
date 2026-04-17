/**
 * 小程序访问后端的 **HTTPS 根地址**（不含 `/app-api`）。
 *
 * **正式 / 体验：走 onrun 公网** —— 保持 `USE_NGROK_TUNNEL === false`，全局使用下方 `HTTP_BASE_URL_REMOTE`。
 * 需与 Nginx 反代到 `yudao-server` 的站点一致，并在微信公众平台配置「request 合法域名」。
 *
 * **仅本地电脑联调 Java（可选）**：将 `USE_NGROK_TUNNEL` 设为 `true`，并填写可用的 `HTTP_BASE_URL_NGROK` 隧道域名。
 *
 * 勿用 `http://127.0.0.1:48080` 作为真机配置——真机上 127.0.0.1 是手机自身，会 `ERR_CONNECTION_REFUSED`。
 */
export const HTTP_BASE_URL_REMOTE = 'https://www.onrunlab.com/mojing/'

/** `false` = 始终走 onrun（`HTTP_BASE_URL_REMOTE`）；`true` 才走 ngrok，仅本地联调用 */
export const USE_NGROK_TUNNEL = false

/** 仅当 `USE_NGROK_TUNNEL === true` 时生效；onrun 线上环境请保持为 false，不必改此项 */
export const HTTP_BASE_URL_NGROK = 'https://kolby-palaeontologic-fuzzily.ngrok-free.dev'

export function resolveHttpBaseUrl(): string {
  const raw = USE_NGROK_TUNNEL ? HTTP_BASE_URL_NGROK : HTTP_BASE_URL_REMOTE
  return raw.replace(/\/$/, '')
}
