/**
 * 护肤柜 · 拍照识别 — 快门与 `pages/camera/index` 一致：`/assets/icons/camera-shutter.png` + cover-image
 * 拍/选图后跳转魔镜精灵（chat-detail type=genie）并自动以图片发送。
 */
import { SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY } from '../../../api/skincare-cabinet'
import { getAccessToken } from '../../../utils/request'

Page({
  data: {
    statusBarHeight: 0,
    safeAreaBottom: 0,
    flashOn: false,
    cameraFlash: 'off' as 'auto' | 'on' | 'off' | 'torch',
  },

  onLoad() {
    const win = wx.getSystemInfoSync()
    const sb = win.statusBarHeight || 0
    const safe = win.safeArea
    const safeBottom =
      safe && win.screenHeight ? Math.max(0, Math.round(win.screenHeight - safe.bottom)) : 0
    this.setData({
      statusBarHeight: sb,
      safeAreaBottom: Math.max(safeBottom, 16),
    })
  },

  onClose() {
    wx.navigateBack({
      fail: () => {
        wx.switchTab({ url: '/pages/skincare-cabinet/index' })
      },
    })
  },

  onCameraError() {
    wx.showModal({
      title: '无法使用相机',
      content: '请在设置中允许小程序使用摄像头，以便拍摄产品。',
      showCancel: false,
    })
  },

  onShutterIconError(e: WechatMiniprogram.CoverImageError) {
    console.error('[skincare-recognize] shutter cover-image 加载失败', e?.detail)
  },

  toggleFlash() {
    const flashOn = !this.data.flashOn
    this.setData({
      flashOn,
      cameraFlash: flashOn ? 'torch' : 'off',
    })
  },

  /** 写入待发送路径并进入魔镜精灵会话（由 chat-detail 消费并发图） */
  goToGenieWithImage(tempFilePath: string) {
    if (!tempFilePath) return
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再识别产品', icon: 'none' })
      return
    }
    try {
      wx.setStorageSync(SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY, tempFilePath)
    } catch (e) {
      console.error('[skincare-recognize] setStorageSync', e)
      wx.showToast({ title: '暂存失败，请重试', icon: 'none' })
      return
    }
    wx.redirectTo({
      url: '/pages/chat-detail/index?type=genie',
      fail: (err) => {
        console.error('[skincare-recognize] redirectTo chat-detail', err)
        try {
          wx.removeStorageSync(SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY)
        } catch {
          /* ignore */
        }
        wx.showToast({ title: '无法打开魔镜精灵', icon: 'none' })
      },
    })
  },

  onCapture() {
    const ctx = wx.createCameraContext()
    ctx.takePhoto({
      quality: 'normal',
      success: (res) => {
        const path = res.tempImagePath
        if (path) this.goToGenieWithImage(path)
      },
      fail: (res) => {
        const em = (res && res.errMsg) || ''
        let title = '拍摄未成功，请重试'
        if (/auth|deny|permission|授权|authorize/i.test(em)) {
          title = '未获得相机权限，请在设置中开启后重试'
        }
        wx.showToast({ title, icon: 'none', duration: 2800 })
      },
    })
  },

  onAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      sizeType: ['compressed'],
      success: (r) => {
        const path = r.tempFiles[0]?.tempFilePath
        if (path) this.goToGenieWithImage(path)
        else wx.showToast({ title: '未选择图片', icon: 'none' })
      },
      fail: (err) => {
        const msg = String(err?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        wx.showToast({ title: '无法打开相册', icon: 'none' })
      },
    })
  },
})
