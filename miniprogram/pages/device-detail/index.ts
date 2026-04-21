import DeviceApi from '../../api/device'
import { FIGMA_DEVICE_MIRROR_HERO } from '../../constants/figma-assets'

const MIRROR_SRC = FIGMA_DEVICE_MIRROR_HERO
const STAT_MAGIC_SRC = '/assets/images/device_detail_stat_magic.svg'
const STAT_TIME_SRC = '/assets/images/device_detail_stat_time.svg'
const ICON_BRIGHTNESS = '/assets/images/device_detail_icon_brightness.svg'
const ICON_COLORTEMP = '/assets/images/device_detail_icon_colortemp.svg'
const ICON_VOLUME = '/assets/images/device_detail_icon_volume.svg'
const ICON_WIFI = '/assets/images/device_detail_icon_wifi.svg'
const CHEVRON_SRC = '/assets/images/device_detail_chevron.svg'

/**
 * 后端 CapturePhotoReqVO 要求 uploadUrl 非空；服务端 processCapturePhoto 会用 TOS 预签名 URL 覆盖。
 */
const CAPTURE_UPLOAD_URL_PLACEHOLDER = 'https://example.com/mojing-capture-placeholder'

/** 色温滑块 0–100 → 2700K–6500K（展示用） */
function kelvinFromSlider(v: number): number {
  return Math.round(2700 + (v / 100) * (6500 - 2700))
}

function sliderFromKelvin(k: number): number {
  return Math.round(((k - 2700) / (6500 - 2700)) * 100)
}

/** 后端 LightColorTempEnum：cool / warm / mixed */
function kelvinToColorTempMode(k: number): 'cool' | 'warm' | 'mixed' {
  if (k <= 3800) return 'warm'
  if (k >= 5200) return 'cool'
  return 'mixed'
}

/** 解析路由上的设备名 */
function parseDeviceNameFromQuery(raw?: string): string {
  if (!raw) return '魔镜'
  try {
    if (/%[0-9A-Fa-f]{2}/.test(raw)) {
      return decodeURIComponent(raw)
    }
  } catch {
    /* ignore */
  }
  return raw
}

interface ControlParamRow {
  iconSrc: string
  iconBg: string
  label: string
  desc: string
  value: string
  hasSlider: boolean
  sliderValue: number
  sliderMin: number
  sliderMax: number
}

function cloneParams(rows: ControlParamRow[]): ControlParamRow[] {
  return rows.map((r) => ({ ...r }))
}

