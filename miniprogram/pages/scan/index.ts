import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import { parseQrContent } from '../../utils/qr-parser'

const app = getApp<IAppOption>()

/** 防止 camera / 系统扫码 连续触发多次 */
let scanBusy = false
/** 为 true 表示已成功解析并即将进入 bind-mirror，onUnload 不清 global deviceInfo */
let scanLeavingAfterSuccessfulParse = false

Page({
  data: {
    statusBarHeight: 0,
    flashOn: false,
    /** cover-view 内展示用（闪光灯按钮） */
    flashLabel: '⚡',
    /** camera 组件 flash：关 / 常亮（扫码补光） */
    cameraFlash: 'off' as 'auto' | 'on' | 'off' | 'torch',
  },

  onLoad() {
    scanLeavingAfterSuccessfulParse = false
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight })
  },

  onUnload() {
    scanBusy = false
    if (!scanLeavingAfterSuccessfulParse) {
      clearBindFlowDraftState()
    }
    scanLeavingAfterSuccessfulParse = false
  },

  onClose() {
    clearBindFlowDraftState()
    wx.navigateBack({
      fail: () => {
        wx.switchTab({ url: '/pages/chat/index' })
      },
    })
  },

  onAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      success: () => {
        // TODO: 从相册图片中识别二维码（需第三方解码或服务端）
        wx.showToast({ title: '暂不支持相册识别', icon: 'none' })
      },
    })
  },

  toggleFlash() {
    const flashOn = !this.data.flashOn
    this.setData({
      flashOn,
      cameraFlash: flashOn ? 'torch' : 'off',
      flashLabel: flashOn ? '🔦' : '⚡',
    })
  },

  /** 调起微信系统扫码（与旧版 uni.scanCode 一致；camera 预览仍为主路径） */
  onSystemScanCode() {
    if (scanBusy) return
    wx.scanCode({
      onlyFromCamera: true,
      scanType: ['qrCode', 'barCode'],
      success: (res) => {
        this.applyScanResult(res.result)
      },
      fail: (err) => {
        if (err.errMsg?.includes('cancel')) return
        wx.showToast({ title: '扫码已取消或失败', icon: 'none' })
      },
    })
  },

  onCameraError(e: WechatMiniprogram.CustomEvent) {
    console.error('[Scan] camera error', e.detail)
    wx.showModal({
      title: '无法使用相机',
      content: '请在设置中允许小程序使用摄像头，以便扫码连接魔镜。',
      showCancel: false,
    })
  },

  onCameraScanCode(e: WechatMiniprogram.CustomEvent<{ result: string }>) {
    const raw = e.detail?.result
    if (raw) this.applyScanResult(raw)
  },

  applyScanResult(raw: string) {
    if (scanBusy) return
    if (!raw) return

    scanBusy = true
    console.log('[Scan] 扫码结果:', raw)

    const parsed = parseQrContent(raw)

    if (!parsed) {
      scanBusy = false
      wx.showModal({
        title: '识别失败',
        content: `二维码内容无法解析：${raw}`,
        showCancel: false,
      })
      return
    }

    console.log('[Scan] 解析成功:', parsed)
    app.globalData.deviceInfo = {
      deviceCode: parsed.deviceCode,
      ip: parsed.ip,
      port: parsed.port,
    }

    scanLeavingAfterSuccessfulParse = true
    wx.navigateTo({
      url: '/pages/bind-mirror/index',
      fail: () => {
        scanLeavingAfterSuccessfulParse = false
        scanBusy = false
        clearBindFlowDraftState()
        wx.showToast({ title: '无法打开绑定页', icon: 'none' })
      },
    })
  },
})
