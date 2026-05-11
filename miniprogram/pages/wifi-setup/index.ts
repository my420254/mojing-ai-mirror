import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import { DeviceApi } from '../../api/device'
import { getStoredUserId } from '../../utils/user-info'
import { agentDebugLog } from '../../utils/agent-debug-log'
import tcpClient, { type WifiItem } from '../../utils/tcp-client'

// #region agent log
const DBG_WIFI = (location: string, message: string, data: Record<string, unknown>, hypothesisId: string) => {
  agentDebugLog(location, message, data, hypothesisId, 'pre')
}
// #endregion

const app = getApp<IAppOption>()

type WifiSetupFailure = { cause: 'tcp' | 'submit'; message: string }

const WIFI_PSK_ERROR_HINT = 'WiFi密码错误，请检查后重试'

/** 设备返回的失败文案中，推断为 WiFi 密码错误时走按钮上方粉字提示，其余仍用全屏失败面板 */
function isLikelyWifiPasswordError(message: string): boolean {
  return /密码|口令|密钥错误|PSK|WPA|认证失败|鉴权失败|wrong\s*password|incorrect\s*password|invalid\s*psk|authentication\s*fail|auth\s*fail/i.test(
    message,
  )
}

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
  passwordVisible: boolean
  wifiError: string
  passwordError: string
  submitPasswordHint: string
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
    passwordVisible: false,
    wifiError: '',
    passwordError: '',
    submitPasswordHint: '',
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
    passwordVisible: false,
    wifiError: '',
    passwordError: '',
    submitPasswordHint: '',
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
      // #region agent log
      DBG_WIFI('wifi-setup/index.ts:initTcp', 'no_deviceInfo', { page: 'wifi-setup' }, 'A')
      // #endregion
      this.setData({
        tcpConnecting: false,
        failure: { cause: 'tcp', message: '未获取到设备信息，请返回重新扫码' },
        tcpProgress: 0,
      })
      return
    }

    const { ip, port } = deviceInfo
    // #region agent log
    DBG_WIFI(
      'wifi-setup/index.ts:initTcp',
      'tcp_connect_start',
      { page: 'wifi-setup', hasIp: !!ip, port: port ?? null },
      'B',
    )
    // #endregion
    console.log('[WifiSetup] 开始连接设备 TCP:', ip, port)

    clearWifiSetupProgressTimer()
    this.setData({
      tcpConnecting: true,
      failure: null,
      submitPasswordHint: '',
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
      // #region agent log
      DBG_WIFI('wifi-setup/index.ts:initTcp', 'tcp_connect_fail', { errMsg: msg.slice(0, 200) }, 'B')
      // #endregion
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
        // #region agent log
        DBG_WIFI('wifi-setup/index.ts:initTcp', 'scan_empty_list', { wifiListLen: 0 }, 'C')
        // #endregion
        this.setData({
          failure: {
            cause: 'tcp',
            message: '设备返回的 WiFi 列表为空，请确认设备正常后重试',
          },
        })
      } else {
        // #region agent log
        DBG_WIFI('wifi-setup/index.ts:initTcp', 'scan_ok', { wifiListLen: list.length }, 'C')
        // #endregion
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      // #region agent log
      DBG_WIFI('wifi-setup/index.ts:initTcp', 'scan_fail', { errMsg: msg.slice(0, 200) }, 'C')
      // #endregion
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
      submitPasswordHint: '',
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
      this.setData({ failure: null, submitPasswordHint: '' })
      return
    }
    this.onRetryTcp()
  },

  /** Figma 1613:1280「返回扫码」— 与 bind-result 一致：清草稿、断 TCP、进扫一扫 */
  onWifiFailureTertiary() {
    try {
      tcpClient.close()
    } catch {
      /* ignore */
    }
    this.setData({ failure: null })
    clearBindFlowDraftState()
    wx.redirectTo({
      url: '/package-scan/pages/scan/index',
      fail: () => {
        wx.showToast({ title: '无法打开扫一扫', icon: 'none' })
      },
    })
  },

  toggleDropdown() {
    if (this.data.loading || this.data.tcpConnecting) return
    this.setData({ dropdownOpen: !this.data.dropdownOpen })
  },

  selectWifi(e: WechatMiniprogram.TouchEvent) {
    const name = e.currentTarget.dataset.name as string
    this.setData({ selectedWifi: name, dropdownOpen: false, wifiError: '', submitPasswordHint: '' })
  },

  togglePasswordVisible() {
    this.setData({ passwordVisible: !this.data.passwordVisible })
  },

  onPasswordInput(e: WechatMiniprogram.Input) {
    this.setData({
      password: e.detail.value,
      passwordError: '',
      submitPasswordHint: '',
    })
  },

  async onSubmit() {
    if (this.data.loading) return

    let hasError = false
    if (!this.data.selectedWifi) {
      this.setData({ wifiError: '请选择一个WiFi网络', submitPasswordHint: '' })
      hasError = true
    }
    if (!this.data.password) {
      this.setData({ passwordError: '请输入WiFi密码', submitPasswordHint: '' })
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

    this.setData({ loading: true, submitPasswordHint: '' })

    try {
      // #region agent log
      DBG_WIFI('wifi-setup/index.ts:onSubmit', 'submit_start', { hasWifi: !!this.data.selectedWifi }, 'D')
      // #endregion
      try {
        const listRes = await DeviceApi.getDeviceList({ showLoading: false, showError: false })
        // #region agent log
        DBG_WIFI(
          'wifi-setup/index.ts:onSubmit',
          'baseline_getDeviceList',
          {
            code: listRes.code,
            listLen: listRes.data?.length ?? 0,
          },
          'D',
        )
        // #endregion
        if (listRes.code === 0 && listRes.data) {
          app.globalData.bindFlowBaseDevices = listRes.data
            .map((d) => ({
              deviceId: Number(d.deviceId),
              status: d.status,
              mqttStatus: d.mqttStatus,
              bindAt: d.bindAt,
            }))
            .filter((d) => Number.isFinite(d.deviceId))
        } else {
          app.globalData.bindFlowBaseDevices = []
        }
      } catch {
        app.globalData.bindFlowBaseDevices = []
      }

      const raceResult = await Promise.race([
        tcpClient.setWifi(this.data.selectedWifi, this.data.password, userId)
          .then(() => 'success' as const),
        new Promise<'timeout'>((resolve) => setTimeout(() => resolve('timeout'), 5000)),
      ])

      if (raceResult === 'timeout') {
        // #region agent log
        DBG_WIFI('wifi-setup/index.ts:onSubmit', 'setWifi_race_timeout', {}, 'D')
        // #endregion
        console.warn('[WifiSetup] set_wifi 指令 5s 未返回，视为已下发，继续跳转')
      } else {
        // #region agent log
        DBG_WIFI('wifi-setup/index.ts:onSubmit', 'setWifi_success', { raceResult }, 'D')
        // #endregion
        console.log('[WifiSetup] set_wifi 成功')
      }

      // 进入结果页后仅通过后端状态判断，无需保留 TCP 连接，提前关闭避免 30s command timeout 噪声日志。
      try {
        tcpClient.close()
      } catch {
        /* ignore */
      }
      wifiSetupLeftViaRedirectToResult = true
      wx.redirectTo({ url: '/pages/bind-result/index' })
    } catch (err) {
      console.error('[WifiSetup] set_wifi 失败:', err)
      const msg = err instanceof Error ? err.message : String(err)
      const psk = isLikelyWifiPasswordError(msg)
      // #region agent log
      DBG_WIFI(
        'wifi-setup/index.ts:onSubmit',
        'setWifi_catch',
        { errMsg: msg.slice(0, 200), treatAsPsk: psk, willShowFailure: !psk },
        'D',
      )
      // #endregion
      if (psk) {
        this.setData({
          loading: false,
          submitPasswordHint: WIFI_PSK_ERROR_HINT,
        })
        return
      }
      this.setData({
        loading: false,
        failure: {
          cause: 'submit',
          message: `配网指令下发失败：${msg}。请检查魔镜热点连接与密码信息后，点击「重新配网」再次尝试。`,
        },
      })
    }
  },
})
