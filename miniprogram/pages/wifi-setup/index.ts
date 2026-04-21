import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import { getStoredUserId } from '../../utils/user-info'
import tcpClient, { type WifiItem } from '../../utils/tcp-client'

const app = getApp<IAppOption>()

type WifiSetupFailure = { cause: 'tcp' | 'submit'; message: string }

/** 为 true 表示已通过 redirectTo 进入 bind-result，onUnload 不清 deviceInfo、不强制关 TCP（bind-result/onLoad 会关） */
let wifiSetupLeftViaRedirectToResult = false

let wifiSetupProgressTimer: ReturnType<typeof setInterval> | null = null

function clearWifiSetupProgressTimer() {
  if (wifiSetupProgressTimer) {
    clearInterval(wifiSetupProgressTimer)
    wifiSetupProgressTimer = null
  }
}

function initialWifiSetupData(): {
  dropdownOpen: boolean
  selectedWifi: string
  password: string
  wifiError: string
  passwordError: string
  loading: boolean
  wifiList: WifiItem[]
  tcpConnecting: boolean
  tcpStatus: string
  tcpProgress: number
  failure: WifiSetupFailure | null
} {
  return {
    dropdownOpen: false,
    selectedWifi: '',
    password: '',
    wifiError: '',
    passwordError: '',
    loading: false,
    wifiList: [],
    tcpConnecting: true,
    tcpStatus: '建立魔法连接，请稍候...',
    tcpProgress: 0,
    failure: null,
  }
}

