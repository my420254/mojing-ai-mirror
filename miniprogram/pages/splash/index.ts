import { getAccessToken } from '../../utils/request'

Page({
  /**
   * 兼容旧链接：`?step=activate` / `?from=profile` 已迁至 `pages/activate/index`
   */
  onLoad(options: Record<string, string | undefined>) {
    if (options.step === 'activate' || options.from === 'profile') {
      const parts: string[] = []
      if (options.from) parts.push(`from=${encodeURIComponent(options.from)}`)
      if (options.step) parts.push(`step=${encodeURIComponent(options.step)}`)
      wx.redirectTo({
        url: `/pages/activate/index${parts.length ? '?' + parts.join('&') : ''}`,
      })
    }
  },

  /**
   * 「轻触进入」
   * - 已登录：进入 Tab「对话」主列表（chat）
   * - 未登录：欢迎引导 / 开启肌肤之旅（onboard）
   */
  onTapActivateIntro() {
    if (getAccessToken()) {
      wx.switchTab({ url: '/pages/chat/index' })
      return
    }
    wx.navigateTo({ url: '/pages/onboard/index' })
  },
})
