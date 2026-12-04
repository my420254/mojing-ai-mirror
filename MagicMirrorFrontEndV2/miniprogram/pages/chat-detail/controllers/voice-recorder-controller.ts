/** 过短视为误触，不进入上传 / STT */
export const VOICE_MIN_DURATION_MS = 500

export interface VoiceRecorderHost {
  data: {
    type: string
    genieChatNeedLogin: boolean
    genieSending: boolean
    showAttach: boolean
    voiceRecording: boolean
  }
  _recorderManager: WechatMiniprogram.RecorderManager | null
  _voiceFingerDown: boolean
  _voiceRecordStarted: boolean
  _voiceStartPending: boolean
  setData: (patch: { voiceRecording: boolean }) => void
  handleVoiceRecord: (tempFilePath: string, durationMs: number) => void
}

/**
 * 麦克风授权：已拒绝则弹窗引导 `wx.openSetting`；未请求过则 `wx.authorize`
 */
export function ensureRecordPermission(): Promise<boolean> {
  return new Promise((resolve) => {
    wx.getSetting({
      success: (res) => {
        const st = res.authSetting['scope.record']
        if (st === true) {
          resolve(true)
          return
        }
        if (st === false) {
          wx.showModal({
            title: '需要麦克风权限',
            content: '你此前拒绝了麦克风授权。使用语音输入需在设置中开启麦克风。',
            confirmText: '去设置',
            cancelText: '取消',
            success: (m) => {
              if (!m.confirm) {
                resolve(false)
                return
              }
              wx.openSetting({
                success: (s) => resolve(s.authSetting['scope.record'] === true),
                fail: () => resolve(false),
              })
            },
          })
          return
        }
        wx.authorize({
          scope: 'scope.record',
          success: () => resolve(true),
          fail: () => {
            wx.showModal({
              title: '需要麦克风权限',
              content: '使用语音输入需要麦克风权限，请在设置中开启。',
              confirmText: '去设置',
              cancelText: '取消',
              success: (m) => {
                if (!m.confirm) {
                  resolve(false)
                  return
                }
                wx.openSetting({
                  success: (s) => resolve(s.authSetting['scope.record'] === true),
                  fail: () => resolve(false),
                })
              },
            })
          },
        })
      },
      fail: () => resolve(false),
    })
  })
}

export function handleRecorderStop(
  host: VoiceRecorderHost,
  res: { tempFilePath: string; duration: number; fileSize?: number },
): void {
  wx.hideToast()
  host.setData({ voiceRecording: false })
  host._voiceRecordStarted = false
  const durationMs = typeof res.duration === 'number' ? res.duration : 0
  if (durationMs < VOICE_MIN_DURATION_MS) {
    wx.showToast({ title: '说话时间太短', icon: 'none' })
    return
  }
  const path = res.tempFilePath
  if (!path) return
  if (host.data.type === 'genie' && !host.data.genieChatNeedLogin) {
    host.handleVoiceRecord(path, durationMs)
  }
}

export function beginVoiceTouch(host: VoiceRecorderHost): void {
  if (
    host.data.type !== 'genie'
    || host.data.genieChatNeedLogin
    || host.data.genieSending
    || host.data.showAttach
  ) {
    return
  }
  host._voiceFingerDown = true
  host._voiceStartPending = true
  void tryStartVoiceRecord(host)
}

export async function tryStartVoiceRecord(host: VoiceRecorderHost): Promise<void> {
  if (
    host.data.type !== 'genie'
    || host.data.genieChatNeedLogin
    || host.data.genieSending
  ) {
    host._voiceStartPending = false
    return
  }
  const ok = await ensureRecordPermission()
  if (!host._voiceFingerDown || !host._voiceStartPending) return
  if (!ok) {
    host._voiceStartPending = false
    return
  }
  const rm = host._recorderManager
  if (!rm) return
  try {
    /**
     * 真机上 `mp3` + 自定义 sampleRate/encodeBitRate 常触发 onError；
     * `aac` + 仅 duration 兼容性最好（与微信文档推荐一致）。
     */
    rm.start({
      duration: 60000,
      format: 'aac',
    })
  } catch (e) {
    console.error('[chat-detail] recorder.start', e)
    host._voiceStartPending = false
    wx.showToast({ title: '无法启动录音', icon: 'none' })
  }
}

export function endVoiceTouch(host: VoiceRecorderHost): void {
  host._voiceFingerDown = false
  if (!host._voiceRecordStarted) {
    host._voiceStartPending = false
    return
  }
  wx.hideToast()
  host.setData({ voiceRecording: false })
  try {
    host._recorderManager?.stop()
  } catch (err) { console.debug('[voice-recorder-controller]', err) }
}