function buildParamsAfterSliderMove(
  params: ControlParamRow[],
  idx: number,
  val: number,
): ControlParamRow[] {
  return params.map((p, i) => {
    if (i !== idx) return p
    if (idx === 0) {
      return { ...p, value: `${Math.round(val)}%`, sliderValue: val }
    }
    if (idx === 1) {
      const k = kelvinFromSlider(val)
      return { ...p, value: `${k}K`, sliderValue: val }
    }
    return { ...p, value: `${Math.round(val)}%`, sliderValue: val }
  })
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function waitCommandFinished(commandId: string): Promise<void> {
  const MAX_ATTEMPTS = 12
  for (let i = 0; i < MAX_ATTEMPTS; i++) {
    const res = await DeviceApi.getCommandStatus(commandId, {
      showLoading: false,
      showError: false,
    })
    if (res.code !== 0 || !res.data) {
      await sleep(700)
      continue
    }
    const st = res.data.status
    if (st === 'ack_success') {
      return
    }
    if (st === 'ack_failed') {
      throw new Error(res.data.errorMsg || '设备执行失败')
    }
    if (st === 'timeout') {
      throw new Error(res.data.errorMsg || '设备响应超时')
    }
    await sleep(700)
  }
  throw new Error('设备响应超时，请重试')
}

Page({
  data: {
    statusBarHeight: 0,
    scrollHeightPx: 500,
    deviceName: '魔镜',
    deviceId: 0,
    mirrorSrc: MIRROR_SRC,
    statMagicSrc: STAT_MAGIC_SRC,
    statTimeSrc: STAT_TIME_SRC,
    wifiIconSrc: ICON_WIFI,
    chevronSrc: CHEVRON_SRC,
    photoBusy: false,
    controlStatusText: '',
    controlStatusType: 'idle' as 'idle' | 'working' | 'success' | 'error',
    params: [
      {
        iconSrc: ICON_BRIGHTNESS,
        iconBg: 'rgba(248, 210, 157, 0.2)',
        label: '亮度',
        desc: '调节魔镜亮度',
        value: '75%',
        hasSlider: true,
        sliderValue: 75,
        sliderMin: 0,
        sliderMax: 100,
      },
      {
        iconSrc: ICON_COLORTEMP,
        iconBg: 'rgba(144, 196, 169, 0.2)',
        label: '色温',
        desc: '调节光线色温（暖/混合/冷）',
        value: '4500K',
        hasSlider: true,
        sliderValue: sliderFromKelvin(4500),
        sliderMin: 0,
        sliderMax: 100,
      },
      {
        iconSrc: ICON_VOLUME,
        iconBg: 'rgba(124, 191, 212, 0.2)',
        label: '音量',
        desc: '调节语音音量',
        value: '60%',
        hasSlider: true,
        sliderValue: 60,
        sliderMin: 0,
        sliderMax: 100,
      },
    ] as ControlParamRow[],
  },

  onLoad(options: Record<string, string>) {
    const win = wx.getSystemInfoSync()
    const statusBarHeight = win.statusBarHeight
    const navBlock = statusBarHeight + 54
    const deviceId = Number(options.deviceId)
    const deviceName = parseDeviceNameFromQuery(options.name)

    this.setData({
      statusBarHeight,
      scrollHeightPx: (win.windowHeight ?? 0) - navBlock,
      deviceName,
      deviceId: Number.isNaN(deviceId) ? 0 : deviceId,
    })

    if (!options.deviceId || Number.isNaN(deviceId) || deviceId <= 0) {
      wx.showToast({ title: '缺少设备信息，请从设备列表进入', icon: 'none' })
      setTimeout(() => wx.navigateBack(), 400)
      return
    }
  },

  goBack() {
    wx.navigateBack()
  },

  goWifi() {
    wx.navigateTo({ url: '/pages/wifi-setup/index' })
  },

  onSliderChange(e: WechatMiniprogram.SliderChange) {
    const idx = Number(e.currentTarget.dataset.idx)
    const val = Number(e.detail.value)
    const rollback = cloneParams(this.data.params)
    const params = buildParamsAfterSliderMove(rollback, idx, val)
    this.setData({ params })
    void this.commitSliderControl(idx, val, rollback)
  },

  async commitSliderControl(idx: number, val: number, rollbackParams: ControlParamRow[]) {
    const deviceId = this.data.deviceId
    if (!deviceId) return

    const custom = { showLoading: false, showError: false, showSuccess: false }
    this.setData({
      controlStatusText: '指令下发中，正在等待设备确认...',
      controlStatusType: 'working',
    })

    try {
      if (idx === 0) {
        const res = await DeviceApi.lightBrightnessSet(
          { deviceId, brightness: Math.round(val) },
          custom,
        )
        if (res.code !== 0) {
          throw new Error(res.msg || '亮度设置失败')
        }
        const commandId = res.data?.commandId
        if (!commandId) throw new Error('亮度设置失败：缺少命令ID')
        await waitCommandFinished(commandId)
      } else if (idx === 1) {
        const k = kelvinFromSlider(val)
        const mode = kelvinToColorTempMode(k)
        const res = await DeviceApi.lightColorTemp({ deviceId, colorTempMode: mode }, custom)
        if (res.code !== 0) {
          throw new Error(res.msg || '色温设置失败')
        }
        const commandId = res.data?.commandId
        if (!commandId) throw new Error('色温设置失败：缺少命令ID')
        await waitCommandFinished(commandId)
      } else if (idx === 2) {
        const res = await DeviceApi.volumeSet(
          { deviceId, percentage: Math.round(val) },
          custom,
        )
        if (res.code !== 0) {
          throw new Error(res.msg || '音量设置失败')
        }
        const commandId = res.data?.commandId
        if (!commandId) throw new Error('音量设置失败：缺少命令ID')
        await waitCommandFinished(commandId)
      }
      this.setData({
        controlStatusText: '设备执行成功',
        controlStatusType: 'success',
      })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '控制失败，请重试'
      wx.showToast({ title: msg, icon: 'none' })
      this.setData({ params: rollbackParams })
      this.setData({
        controlStatusText: msg,
        controlStatusType: 'error',
      })
    }
  },

  async onCapturePhoto() {
    const deviceId = this.data.deviceId
    if (!deviceId) {
      wx.showToast({ title: '缺少设备信息', icon: 'none' })
      return
    }
    if (this.data.photoBusy) return

    this.setData({ photoBusy: true })
    this.setData({
      controlStatusText: '拍照指令下发中，正在等待设备确认...',
      controlStatusType: 'working',
    })
    wx.showLoading({ title: '发送拍照指令…', mask: true })
    try {
      const res = await DeviceApi.capturePhoto(
        {
          deviceId,
          uploadUrl: CAPTURE_UPLOAD_URL_PLACEHOLDER,
          quality: 'high',
        },
        {
          showLoading: false,
          showError: false,
          showSuccess: false,
        },
      )
      if (res.code !== 0) {
        throw new Error(res.msg || '拍照指令发送失败')
      }
      const commandId = res.data?.commandId
      if (!commandId) {
        throw new Error('拍照指令发送失败：缺少命令ID')
      }
      await waitCommandFinished(commandId)
      this.setData({
        controlStatusText: '拍照指令已执行',
        controlStatusType: 'success',
      })
      wx.showToast({ title: '已发送拍照指令', icon: 'success' })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '拍照失败，请重试'
      wx.showToast({ title: msg, icon: 'none' })
      this.setData({
        controlStatusText: msg,
        controlStatusType: 'error',
      })
    } finally {
      try {
        wx.hideLoading()
      } catch {
        /* ignore */
      }
      this.setData({ photoBusy: false })
    }
  },
})
