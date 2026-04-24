import { ONBOARD_HERO_COMPOSITE } from '../../constants/figma-assets'
import { TAB_BAR_PROFILE_ICON } from '../../constants/ui-assets'
import { getBindStatusForEntry } from '../../utils/device-binding'
import { getAccessToken } from '../../utils/request'
import { weixinMiniAppLoginWithPhoneCode } from '../../utils/weixin-mini-login'

Page({
  data: {
    statusBarHeight: 0,
    /** 底部弹层高度 = 视窗一半（px）；不用 vh，部分基础库对 vh 支持差导致高度不对 */
    loginPanelHeightPx: 0,
    heroComposite: ONBOARD_HERO_COMPOSITE,
    profileTabIcon: TAB_BAR_PROFILE_ICON,
    showLoginSheet: false,
    isAgreed: false,
    /** 从精灵服务页未登录入口进入：登录成功后返回上一页 */
    entryFromChat: false,
    /** 从 profile 未登录入口进入：登录成功后返回上一页 */
    entryFromProfile: false,
  },

  onLoad(options: Record<string, string | undefined>) {
    this._syncLoginPanelHeight()
    const fromChat = options.from === 'chat'
    const fromProfile = options.from === 'profile'
    const forceShowLoginSheet = options.showLoginSheet === '1'
    this.setData({
      entryFromChat: fromChat,
      entryFromProfile: fromProfile,
      showLoginSheet: forceShowLoginSheet,
    })
  },

  onShow() {
    this._syncLoginPanelHeight()
  },

  _syncLoginPanelHeight() {
    const sys = wx.getSystemInfoSync()
    const winH = sys.windowHeight || 667
    this.setData({
      statusBarHeight: sys.statusBarHeight || 44,
      loginPanelHeightPx: Math.round(winH / 2),
    })
  },

  /**
   * 未登录：弹登录层；已登录：已绑定进对话，未绑定进绑定引导
   */
  onAddDevice() {
    if (getAccessToken()) {
      void this._afterOnboardLoginNavigate()
      return
    }
    this.setData({ showLoginSheet: true })
  },

  async _afterOnboardLoginNavigate() {
    if (this.data.entryFromChat || this.data.entryFromProfile) {
      wx.navigateBack()
      return
    }
    const bindStatus = await getBindStatusForEntry()
    if (bindStatus === 'unbound') {
      wx.redirectTo({ url: '/pages/provisioning-choice/index' })
      return
    }
    wx.switchTab({ url: '/pages/chat/index' })
  },

  onLoginSheetMaskTap() {
    this.setData({ showLoginSheet: false })
  },

  preventLoginSheetScroll() {},

  noop() {},

  onToggleLoginAgreed() {
    this.setData({ isAgreed: !this.data.isAgreed })
  },

  onWeChatPhoneLoginTap() {
    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
    }
  },

  async handleGetPhoneNumber(e: WechatMiniprogram.CustomEvent) {
    const detail = e.detail as {
      errMsg?: string
      code?: string
    }

    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
      return
    }

    const errMsg = detail.errMsg || ''
    if (errMsg && !errMsg.includes('ok')) {
      const denied =
        errMsg.includes('deny') || errMsg.includes('cancel') || errMsg.includes('拒绝')
      wx.showToast({
        title: denied ? '需要授权手机号才能完成登录' : `获取手机号失败：${errMsg}`,
        icon: 'none',
      })
      return
    }

    const phoneCode = detail.code
    if (!phoneCode) {
      wx.showToast({
        title: '未拿到手机号凭证，请用真机预览重试',
        icon: 'none',
      })
      return
    }

    wx.showLoading({ title: '登录中', mask: true })

    try {
      const result = await weixinMiniAppLoginWithPhoneCode(phoneCode)

      if (result.ok) {
        wx.showToast({ title: '登录成功', icon: 'success' })
        this.setData({ showLoginSheet: false, isAgreed: false })
        setTimeout(() => {
          void this._afterOnboardLoginNavigate()
        }, 600)
      } else {
        const msg = result.msg || '登录失败，请稍后重试'
        if (result.phoneCfgHint) {
          wx.showModal({
            title: '登录失败',
            content: `${msg}\n\n若刚更换小程序 AppID：请在服务端将微信小程序的 AppId、AppSecret 与当前小程序一致后再试。`,
            showCancel: false,
            confirmText: '知道了',
          })
        } else {
          wx.showToast({ title: msg, icon: 'none' })
        }
      }
    } catch {
      wx.showToast({ title: '登录失败，请稍后重试', icon: 'none' })
    } finally {
      wx.hideLoading()
    }
  },

  goPhoneLoginFromSheet() {
    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
      return
    }
    this.setData({ showLoginSheet: false })
    wx.navigateTo({
      url: this.data.entryFromChat
        ? '/pages/phone-login/index?from=chat'
        : this.data.entryFromProfile
          ? '/pages/phone-login/index?from=profile'
          : '/pages/phone-login/index?from=onboard',
    })
  },

  goLoginAgreement() {
    wx.navigateTo({ url: '/pages/legal/index?type=agreement' })
  },

  goLoginPrivacy() {
    wx.navigateTo({ url: '/pages/legal/index?type=privacy' })
  },

  onDockChat() {
    wx.switchTab({ url: '/pages/chat/index' })
  },

  onDockProfile() {
    wx.switchTab({ url: '/pages/profile/index' })
  },
})
