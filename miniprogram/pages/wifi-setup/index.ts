import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import { getStoredUserId } from '../../utils/user-info'
import tcpClient, { type WifiItem } from '../../utils/tcp-client'

const app = getApp<IAppOption>()

/** 为 true 表示已通过 redirectTo 进入 bind-result，onUnload 不清 deviceInfo、不强制关 TCP（bind-result/onLoad 会关） */
let wifiSetupLeftViaRedirectToResult = false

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
  tcpError: string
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
    tcpStatus: '正在连接设备...',
    tcpError: '',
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
    tcpStatus: '正在连接设备...',
    tcpError: '',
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
    clearBindFlowDraftState()
    try {
      tcpClient.close()
    } catch {
      /* ignore */
    }
    wx.navigateBack()
  },

  async initTcpAndScanWifi() {
    const deviceInfo = app.globalData.deviceInfo
    if (!deviceInfo) {
      this.setData({ tcpConnecting: false, tcpError: '未获取到设备信息，请返回重新扫码' })
      return
    }

    const { ip, port } = deviceInfo
    console.log('[WifiSetup] 开始连接设备 TCP:', ip, port)
    this.setData({ tcpStatus: `正在连接设备 ${ip}:${port}...` })

    try {
      await tcpClient.connect(ip, port)
      console.log('[WifiSetup] TCP 连接成功')
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      console.error('[WifiSetup] TCP 连接失败:', msg)
      this.setData({
        tcpConnecting: false,
        tcpError: `连接设备失败：${msg}`,
      })
      return
    }

    this.setData({ tcpStatus: '连接成功，等待设备就绪...' })
    await tcpClient.delay(1000)

    this.setData({ tcpStatus: '正在获取 WiFi 列表（最长30秒）...' })
    console.log('[WifiSetup] 开始扫描 WiFi...')

    try {
      const list = await tcpClient.scanWifi()
      console.log('[WifiSetup] WiFi 列表:', JSON.stringify(list))
      this.setData({ tcpConnecting: false, wifiList: list })

      if (list.length === 0) {
        this.setData({ tcpError: '设备返回的 WiFi 列表为空，请确认设备正常后重试' })
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      console.error('[WifiSetup] 扫描 WiFi 失败:', msg)
      this.setData({
        tcpConnecting: false,
        tcpError: `获取 WiFi 列表失败：${msg}`,
      })
    }
  },

  onRetryTcp() {
    tcpClient.close()
    this.setData({ tcpConnecting: true, tcpError: '', tcpStatus: '正在连接设备...' })
    this.initTcpAndScanWifi()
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
      this.setData({ loading: false })
      wx.showToast({ title: '配网失败，请重试', icon: 'none' })
    }
  },
})
