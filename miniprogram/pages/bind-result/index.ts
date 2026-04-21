import { DeviceApi } from '../../api/device'
import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import tcpClient from '../../utils/tcp-client'

const MIN_LOADING_MS = 3000
const ONLINE_WAIT_MAX_MS = 30000
const ONLINE_POLL_INTERVAL_MS = 2000

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function isDeviceOnline(status?: number, mqttStatus?: number): boolean {
  return status === 1 || mqttStatus === 1
}

async function waitDeviceOnlineAfterBind(deviceCode: string): Promise<boolean> {
  const started = Date.now()
  while (Date.now() - started < ONLINE_WAIT_MAX_MS) {
    try {
      const listRes = await DeviceApi.getDeviceList({
        showLoading: false,
        showError: false,
      })
      if (listRes.code === 0 && listRes.data?.length) {
        const hit = listRes.data.find((d) => d.deviceCode === deviceCode)
        if (hit && isDeviceOnline(hit.status, hit.mqttStatus)) {
          return true
        }
      }
    } catch {
      // 网络抖动时继续轮询
    }
    await delay(ONLINE_POLL_INTERVAL_MS)
  }
  return false
}

Page({
  data: {
    phase: 'loading' as 'loading' | 'done' | 'failed',
    loadingTitle: '正在与魔镜连接中',
    loadingDesc: '建立魔法连接，请稍候...',
    resultTitle: '主人，你的专属魔镜已就位',
    resultDesc: '现在，让我们开启魔镜肌肤秘典吧！',
    onlineConfirmed: false,
    deviceCode: '',
    retryingOnline: false,
  },

  onLoad() {
    void this.startBindFlow()
  },

  onUnload() {
    try {
      tcpClient.close()
    } catch {
      /* ignore */
    }
    clearBindFlowDraftState()
  },

  onEnter() {
    clearBindFlowDraftState()
    wx.switchTab({ url: '/pages/chat/index' })
  },

  async startBindFlow() {
    const startedAt = Date.now()
    this.setData({
      phase: 'loading',
      loadingTitle: '正在绑定设备',
      loadingDesc: '正在将魔镜加入你的账号...',
      onlineConfirmed: false,
      retryingOnline: false,
    })
    const app = getApp<IAppOption>()
    const info = app.globalData.deviceInfo
    const code = info?.deviceCode || ''
    this.setData({ deviceCode: code })

    if (!code || code === 'unknown-device') {
      this.setData({
        phase: 'failed',
        resultDesc: '缺少有效设备码，请返回「扫一扫」重新扫码后再试。',
      })
      return
    }

    try {
      await DeviceApi.bindDevice(
        { deviceCode: code },
        {
          showLoading: false,
          showSuccess: true,
          successMsg: '绑定成功',
          showError: true,
        },
      )
      this.setData({
        loadingTitle: '正在确认设备上线',
        loadingDesc: '检测魔镜是否已连接到网络（最多30秒）...',
      })
      const onlineConfirmed = await waitDeviceOnlineAfterBind(code)
      const elapsed = Date.now() - startedAt
      const rest = Math.max(0, MIN_LOADING_MS - elapsed)
      setTimeout(() => {
        this.setData({
          phase: 'done',
          onlineConfirmed,
          resultTitle: onlineConfirmed ? '主人，你的专属魔镜已就位' : '设备已绑定，等待上线中',
          resultDesc: onlineConfirmed
            ? '现在，让我们开启魔镜肌肤秘典吧！'
            : '可稍后在设备管理页查看在线状态，或点击下方重试检测。',
        })
        if (!onlineConfirmed) {
          wx.showToast({
            title: '设备已绑定，正在等待上线，可稍后重试检测',
            icon: 'none',
          })
        }
        tcpClient.close()
        console.log('[BindResult] TCP 连接已关闭')
      }, rest)
    } catch (e) {
      console.error('[BindResult] bindDevice', e)
      this.setData({
        phase: 'failed',
        resultDesc:
          '请前往手机【设置】→ WiFi，连接魔镜热点后返回此页，点击「我再试一次」继续。',
      })
      try {
        tcpClient.close()
      } catch {
        /* ignore */
      }
    }
  },

  async onRetryOnlineCheck() {
    if (this.data.retryingOnline) return
    const code = this.data.deviceCode
    if (!code || code === 'unknown-device') {
      wx.showToast({ title: '缺少设备码，请重新扫码', icon: 'none' })
      return
    }
    this.setData({ retryingOnline: true })
    wx.showLoading({ title: '正在检测上线…', mask: true })
    try {
      const ok = await waitDeviceOnlineAfterBind(code)
      if (ok) {
        this.setData({
          onlineConfirmed: true,
          resultTitle: '主人，你的专属魔镜已就位',
          resultDesc: '现在，让我们开启魔镜肌肤秘典吧！',
        })
        wx.showToast({ title: '设备已上线', icon: 'success' })
      } else {
        wx.showToast({ title: '仍未检测到上线，请稍后再试', icon: 'none' })
      }
    } finally {
      try {
        wx.hideLoading()
      } catch {
        /* ignore */
      }
      this.setData({ retryingOnline: false })
    }
  },

  /** Figma 1613:4002 — 前往绑定热点引导页（保留 global deviceInfo，不使用 redirect 以免误触 onUnload 清栈） */
  onRetryHotspot() {
    wx.navigateTo({
      url: '/pages/bind-mirror/index',
      fail: () => {
        wx.showToast({ title: '无法打开页面', icon: 'none' })
      },
    })
  },

  onBackToScan() {
    clearBindFlowDraftState()
    wx.redirectTo({
      url: '/pages/scan/index',
      fail: () => {
        wx.showToast({ title: '无法打开扫一扫', icon: 'none' })
      },
    })
  },
})
