import { DeviceApi } from '../../api/device'
import { FLOW_FAILURE_GENIE_ILLUSTRATION } from '../../constants/figma-assets'
import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import { agentDebugLog } from '../../utils/agent-debug-log'
import tcpClient from '../../utils/tcp-client'

// #region agent log
const DBG_BR = (location: string, message: string, data: Record<string, unknown>, hypothesisId: string) => {
  agentDebugLog(location, message, data, hypothesisId, 'pre')
}
// #endregion

const MIN_LOADING_MS = 3000
const ONLINE_WAIT_MAX_MS = 30000
const ONLINE_POLL_INTERVAL_MS = 2000

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function isDeviceOnline(status?: number, mqttStatus?: number): boolean {
  return status === 1 || mqttStatus === 1
}

function isGenericProvisioningCode(deviceCode: string): boolean {
  const code = (deviceCode || '').trim().toLowerCase()
  return !code || code === 'unknown-device' || code === 'mock-device'
}

async function waitDeviceOnlineAfterBind(
  deviceCode: string,
  baseDevices: IBindFlowBaselineDevice[] = [],
): Promise<{ bindDetected: boolean; onlineConfirmed: boolean }> {
  const started = Date.now()
  const genericCode = isGenericProvisioningCode(deviceCode)
  const baselineMap = new Map<number, IBindFlowBaselineDevice>()
  for (const d of baseDevices) {
    if (Number.isFinite(d.deviceId)) {
      baselineMap.set(Number(d.deviceId), d)
    }
  }
  let bindDetected = false

  while (Date.now() - started < ONLINE_WAIT_MAX_MS) {
    try {
      const listRes = await DeviceApi.getDeviceList({
        showLoading: false,
        showError: false,
      })
      if (listRes.code === 0 && listRes.data?.length) {
        if (genericCode) {
          const turnedOnline = listRes.data.some((d) => {
            const id = Number(d.deviceId)
            if (!Number.isFinite(id)) return false
            const old = baselineMap.get(id)
            if (!old) return false
            return !isDeviceOnline(old.status, old.mqttStatus) && isDeviceOnline(d.status, d.mqttStatus)
          })
          const newBound = listRes.data.filter((d) => {
            const id = Number(d.deviceId)
            return Number.isFinite(id) && !baselineMap.has(id)
          })
          if (newBound.length > 0 || turnedOnline) {
            bindDetected = true
          }
          if (turnedOnline || newBound.some((d) => isDeviceOnline(d.status, d.mqttStatus))) {
            return { bindDetected: true, onlineConfirmed: true }
          }
        } else {
          const hit = listRes.data.find((d) => d.deviceCode === deviceCode)
          if (hit) {
            bindDetected = true
            if (isDeviceOnline(hit.status, hit.mqttStatus)) {
              return { bindDetected: true, onlineConfirmed: true }
            }
          }
        }
      }
    } catch {
      // 网络抖动时继续轮询
    }
    await delay(ONLINE_POLL_INTERVAL_MS)
  }
  return { bindDetected, onlineConfirmed: false }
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
    const baseDevices = app.globalData.bindFlowBaseDevices || []
    this.setData({ deviceCode: code })

    if (!code) {
      // #region agent log
      DBG_BR('bind-result/index.ts:startBindFlow', 'failed_no_deviceCode', { page: 'bind-result' }, 'E')
      // #endregion
      this.setData({
        phase: 'failed',
        resultDesc: '缺少有效设备码，请返回「扫一扫」重新扫码后再试。',
      })
      return
    }

    try {
      // 统一以硬件回调绑定为准：前端不再调用 /app-api/device/bind，避免与 IoT 绑定通道并存导致状态冲突。
      console.info('[BindResult] 等待硬件回调绑定（POST /iot-api/device/bind）')
      wx.showToast({ title: '配网已提交', icon: 'success' })
      this.setData({
        loadingTitle: '正在为魔镜编织网络...',
        loadingDesc: '连接成功后即可开始肌肤检测',
      })
      const waitResult = await waitDeviceOnlineAfterBind(code, baseDevices)
      // #region agent log
      DBG_BR(
        'bind-result/index.ts:startBindFlow',
        'wait_bind_result',
        {
          bindDetected: waitResult.bindDetected,
          onlineConfirmed: waitResult.onlineConfirmed,
          genericCode: isGenericProvisioningCode(code),
          baseDeviceCount: baseDevices.length,
        },
        'F',
      )
      // #endregion
      if (!waitResult.bindDetected) {
        throw new Error(
          '配网已提交，但在等待窗口内未检测到新的绑定记录。请确认硬件是否已调用 IoT 绑定：POST /iot-api/device/bind。',
        )
      }
      const elapsed = Date.now() - startedAt
      const rest = Math.max(0, MIN_LOADING_MS - elapsed)
      setTimeout(() => {
        this.setData({
          phase: 'done',
          onlineConfirmed: waitResult.onlineConfirmed,
          resultTitle: '魔镜已就绪！',
          resultDesc: '你的 AI 护肤镜已完成所有配置\n准备好开始你的肌肤管理之旅了',
        })
        tcpClient.close()
        console.log('[BindResult] TCP 连接已关闭')
      }, rest)
    } catch (e) {
      console.error('[BindResult] bindDevice', e)
      const detail = e instanceof Error ? e.message : ''
      // #region agent log
      DBG_BR(
        'bind-result/index.ts:startBindFlow',
        'catch_failed',
        {
          errDetail: (detail || 'unknown').slice(0, 240),
          isBindNotDetectedMsg: /仍未出现新绑定/.test(detail),
        },
        'F',
      )
      // #endregion
      this.setData({
        phase: 'failed',
        resultDesc:
          detail ||
          '当前未能确认设备联网状态。请确认设备已完成联网并保持开机，稍后点击「我再试一次」。',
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
      const app = getApp<IAppOption>()
      const baseDevices = app.globalData.bindFlowBaseDevices || []
      const ret = await waitDeviceOnlineAfterBind(code, baseDevices)
      if (ret.onlineConfirmed) {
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
      url: '/package-scan/pages/scan/index',
      fail: () => {
        wx.showToast({ title: '无法打开扫一扫', icon: 'none' })
      },
    })
  },
})
