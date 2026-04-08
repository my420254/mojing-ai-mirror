import { clearBindFlowDraftState } from '../../utils/bind-flow-state'

/** 为 true 表示用户已点「继续前行」进入 WiFi 配网，onUnload 不清 deviceInfo */
let bindMirrorLeavingToWifiSetup = false

Page({
  data: {
    statusBarHeight: 0,
  },

  onLoad() {
    bindMirrorLeavingToWifiSetup = false
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight || 44 })
  },

  onUnload() {
    if (!bindMirrorLeavingToWifiSetup) {
      clearBindFlowDraftState()
    }
    bindMirrorLeavingToWifiSetup = false
  },

  /** 左上角/显式取消：清理草稿并返回 */
  onCancel() {
    clearBindFlowDraftState()
    wx.navigateBack()
  },

  onConfirm() {
    bindMirrorLeavingToWifiSetup = true
    // TODO: 后续需在此判断用户是否已连上魔镜指定热点（如 SSID 前缀 YouYan_*_AP）
    // 如未连上应阻止跳转并提示用户先去系统 WiFi 设置连接
    wx.startWifi({
      success: () => {
        wx.getConnectedWifi({
          partialInfo: false,
          success: (res) => {
            console.log('[BindMirror] 当前连接的 WiFi:', res.wifi.SSID)
            console.log('[BindMirror] WiFi 详情:', JSON.stringify(res.wifi))
          },
          fail: (err) => {
            console.warn('[BindMirror] 获取 WiFi 信息失败:', err.errMsg)
          },
          complete: () => {
            wx.navigateTo({
              url: '/pages/wifi-setup/index',
              fail: () => {
                bindMirrorLeavingToWifiSetup = false
                clearBindFlowDraftState()
                wx.showToast({ title: '无法打开配网页', icon: 'none' })
              },
            })
          },
        })
      },
      fail: (err) => {
        console.warn('[BindMirror] startWifi 失败:', err.errMsg)
        wx.navigateTo({
          url: '/pages/wifi-setup/index',
          fail: () => {
            bindMirrorLeavingToWifiSetup = false
            clearBindFlowDraftState()
            wx.showToast({ title: '无法打开配网页', icon: 'none' })
          },
        })
      },
    })
  },
})
