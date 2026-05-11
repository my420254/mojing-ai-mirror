import DeviceApi, { type DeviceListItem } from '../../api/device'
import {
  type DeviceManageRow,
  persistDeviceNameForDeviceId,
  resolveDeviceDisplayName,
} from '../../utils/device-display-names'

const MIRROR_ICON = '/assets/images/device_manage_mirror.svg'
const MIRROR_ICON_SM = '/assets/images/device_manage_mirror_sm.svg'
const EDIT_ICON = '/assets/images/device_manage_edit.svg'
const EDIT_ICON_SM = '/assets/images/device_manage_edit_sm.svg'

/** 设备在线：status 1 或 MQTT 已连接 1（与 DeviceListRespVO 注释一致） */
function isDeviceOnline(it: Pick<DeviceListItem, 'status' | 'mqttStatus'>): boolean {
  return it.status === 1 || it.mqttStatus === 1
}

const HARDWARE_UNBIND_FAIL = '1_001_000_011'
const HARDWARE_UNBIND_TIMEOUT = '1_001_000_012'

function errorCodeToUnbindMsg(code: number, serverMsg?: string): string {
  const codeStr = String(code)
  if (codeStr === HARDWARE_UNBIND_FAIL) return serverMsg || '硬件侧解绑失败'
  if (codeStr === HARDWARE_UNBIND_TIMEOUT) return '设备未响应，请确认设备在线后重试'
  return serverMsg || '解绑失败'
}

function mapItemsToRows(items: DeviceListItem[], prev: DeviceManageRow[]): DeviceManageRow[] {
  return items.map((it, index) => {
    const deviceId = it.deviceId
    const prevRow = prev.find((p) => p.deviceId === deviceId)
    return {
      id: String(deviceId),
      deviceId,
      deviceCode: it.deviceCode ?? '',
      name: resolveDeviceDisplayName(deviceId, it.deviceName),
      connected: isDeviceOnline(it),
      compact: index > 0,
      actionBusy: prevRow?.actionBusy === true,
    }
  })
}

let statusPollTimer: ReturnType<typeof setInterval> | null = null

function clearStatusPollTimer() {
  if (statusPollTimer != null) {
    clearInterval(statusPollTimer)
    statusPollTimer = null
  }
}

