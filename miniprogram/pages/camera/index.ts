Page({
  data: {
    statusBarHeight: 0,
    safeAreaBottom: 0,
    headerPaddingTop: 100,
    flash: 'auto' as 'auto' | 'on' | 'off',
    /** Figma 360:3044 相册唤醒中弹窗 */
    showAlbumModal: false,
  },

  onLoad() {
    const win = wx.getSystemInfoSync()
    const sb = win.statusBarHeight || 0
    const safe = win.safeArea
    const safeBottom = safe && win.screenHeight ? win.screenHeight - safe.bottom : 0
    this.setData({
      statusBarHeight: sb,
      safeAreaBottom: Math.max(safeBottom, 0),
      headerPaddingTop: sb + 56,
    })
  },

  onClose() {
    wx.navigateBack()
  },

  onCloseIconError(e: WechatMiniprogram.CoverImageError) {
    console.error('[camera] 关闭 cover-image 加载失败', e?.detail)
  },

  onAlbumIconError(e: WechatMiniprogram.CoverImageError) {
    console.error('[camera] 相册 cover-image 加载失败', e?.detail)
  },

  onShutterIconError(e: WechatMiniprogram.CoverImageError) {
    console.error('[camera] 快门 cover-image 加载失败', e?.detail)
  },

  onCapture() {
    const ctx = wx.createCameraContext()
    ctx.takePhoto({
      /** 适当降低体积，减轻 /chat/image/upload 压力 */
      quality: 'normal',
      success: (res) => {
        const path = res.tempImagePath
        const ec = this.getOpenerEventChannel?.()
        if (ec && path) {
          ec.emit('cameraCapture', { tempImagePath: path })
        }
        wx.navigateBack()
      },
      fail: () => {
        wx.showToast({ title: '拍照失败', icon: 'none' })
      },
    })
  },

  openAlbumPermissionModal() {
    this.setData({ showAlbumModal: true })
  },

  onAlbumModalSkip() {
    this.setData({ showAlbumModal: false })
  },

  onAlbumModalCatch() {},

  onAlbumModalGrant() {
    this.setData({ showAlbumModal: false })
    this.pickFromAlbumAndReturn()
  },

  /** 同意唤醒后：选择相册图片并沿用原有回传逻辑 */
  pickFromAlbumAndReturn() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      sizeType: ['compressed'],
      success: (r) => {
        const path = r.tempFiles[0]?.tempFilePath
        const ec = this.getOpenerEventChannel?.()
        if (ec && path) {
          ec.emit('cameraCapture', { tempImagePath: path })
        }
        wx.navigateBack()
      },
    })
  },

  toggleFlash() {
    const order: Array<'auto' | 'on' | 'off'> = ['auto', 'on', 'off']
    const idx = order.indexOf(this.data.flash)
    const next = order[(idx + 1) % 3]
    const toast: Record<'auto' | 'on' | 'off', string> = {
      auto: '闪光灯：自动',
      on: '闪光灯：开',
      off: '闪光灯：关',
    }
    this.setData({ flash: next })
    wx.showToast({ title: toast[next], icon: 'none', duration: 900 })
  },

  onFlashIconError(e: WechatMiniprogram.CoverImageError) {
    console.error('[camera] 闪光灯 cover-image 加载失败', e?.detail)
  },
})
