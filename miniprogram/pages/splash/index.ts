import { getAccessToken } from '../../utils/request'
import { getBindStatusForEntry } from '../../utils/device-binding'

Page({
  async _routeAfterLoginCheck() {
    const bindStatus = await getBindStatusForEntry()
    if (bindStatus === 'unbound') {
      wx.redirectTo({ url: '/pages/provisioning-choice/index' })
      return
    }
    wx.switchTab({ url: '/pages/chat/index' })
  },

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
      return
    }
  },

  /**
   * 「轻触进入」
   * - 已登录：根据是否已绑定设备分流（已绑定→chat，未绑定→绑定引导）
   * - 未登录：欢迎引导 / 开启肌肤之旅（onboard）
   */
  onTapActivateIntro() {
    if (getAccessToken()) {
      void this._routeAfterLoginCheck()
      return
    }
    wx.navigateTo({ url: '/pages/onboard/index' })
  },
})
