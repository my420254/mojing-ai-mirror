/**
 * 肌肤日记：仅在深度报告 P5 等流程中点击「唤醒肌肤日记」后解锁（本地 `skin_diary_tab_unlocked`）。
 * 与 custom-tab-bar 第二项、首页对话列表中「肌肤日记」行（pages/chat）共用 isSkinDiaryTabBarUnlocked()。
 * 未解锁时底部仅「对话」「精灵服务」，且首页不展示「肌肤日记」会话行。
 */
const STORAGE_KEY = 'skin_diary_tab_unlocked'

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

/** 从非 Tab 页解锁后，尝试刷新当前栈里 Tab 页的自定义 tabBar */
export function notifyTabBarSkinDiaryUnlocked(): void {
  const pages = getCurrentPages()
  for (let i = pages.length - 1; i >= 0; i--) {
    const p = pages[i] as WechatMiniprogram.Page.Instance<
      WechatMiniprogram.IAnyObject,
      WechatMiniprogram.IAnyObject
    >
    if (p && typeof p.getTabBar === 'function') {
      const bar = p.getTabBar() as WechatMiniprogram.Component.TrivialInstance | undefined
      if (bar && typeof bar.setData === 'function') {
        bar.setData({ skinDiaryTabUnlocked: true })
      }
      break
    }
  }
}

export type TabBarRouteKey = 'chat' | 'profile' | 'wiki'

/** Tab 页 onShow 调用：同步解锁态与选中下标（profile 在双 Tab 时为 1，三 Tab 时为 2） */
export function syncCustomTabBarForPage(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  route: TabBarRouteKey,
): void {
  if (typeof page.getTabBar !== 'function') return
  const bar = page.getTabBar() as WechatMiniprogram.Component.TrivialInstance | undefined
  if (!bar || typeof bar.setData !== 'function') return
  const unlocked = isSkinDiaryTabBarUnlocked()
  let selected = 0
  if (route === 'chat') selected = 0
  else if (route === 'profile') selected = unlocked ? 2 : 1
  else if (route === 'wiki') selected = 0
  bar.setData({ skinDiaryTabUnlocked: unlocked, selected })
}
