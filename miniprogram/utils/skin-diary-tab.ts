/**
 * 肌肤日记：本地 `skin_diary_tab_unlocked` 置位后解锁。
 * 置位来源：
 * 1) 深度报告 P5 等流程中点击「唤醒肌肤日记」；
 * 2) 已存在肌肤日记记录时自动置位（见 ensureSkinDiaryTabBarUnlockedByHistory）。
 * 与 custom-tab-bar 第二项、首页对话列表中「肌肤日记」行（pages/chat）共用 isSkinDiaryTabBarUnlocked()。
 * 未解锁时底部无「肌肤日记」项，仍有「对话」…「精灵服务」。
 * 未登录时底部不展示「护肤柜」（仅对话 + 可选肌肤日记 + 精灵服务）。
 */
import SkinDiaryApi from '../api/skin-diary'
import { getAccessToken } from './request'

const STORAGE_KEY = 'skin_diary_tab_unlocked'
const RETURN_TAB_ROUTE_STORAGE_KEY = 'skin_diary_return_tab_route'
const TAB_BAR_SYNC_DELAY_MS = 120
const tabBarSyncTimers = new WeakMap<object, number>()

export const DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE = '/pages/chat/index'

const RETURN_TAB_ROUTE_BY_KEY: Partial<Record<TabBarRouteKey, string>> = {
  chat: DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE,
  wiki: '/pages/wiki/index',
  profile: '/pages/profile/index',
  cabinet: '/pages/skincare-cabinet/index',
}

export function unlockSkinDiaryTabBar(): void {
  try {
    wx.setStorageSync(STORAGE_KEY, true)
  } catch {
    /* ignore */
  }
  notifyTabBarSkinDiaryUnlocked()
}

export function isSkinDiaryTabBarUnlocked(): boolean {
  try {
    const v = wx.getStorageSync(STORAGE_KEY)
    return v === true || v === 'true' || v === 1 || v === '1'
  } catch {
    return false
  }
}

/**
 * 当用户已经产生肌肤日记记录时，自动解锁肌肤日记入口。
 * 返回 true 表示本次调用后处于“已解锁”状态（可能原本就已解锁）。
 */
export async function ensureSkinDiaryTabBarUnlockedByHistory(): Promise<boolean> {
  if (isSkinDiaryTabBarUnlocked()) return true
  if (!getAccessToken()) return false
  try {
    const res = await SkinDiaryApi.listHistory(
      { pageNo: 1, pageSize: 1 },
      { showLoading: false, showError: false, showSuccess: false },
    )
    const hasRecord = res.code === 0 && Array.isArray(res.data?.list) && res.data.list.length > 0
    if (hasRecord) {
      unlockSkinDiaryTabBar()
      return true
    }
  } catch {
    /* ignore */
  }
  return isSkinDiaryTabBarUnlocked()
}

export type TabBarRouteKey = 'chat' | 'profile' | 'wiki' | 'cabinet' | 'skindiary'

/** 从页面 route 推断 TabBarRouteKey（用于 notify 等） */
export function tabBarRouteFromPageRoute(route: string): TabBarRouteKey {
  const r = route || ''
  if (r.startsWith('pages/skin-diary/')) return 'skindiary'
  if (r.startsWith('pages/profile/')) return 'profile'
  if (r.startsWith('pages/wiki/')) return 'wiki'
  if (r.startsWith('pages/skincare-cabinet/')) return 'cabinet'
  return 'chat'
}

/**
 * `switchTab` 会清空原页面栈。进入肌肤日记前记录来源 Tab，
 * 让肌肤日记左上角返回键仍能回到用户刚才所在的底部导航页。
 */
export function rememberSkinDiaryReturnTabRoute(pageRoute: string): void {
  const routeKey = tabBarRouteFromPageRoute(pageRoute)
  const returnRoute = RETURN_TAB_ROUTE_BY_KEY[routeKey] ?? DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE
  try {
    wx.setStorageSync(RETURN_TAB_ROUTE_STORAGE_KEY, returnRoute)
  } catch {
    /* ignore */
  }
}

/**
 * 读取后立即清理，避免直接启动肌肤日记时误用上一次会话的返回目标。
 */
export function consumeSkinDiaryReturnTabRoute(): string {
  let returnRoute = DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE
  try {
    const stored = String(wx.getStorageSync(RETURN_TAB_ROUTE_STORAGE_KEY) || '')
    if (Object.values(RETURN_TAB_ROUTE_BY_KEY).includes(stored)) {
      returnRoute = stored
    }
    wx.removeStorageSync(RETURN_TAB_ROUTE_STORAGE_KEY)
  } catch {
    /* ignore */
  }
  return returnRoute
}

