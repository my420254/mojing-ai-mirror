Page({
  /** 否：进入扫一扫配网 */
  onContinueProvisioning() {
    wx.redirectTo({ url: '/pages/scan/index' })
  },

  /** 是：进主对话页（Tab） */
  onSkipProvisioning() {
    wx.switchTab({ url: '/pages/chat/index' })
  },
})
