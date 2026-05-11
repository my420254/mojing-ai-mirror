import { ONBOARD_HERO_COMPOSITE } from '../../constants/figma-assets'

Page({
  data: {
    statusBarHeight: 0,
    heroComposite: ONBOARD_HERO_COMPOSITE,
  },

  onLoad() {
    const sys = wx.getSystemInfoSync()
    this.setData({ statusBarHeight: sys.statusBarHeight || 44 })
  },

  /** 开始连接设备 → 扫一扫配网 */
  onContinueProvisioning() {
    wx.redirectTo({ url: '/package-scan/pages/scan/index' })
  },

  /** 稍后再说 → 主对话 Tab */
  onSkipProvisioning() {
    wx.switchTab({ url: '/pages/chat/index' })
  },
})
