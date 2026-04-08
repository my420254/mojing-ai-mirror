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

  /** 首屏「激活魔镜」→ 配网选择页（非登录页） */
  onTapActivateIntro() {
    wx.redirectTo({ url: '/pages/provisioning-choice/index' })
  },
})
