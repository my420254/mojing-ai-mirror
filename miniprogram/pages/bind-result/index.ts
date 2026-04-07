import tcpClient from '../../utils/tcp-client'

Page({
  data: {
    phase: 'loading' as 'loading' | 'done',
  },

  onLoad() {
    setTimeout(() => {
      this.setData({ phase: 'done' })
      tcpClient.close()
      console.log('[BindResult] TCP 连接已关闭')
    }, 3000)
  },

  onUnload() {
    tcpClient.close()
  },

  onEnter() {
    wx.switchTab({ url: '/pages/chat/index' })
  },
})
