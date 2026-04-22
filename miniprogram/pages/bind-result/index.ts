import { DeviceApi } from '../../api/device'
import { FLOW_FAILURE_GENIE_ILLUSTRATION } from '../../constants/figma-assets'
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
    loadingTitle: '正在为魔镜编织网络...',
    loadingDesc: '连接成功后即可开始肌肤检测',
    resultTitle: '魔镜已就绪！',
    resultDesc: '你的 AI 护肤镜已完成所有配置\n准备好开始你的肌肤管理之旅了',
    onlineConfirmed: false,
    deviceCode: '',
    retryingOnline: false,
    genieSrc: FLOW_FAILURE_GENIE_ILLUSTRATION,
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
      loadingTitle: '正在为魔镜编织网络...',
      loadingDesc: '连接成功后即可开始肌肤检测',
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
      const bindRes = await DeviceApi.bindDevice(
        { deviceCode: code },
        {
          showLoading: false,
          showSuccess: false,
          showError: true,
        },
      )
      // request.ts 对 code!=0 仍会 resolve；这里必须显式校验，避免“绑定失败却进入成功页”。
      if (bindRes.code !== 0) {
        throw new Error(bindRes.msg || '绑定失败，请重试')
      }
      wx.showToast({ title: '绑定成功', icon: 'success' })
      this.setData({
        loadingTitle: '正在为魔镜编织网络...',
        loadingDesc: '连接成功后即可开始肌肤检测',
      })
      const onlineConfirmed = await waitDeviceOnlineAfterBind(code)
      const elapsed = Date.now() - startedAt
      const rest = Math.max(0, MIN_LOADING_MS - elapsed)
      setTimeout(() => {
        this.setData({
          phase: 'done',
          onlineConfirmed,
          resultTitle: '魔镜已就绪！',
          resultDesc: '你的 AI 护肤镜已完成所有配置\n准备好开始你的肌肤管理之旅了',
        })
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
          resultTitle: '魔镜已就绪！',
          resultDesc: '你的 AI 护肤镜已完成所有配置\n准备好开始你的肌肤管理之旅了',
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
