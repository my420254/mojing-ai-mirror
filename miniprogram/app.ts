import { configureRequestAuth, setHttpBaseUrl } from './utils/request'
import { resolveHttpBaseUrl } from './config/api'
import { fetchAndPromptAccountCancellationIfNeeded } from './utils/account-cancel-guard'
import { clearAuthSessionStorage } from './utils/session-cleanup'

const ACCOUNT_GUARD_SKIP_ROUTES = new Set([
  'pages/splash/index',
  'pages/onboard/index',
  'pages/activate/index',
  'pages/phone-login/index',
  'pages/legal/index',
])

function relaunchSplashIfNeeded() {
  try {
    const pages = getCurrentPages()
    const cur = pages[pages.length - 1]
    if (cur?.route === 'pages/splash/index') return
  } catch {
    /* ignore */
  }
  wx.reLaunch({ url: '/pages/splash/index' })
}

/**
 * 统一走 `config/api.ts`：
 * - 默认：远程 HTTPS（与服务器 Nginx 反代一致，`USE_NGROK_TUNNEL === false`）
 * - 本地联调 Java：在 config/api.ts 设 `USE_NGROK_TUNNEL = true` 并填 ngrok 域名
 *
 * 开发者工具 / 体验版 / 正式版 均使用同一套 BaseURL，避免体验版仍指向旧 ngrok。
 */
App<IAppOption>({
  globalData: {},
  onLaunch() {
    setHttpBaseUrl(resolveHttpBaseUrl())

    configureRequestAuth({
      setToken: (accessToken, refreshToken) => {
        wx.setStorageSync('token', accessToken)
        if (refreshToken) {
          wx.setStorageSync('refresh-token', refreshToken)
        }
      },
      logout: () => {
        clearAuthSessionStorage()
      },
      loginPagePath: '/pages/login/index',
    })

    // 仅冷启动进入 splash；从后台回前台不 reLaunch，避免中断当前页流程
    relaunchSplashIfNeeded()
  },
  onShow() {
    // 从后台切回与冷启动后都会走 onShow；不再在此处 reLaunch splash
    setTimeout(() => {
      try {
        const pages = getCurrentPages()
        const cur = pages[pages.length - 1]
        if (!cur?.route || ACCOUNT_GUARD_SKIP_ROUTES.has(cur.route)) return
      } catch {
        return
      }
      void fetchAndPromptAccountCancellationIfNeeded()
    }, 800)
  },
})
