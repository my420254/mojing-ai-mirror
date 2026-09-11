import { syncMessageNotifyEnabled } from '../../api/notify'
import { getMemberUserInfo } from '../../api/member-user'
import { FIGMA_FAIRY_AVATAR, FLOW_FAILURE_GENIE_ILLUSTRATION } from '../../constants/figma-assets'
import { getStoredUserAvatarUrl, getStoredUserDisplayName, mergeStoredUserProfile } from '../../utils/user-info'
import { getAccessToken } from '../../utils/request'
import { syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { promptAccountCancellationIfNeeded } from '../../utils/account-cancel-guard'
import { trackPageAction } from '../../utils/behavior-tracker'
import { clearAuthSessionStorage, reLaunchToSplashAfterLogout } from '../../utils/session-cleanup'
import {
  CUSTOMER_SERVICE_PHONE_DIAL,
  CUSTOMER_SERVICE_PHONE_DISPLAY,
  digitsForPhoneCall,
} from '../../utils/customer-service'
import {
  CHAT_NAV_SPARKLE_LEFT_8709824,
  CHAT_NAV_SPARKLE_RIGHT_8709824,
} from '../../constants/ui-assets'

/** 订阅消息模板 ID（微信公众平台 → 功能 → 订阅消息，与 wx.requestSubscribeMessage 的 tmplIds 一致） */
const TEMPLATE_ID = 'p-DK-Rkiyh6cXOWBmBCPC7BYQvJANYhmRgkpFf4Zxcw'

/** 与 chat / chat-detail 一致（Figma MCP 图，不入包） */
const PROFILE_FAIRY_SRC = FIGMA_FAIRY_AVATAR
/** Figma 368:4481 设备管理 / 消息通知 / 设置 行图标（本地 SVG） */
const PROFILE_DEVICE_ICON_SRC = '/assets/images/profile_menu_device.svg'
const PROFILE_NOTIFY_ICON_SRC = '/assets/images/profile_menu_notify.svg'
const PROFILE_SETTINGS_ICON_SRC = '/assets/images/profile_menu_settings.svg'
const PROFILE_CONTACT_ICON_SRC = '/assets/images/profile_menu_contact.svg'
const PROFILE_CHEVRON_SRC = '/assets/images/profile_menu_chevron.svg'
/** 未登录占位头像（设计稿 PNG） */
const PROFILE_GUEST_AVATAR_SRC = '/assets/images/profile_guest_avatar.png'

/** 与后端约定：仅明确为「开」时为 true；null/undefined/其它一律关（默认关） */
function parseSubscribeMessageNotifyOn(v: unknown): boolean {
  if (v === true) return true
  if (v === false) return false
  if (typeof v === 'number' && v === 1) return true
  if (typeof v === 'number' && v === 0) return false
  if (typeof v === 'string') {
    const s = v.trim().toLowerCase()
    if (s === '1' || s === 'true') return true
    if (s === '0' || s === 'false' || s === '') return false
  }
  return false
}

Page({
  data: {
    statusBarHeight: 0,
    /** 无 token 时展示未登录态（Figma 870:15299），有 token 展示精灵档案 */
    isLoggedIn: false,
    guestAvatarSrc: PROFILE_GUEST_AVATAR_SRC,
    /** 与后端一致前默认为关；TODO: onShow 中请求用户信息拉取服务端开关 */
    notifyOn: false,
    /** 防止重复点击；异步流程中禁用 switch */
    notifySwitchBusy: false,
    fairyAvatarSrc: PROFILE_FAIRY_SRC,
    profileUserName: '魔镜用户',
    profileUserSub: '个人资料与设备管理',
    deviceImageSrc: PROFILE_DEVICE_ICON_SRC,
    notifyImageSrc: PROFILE_NOTIFY_ICON_SRC,
    settingsImageSrc: PROFILE_SETTINGS_ICON_SRC,
    contactImageSrc: PROFILE_CONTACT_ICON_SRC,
    chevronSrc: PROFILE_CHEVRON_SRC,
    /** 联系客服弹窗 */
    showContactModal: false,
    contactPhoneDisplay: '',
    contactPhoneDial: '',
    /** 退出登录确认弹窗 */
    showLogoutModal: false,
    /** 半屏登录弹窗 */
    showLoginSheet: false,
    /** 退出确认弹窗插画：Figma 1613:1961，与流程失败页同源包内图 */
    logoutModalGenieSrc: FLOW_FAILURE_GENIE_ILLUSTRATION,
    /** 标题两侧金星：Figma 1613:1972 GoldSparkleIcon，与聊天导航同款包内 SVG */
    logoutModalSparkleLeft: CHAT_NAV_SPARKLE_LEFT_8709824,
    logoutModalSparkleRight: CHAT_NAV_SPARKLE_RIGHT_8709824,
  },
  onLoad() {
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight })
  },
  onShow() {
    const token = wx.getStorageSync('token')
    const loggedIn = !!token
    const displayName = getStoredUserDisplayName()
    const cachedAvatar = getStoredUserAvatarUrl()
    this.setData({
      isLoggedIn: loggedIn,
      fairyAvatarSrc: loggedIn && cachedAvatar ? cachedAvatar : PROFILE_FAIRY_SRC,
      profileUserName: displayName || '魔镜用户',
      profileUserSub: '个人资料与设备管理',
    })
    syncCustomTabBarForPage(this, 'profile')
    if (!this.data.showLoginSheet) {
      const tb = this.getTabBar()
      if (tb) tb.setData({ hidden: false })
    }
    if (loggedIn && getAccessToken()) {
      void this.refreshMemberBriefFromServer()
    }
  },

  /** 登录态下轻量拉取会员信息，同步头像/昵称到 Tab 展示与本地缓存 */
  async refreshMemberBriefFromServer() {
    try {
      const res = await getMemberUserInfo()
      if (res.code !== 0 || !res.data) return
      const d = res.data
      promptAccountCancellationIfNeeded(d)
      const nick = (d.nickname || '').trim()
      const av = (d.avatar || '').trim()
      mergeStoredUserProfile({
        nickname: nick || undefined,
        avatar: /^https?:\/\//i.test(av) ? av : undefined,
      })
      const displayName = nick || getStoredUserDisplayName() || '魔镜用户'
      const avatarUrl = /^https?:\/\//i.test(av) ? av : getStoredUserAvatarUrl()
      const notifyPatch = { notifyOn: parseSubscribeMessageNotifyOn(d.subscribeMessageNotify) }
      this.setData({
        profileUserName: displayName,
        fairyAvatarSrc: avatarUrl || PROFILE_FAIRY_SRC,
        ...notifyPatch,
      })
    } catch {
      /* ignore */
    }
  },
  /** 精灵服务未登录入口：在当前页拉起半屏登录弹窗 */
  goLogin() {
    this.setData({ showLoginSheet: true })
    // 隐藏底部 tabBar，避免盖在半屏弹窗之上
    const tb = this.getTabBar()
    if (tb) tb.setData({ hidden: true })
  },

  onLoginSheetMaskTap() {
    this.setData({ showLoginSheet: false })
    const tb = this.getTabBar()
    if (tb) tb.setData({ hidden: false })
  },

  onLoginSheetSuccess() {
    this.setData({ showLoginSheet: false })
    const tb = this.getTabBar()
    if (tb) tb.setData({ hidden: false })
    // 刷新登录态
    const token = wx.getStorageSync('token')
    if (token) {
      this.setData({ isLoggedIn: true })
      void this.refreshMemberBriefFromServer()
    }
  },

  goPhoneLoginFromSheet() {
    this.setData({ showLoginSheet: false })
    const tb = this.getTabBar()
    if (tb) tb.setData({ hidden: false })
    wx.navigateTo({ url: '/pages/phone-login/index?from=profile' })
  },

  goLoginAgreement() {
    wx.navigateTo({ url: '/pages/legal/index?type=agreement' })
  },

  goLoginPrivacy() {
    wx.navigateTo({ url: '/pages/legal/index?type=privacy' })
  },
  goProfile() { wx.navigateTo({ url: '/pages/profile-edit/index' }) },
  goDevice() {
    wx.navigateTo({ url: '/pages/device-manage/index' })
  },
  toggleNotify(e: WechatMiniprogram.SwitchChange) {
    const nextOn = e.detail.value
    const prevOn = this.data.notifyOn

    if (nextOn === prevOn) {
      return
    }

    if (!this.data.isLoggedIn) {
      this.setData({ notifyOn: false })
      wx.showToast({ title: '请先登录', icon: 'none' })
      return
    }

    if (nextOn) {
      this.openNotifyAfterSubscribe()
    } else {
      this.closeNotifyAfterApi()
    }
  },

  /** 关 -> 开：先保持关闭态，订阅授权成功后再调后端，最后亮灯 */
  openNotifyAfterSubscribe() {
    this.setData({ notifyOn: false, notifySwitchBusy: true })

    const tmplIds = TEMPLATE_ID ? [TEMPLATE_ID] : []
    if (!tmplIds.length) {
      this.setData({ notifySwitchBusy: false })
      wx.showToast({
        title: '未配置订阅模板',
        icon: 'none',
      })
      return
    }

    wx.requestSubscribeMessage({
      tmplIds,
      success: (res) => {
        const status = (res as Record<string, string>)[TEMPLATE_ID]
        const accepted = status === 'accept'

        if (!accepted) {
          this.setData({ notifyOn: false, notifySwitchBusy: false })
          wx.showToast({ title: '已取消授权', icon: 'none' })
          return
        }

        void this.persistNotifyOnAfterSubscribeAccepted()
      },
      fail: () => {
        this.setData({ notifyOn: false, notifySwitchBusy: false })
        wx.showToast({ title: '已取消授权', icon: 'none' })
      },
    })
  },

  async persistNotifyOnAfterSubscribeAccepted() {
    try {
      const body = await syncMessageNotifyEnabled(true)
      if (body.code === 0) {
        this.setData({ notifyOn: true, notifySwitchBusy: false })
        trackPageAction(this, 'profile.notification_change', { value: true })
        return
      }
      this.setData({ notifyOn: false, notifySwitchBusy: false })
      wx.showToast({ title: body.msg || '开启失败', icon: 'none' })
    } catch {
      this.setData({ notifyOn: false, notifySwitchBusy: false })
      wx.showToast({ title: '开启失败', icon: 'none' })
    }
  },

  /** 开 -> 关：不调微信授权，仅后端；失败则回滚为开启 */
  async closeNotifyAfterApi() {
    this.setData({ notifyOn: true, notifySwitchBusy: true })

    try {
      const body = await syncMessageNotifyEnabled(false)
      if (body.code === 0) {
        this.setData({ notifyOn: false, notifySwitchBusy: false })
        trackPageAction(this, 'profile.notification_change', { value: false })
        return
      }
      this.setData({ notifyOn: true, notifySwitchBusy: false })
      wx.showToast({ title: '关闭失败', icon: 'none' })
    } catch {
      this.setData({ notifyOn: true, notifySwitchBusy: false })
      wx.showToast({ title: '关闭失败', icon: 'none' })
    }
  },
  goSettings() {
    wx.navigateTo({ url: '/package-profile/pages/settings/index' })
  },

  /** Figma 1613:1765 — 联系客服：弹窗展示虚拟号，用户确认后拨打 */
  goContactService() {
    const display = (CUSTOMER_SERVICE_PHONE_DISPLAY || '').trim()
    if (!display) {
      wx.showToast({ title: '客服号码未配置', icon: 'none' })
      return
    }
    const num = digitsForPhoneCall(display, CUSTOMER_SERVICE_PHONE_DIAL)
    if (!num) {
      wx.showToast({ title: '客服号码格式无效', icon: 'none' })
      return
    }
    this.setData({
      showContactModal: true,
      contactPhoneDisplay: display,
      contactPhoneDial: num,
    })
  },

  preventContactModalScroll() {
    /* 遮罩层阻止底层页面滚动 */
  },

  onContactModalMaskTap() {
    this.setData({ showContactModal: false })
  },

  onContactModalCancel() {
    this.setData({ showContactModal: false })
  },

  onContactModalCall() {
    const num = (this.data.contactPhoneDial || '').replace(/\D/g, '')
    if (!num) {
      this.setData({ showContactModal: false })
      return
    }
    wx.makePhoneCall({
      phoneNumber: num,
      complete: () => {
        this.setData({ showContactModal: false })
      },
      fail: () => {
        wx.showToast({ title: '无法拨打电话', icon: 'none' })
      },
    })
  },
  onLogout() {
    this.setData({ showLogoutModal: true })
  },

  preventLogoutModalScroll() {
    /* 遮罩层阻止底层页面滚动 */
  },

  onLogoutModalMaskTap() {
    this.setData({ showLogoutModal: false })
  },

  onLogoutModalCancel() {
    this.setData({ showLogoutModal: false })
  },

  onLogoutModalConfirm() {
    this.setData({ showLogoutModal: false })
    clearAuthSessionStorage()
    wx.clearStorageSync()
    reLaunchToSplashAfterLogout()
  },
})
