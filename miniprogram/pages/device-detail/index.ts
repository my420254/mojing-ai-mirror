import { FIGMA_DEVICE_MIRROR_HERO } from '../../constants/figma-assets'

const MIRROR_SRC = FIGMA_DEVICE_MIRROR_HERO
const STAT_MAGIC_SRC = '/assets/images/device_detail_stat_magic.svg'
const STAT_TIME_SRC = '/assets/images/device_detail_stat_time.svg'
const NAV_BACK_SRC = '/assets/images/device_detail_nav_back.svg'
const ICON_BRIGHTNESS = '/assets/images/device_detail_icon_brightness.svg'
const ICON_COLORTEMP = '/assets/images/device_detail_icon_colortemp.svg'
const ICON_VOLUME = '/assets/images/device_detail_icon_volume.svg'
const ICON_WIFI = '/assets/images/device_detail_icon_wifi.svg'
const CHEVRON_SRC = '/assets/images/device_detail_chevron.svg'

/** 色温：slider 0–100 → 2700K–6500K */
function kelvinFromSlider(v: number): number {
  return Math.round(2700 + (v / 100) * (6500 - 2700))
}

function sliderFromKelvin(k: number): number {
  return Math.round(((k - 2700) / (6500 - 2700)) * 100)
}

/** 解析路由上的设备名：兼容明文中文与已编码的 name 参数 */
function parseDeviceNameFromQuery(raw?: string): string {
  if (!raw) return '卧室镜'
  try {
    if (/%[0-9A-Fa-f]{2}/.test(raw)) {
      return decodeURIComponent(raw)
    }
  } catch {
    /* ignore */
  }
  return raw
}

Page({
  data: {
    statusBarHeight: 0,
    scrollHeightPx: 500,
    deviceName: '卧室镜',
    mirrorSrc: MIRROR_SRC,
    statMagicSrc: STAT_MAGIC_SRC,
    statTimeSrc: STAT_TIME_SRC,
    navBackSrc: NAV_BACK_SRC,
    wifiIconSrc: ICON_WIFI,
    chevronSrc: CHEVRON_SRC,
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
        desc: '调节光线色温',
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
    ],
  },

  onLoad(options: Record<string, string>) {
    const win = wx.getSystemInfoSync()
    const statusBarHeight = win.statusBarHeight
    const navBlock = statusBarHeight + 54
    this.setData({
      statusBarHeight,
      scrollHeightPx: (win.windowHeight ?? 0) - navBlock,
      deviceName: parseDeviceNameFromQuery(options.name),
    })
  },

  goBack() {
    wx.navigateBack()
  },

  goWifi() {
    wx.navigateTo({ url: '/pages/wifi-setup/index' })
  },

  onSliderChange(e: WechatMiniprogram.SliderChange) {
    const idx = Number(e.currentTarget.dataset.idx)
    const val = e.detail.value
    const params = this.data.params.map((p, i) => {
      if (i !== idx) return p
      let value = p.value
      if (idx === 0) value = `${val}%`
      else if (idx === 1) value = `${kelvinFromSlider(val)}K`
      else value = `${val}%`
      return { ...p, value, sliderValue: val }
    })
    this.setData({ params })
  },
})
