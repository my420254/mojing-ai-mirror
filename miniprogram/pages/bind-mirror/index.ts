import { clearBindFlowDraftState } from '../../utils/bind-flow-state'

/** 为 true 表示用户已点「继续前行」进入 WiFi 配网，onUnload 不清 deviceInfo */
let bindMirrorLeavingToWifiSetup = false

/** 是否已连上魔镜热点（SSID 启发式） */
function isLikelyMirrorHotspot(ssid: string): boolean {
  const s = (ssid || '').trim()
  if (!s) return false
  return /魔镜|Mirror|MOJING|mojing|YouYan|youyan|魔鏡/i.test(s)
}

const app = getApp<IAppOption>()

Page({
  data: {
    statusBarHeight: 0,
    mirrorHotspotConnected: false,
    connectedSsid: '',
    hotspotSsid: '',
    hotspotConnecting: false,
  },

  onLoad() {
    bindMirrorLeavingToWifiSetup = false
    const deviceCode = app.globalData.deviceInfo?.deviceCode || ''
    const hotspotSsid = deviceCode ? `YouYan_${deviceCode}_AP` : ''
    this.setData({
      statusBarHeight: wx.getSystemInfoSync().statusBarHeight || 44,
      hotspotSsid,
    })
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

  onConnectHotspot() {
    const { hotspotSsid } = this.data
    if (!hotspotSsid) {
      wx.showToast({ title: '未获取到设备信息，请返回扫码重试', icon: 'none' })
      return
    }

    this.setData({ hotspotConnecting: true })

    // 先获取位置权限（iOS WiFi API 的前置条件），再跳转系统 WiFi 设置
    wx.authorize({
      scope: 'scope.userLocation',
      success: () => {
        wx.startWifi({
          success: () => {
            wx.connectWifi({
              SSID: hotspotSsid,
              password: '',
              maunal: true,
              success: () => {
                console.log('[BindMirror] connectWifi 成功:', hotspotSsid)
                this.setData({ hotspotConnecting: false })
                wx.showToast({ title: '请在 WiFi 列表中选择魔镜热点连接', icon: 'none', duration: 2500 })
              },
              fail: (err) => {
                console.warn('[BindMirror] connectWifi 失败:', err.errMsg)
                this.setData({ hotspotConnecting: false })
                wx.showToast({ title: '跳转失败，请手动连接', icon: 'none' })
              },
            })
          },
          fail: (err) => {
            console.warn('[BindMirror] startWifi 失败:', err.errMsg)
            this.setData({ hotspotConnecting: false })
            wx.showToast({ title: 'WiFi 模块初始化失败', icon: 'none' })
          },
        })
      },
      fail: () => {
        // 用户拒绝或之前已拒绝过，引导去设置页开启
        this.setData({ hotspotConnecting: false })
        wx.showModal({
          title: '需要位置权限',
          content: '跳转 WiFi 设置需要位置权限，请在系统设置中允许微信访问位置信息',
          confirmText: '去设置',
          success: (res) => {
            if (res.confirm) {
              wx.openSetting()
            }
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