Page({
  data: {
    statusBarHeight: 0,
    dropdownOpen: false,
    selectedWifi: '',
    password: '',
    wifiError: '',
    passwordError: '',
    loading: false,
    wifiList: [] as WifiItem[],
    tcpConnecting: true,
    tcpStatus: '建立魔法连接，请稍候...',
    tcpProgress: 0,
    failure: null as WifiSetupFailure | null,
  },

  onLoad() {
    wifiSetupLeftViaRedirectToResult = false
    this.setData({
      statusBarHeight: wx.getSystemInfoSync().statusBarHeight || 44,
      ...initialWifiSetupData(),
    })
    this.initTcpAndScanWifi()
  },

  onUnload() {
    clearWifiSetupProgressTimer()
    if (!wifiSetupLeftViaRedirectToResult) {
      clearBindFlowDraftState()
      try {
        tcpClient.close()
      } catch {
        /* ignore */
      }
    }
    wifiSetupLeftViaRedirectToResult = false
  },

  /** 返回 / 取消：清草稿、断 TCP、回上一页 */
  onCancelWifiSetup() {
    clearWifiSetupProgressTimer()
    clearBindFlowDraftState()
    try {
      tcpClient.close()
    } catch {
      /* ignore */
    }
    wx.navigateBack()
  },

  async _withProgressWhile<T>(
    work: Promise<T>,
    opts: { max: number; intervalMs: number; step: number },
  ): Promise<T> {
    clearWifiSetupProgressTimer()
    wifiSetupProgressTimer = setInterval(() => {
      const cur = this.data.tcpProgress
      if (cur < opts.max) {
        this.setData({ tcpProgress: Math.min(opts.max, cur + opts.step) })
      }
    }, opts.intervalMs)
    try {
      return await work
    } finally {
      clearWifiSetupProgressTimer()
    }
  },

  async initTcpAndScanWifi() {
    const deviceInfo = app.globalData.deviceInfo
    if (!deviceInfo) {
      this.setData({
        tcpConnecting: false,
        failure: { cause: 'tcp', message: '未获取到设备信息，请返回重新扫码' },
        tcpProgress: 0,
      })
      return
    }

    const { ip, port } = deviceInfo
    console.log('[WifiSetup] 开始连接设备 TCP:', ip, port)

    clearWifiSetupProgressTimer()
    this.setData({
      tcpConnecting: true,
      failure: null,
      tcpProgress: 0,
      tcpStatus: '正在与安全通道握手...',
    })

    try {
      await this._withProgressWhile(tcpClient.connect(ip, port), {
        max: 34,
        intervalMs: 90,
        step: 2,
      })
      console.log('[WifiSetup] TCP 连接成功')
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      console.error('[WifiSetup] TCP 连接失败:', msg)
      this.setData({
        tcpConnecting: false,
        failure: { cause: 'tcp', message: `连接设备失败：${msg}` },
        tcpProgress: 0,
      })
      return
    }

    this.setData({
      tcpProgress: Math.max(this.data.tcpProgress, 38),
      tcpStatus: '建立魔法连接，请稍候...',
    })

    await tcpClient.delay(1000)
    this.setData({ tcpProgress: Math.max(this.data.tcpProgress, 52) })

    this.setData({ tcpStatus: '正在同步魔镜 WiFi 列表...' })
    console.log('[WifiSetup] 开始扫描 WiFi...')

    try {
      const list = await this._withProgressWhile(tcpClient.scanWifi(), {
        max: 94,
        intervalMs: 110,
        step: 2,
      })
      console.log('[WifiSetup] WiFi 列表:', JSON.stringify(list))
      this.setData({
        tcpProgress: 100,
        tcpStatus: '魔法连接即将完成...',
      })
      await new Promise<void>((r) => setTimeout(r, 320))
      this.setData({
        tcpConnecting: false,
        wifiList: list,
        tcpProgress: 0,
      })

      if (list.length === 0) {
        this.setData({
          failure: {
            cause: 'tcp',
            message: '设备返回的 WiFi 列表为空，请确认设备正常后重试',
          },
        })
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      console.error('[WifiSetup] 扫描 WiFi 失败:', msg)
      this.setData({
        tcpConnecting: false,
        failure: { cause: 'tcp', message: `获取 WiFi 列表失败：${msg}` },
        tcpProgress: 0,
      })
    }
  },

  onRetryTcp() {
    clearWifiSetupProgressTimer()
    tcpClient.close()
    this.setData({
      tcpConnecting: true,
      failure: null,
      tcpStatus: '建立魔法连接，请稍候...',
      tcpProgress: 0,
    })
    this.initTcpAndScanWifi()
  },

  /** 02 配网失败弹窗 — 主按钮 */
  onWifiFailurePrimary() {
    const f = this.data.failure
    if (!f) return
    if (f.cause === 'submit') {
      this.setData({ failure: null })
      return
    }
    this.onRetryTcp()
  },

  /** 稍后再试：关闭 TCP 并返回上一页（如绑定热点引导） */
  onWifiFailureTertiary() {
    try {
      tcpClient.close()
    } catch {
      /* ignore */
    }
    this.setData({ failure: null })
    wx.navigateBack()
  },

  toggleDropdown() {
    if (this.data.loading || this.data.tcpConnecting) return
    this.setData({ dropdownOpen: !this.data.dropdownOpen })
  },

  selectWifi(e: WechatMiniprogram.TouchEvent) {
    const name = e.currentTarget.dataset.name as string
    this.setData({ selectedWifi: name, dropdownOpen: false, wifiError: '' })
  },

  onPasswordInput(e: WechatMiniprogram.Input) {
    this.setData({ password: e.detail.value, passwordError: '' })
  },

  async onSubmit() {
    if (this.data.loading) return

    let hasError = false
    if (!this.data.selectedWifi) {
      this.setData({ wifiError: '请选择一个WiFi网络' })
      hasError = true
    }
    if (!this.data.password) {
      this.setData({ passwordError: '请输入WiFi密码' })
      hasError = true
    }
    if (hasError) return

    const userId = getStoredUserId()
    if (userId === undefined) {
      wx.showToast({
        title: '未获取到用户ID，请重新登录后再配网',
        icon: 'none',
      })
      return
    }

    this.setData({ loading: true })

    try {
      const raceResult = await Promise.race([
        tcpClient.setWifi(this.data.selectedWifi, this.data.password, userId)
          .then(() => 'success' as const),
        new Promise<'timeout'>((resolve) => setTimeout(() => resolve('timeout'), 5000)),
      ])

      if (raceResult === 'timeout') {
        console.warn('[WifiSetup] set_wifi 指令 5s 未返回，视为已下发，继续跳转')
      } else {
        console.log('[WifiSetup] set_wifi 成功')
      }

      wifiSetupLeftViaRedirectToResult = true
      wx.redirectTo({ url: '/pages/bind-result/index' })
    } catch (err) {
      console.error('[WifiSetup] set_wifi 失败:', err)
      const msg = err instanceof Error ? err.message : String(err)
      this.setData({
        loading: false,
        failure: {
          cause: 'submit',
          message: `配网指令未成功：${msg}。请检查 WiFi 密码与网络后，点击「重新配网」再次尝试。`,
        },
      })
    }
  },
})
