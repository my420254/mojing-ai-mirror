import { clearBindFlowDraftState } from '../../utils/bind-flow-state'

/** 为 true 表示用户已点「继续前行」进入 WiFi 配网，onUnload 不清 deviceInfo */
let bindMirrorLeavingToWifiSetup = false

/** 是否已连上魔镜热点（SSID 启发式） */
function isLikelyMirrorHotspot(ssid: string): boolean {
  const s = (ssid || '').trim()
  if (!s) return false
  return /魔镜|Mirror|MOJING|mojing|YouYan|youyan|魔鏡/i.test(s)
}

Page({
  data: {
    statusBarHeight: 0,
    mirrorHotspotConnected: false,
    connectedSsid: '',
  },

  onLoad() {
    bindMirrorLeavingToWifiSetup = false
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight || 44 })
  },

  onShow() {
    this.refreshHotspotStatus()
  },

  onUnload() {
    if (!bindMirrorLeavingToWifiSetup) {
      clearBindFlowDraftState()
    }
    bindMirrorLeavingToWifiSetup = false
  },

  refreshHotspotStatus() {
    wx.startWifi({
      fail: () => {
        this.setData({ mirrorHotspotConnected: false, connectedSsid: '' })
      },
      complete: () => {
        wx.getConnectedWifi({
          partialInfo: false,
          success: (res) => {
            const ssid = res.wifi?.SSID || ''
            this.setData({
              mirrorHotspotConnected: isLikelyMirrorHotspot(ssid),
              connectedSsid: ssid,
            })
          },
          fail: () => {
            this.setData({ mirrorHotspotConnected: false, connectedSsid: '' })
          },
        })
      },
    })
  },

  onBack() {
    clearBindFlowDraftState()
    wx.navigateBack()
  },

  onConfirm() {
    bindMirrorLeavingToWifiSetup = true
    wx.startWifi({
      success: () => {
        wx.getConnectedWifi({
          partialInfo: false,
          success: (res) => {
            console.log('[BindMirror] 当前 WiFi:', res.wifi?.SSID)
          },
          fail: (err) => {
            console.warn('[BindMirror] getConnectedWifi:', err.errMsg)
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
        console.warn('[BindMirror] startWifi:', err.errMsg)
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
