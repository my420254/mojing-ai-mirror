import authApi from '../../api/auth'

Page({
  goAgreement() {
    wx.navigateTo({ url: '/pages/legal/index?type=agreement' })
  },

  goPrivacy() {
    wx.navigateTo({ url: '/pages/legal/index?type=privacy' })
  },

  async handleGetPhoneNumber(e: WechatMiniprogram.CustomEvent) {
    const detail = e.detail as {
      errMsg?: string
      code?: string
      errno?: number
    }
    console.log('获取手机号返回详情：', detail)

    const errMsg = detail.errMsg || ''
    if (errMsg && !errMsg.includes('ok')) {
      const denied =
        errMsg.includes('deny') || errMsg.includes('cancel') || errMsg.includes('拒绝')
      wx.showToast({
        title: denied ? '需要允许授权才能激活哦' : `获取手机号失败：${errMsg}`,
        icon: 'none',
      })
      return
    }

    if (!detail.code) {
      wx.showToast({
        title: '未拿到手机号凭证，请用真机预览重试（开发者工具能力有限）',
        icon: 'none',
      })
      return
    }

    const phoneCode = detail.code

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
        // token 已在 request 成功回调里经 setToken 写入 Storage
        wx.showToast({ title: '激活成功', icon: 'success' })
        setTimeout(() => {
          wx.redirectTo({ url: '/pages/provisioning-choice/index' })
        }, 1600)
      } else {
        const msg = res.msg || '激活失败，请稍后重试'
        const phoneCfgHint = /手机号/.test(msg) && /失败|错误/.test(msg)
        if (phoneCfgHint) {
          wx.showModal({
            title: '激活失败',
            content: `${msg}\n\n若刚更换小程序 AppID：请在服务端/管理后台将微信小程序的 AppId、AppSecret 更新为新小程序后再试。`,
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
        title: '激活失败',
        content,
        showCancel: false,
        confirmText: '知道了',
      })
    } finally {
      wx.hideLoading()
    }
  },
})
