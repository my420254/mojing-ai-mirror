import { configureRequestAuth, setHttpBaseUrl } from './utils/request'
import { resolveHttpBaseUrl } from './config/api'
import { fetchAndPromptAccountCancellationIfNeeded } from './utils/account-cancel-guard'
import { clearAuthSessionStorage } from './utils/session-cleanup'

let appHiddenOnce = false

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

    relaunchSplashIfNeeded()
  },
  onHide() {
    appHiddenOnce = true
  },
  onShow() {
    /**
     * 从后台回到前台时统一回到 splash 起点页；
     * 不在首次冷启动 onShow 执行（避免 onLaunch 后重复 reLaunch）。
     */
    if (appHiddenOnce) {
      appHiddenOnce = false
      relaunchSplashIfNeeded()
      return
    }
    void fetchAndPromptAccountCancellationIfNeeded()
  },
})