Page({
  data: {
    statusBarHeight: 0,
    mirrorIconSrc: MIRROR_ICON,
    mirrorIconSmSrc: MIRROR_ICON_SM,
    editIconSrc: EDIT_ICON,
    editIconSmSrc: EDIT_ICON_SM,
    devices: [] as DeviceManageRow[],
    addBusy: false,
  },

  onLoad() {
    this.setData({
      statusBarHeight: wx.getSystemInfoSync().statusBarHeight,
    })
    void this.loadInitialDevices()
  },

  onShow() {
    clearStatusPollTimer()
    statusPollTimer = setInterval(() => {
      void this.pollRefreshDevices()
    }, 5000)
    void this.pollRefreshDevices()
  },

  onHide() {
    clearStatusPollTimer()
  },

  onUnload() {
    clearStatusPollTimer()
  },

  async loadInitialDevices(options?: { silent?: boolean }) {
    const silent = options?.silent === true
    if (!silent) {
      wx.showLoading({ title: '加载中', mask: true })
    }
    try {
      const res = await DeviceApi.getDeviceList({
        showLoading: false,
        showError: false,
      })
      if (res.code !== 0) {
        if (!silent) {
          wx.showToast({ title: res.msg || '加载设备列表失败', icon: 'none' })
        }
        this.setData({ devices: [] })
        return
      }
      const list = res.data ?? []
      this.setData({
        devices: mapItemsToRows(list, this.data.devices),
      })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '网络异常，请稍后重试'
      if (!silent) {
        wx.showToast({ title: msg, icon: 'none' })
      }
      this.setData({ devices: [] })
    } finally {
      if (!silent) {
        wx.hideLoading()
      }
    }
  },

  /**
   * 轮询：复用列表接口一次拉全量，更新在线状态（不展示全屏 loading）
   */
  async pollRefreshDevices() {
    try {
      const res = await DeviceApi.getDeviceList({
        showLoading: false,
        showError: false,
      })
      if (res.code !== 0 || !res.data) return
      this.setData({
        devices: mapItemsToRows(res.data, this.data.devices),
      })
    } catch {
      /* 轮询失败不打断用户 */
    }
  },

  setDeviceActionBusy(deviceId: number, busy: boolean) {
    const devices = this.data.devices.map((d) =>
      d.deviceId === deviceId ? { ...d, actionBusy: busy } : d,
    )
    this.setData({ devices })
  },

  goBack() {
    wx.navigateBack()
  },

  goDetail(e: WechatMiniprogram.TouchEvent) {
    const name = e.currentTarget.dataset.name as string | undefined
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!name || Number.isNaN(deviceId)) return
    wx.navigateTo({ url: `/pages/device-detail/index?name=${name}&deviceId=${deviceId}` })
  },

  onEditName(e: WechatMiniprogram.TouchEvent) {
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!deviceId || Number.isNaN(deviceId)) return
    const idx = this.data.devices.findIndex((d) => d.deviceId === deviceId)
    if (idx < 0) return
    const current = this.data.devices[idx].name

    wx.showModal({
      title: '修改设备名称',
      editable: true,
      placeholderText: '请输入设备名称',
      content: current,
      confirmText: '保存',
      cancelText: '取消',
      success: (res) => {
        if (!res.confirm) return
        const raw = (res.content || '').trim()
        if (!raw) {
          wx.showToast({ title: '名称不能为空', icon: 'none' })
          return
        }
        if (raw.length > 24) {
          wx.showToast({ title: '名称请控制在24字以内', icon: 'none' })
          return
        }
        try {
          const devices = this.data.devices.map((d: DeviceManageRow, i: number) =>
            i === idx ? { ...d, name: raw } : d,
          )
          this.setData({ devices })
          persistDeviceNameForDeviceId(deviceId, raw)
          wx.showToast({ title: '已保存', icon: 'success' })
        } catch (_e) {
          wx.showToast({ title: '保存失败', icon: 'none' })
        }
      },
    })
  },

  async onDisconnect(e: WechatMiniprogram.TouchEvent) {
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    const deviceCode = e.currentTarget.dataset.deviceCode as string | undefined
    if (!deviceId || Number.isNaN(deviceId)) return
    if (!deviceCode) {
      wx.showToast({ title: '设备编码缺失，请重试', icon: 'none' })
      return
    }
    const row = this.data.devices.find((d) => d.deviceId === deviceId)
    if (row?.actionBusy) return

    this.setDeviceActionBusy(deviceId, true)
    try {
      const res = await DeviceApi.unbindDeviceWithMqtt(deviceCode, undefined, {
        showLoading: false,
        showError: false,
        showSuccess: false,
      })
      if (res.code !== 0) {
        const errMsg = errorCodeToUnbindMsg(res.code, res.msg)
        wx.showToast({ title: errMsg, icon: 'none' })
        return
      }
      wx.showToast({ title: '已解绑', icon: 'success' })
      await this.loadInitialDevices({ silent: true })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '解绑失败，请重试'
      wx.showToast({ title: msg, icon: 'none' })
    } finally {
      this.setDeviceActionBusy(deviceId, false)
    }
  },

  /**
   * 「连接」：后端无单独唤醒接口时，拉取单设备状态以同步 UI（与轮询一致的数据源）
   */
  async onConnect(e: WechatMiniprogram.TouchEvent) {
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!deviceId || Number.isNaN(deviceId)) return
    const row = this.data.devices.find((d) => d.deviceId === deviceId)
    if (row?.actionBusy) return

    this.setDeviceActionBusy(deviceId, true)
    try {
      const res = await DeviceApi.getDeviceStatus(deviceId, {
        showLoading: false,
        showError: false,
      })
      if (res.code !== 0) {
        wx.showToast({ title: res.msg || '获取设备状态失败', icon: 'none' })
        return
      }
      const d = res.data
      if (!d) {
        wx.showToast({ title: '暂无设备状态', icon: 'none' })
        return
      }
      const connected = d.status === 1 || d.mqttStatus === 1
      const devices = this.data.devices.map((r) =>
        r.deviceId === deviceId
          ? {
              ...r,
              connected,
              name: resolveDeviceDisplayName(deviceId, d.deviceName || r.name),
            }
          : r,
      )
      this.setData({ devices })
      wx.showToast({
        title: connected ? '设备已在线' : '设备仍离线，请检查魔镜网络与电源',
        icon: 'none',
      })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '操作失败，请重试'
      wx.showToast({ title: msg, icon: 'none' })
    } finally {
      this.setDeviceActionBusy(deviceId, false)
    }
  },

  addDevice() {
    if (this.data.addBusy) return
    this.setData({ addBusy: true })
    try {
      wx.navigateTo({
        url: '/package-scan/pages/scan/index',
        complete: () => {
          this.setData({ addBusy: false })
        },
        fail: () => {
          this.setData({ addBusy: false })
          wx.showToast({ title: '无法打开扫码页', icon: 'none' })
        },
      })
    } catch (_e) {
      this.setData({ addBusy: false })
      wx.showToast({ title: '操作失败', icon: 'none' })
    }
  },
})
