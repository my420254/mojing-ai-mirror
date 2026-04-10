import authApi from '../../api/auth'

/** 与后端 SmsSceneEnum.MEMBER_LOGIN 一致，用于发送登录短信 */
const SMS_SCENE_MEMBER_LOGIN = 1

Page({
  data: {
    statusBarHeight: 0,
    /** 深色激活页标题区：Figma 870:15275 距屏顶 211px，减去状态栏后与稿对齐 */
    heroMarginTop: 156,
    /** 从精灵服务未登录入口进入时，登录成功后返回 profile 而非配网页 */
    entryFromProfile: false,
    /** 从对话页「去登录」进入时，登录成功后 navigateBack 回对话 */
    entryFromChat: false,
    showActivateModal: false,
    phone: '',
    code: '',
    countdown: 0,
    /** 主界面协议勾选：一键登录 / 其他手机号登录前必须勾选 */
    isAgreed: false,
    phoneFocused: false,
    codeFocused: false,
  },

  _timer: null as number | null,

  onLoad(options: Record<string, string | undefined>) {
    const fromProfile = options.step === 'activate' || options.from === 'profile'
    const fromChat = options.from === 'chat'
    const statusBarHeight = wx.getSystemInfoSync().statusBarHeight || 20
    const heroMarginTop = Math.max(40, Math.round(211 - statusBarHeight))
    this.setData({
      statusBarHeight,
      heroMarginTop,
      entryFromProfile: fromProfile && !fromChat,
      entryFromChat: fromChat,
    })
  },

  /** 退出：有上一页则返回，否则回对话首页 */
  onTapExit() {
    wx.navigateBack({
      delta: 1,
      fail: () => {
        wx.switchTab({ url: '/pages/chat/index' })
      },
    })
  },

  /** 未勾选协议时拦截原生手机号能力；勾选后由 open-type=getPhoneNumber 正常拉起授权 */
  onWeChatPhoneLoginTap() {
    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
    }
  },

  onToggleIsAgreed() {
    this.setData({ isAgreed: !this.data.isAgreed })
  },

  /** 登录成功后：从对话 / profile 来则返回；否则进配网（兼容旧入口） */
  _afterLoginSuccessNavigate() {
    if (this.data.entryFromChat || this.data.entryFromProfile) {
      wx.navigateBack()
    } else {
      wx.redirectTo({ url: '/pages/provisioning-choice/index' })
    }
  },

  onUnload() {
    if (this._timer) {
      clearInterval(this._timer)
      this._timer = null
    }
  },

  /**
   * 微信激活：`open-type="getPhoneNumber"` 回调。
   * - 客户端失败：看 `errMsg`（如用户拒绝、开发者工具限制）。
   * - 接口返回「获得手机号失败/获取手机号失败」：多为换 AppID 后后端仍用旧小程序 AppSecret，
   *   需在管理后台「社交客户端 / 微信小程序」配置与当前小程序一致的 AppId + AppSecret。
   */
  async handleGetPhoneNumber(e: WechatMiniprogram.CustomEvent) {
    const detail = e.detail as {
      errMsg?: string
      code?: string
      errno?: number
    }
    console.log('[activate] getPhoneNumber detail', detail)

    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
      return
    }

    const errMsg = detail.errMsg || ''
    if (errMsg && !errMsg.includes('ok')) {
      const denied =
        errMsg.includes('deny') || errMsg.includes('cancel') || errMsg.includes('拒绝')
      wx.showToast({
        title: denied ? '需要授权手机号才能完成激活' : `获取手机号失败：${errMsg}`,
        icon: 'none',
      })
      return
    }

    const phoneCode = detail.code
    if (!phoneCode) {
      wx.showToast({
        title: '未拿到手机号凭证，请用真机预览重试（开发者工具能力有限）',
        icon: 'none',
      })
      return
    }

    wx.showLoading({ title: '登录中', mask: true })

    try {
      const loginRes = await new Promise<WechatMiniprogram.LoginSuccessCallbackResult>(
        (resolve, reject) => {
          wx.login({
            success: (res) => resolve(res),
            fail: reject,
          })
        },
      )

      if (loginRes.errMsg !== 'login:ok' || !loginRes.code) {
        throw new Error('微信登录失败，请重试')
      }

      const res = await authApi.mojing.weixinMiniAppLogin(
        {
          phoneCode,
          loginCode: loginRes.code,
          state: 'default',
        },
        {
          showLoading: false,
          showError: false,
          showSuccess: false,
        },
      )

      if (res.code === 0 && res.data?.accessToken) {
        wx.showToast({ title: '激活成功', icon: 'success' })
        setTimeout(() => {
          this._afterLoginSuccessNavigate()
        }, 1600)
      } else {
        const msg = res.msg || '激活失败，请稍后重试'
        const phoneCfgHint = /手机号/.test(msg) && /失败|错误/.test(msg)
        if (phoneCfgHint) {
          wx.showModal({
            title: '激活失败',
            content: `${msg}\n\n若刚更换小程序 AppID：请在服务端/管理后台将微信小程序的 AppId、AppSecret 更新为新小程序，与当前开发者工具一致后再试。`,
            showCancel: false,
            confirmText: '知道了',
          })
        } else {
          wx.showToast({ title: msg, icon: 'none' })
        }
      }
    } catch (err: any) {
      const msg =
        typeof err?.msg === 'string'
          ? err.msg
          : typeof err?.message === 'string'
            ? err.message
            : typeof err?.errMsg === 'string'
              ? err.errMsg
              : '激活失败，请稍后重试'
      console.error('[activate] weixinMiniAppLogin 失败', err)
      const content = msg.length > 2000 ? `${msg.slice(0, 2000)}…` : msg
      wx.showModal({
        title: '微信激活失败',
        content,
        showCancel: false,
        confirmText: '知道了',
      })
    } finally {
      wx.hideLoading()
    }
  },

  onPhoneActivate() {
    if (!this.data.isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
      return
    }
    this.setData({ showActivateModal: true })
  },

  onCloseModal() {
    this.setData({
      showActivateModal: false,
      phone: '',
      code: '',
    })
  },

  onMaskTap() {
    this.onCloseModal()
  },

  stopPropagation() {
    // 阻止点击卡片时冒泡关闭弹窗
  },

  onPhoneInput(e: WechatMiniprogram.Input) {
    this.setData({ phone: e.detail.value })
  },

  onCodeInput(e: WechatMiniprogram.Input) {
    this.setData({ code: e.detail.value })
  },

  onPhoneFocus() {
    this.setData({ phoneFocused: true })
  },

  onPhoneBlur() {
    this.setData({ phoneFocused: false })
  },

  onCodeFocus() {
    this.setData({ codeFocused: true })
  },

  onCodeBlur() {
    this.setData({ codeFocused: false })
  },

  _startSmsCountdown() {
    this.setData({ countdown: 60 })
    if (this._timer) {
      clearInterval(this._timer)
      this._timer = null
    }
    this._timer = setInterval(() => {
      const c = this.data.countdown - 1
      if (c <= 0) {
        clearInterval(this._timer!)
        this._timer = null
        this.setData({ countdown: 0 })
      } else {
        this.setData({ countdown: c })
      }
    }, 1000) as unknown as number
  },

  async onSendCode() {
    const { phone, countdown } = this.data
    if (countdown > 0) return

    if (!phone || phone.length !== 11) {
      wx.showToast({ title: '请输入正确的手机号', icon: 'none' })
      return
    }

    try {
      const res = await authApi.member.sendSmsCode(phone, SMS_SCENE_MEMBER_LOGIN)
      if (res.code !== 0) {
        return
      }
      this._startSmsCountdown()
    } catch (e) {
      console.error('[activate] sendSmsCode', e)
    }
  },

  goAgreement() {
    wx.navigateTo({ url: '/pages/legal/index?type=agreement' })
  },

  goPrivacy() {
    wx.navigateTo({ url: '/pages/legal/index?type=privacy' })
  },

  /**
   * 手机号+验证码：走 `/mojing/auth/login-by-sms`，成功后 request 层写入真实 token。
   */
  async onActivate() {
    const { phone, code, isAgreed } = this.data

    if (!phone || phone.length !== 11) {
      wx.showToast({ title: '请输入正确的手机号', icon: 'none' })
      return
    }

    if (!code || code.length < 4) {
      wx.showToast({ title: '请输入验证码', icon: 'none' })
      return
    }

    if (!isAgreed) {
      wx.showToast({ title: '请先阅读并勾选协议', icon: 'none' })
      return
    }

    wx.showLoading({ title: '激活中...', mask: true })

    try {
      const res = await authApi.mojing.loginBySms(
        { mobile: phone, code },
        {
          showLoading: false,
          showSuccess: false,
          showError: false,
        },
      )

      if (res.code === 0 && res.data?.accessToken) {
        wx.showToast({ title: '激活成功', icon: 'success' })
        setTimeout(() => {
          this._afterLoginSuccessNavigate()
        }, 600)
      } else {
        wx.showToast({
          title: res.msg || '激活失败，请检查验证码',
          icon: 'none',
        })
      }
    } catch (e) {
      console.error('[activate] loginBySms', e)
      wx.showToast({ title: '登录失败，请稍后重试', icon: 'none' })
    } finally {
      wx.hideLoading()
    }
  },
})
