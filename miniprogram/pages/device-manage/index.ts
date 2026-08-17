import DeviceApi, {
  forgetDeviceLocalAliases,
  type DeviceListItem,
  type DeviceUnbindHardwareCleanupStatus,
} from '../../api/device'
import {
  type DeviceManageRow,
  persistDeviceNameForDeviceId,
  removeStoredDisplayNameForDeviceId,
  resolveDeviceDisplayName,
} from '../../utils/device-display-names'
import { clearBindFlowDraftState } from '../../utils/bind-flow-state'

const MIRROR_ICON = '/assets/images/device_manage_mirror.svg'
const MIRROR_ICON_SM = '/assets/images/device_manage_mirror_sm.svg'
const EDIT_ICON = '/assets/images/device_manage_edit.svg'
const EDIT_ICON_SM = '/assets/images/device_manage_edit_sm.svg'

/** 设备在线：status 1 或 MQTT 已连接 1（与 DeviceListRespVO 注释一致） */
function isDeviceOnline(it: Pick<DeviceListItem, 'status' | 'mqttStatus'>): boolean {
  return it.status === 1 || it.mqttStatus === 1
}

function confirmUnbind(row: DeviceManageRow): Promise<boolean> {
  const content = row.connected
    ? `解绑后，${row.name}会清除当前账号和 WiFi 配置，并重新开启配网热点。`
    : `${row.name}当前离线。云端可以解除绑定，但设备可能收不到清理命令，之后可能需要重启或手动清理配网信息。`
  return new Promise((resolve) => {
    wx.showModal({
      title: '确认解绑设备',
      content,
      confirmText: '确认解绑',
      confirmColor: '#c56f63',
      cancelText: '取消',
      success: (res) => resolve(res.confirm),
      fail: () => resolve(false),
    })
  })
}

function hardwareCleanupConfirmed(status: DeviceUnbindHardwareCleanupStatus): boolean {
  return status === 'ack_success' || status === 'completed'
}

function mapItemsToRows(items: DeviceListItem[], prev: DeviceManageRow[]): DeviceManageRow[] {
  return items.map((it, index) => {
    const deviceId = it.deviceId
    const prevRow = prev.find((p) => p.deviceId === deviceId)
    return {
      id: String(deviceId),
      deviceId,
      backendDeviceId: it.backendDeviceId,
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

  async onUnbind(e: WechatMiniprogram.TouchEvent) {
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!deviceId || Number.isNaN(deviceId)) return
    const row = this.data.devices.find((d) => d.deviceId === deviceId)
    if (!row || row.actionBusy) return
    if (!row.backendDeviceId) {
      wx.showToast({ title: '设备标识缺失，请刷新后重试', icon: 'none' })
      return
    }
    this.setDeviceActionBusy(deviceId, true)
    if (!await confirmUnbind(row)) {
      this.setDeviceActionBusy(deviceId, false)
      return
    }

    try {
      const res = await DeviceApi.unbindDevice(row.backendDeviceId, {
        showLoading: true,
        showError: false,
        showSuccess: false,
      })
      if (res.code !== 0) {
        wx.showModal({
          title: '解绑失败',
          content: res.msg || res.message || '解绑失败，请稍后重试',
          showCancel: false,
        })
        return
      }

      const cleanupStatus = res.data?.hardwareCleanupStatus ?? 'unknown'
      clearBindFlowDraftState()
      forgetDeviceLocalAliases(deviceId, row.backendDeviceId, row.deviceCode)
      removeStoredDisplayNameForDeviceId(deviceId)
      await this.loadInitialDevices({ silent: true })

      if (hardwareCleanupConfirmed(cleanupStatus)) {
        wx.showModal({
          title: '解绑成功',
          content: '魔镜已确认清除当前账号和 WiFi 配置，正在重新开启配网热点。',
          showCancel: false,
          confirmText: '知道了',
        })
      } else {
        const pending = cleanupStatus === 'pending'
        const failed = cleanupStatus === 'ack_failed'
        wx.showModal({
          title: '云端已解绑',
          content: pending
            ? '云端已解绑，设备尚未确认清理完成。请查看是否出现 MoJing_ 开头的热点；如未出现，请稍后重启魔镜再看一次。'
            : failed
              ? '设备返回了清理失败。请重启魔镜并确认是否出现 MoJing_ 开头的热点；如未出现，请手动清理设备配网信息。'
              : '没有收到设备清理成功回执。请确认是否出现 MoJing_ 开头的热点；如未出现，请重启魔镜或手动清理设备配网信息。',
          showCancel: false,
          confirmText: '知道了',
        })
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '解绑失败，请重试'
      wx.showModal({ title: '解绑失败', content: msg, showCancel: false })
    } finally {
      this.setDeviceActionBusy(deviceId, false)
    }
  },

  addDevice() {
    if (this.data.addBusy) return
    this.setData({ addBusy: true })
    try {
      wx.navigateTo({
        url: '/pages/bind-mirror/index',
        complete: () => {
          this.setData({ addBusy: false })
        },
        fail: () => {
          this.setData({ addBusy: false })
          wx.showToast({ title: '无法打开添加设备页面', icon: 'none' })
        },
      })
    } catch (_e) {
      this.setData({ addBusy: false })
      wx.showToast({ title: '操作失败', icon: 'none' })
    }
  },
})
