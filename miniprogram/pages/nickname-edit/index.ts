function computeNavLayout(): {
  navBarInnerHeight: number
  saveBtnOffsetRight: number
} {
  try {
    const win = wx.getSystemInfoSync()
    const menu = wx.getMenuButtonBoundingClientRect()
    const topGap = menu.top - win.statusBarHeight
    const navBarInnerHeight = topGap * 2 + menu.height
    const saveBtnOffsetRight = win.windowWidth - menu.left + 8
    return { navBarInnerHeight, saveBtnOffsetRight }
  } catch {
    return { navBarInnerHeight: 44, saveBtnOffsetRight: 16 }
  }
}

Page({
  data: {
    statusBarHeight: 0,
    navBarInnerHeight: 44,
    saveBtnOffsetRight: 16,
    nickname: '冒泡的鱼儿',
  },

  onLoad() {
    const win = wx.getSystemInfoSync()
    const { navBarInnerHeight, saveBtnOffsetRight } = computeNavLayout()
    this.setData({
      statusBarHeight: win.statusBarHeight,
      navBarInnerHeight,
      saveBtnOffsetRight,
    })
  },

  goBack() {
    wx.navigateBack()
  },

  onInput(e: WechatMiniprogram.Input) {
    this.setData({ nickname: e.detail.value })
  },

  onSave() {
    if (!this.data.nickname.trim()) {
      wx.showToast({ title: '昵称不能为空', icon: 'none' })
      return
    }
    wx.showToast({ title: '保存成功', icon: 'success' })
    setTimeout(() => wx.navigateBack(), 1000)
  },
})
