import { DeviceApi } from '../../api/device'
import { clearBindFlowDraftState } from '../../utils/bind-flow-state'
import tcpClient from '../../utils/tcp-client'

const MIN_LOADING_MS = 3000

Page({
  data: {
    phase: 'loading' as 'loading' | 'done',
  },

  onLoad() {
    const startedAt = Date.now()
    void (async () => {
      const app = getApp<IAppOption>()
      const info = app.globalData.deviceInfo
      const code = info?.deviceCode

      if (code && code !== 'unknown-device') {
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
        } catch (e) {
          console.error('[BindResult] bindDevice', e)
        }
      } else {
        wx.showToast({
          title: '缺少有效设备码，无法加入设备列表，请重新扫码',
          icon: 'none',
        })
      }

      const elapsed = Date.now() - startedAt
      const rest = Math.max(0, MIN_LOADING_MS - elapsed)
      setTimeout(() => {
        this.setData({ phase: 'done' })
        tcpClient.close()
        console.log('[BindResult] TCP 连接已关闭')
      }, rest)
    })()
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
})