/** 从非 Tab 页解锁后，尝试刷新当前栈里 Tab 页的自定义 tabBar */
export function notifyTabBarSkinDiaryUnlocked(): void {
  const pages = getCurrentPages()
  for (let i = pages.length - 1; i >= 0; i--) {
    const p = pages[i] as WechatMiniprogram.Page.Instance<
      WechatMiniprogram.IAnyObject,
      WechatMiniprogram.IAnyObject
    >
    if (p && typeof p.getTabBar === 'function') {
      const route = tabBarRouteFromPageRoute(p.route || '')
      syncCustomTabBarForPage(p, route)
      break
    }
  }
}

export function tabBarMeta(unlocked: boolean, loggedIn: boolean) {
  const profileTabIndex = !loggedIn ? (unlocked ? 2 : 1) : unlocked ? 3 : 2
  const cabinetTabIndex = unlocked ? 2 : 1
  let tabBarClassExtra = ''
  if (loggedIn && unlocked) tabBarClassExtra = 'tab-bar--wide'
  else if (!loggedIn && !unlocked) tabBarClassExtra = 'tab-bar--narrow'
  const maxIdx = !loggedIn ? (unlocked ? 2 : 1) : unlocked ? 3 : 2
  return { profileTabIndex, cabinetTabIndex, tabBarClassExtra, maxIdx }
}

/** 与 custom-tab-bar 槽位一致（护肤柜仅在已登录时出现） */
export function computeTabBarSelected(
  route: TabBarRouteKey,
  unlocked: boolean,
  loggedIn: boolean,
): number {
  if (route === 'chat' || route === 'wiki') return 0
  if (route === 'skindiary') return unlocked ? 1 : 0
  if (route === 'cabinet') {
    if (!loggedIn) return 0
    return unlocked ? 2 : 1
  }
  if (route === 'profile') {
    return !loggedIn ? (unlocked ? 2 : 1) : unlocked ? 3 : 2
  }
  return 0
}

/** Tab 页 onShow 调用：同步解锁态、登录态与选中下标 */
export function syncCustomTabBarForPage(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  route: TabBarRouteKey,
): void {
  const key = page as unknown as object
  const oldTimer = tabBarSyncTimers.get(key)
  if (oldTimer) clearTimeout(oldTimer)
  const timer = setTimeout(() => {
    tabBarSyncTimers.delete(key)
    if (typeof wx.nextTick === 'function') {
      wx.nextTick(() => syncCustomTabBarForPageNow(page, route))
      return
    }
    syncCustomTabBarForPageNow(page, route)
  }, TAB_BAR_SYNC_DELAY_MS) as unknown as number
  tabBarSyncTimers.set(key, timer)
}

function syncCustomTabBarForPageNow(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  route: TabBarRouteKey,
): void {
  if (typeof page.getTabBar !== 'function') return
  const bar = page.getTabBar() as WechatMiniprogram.Component.TrivialInstance | undefined
  if (!bar || typeof bar.setData !== 'function') return
  const unlocked = isSkinDiaryTabBarUnlocked()
  const loggedIn = Boolean(getAccessToken())
  const selected = computeTabBarSelected(route, unlocked, loggedIn)
  const { profileTabIndex, cabinetTabIndex, tabBarClassExtra } = tabBarMeta(unlocked, loggedIn)
  bar.setData({
    skinDiaryTabUnlocked: unlocked,
    loggedIn,
    selected,
    profileTabIndex,
    cabinetTabIndex,
    tabBarClassExtra,
  })
}

/**
 * 从二级页返回或直接进入非 Tab 页时，自定义 tabBar 可能仍保持 hidden（精灵半屏、资料页登录层曾隐藏）。
 * 从栈里找到仍持有 getTabBar 的 Tab 页并强制显示。
 */
export function ensureCustomTabBarVisible(): void {
  setTimeout(() => {
    if (typeof wx.nextTick === 'function') {
      wx.nextTick(() => ensureCustomTabBarVisibleNow())
      return
    }
    ensureCustomTabBarVisibleNow()
  }, TAB_BAR_SYNC_DELAY_MS)
}

function ensureCustomTabBarVisibleNow(): void {
  const pages = getCurrentPages()
  for (let i = pages.length - 1; i >= 0; i--) {
    const p = pages[i] as WechatMiniprogram.Page.Instance<
      WechatMiniprogram.IAnyObject,
      WechatMiniprogram.IAnyObject
    >
    if (typeof p.getTabBar !== 'function') continue
    const bar = p.getTabBar() as WechatMiniprogram.Component.TrivialInstance | undefined
    if (bar && typeof bar.setData === 'function') {
      bar.setData({ hidden: false })
    }
    return
  }
}
