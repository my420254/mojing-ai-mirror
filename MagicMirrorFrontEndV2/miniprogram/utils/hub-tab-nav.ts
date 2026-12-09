import { getAccessToken } from './request'
import { setNextPageTrigger } from './behavior-tracker'
import { rememberSkinDiaryReturnTabRoute } from './skin-diary-tab'

const HUB_TAB_AGENT_PATH = '/pages/chat-detail/index'
const HUB_TAB_SKIN_PATH = '/pages/skin-diary/index'
const HUB_TAB_REPORT_PATH = '/pages/deep-report-tab/index'
const HUB_TAB_CARE_PATH = '/pages/skincare-cabinet/index'
const HUB_TAB_ME_PATH = '/pages/profile/index'

const HUB_TAB_CARE_LOGIN_TOAST = '登录后可使用护肤柜'
const TAB_SWITCH_LOCK_MS = 600

let tabSwitchInFlightUntil = 0

function normalizeTabRoute(route: string): string {
  const clean = String(route || '').trim().split('?')[0]
  if (!clean) return ''
  return clean.startsWith('/') ? clean : `/${clean}`
}

function safeSwitchTab(url: string): boolean {
  const now = Date.now()
  if (now < tabSwitchInFlightUntil) return false
  tabSwitchInFlightUntil = now + TAB_SWITCH_LOCK_MS
  wx.switchTab({
    url,
    complete: () => {
      tabSwitchInFlightUntil = 0
    },
    fail: (err) => {
      console.warn('[hub-tab-nav] switchTab failed:', url, err)
    },
  })
  return true
}

export function hubTabSelectedForRoute(route: string): number {
  const r = route || ''
  if (r.startsWith('pages/skin-diary') || r.startsWith('/pages/skin-diary')) return 1
  if (r.startsWith('pages/deep-report-tab') || r.startsWith('/pages/deep-report-tab')) return 2
  if (r.startsWith('pages/skincare-cabinet') || r.startsWith('/pages/skincare-cabinet')) return 3
  if (r.startsWith('pages/profile') || r.startsWith('/pages/profile')) return 4
  if (r.startsWith('pages/wiki') || r.startsWith('/pages/wiki')) return -1
  return 0
}

export function switchHubTab(path: string, opt?: { stayOnAgent?: boolean }): boolean {
  const target = normalizeTabRoute(path)
  if (!target) return false

  const pages = typeof getCurrentPages === 'function' ? getCurrentPages() : []
  const currentPage = pages[pages.length - 1] as
    | (WechatMiniprogram.Page.TrivialInstance & { onTabItemReTap?: () => void })
    | undefined
  const currentRoute = normalizeTabRoute(currentPage?.route || '')

  // 已在目标 Tab：不重复调用 wx.switchTab（避免 WebView routeDone 竞态报错），
  // 肌肤页支持业界标准的「再次点击当前 Tab 归位到最新并回顶」。
  if (currentRoute && currentRoute === target) {
    if (target === HUB_TAB_SKIN_PATH && typeof currentPage?.onTabItemReTap === 'function') {
      currentPage.onTabItemReTap()
    }
    return true
  }

  if (target === HUB_TAB_AGENT_PATH) {
    if (opt?.stayOnAgent) return true
    const loggedIn = Boolean(getAccessToken())
    if (!loggedIn) {
      setNextPageTrigger('tab_bar.chat_login_gate', 'page.onboard')
      wx.reLaunch({ url: '/pages/onboard/index' })
      return true
    }
    setNextPageTrigger('tab_bar.chat', 'page.chat_home')
    return safeSwitchTab(target)
  }

  if (target === HUB_TAB_SKIN_PATH) {
    rememberSkinDiaryReturnTabRoute(currentPage?.route || '')
    setNextPageTrigger('tab_bar.skin_diary', 'page.skin_diary_home')
    return safeSwitchTab(target)
  }

  if (target === HUB_TAB_REPORT_PATH) {
    setNextPageTrigger('tab_bar.deep_report', 'page.deep_report_tab')
    return safeSwitchTab(target)
  }

  if (target === HUB_TAB_CARE_PATH) {
    if (!getAccessToken()) {
      wx.showToast({ title: HUB_TAB_CARE_LOGIN_TOAST, icon: 'none' })
      return false
    }
    setNextPageTrigger('tab_bar.cabinet', 'page.cabinet_home')
    return safeSwitchTab(target)
  }

  if (target === HUB_TAB_ME_PATH) {
    setNextPageTrigger('tab_bar.profile', 'page.profile')
    return safeSwitchTab(target)
  }
  return false
}
