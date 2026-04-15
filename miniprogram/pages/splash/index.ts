Page({
  /**
   * 兼容旧链接：`?step=activate` / `?from=profile` 已迁至 `pages/activate/index`
   */
  onLoad(options: Record<string, string | undefined>) {
    if (options.step === 'activate' || options.from === 'profile') {
      const parts: string[] = []
      if (options.from) parts.push(`from=${encodeURIComponent(options.from)}`)
      if (options.step) parts.push(`step=${encodeURIComponent(options.step)}`)
      wx.redirectTo({
        url: `/pages/activate/index${parts.length ? '?' + parts.join('&') : ''}`,
      })
    }
  },

  /** 首屏「轻触进入」→ 欢迎引导页（再由「立即开始」进入登录） */
  onTapActivateIntro() {
    wx.navigateTo({ url: '/pages/onboard/index' })
  },
})
