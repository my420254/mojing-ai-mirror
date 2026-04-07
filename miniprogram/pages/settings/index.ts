const SETTINGS_CHEVRON_SRC = '/assets/images/profile_menu_chevron.svg'

Page({
  data: {
    statusBarHeight: 0,
    showDeactivateModal: false,
    inCooldown: false,
    cooldownText: '71:59:58',
    chevronSrc: SETTINGS_CHEVRON_SRC,
  },
  noop() {},
  onLoad() {
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight })
  },
  goBack() { wx.navigateBack() },
  onDeactivate() { this.setData({ showDeactivateModal: true }) },
  cancelModal() { this.setData({ showDeactivateModal: false }) },
  confirmDeactivate() {
    this.setData({ showDeactivateModal: false, inCooldown: true })
    wx.showToast({ title: '已进入冷静期', icon: 'none' })
  },
  cancelDeactivate() {
    this.setData({ inCooldown: false })
    wx.showToast({ title: '已撤回注销', icon: 'success' })
  },
  goAgreement() { wx.navigateTo({ url: '/pages/legal/index?type=agreement' }) },
  goPrivacy() { wx.navigateTo({ url: '/pages/legal/index?type=privacy' }) },
})
