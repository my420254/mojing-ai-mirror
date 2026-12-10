import { configureRequestAuth, getAccessToken, setHttpBaseUrl } from './utils/request'
import {
  getManualApiEnvOverride,
  HTTP_BASE_URL_LOCAL,
  resolveHttpBaseUrl,
  setLocalGatewayUnavailableFallback,
  shouldUseLocalGateway,
  USE_LOCAL_HOTGO,
  USE_LOCAL_PRIVATE_MODE,
} from './config/api'
import { fetchAndPromptAccountCancellationIfNeeded } from './utils/account-cancel-guard'
import { clearAuthSessionStorage } from './utils/session-cleanup'
import { centrifugeClient } from './utils/centrifuge-client'
import {
  installPageBehaviorTracking,
  markBehaviorAuthenticated,
  trackAppHidden,
  trackAppShown,
} from './utils/behavior-tracker'
import { ensurePrivacyAuthListenerInstalled } from './utils/privacy-auth'

installPageBehaviorTracking()

const ACCOUNT_GUARD_SKIP_ROUTES = new Set([
  'pages/splash/index',
  'pages/onboard/index',
  'pages/activate/index',
  'pages/phone-login/index',
  'package-profile/pages/legal/index',
])

function relaunchSplashIfNeeded() {
  try {
    const pages = getCurrentPages()
    const cur = pages[pages.length - 1]
    if (cur?.route === 'pages/splash/index') return
  } catch (err) { console.debug('[app]', err) }
  wx.reLaunch({ url: '/pages/splash/index' })
}

/**
 * 统一走 `config/api.ts`：
 * - 本机 HotGo：`config/api.ts` 里 `USE_LOCAL_HOTGO === true` → `http://127.0.0.1:8000`
 * - 远程 HTTPS：关掉 `USE_LOCAL_HOTGO`，且 `USE_NGROK_TUNNEL === false`
 * - ngrok：`USE_NGROK_TUNNEL = true` 并填隧道域名
 *
 * 开发者工具 / 体验版 / 正式版 均使用同一套 BaseURL，避免体验版仍指向旧 ngrok。
 */
App<IAppOption>({
  globalData: {},
  onLaunch() {
    ensurePrivacyAuthListenerInstalled()
    setLocalGatewayUnavailableFallback(false)
    setHttpBaseUrl(resolveHttpBaseUrl())

    if (
      typeof wx !== 'undefined' &&
      shouldUseLocalGateway() &&
      !USE_LOCAL_HOTGO &&
      getManualApiEnvOverride() !== 'local'
    ) {
      wx.request({
        url: `${HTTP_BASE_URL_LOCAL}/gateway/health`,
        method: 'GET',
        timeout: 1200,
        success: (res) => {
          if (res.statusCode >= 200 && res.statusCode < 500) {
            console.info(`[api-env] 本地网关可用，当前优先连接 ${HTTP_BASE_URL_LOCAL}`)
            return
          }
          setLocalGatewayUnavailableFallback(true)
          const remoteBase = resolveHttpBaseUrl()
          setHttpBaseUrl(remoteBase)
          console.warn(`[api-env] 本地网关状态异常 (${res.statusCode})，自动回退云端 ${remoteBase}`)
          centrifugeClient.disconnect()
          if (getAccessToken()) {
            void centrifugeClient.connect().catch(() => {})
          }
        },
        fail: () => {
          setLocalGatewayUnavailableFallback(true)
          const remoteBase = resolveHttpBaseUrl()
          setHttpBaseUrl(remoteBase)
          console.warn(`[api-env] 本地网关 :8000 不可达，已自动回退云端 ${remoteBase}`)
          centrifugeClient.disconnect()
          if (getAccessToken()) {
            void centrifugeClient.connect().catch(() => {})
          }
        },
      })
    }

    if (USE_LOCAL_PRIVATE_MODE) {
      try {
        if (!wx.getStorageSync('token')) {
          wx.setStorageSync('token', 'local_private_token')
        }
        if (!wx.getStorageSync('refresh-token')) {
          wx.setStorageSync('refresh-token', 'local_private_refresh_token')
        }
        if (!wx.getStorageSync('userInfo')) {
          wx.setStorageSync('userInfo', {
            userId: 1,
            id: 1,
            nickname: '魔镜探索者',
            mobile: '15524247111',
            avatar: '',
          })
        }
      } catch (err) { console.debug('[app]', err) }
    }

    configureRequestAuth({
      setToken: (accessToken, refreshToken) => {
        wx.setStorageSync('token', accessToken)
        if (refreshToken) {
          wx.setStorageSync('refresh-token', refreshToken)
        }
        markBehaviorAuthenticated()
        void centrifugeClient.connect().catch(() => {
          /* 页面首次同步仍可通过 HTTP 完成，连接会统一重试 */
        })
      },
      logout: () => {
        clearAuthSessionStorage()
      },
      loginPagePath: '/pages/phone-login/index',
    })

    // 仅冷启动进入 splash；从后台回前台不 reLaunch，避免中断当前页流程
    relaunchSplashIfNeeded()
  },
  onShow() {
    trackAppShown()
    // 从后台切回与冷启动后都会走 onShow；不再在此处 reLaunch splash
    if (getAccessToken()) {
      void centrifugeClient.connect().catch(() => {
        /* 连接失败不阻塞页面，领域页面仍会执行一次 HTTP 权威同步 */
      })
    }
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
  onHide() {
    trackAppHidden()
  },
})
