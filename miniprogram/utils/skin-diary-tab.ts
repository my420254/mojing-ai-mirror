/** 肌肤页与底部导航的选中态、可见性及返回来源管理。 */
const RETURN_TAB_ROUTE_STORAGE_KEY = 'skin_diary_return_tab_route'
const TAB_BAR_RESET_STORAGE_KEY = 'skin_diary_tab_bar_reset_pending'

export const DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE = '/pages/chat-detail/index'

const RETURN_TAB_ROUTE_BY_KEY: Partial<Record<TabBarRouteKey, string>> = {
  chat: DEFAULT_SKIN_DIARY_RETURN_TAB_ROUTE,
  wiki: '/pages/wiki/index',
  profile: '/pages/profile/index',
  cabinet: '/pages/skincare-cabinet/index',
}

export type TabBarRouteKey = 'chat' | 'profile' | 'wiki' | 'cabinet' | 'skindiary' | 'report'

/** 从页面 route 推断 TabBarRouteKey */
function tabBarRouteFromPageRoute(route: string): TabBarRouteKey {
  const r = route || ''
  if (r.startsWith('pages/skin-diary/')) return 'skindiary'
  if (r.startsWith('pages/deep-report-tab/')) return 'report'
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
  } catch (err) {
    console.warn('[skin-diary-tab] remember return route failed', err)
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
  } catch (err) {
    console.warn('[skin-diary-tab] consume return route failed', err)
  }
  return returnRoute
}

export function markSkinDiaryTabBarResetPending(): void {
  try {
    wx.setStorageSync(TAB_BAR_RESET_STORAGE_KEY, '1')
  } catch (err) {
    console.warn('[skin-diary-tab] mark reset pending failed', err)
  }
}

export function takeSkinDiaryTabBarResetPending(): boolean {
  try {
    const val = wx.getStorageSync(TAB_BAR_RESET_STORAGE_KEY)
    if (val === '1' || val === true) {
      wx.removeStorageSync(TAB_BAR_RESET_STORAGE_KEY)
      return true
    }
  } catch (err) {
    console.warn('[skin-diary-tab] take reset pending failed', err)
  }
  return false
}

function computeTabBarSelected(
  route: TabBarRouteKey,
): number {
  if (route === 'skindiary') return 1
  if (route === 'report') return 2
  if (route === 'cabinet') return 3
  if (route === 'profile') return 4
  if (route === 'wiki') return -1
  return 0
}

/** Tab 页 onShow 调用：零延迟同步可见性与选中下标，确保切 Tab 即时顺滑无闪烁 */
export function syncCustomTabBarForPage(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  route: TabBarRouteKey,
): void {
  // 1. 立即同步当前活跃的 tabBar 实例（0延迟）
  syncCustomTabBarForPageNow(page, route)

  // 2. 兜底在微任务中再次同步（防止冷启动或首次挂载未完成情况）
  if (typeof wx.nextTick === 'function') {
    wx.nextTick(() => syncCustomTabBarForPageNow(page, route))
  }
}

function syncCustomTabBarForPageNow(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  route: TabBarRouteKey,
): void {
  if (typeof page.getTabBar !== 'function') return
  const bar = page.getTabBar() as WechatMiniprogram.Component.TrivialInstance | undefined
  if (!bar || typeof bar.setData !== 'function') return
  const selected = computeTabBarSelected(route)
  bar.setData({
    selected,
    hidden: false,
  })
}

/**
 * 从二级页返回或直接进入非 Tab 页时，自定义 tabBar 可能仍保持 hidden（精灵半屏、资料页登录层曾隐藏）。
 * 从栈里找到仍持有 getTabBar 的 Tab 页并强制显示。
 */
export function ensureCustomTabBarVisible(): void {
  ensureCustomTabBarVisibleNow()
  if (typeof wx.nextTick === 'function') {
    wx.nextTick(() => ensureCustomTabBarVisibleNow())
  }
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
