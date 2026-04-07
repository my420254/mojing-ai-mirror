import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'

/** 与 chat / chat-detail 一致（Figma MCP 图，不入包） */
const PROFILE_FAIRY_SRC = FIGMA_FAIRY_AVATAR
/** Figma 368:4481 设备管理 / 消息通知 / 设置 行图标（本地 SVG） */
const PROFILE_DEVICE_ICON_SRC = '/assets/images/profile_menu_device.svg'
const PROFILE_NOTIFY_ICON_SRC = '/assets/images/profile_menu_notify.svg'
const PROFILE_SETTINGS_ICON_SRC = '/assets/images/profile_menu_settings.svg'
const PROFILE_CHEVRON_SRC = '/assets/images/profile_menu_chevron.svg'
/** 未登录占位头像（设计稿 PNG） */
const PROFILE_GUEST_AVATAR_SRC = '/assets/images/profile_guest_avatar.png'

Page({
  data: {
    statusBarHeight: 0,
    /** 无 token 时展示未登录态（Figma 870:15299），有 token 展示精灵档案 */
    isLoggedIn: false,
    guestAvatarSrc: PROFILE_GUEST_AVATAR_SRC,
    notifyOn: true,
    fairyAvatarSrc: PROFILE_FAIRY_SRC,
    deviceImageSrc: PROFILE_DEVICE_ICON_SRC,
    notifyImageSrc: PROFILE_NOTIFY_ICON_SRC,
    settingsImageSrc: PROFILE_SETTINGS_ICON_SRC,
    chevronSrc: PROFILE_CHEVRON_SRC,
  },
  onLoad() {
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight })
  },
  onShow() {
    const token = wx.getStorageSync('token')
    this.setData({ isLoggedIn: !!token })
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 2 })
    }
  },
  /** 微信激活 / 手机号激活（Figma 870:15108，独立页 pages/activate） */
  goLogin() {
    wx.navigateTo({ url: '/pages/activate/index?from=profile' })
  },
  goProfile() { wx.navigateTo({ url: '/pages/profile-edit/index' }) },
  goDevice() {
    wx.navigateTo({ url: '/pages/device-manage/index' })
  },
  toggleNotify(e: WechatMiniprogram.SwitchChange) {
    this.setData({ notifyOn: e.detail.value })
  },
  goSettings() {
    wx.navigateTo({ url: '/pages/settings/index' })
  },
  onLogout() {
    wx.showModal({
      title: '确认退出',
      content: '确定要退出登录吗？',
      confirmText: '退出',
      confirmColor: '#EA8094',
      success(res) {
        if (res.confirm) {
          wx.clearStorageSync()
          wx.reLaunch({ url: '/pages/profile/index' })
        }
      }
    })
  },
})
