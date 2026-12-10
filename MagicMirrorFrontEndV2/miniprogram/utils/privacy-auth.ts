/**
 * 微信官方隐私保护授权桥接（基础库 >= 2.32.3）。
 * 统一注册 `wx.onNeedPrivacyAuthorization`，将挂起的 resolve 队列分发给当前活跃页面的 `<privacy-popup />`。
 */

export type PrivacyResolveFn = (params: {
  buttonId?: string
  event: 'agree' | 'disagree'
}) => void

type PopupListener = (contractName: string) => void

let listenerInstalled = false
let activeListener: PopupListener | null = null
let pendingResolvers: PrivacyResolveFn[] = []
let cachedContractName = '《小程序隐私保护指引》'

function readContractNameFromWechat(): void {
  const wxAny = typeof wx !== 'undefined' ? (wx as unknown as Record<string, unknown>) : null
  if (!wxAny || typeof wxAny.getPrivacySetting !== 'function') return
  try {
    ;(wxAny.getPrivacySetting as (opt: {
      success?: (res: { needAuthorization?: boolean; privacyContractName?: string }) => void
    }) => void)({
      success: (res) => {
        if (res && typeof res.privacyContractName === 'string' && res.privacyContractName.trim()) {
          cachedContractName = res.privacyContractName.trim()
        }
      },
    })
  } catch (err) {
    console.debug('[privacy-auth] getPrivacySetting skipped', err)
  }
}

export function ensurePrivacyAuthListenerInstalled(): void {
  if (listenerInstalled) return
  const wxAny = typeof wx !== 'undefined' ? (wx as unknown as Record<string, unknown>) : null
  if (!wxAny || typeof wxAny.onNeedPrivacyAuthorization !== 'function') return
  listenerInstalled = true
  readContractNameFromWechat()
  ;(wxAny.onNeedPrivacyAuthorization as (cb: (resolve: PrivacyResolveFn) => void) => void)(
    (resolve) => {
      pendingResolvers.push(resolve)
      if (activeListener) {
        activeListener(cachedContractName)
      }
    },
  )
}

export function registerPrivacyPopupListener(listener: PopupListener): () => void {
  ensurePrivacyAuthListenerInstalled()
  activeListener = listener
  if (pendingResolvers.length > 0) {
    listener(cachedContractName)
  }
  return () => {
    if (activeListener === listener) {
      activeListener = null
    }
  }
}

export function resolvePendingPrivacyAuthorizations(
  event: 'agree' | 'disagree',
  buttonId?: string,
): void {
  const resolvers = pendingResolvers
  pendingResolvers = []
  for (const resolve of resolvers) {
    try {
      resolve(event === 'agree' ? { event: 'agree', buttonId } : { event: 'disagree' })
    } catch (err) {
      console.warn('[privacy-auth] resolve failed', err)
    }
  }
}

export function openWechatPrivacyContract(): void {
  const wxAny = typeof wx !== 'undefined' ? (wx as unknown as Record<string, unknown>) : null
  if (wxAny && typeof wxAny.openPrivacyContract === 'function') {
    ;(wxAny.openPrivacyContract as (opt: { fail?: (err: unknown) => void }) => void)({
      fail: (err) => {
        console.warn('[privacy-auth] openPrivacyContract failed', err)
        wx.navigateTo({ url: '/package-profile/pages/legal/index?type=privacy' })
      },
    })
    return
  }
  wx.navigateTo({ url: '/package-profile/pages/legal/index?type=privacy' })
}
