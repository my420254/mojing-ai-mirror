import { FIGMA_ONBOARD_GENIE } from '../../constants/figma-assets'

Page({
  data: {
    statusBarHeight: 0,
    fairyAvatar: FIGMA_ONBOARD_GENIE,
  },

  onLoad() {
    const sys = wx.getSystemInfoSync()
    this.setData({ statusBarHeight: sys.statusBarHeight || 44 })
  },

  /** 「立即开始」→ 手机号登录激活页 */
  onStart() {
    wx.navigateTo({ url: '/pages/activate/index' })
  },
})
