import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import {
  CHAT_DETAIL_DEVICE_IMAGE,
  CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON,
  CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON,
  CHAT_DETAIL_REPORT_IMAGE,
} from '../../constants/ui-assets'
import {
  ChatApi,
  type ApiResponse,
  type ChatAgentMessageSendReqVO,
  type ChatImageUploadRespVO,
  type ChatMessageVO,
} from '../../api/chat'
import {
  createAiProtocolStream,
  formatChatHistoryAiPlainText,
  type AiProtocolStreamMessage,
} from '../../utils/ai-protocol-stream'
import DeviceApi from '../../api/device'
import { mapDeviceListToSheetItems } from '../../utils/device-display-names'
import { setGenieLastReadMessageId } from '../../utils/genie-read-state'
import { getStoredUserDisplayName, substituteUserPlaceholders } from '../../utils/user-info'
import { getAccessToken } from '../../utils/request'

/** 与 pages/chat/index 一致，用于 /chat/history */
const MOJING_CHAT_SESSION_STORAGE_KEY = 'mojing-chat-active-session-id'

/** 过短视为误触，不进入上传 / STT */
const VOICE_MIN_DURATION_MS = 500

/**
 * 麦克风授权：已拒绝则弹窗引导 `wx.openSetting`；未请求过则 `wx.authorize`
 */
function ensureRecordPermission(): Promise<boolean> {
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

/** 魔镜发图 upload 目标上限，超出则继续降 `wx.compressImage` 的 quality */
const MAX_CHAT_IMAGE_UPLOAD_BYTES = 500 * 1024
/** 优先 80，仍超限则逐级降质（仅对 JPG 等生效，见微信文档） */
const CHAT_IMAGE_COMPRESS_QUALITIES: readonly number[] = [80, 65, 50, 35]

function getLocalFileSizeBytes(filePath: string): Promise<number> {
  return new Promise((resolve) => {
    try {
      wx.getFileSystemManager().getFileInfo({
        filePath,
        success: (r) => resolve(typeof r.size === 'number' ? r.size : 0),
        fail: () => resolve(0),
      })
    } catch {
      resolve(0)
    }
  })
}

function compressImageOnce(src: string, quality: number): Promise<string> {
  return new Promise((resolve) => {
    wx.compressImage({
      src,
      quality,
      success: (res) => resolve(res.tempFilePath || src),
      fail: () => resolve(src),
    })
  })
}

/**
 * `chooseMedia` 已用 compressed 后，再用 `compressImage` 压到约 80 质量；
 * 若仍大于 500KB，按 CHAT_IMAGE_COMPRESS_QUALITIES 继续降质，尽量控制上传体积。
 */
async function compressImageForChatUpload(src: string): Promise<string> {
  let path = src
  for (let i = 0; i < CHAT_IMAGE_COMPRESS_QUALITIES.length; i++) {
    const q = CHAT_IMAGE_COMPRESS_QUALITIES[i]
    path = await compressImageOnce(path, q)
    const bytes = await getLocalFileSizeBytes(path)
    if (bytes === 0 || bytes <= MAX_CHAT_IMAGE_UPLOAD_BYTES) {
      break
    }
  }
  return path
}

/** 从上传接口 JSON 取出远端图片地址（禁止把本地路径写入 send） */
function pickUploadedImageUrl(data: ChatImageUploadRespVO | undefined): string {
  if (!data) return ''
  const fromUrl = String(data.imageUrl || '').trim()
  if (fromUrl) return fromUrl
  const fid = String(data.fileId || '').trim()
  if (fid) {
    console.error(
      '[chat-detail] upload 响应仅有 fileId，缺少可请求的 http(s) imageUrl，请在后端返回直链或在前端配置 fileId→URL 规则',
      fid,
    )
  }
  return ''
}

const MAX_REASONABLE_URL_LEN = 8192
const MAX_REASONABLE_TEXT_LEN = 32000

/** 确保 send 里不会出现 wxfile / base64 / 本地路径，避免 HTTP/2 大包或网关错误 */
function assertSafeImageSendPayload(
  payload: Pick<ChatAgentMessageSendReqVO, 'content' | 'imageUrl'>,
  localTempPath: string,
): void {
  const imageUrl = String(payload.imageUrl || '').trim()
  const content = payload.content != null ? String(payload.content) : ''

  if (!imageUrl) {
    throw new Error('imageUrl 为空，请检查 upload 响应中的 imageUrl')
  }
  if (imageUrl.length > MAX_REASONABLE_URL_LEN) {
    throw new Error(`imageUrl 过长（${imageUrl.length}），疑似 Base64，应为短链接`)
  }
  if (imageUrl === localTempPath || /wxfile:\/\//i.test(imageUrl) || /^file:\/\//i.test(imageUrl)) {
    throw new Error('imageUrl 不能使用本地临时路径')
  }
  if (/^data:/i.test(imageUrl)) {
    throw new Error('imageUrl 不能为 data: Base64')
  }
  if (content.length > MAX_REASONABLE_TEXT_LEN) {
    throw new Error('content 过长，疑似误塞入图片数据')
  }
  if (/^data:/i.test(content) || /wxfile:\/\//i.test(content)) {
    throw new Error('content 不能包含本地路径或 data: 数据')
  }
}

function logSendMessageStreamPayload(payload: ChatAgentMessageSendReqVO, label: string) {
  const clip = (s: string | undefined, max: number) => {
    if (s == null) return '(undefined)'
    if (s.length <= max) return s
    return `${s.slice(0, max)}…[len=${s.length}]`
  }
  const imageUrl = payload.imageUrl || ''
  const content = payload.content ?? ''
  console.log(`[chat-detail] ${label} sendMessageStream 最终 payload（字段摘要）:`, {
    sessionId: payload.sessionId,
    messageType: payload.messageType,
    content: clip(content, 200),
    contentLength: content.length,
    imageUrl: clip(imageUrl, 240),
    imageUrlLength: imageUrl.length,
    analysisId: payload.analysisId,
  })
  console.log(
    `[chat-detail] ${label} sendMessageStream 最终 payload JSON:`,
    JSON.stringify(payload),
  )
}

/** 首条 Bot 文案中的 {username}/{nickname} 等与本地昵称对齐（无昵称时用「你」） */
function applyFirstAiWelcomeNickname(messages: ChatMessage[]): ChatMessage[] {
  const idx = messages.findIndex((m) => m.role === 'ai')
  if (idx < 0) return messages
  const m = messages[idx]
  const raw = String(m.content || '')
  const next = substituteUserPlaceholders(raw, getStoredUserDisplayName())
  if (next === raw) return messages
  const copy = messages.slice()
  copy[idx] = { ...m, content: next }
  return copy
}

function mapHistoryVosToMessages(rows: ChatMessageVO[]): ChatMessage[] {
  return (rows || []).map((m, i) => {
    const isUser = m.senderType === 'user'
    let content = (m.content || '').trim()
    if (!content && m.voiceText) content = m.voiceText
    if (!content && (m.imageUrl || m.messageType === 'image')) content = '[图片]'
    if (!content && m.voiceUrl) content = '[语音]'
    // 落库 AI 文本常含魔镜协议标记；流式已剥除，历史需同样清洗（与 mojing-uniapp loadHistoryMessages 结构化分支对齐）
    if (!isUser && content) {
      content = formatChatHistoryAiPlainText(content, m.messageType)
    }

    const base: ChatMessage = {
      role: isUser ? 'user' : 'ai',
      msgKey: m.messageId || `hist-${i}`,
      showThinking: false,
      thinkingOpen: false,
    }

    if (isUser && (m.imageUrl || m.messageType === 'image')) {
      return {
        ...base,
        msgType: 'image',
        imageUrl: m.imageUrl || '',
        content: content || ' ',
      }
    }

    return {
      ...base,
      msgType: 'text',
      content: content || ' ',
    }
  })
}

interface ChatMessage {
  role: 'ai' | 'user' | 'analysis'
  /** 列表项稳定 key */
  msgKey?: string
  /** 用户消息类型：图片 / 文本（用于 WXML 分支） */
  msgType?: 'text' | 'image'
  content?: string
  /** 用户发送的图片（本地临时路径） */
  imageUrl?: string
  /** 分析卡片内标题下的说明文案 */
  cardIntro?: string
  showThinking?: boolean
  thinkingOpen?: boolean
  /** 图片消息：upload 完成至 SSE 首包前，展示桥接文案 + 闪烁 loading */
  showImageSseLoading?: boolean
  /** SSE 流中正处于 <think> 块内，显示思考中动画 */
  thinkingActive?: boolean
  results?: Array<{ label: string; value: string; color: string }>
  advice?: string
}

/** Figma 368:5161 — 魔镜精灵（包内 PNG，见 figma-assets） */
const FAIRY_AVATAR_SRC = FIGMA_FAIRY_AVATAR

/** 与首页对话列表 `pages/chat` 中 report / device 头像一致（包内资源） */
const REPORT_IMAGE_SRC = CHAT_DETAIL_REPORT_IMAGE
const DEVICE_IMAGE_SRC = CHAT_DETAIL_DEVICE_IMAGE
const DEVICE_SHEET_SPARK_ICON = CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON
const DEVICE_SHEET_GEAR_ICON = CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON

interface DeviceSheetItem {
  id: string
  name: string
  connected: boolean
}

interface ChatConfig {
  title: string
  subtitle: string
  placeholder: string
  messages: ChatMessage[]
}

const chatConfig: Record<string, ChatConfig> = {
  genie: {
    title: '魔镜精灵',
    subtitle: '由魔镜精灵施法生成',
    placeholder: '问问魔镜精灵',
    /** 首屏消息由 GET /chat/history 填充；勿在此写占位会话（会先闪假数据） */
    messages: [],
  },
  report: {
    title: '深度报告',
    subtitle: '内容由AI生成',
    placeholder: '问问深度报告',
    messages: [
      {
        role: 'ai',
        content: '你好！我是深度报告助手，可以为你提供详细的皮肤分析报告。有什么想了解的吗？',
        showThinking: true,
        thinkingOpen: false,
      },
    ],
  },
  device: {
    title: '设备管理',
    subtitle: '由魔镜精灵施法生成',
    placeholder: '问问设备管理',
    messages: [],
  },
}

Page({
  /**
   * 最近一次魔镜精灵发送开始时间（ms）。用于判断：异步 getHistory 若在本次发送之后才结束，则不应 setData，以免冲掉流式 UI。
   */
  _genieLastSendAt: 0,
  /** 防止连续点开多张图时异步 getImageInfo 乱序写回 */
  _previewOpenToken: '',
  _recorderManager: null as WechatMiniprogram.RecorderManager | null,
  _voiceFingerDown: false,
  _voiceRecordStarted: false,
  _voiceStartPending: false,

  data: {
    statusBarHeight: 0,
    safeAreaBottom: 24,
    type: 'genie' as string,
    title: '',
    subtitle: '',
    fairyAvatarSrc: FAIRY_AVATAR_SRC,
    reportImageSrc: REPORT_IMAGE_SRC,
    deviceImageSrc: DEVICE_IMAGE_SRC,
    placeholder: '',
    messages: [] as ChatMessage[],
    inputValue: '',
    scrollToId: '',
    /** 消息区高度（px），避免开发者工具里 calc(100vh) 与 Skyline 导致列表高度为 0 */
    msgListHeightPx: 400,
    showAttach: false,
    /** 相机/相册「唤醒」说明弹窗（点击拍摄照片 / 上传照片后展示） */
    showCameraModal: false,
    permType: 'camera' as 'camera' | 'album',
    showMenu: false,
    showDeviceList: false,
    /** Figma 360:2866 全屏图片预览 */
    showImagePreview: false,
    previewImageSrc: '',
    /** 预览相框 / 图片显示尺寸（px，由图片真实比例在可视区内等比算出） */
    previewFrameStyle: '',
    previewImgStyle: '',
    /** 避让微信胶囊，避免导航栏右侧按钮被挡 */
    navRightPadding: 16,
    deviceSparkIcon: DEVICE_SHEET_SPARK_ICON,
    deviceGearIcon: DEVICE_SHEET_GEAR_ICON,
    deviceList: [] as DeviceSheetItem[],
    /** 魔镜精灵：正在请求 SSE，防止重复发送 */
    genieSending: false,
    /** 魔镜精灵：正在拉取 /chat/history，首屏不展示 chatConfig 占位假数据 */
    historyLoading: false,
    /** 魔镜精灵：未登录时展示登录引导，禁止发消息 */
    genieChatNeedLogin: false,
    /** 魔镜精灵：长按麦克风录音中 */
    voiceRecording: false,
    /** 键盘弹起高度（px），用于将 input-bar 上移至键盘上方 */
    keyboardBottom: 0,
    /** 消息列表基准高度（键盘收起时），用于键盘弹起/收起时恢复 */
    msgListBaseHeightPx: 400,
  },

  onLoad(options: Record<string, string>) {
    const type = (options.type || 'genie') as string
    const config = chatConfig[type] || chatConfig.genie
    const win = wx.getSystemInfoSync()
    const { statusBarHeight, safeArea, screenHeight, windowWidth: ww } = win
    const windowWidth = typeof ww === 'number' ? ww : 375
    const safeAreaBottom = safeArea ? screenHeight - safeArea.bottom : 24

    const menu = wx.getMenuButtonBoundingClientRect()
    const navRightPadding = Math.max(
      16,
      Math.round(windowWidth - menu.left + 8),
    )

    const NAV_BAR_PX = 60
    const INPUT_STRIP_PX = 116
    const screenH = win.screenHeight || win.windowHeight || 667
    const msgListHeightPx = Math.max(
      120,
      Math.floor(screenH - statusBarHeight - NAV_BAR_PX - INPUT_STRIP_PX),
    )

    const isGenie = type === 'genie'
    const genieLoggedIn = Boolean(getAccessToken())
    const genieChatNeedLogin = isGenie && !genieLoggedIn
    const messages = isGenie
      ? []
      : (config.messages || []).map((m, i) => ({
          ...m,
          msgKey: m.msgKey || `init-${i}`,
        }))

    this.setData({
      statusBarHeight,
      safeAreaBottom: Math.max(safeAreaBottom, 8),
      navRightPadding,
      msgListHeightPx,
      msgListBaseHeightPx: msgListHeightPx,
      type,
      ...config,
      messages,
      genieChatNeedLogin,
      historyLoading: isGenie && genieLoggedIn,
      deviceList: [],
    })

    // 魔镜精灵：已登录才拉历史；未登录仅展示登录引导（report/device 仍用本地占位）
    if (isGenie && genieLoggedIn) {
      void this.loadChatHistoryForGenie()
    }

    const rm = wx.getRecorderManager()
    this._recorderManager = rm
    rm.onStart(() => {
      if (!this._voiceFingerDown) {
        try {
          rm.stop()
        } catch {
          /* 尚未就绪时 stop 可能无效，忽略 */
        }
        return
      }
      this._voiceRecordStarted = true
      this._voiceStartPending = false
      this.setData({ voiceRecording: true })
      wx.showToast({ title: '正在录音…', icon: 'none', duration: 60000 })
    })
    rm.onStop((res) => {
      this._onRecorderManagerStop(res)
    })
    rm.onError((err) => {
      console.error('[chat-detail] RecorderManager.onError', err)
      wx.hideToast()
      this._voiceRecordStarted = false
      this._voiceStartPending = false
      this.setData({ voiceRecording: false })
      const msg = err && typeof (err as WechatMiniprogram.GeneralCallbackResult).errMsg === 'string'
        ? (err as WechatMiniprogram.GeneralCallbackResult).errMsg
        : ''
      const title =
        /not support|不支持|fail system|interrupted|operate.*too\s*frequent/i.test(msg)
          ? '当前机型请尝试松手稍等再录'
          : /auth|deny|permission|authorize/i.test(msg)
            ? '请允许麦克风权限后重试'
            : '录音失败，请长按麦克风说话'
      wx.showToast({ title, icon: 'none' })
    })
  },

  onUnload() {
    wx.hideToast()
    try {
      if (this._voiceRecordStarted && this._recorderManager) {
        this._recorderManager.stop()
      }
    } catch {
      /* ignore */
    }
    this._voiceRecordStarted = false
    this._voiceFingerDown = false
    this._voiceStartPending = false
  },

  _onRecorderManagerStop(res: { tempFilePath: string; duration: number; fileSize?: number }) {
    wx.hideToast()
    this.setData({ voiceRecording: false })
    this._voiceRecordStarted = false
    const durationMs = typeof res.duration === 'number' ? res.duration : 0
    if (durationMs < VOICE_MIN_DURATION_MS) {
      wx.showToast({ title: '说话时间太短', icon: 'none' })
      return
    }
    const path = res.tempFilePath
    if (!path) return
    if (this.data.type === 'genie' && !this.data.genieChatNeedLogin) {
      this.handleVoiceRecord(path, durationMs)
    }
  },

  /**
   * TODO：将本地录音交给后端 STT 或直接随会话发送。
   * - 上传：`ChatApi.uploadVoice({ filePath, duration: 秒, sessionId })` → `POST /chat/voice/upload`
   * - 发消息：`ChatApi.sendMessageStream({ sessionId, messageType: 'voice', voiceUrl, voiceDuration, content? })`
   * - 若接口返回 `voiceText`，可像文本一样展示或再发给 Agent
   */
  handleVoiceRecord(_tempFilePath: string, _durationMs: number) {
    // 对接后端前无 UI；需要联调时删除下方 void 并接入上传 / SSE
    void _tempFilePath
    void _durationMs
  },

  onVoiceTouchStart() {
    if (
      this.data.type !== 'genie' ||
      this.data.genieChatNeedLogin ||
      this.data.genieSending ||
      this.data.showAttach
    ) {
      return
    }
    this._voiceFingerDown = true
    this._voiceStartPending = true
    void this._tryStartVoiceRecord()
  },

  async _tryStartVoiceRecord() {
    if (
      this.data.type !== 'genie' ||
      this.data.genieChatNeedLogin ||
      this.data.genieSending
    ) {
      this._voiceStartPending = false
      return
    }
    const ok = await ensureRecordPermission()
    if (!this._voiceFingerDown || !this._voiceStartPending) return
    if (!ok) {
      this._voiceStartPending = false
      return
    }
    const rm = this._recorderManager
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
      this._voiceStartPending = false
      wx.showToast({ title: '无法启动录音', icon: 'none' })
      return
    }
    // 须等 onStart 再置 _voiceRecordStarted / 展示「正在录音」，避免未就绪就 stop 导致失败
  },

  onVoiceTouchEnd() {
    this._voiceFingerDown = false
    if (!this._voiceRecordStarted) {
      this._voiceStartPending = false
      return
    }
    wx.hideToast()
    this.setData({ voiceRecording: false })
    try {
      this._recorderManager?.stop()
    } catch {
      /* ignore */
    }
  },

  onVoiceTouchCancel() {
    this.onVoiceTouchEnd()
  },

  /**
   * GET /chat/history —— 需登录；sessionId 来自缓存或会话列表。
   * 若此前仅在 chat 首页而未写入 sessionId，会先 listSessions 再拉历史。
   */
  async loadChatHistoryForGenie() {
    console.log('开始拉取历史记录')
    const loadStartedAt = Date.now()
    try {
      let sessionId = ''
      try {
        const s = wx.getStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY)
        if (typeof s === 'string' && s) sessionId = s
      } catch {
        /* ignore */
      }

      if (!sessionId) {
        const listRes = await ChatApi.listSessions(
          { pageNo: 1, pageSize: 10, type: 0 },
          { showLoading: false, showError: false, auth: true },
        )
        if (listRes.code === 0 && listRes.data?.list?.length) {
          const first = listRes.data.list.find((x) => x.sessionId)
          sessionId = first?.sessionId || ''
          if (sessionId) {
            try {
              wx.setStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY, sessionId)
            } catch {
              /* ignore */
            }
          }
        }
      }

      if (!sessionId) {
        console.warn('[chat-detail] 无可用 sessionId，展示空会话')
        this.setData({ historyLoading: false })
        return
      }

      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: 1, pageSize: 100 },
        { showLoading: false, showError: false, auth: true },
      )

      if (histRes.code !== 0) {
        console.warn('[chat-detail] getHistory 业务码非 0', histRes.code, histRes.msg)
        this.setData({ historyLoading: false })
        return
      }

      const list = histRes.data?.list
      if (!list?.length) {
        console.log('[chat-detail] 历史为空')
        this.setData({ historyLoading: false })
        return
      }

      // 若在本次拉取「开始之后」用户点了发送，则本段异步结束时不得覆盖流式界面
      if (this._genieLastSendAt > loadStartedAt) {
        console.warn(
          '[chat-detail] 跳过本次 getHistory 的 setData（发送晚于本次拉取开始，避免覆盖流式结果）；发送结束后会再拉一次',
        )
        this.setData({ historyLoading: false })
        return
      }

      // 后端按 sendTime 倒序分页，前端按聊天时间正序展示（上旧下新）
      const chronological = [...list].reverse()
      const messages = applyFirstAiWelcomeNickname(mapHistoryVosToMessages(chronological))
      const newest = list[0]
      if (newest?.messageId) {
        setGenieLastReadMessageId(newest.messageId)
      }
      this.setData({
        messages,
        historyLoading: false,
        scrollToId: messages.length ? `msg-${messages.length - 1}` : '',
      })
    } catch (e) {
      console.error('[chat-detail] loadChatHistoryForGenie 异常', e)
      this.setData({ historyLoading: false })
    }
  },

  onShow() {
    if (this.data.type === 'genie') {
      const loggedIn = Boolean(getAccessToken())
      if (!loggedIn) {
        this.setData({
          genieChatNeedLogin: true,
          historyLoading: false,
          messages: [],
          genieSending: false,
          inputValue: '',
          showAttach: false,
        })
      } else {
        const wasNeedLogin = this.data.genieChatNeedLogin
        this.setData({ genieChatNeedLogin: false })
        if (wasNeedLogin) {
          this.setData({ historyLoading: true })
          void this.loadChatHistoryForGenie()
        } else if (this.data.messages.length && !this.data.historyLoading) {
          // 从「编辑昵称」等返回时本地 userInfo 已更新，重跑首条 Bot 占位符替换
          const next = applyFirstAiWelcomeNickname(
            this.data.messages.map((m) => ({ ...m })),
          )
          const firstAiIdx = next.findIndex((m) => m.role === 'ai')
          const prevFirstAiIdx = this.data.messages.findIndex((m) => m.role === 'ai')
          if (
            firstAiIdx >= 0 &&
            prevFirstAiIdx >= 0 &&
            next[firstAiIdx].content !== this.data.messages[prevFirstAiIdx].content
          ) {
            this.setData({ messages: next })
          }
        }
      }
    }
    void this.refreshDeviceSheetList()

    // 实时监听键盘高度变化，在键盘动画过程中同步上移 input-bar，消除 bindfocus 的弹出延迟。
    // onKeyboardHeightChange 会在整个动画期间持续回调（高度从 0 → 最终值），
    // 使输入框与键盘保持同步；键盘收起时 height=0，自动归位。
    wx.onKeyboardHeightChange((res) => {
      const height = res.height
      const updates: Record<string, number> = { keyboardBottom: height }
      if (height === 0) {
        updates.msgListHeightPx = this.data.msgListBaseHeightPx
      }
      this.setData(updates)
    })
  },

  /** 与设备管理页同源：拉取用户设备列表供底部设备条使用 */
  async refreshDeviceSheetList() {
    try {
      const res = await DeviceApi.getDeviceList({ showLoading: false, showError: false })
      if (res.code === 0 && res.data?.length) {
        this.setData({ deviceList: mapDeviceListToSheetItems(res.data) })
      } else if (res.code === 0) {
        this.setData({ deviceList: [] })
      }
    } catch {
      /* 忽略，保留上次 deviceList */
    }
  },

  /**
   * 离开会话页时把「已读到最新」同步到本地，避免首页未读角标不消；
   * （进入时已在 loadChatHistoryForGenie 写入；此处覆盖用户停留期间产生的新消息。）
   */
  onHide() {
    // 页面隐藏时注销键盘监听，防止在其他页面误触发
    wx.offKeyboardHeightChange()
    if (this.data.type === 'genie' && getAccessToken()) {
      void this.syncGenieLastReadFromServer()
    }
  },

  /** 跳转激活页登录，成功后返回本页（activate `from=chat`） */
  goLoginForChat() {
    wx.navigateTo({ url: '/pages/activate/index?from=chat' })
  },

  async syncGenieLastReadFromServer() {
    try {
      if (!getAccessToken()) return
      let sessionId = ''
      try {
        const s = wx.getStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY)
        if (typeof s === 'string' && s) sessionId = s
      } catch {
        return
      }
      if (!sessionId) return
      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: 1, pageSize: 1 },
        { showLoading: false, showError: false, auth: true },
      )
      const id = histRes.data?.list?.[0]?.messageId
      if (id) setGenieLastReadMessageId(id)
    } catch {
      /* ignore */
    }
  },

  /**
   * 键盘弹起：keyboardBottom 已由 wx.onKeyboardHeightChange 实时更新，此处仅压缩消息列
   * 高度（一次性），并滚动至最新消息，确保最新内容在键盘上方可见。
   */
  onInputFocus(e: WechatMiniprogram.InputFocus) {
    const keyboardHeight = (e.detail as { height?: number }).height || 0
    if (keyboardHeight <= 0) return
    const newHeight = Math.max(100, this.data.msgListBaseHeightPx - keyboardHeight)
    this.setData({ msgListHeightPx: newHeight })
    const msgs = this.data.messages as { role: string }[]
    if (msgs.length) {
      setTimeout(() => {
        this.setData({ scrollToId: `msg-${msgs.length - 1}` })
      }, 80)
    }
  },

  /**
   * 键盘收起：恢复消息列高度；keyboardBottom 由 onKeyboardHeightChange(height=0) 自动归零。
   * 此处作为安全兜底同步重置。
   */
  onInputBlur() {
    this.setData({
      keyboardBottom: 0,
      msgListHeightPx: this.data.msgListBaseHeightPx,
    })
  },

  goBack() {
    wx.navigateBack()
  },

  toggleThinking(e: WechatMiniprogram.TouchEvent) {
    const idx = e.currentTarget.dataset.idx as number
    const key = `messages[${idx}].thinkingOpen`
    this.setData({ [key]: !this.data.messages[idx].thinkingOpen })
  },

  onInput(e: WechatMiniprogram.Input) {
    this.setData({ inputValue: e.detail.value })
  },

  onSend() {
    const text = this.data.inputValue.trim()
    if (!text) return

    if (this.data.type === 'genie') {
      if (this.data.genieChatNeedLogin) {
        wx.showToast({ title: '请先登录后再发送', icon: 'none' })
        return
      }
      if (this.data.genieSending) return
      void this.sendGenieTextMessage(text)
      return
    }

    const messages = [
      ...this.data.messages,
      {
        role: 'user' as const,
        msgType: 'text' as const,
        msgKey: `txt-${Date.now()}`,
        content: text,
      },
    ]
    this.setData({
      messages,
      inputValue: '',
      scrollToId: `msg-${messages.length - 1}`,
    })
  },

  /**
   * 魔镜精灵：POST /chat/message/send（SSE），终端/Network 可看到 wx.request
   */
  async sendGenieTextMessage(text: string) {
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再发送', icon: 'none' })
      this.setData({ genieChatNeedLogin: true, messages: [] })
      return
    }
    console.log('[chat-detail] 发送消息，调用 /chat/message/send', text)
    this._genieLastSendAt = Date.now()
    this.setData({ genieSending: true })

    const userMsg: ChatMessage = {
      role: 'user',
      msgType: 'text',
      msgKey: `txt-${Date.now()}`,
      content: text,
    }
    const baseMessages = [...this.data.messages, userMsg]
    this.setData({
      messages: baseMessages,
      inputValue: '',
      scrollToId: `msg-${baseMessages.length - 1}`,
    })

    const sessionId = await this.ensureGenieSessionId()
    if (!sessionId) {
      wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
      this.setData({ genieSending: false })
      return
    }

    const aiMsgKey = `ai-${Date.now()}`
    const withAiPlaceholder: ChatMessage[] = [
      ...baseMessages,
      {
        role: 'ai',
        msgKey: aiMsgKey,
        content: '…',
        showThinking: false,
        thinkingOpen: false,
      },
    ]
    const aiIdx = withAiPlaceholder.length - 1
    this.setData({
      messages: withAiPlaceholder,
      scrollToId: `msg-${aiIdx}`,
    })

    const stream = createAiProtocolStream({
      initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
      firstAiMsgKey: aiMsgKey,
      onChange: (next) => {
        const display = next.map((m) => {
          if (m.role === 'ai' && !String(m.content || '').trim()) {
            return { ...m, content: '…' }
          }
          return m
        }) as ChatMessage[]
        const lastIdx = display.length - 1
        this.setData({
          messages: display,
          scrollToId: lastIdx >= 0 ? `msg-${lastIdx}` : '',
        })
      },
    })

    try {
      await ChatApi.sendMessageStream(
        {
          sessionId,
          messageType: 'text',
          content: text,
        },
        {
          onData: (chunk: string) => {
            stream.feed(chunk)
          },
          onDone: () => {
            stream.flush()
            console.log('[chat-detail] SSE 结束')
          },
          onError: (err) => {
            console.error('[chat-detail] SSE onError', err)
            wx.showToast({ title: '回复失败，请重试', icon: 'none' })
          },
        },
      )
    } catch (e) {
      console.error('[chat-detail] sendMessageStream 异常', e)
      stream.destroy()  // 异常时立即停止打字机，避免显示残留内容
      wx.showToast({ title: '网络异常', icon: 'none' })
    } finally {
      this.setData({ genieSending: false })
      // 不要在 SSE 刚结束立刻拉历史：后端此时可能尚未把本轮 AI 回复落库，getHistory 仍是旧数据，
      // 会把界面覆盖成「最后一条还是旧乱码」。退出再进由 onLoad 拉取即可；若需对齐 msgId 可改延迟刷新。
    }
  },

  /**
   * 优先：本地缓存 → 已有会话列表（避免无谓 create，减少失败与等待）
   * 最后才 createSession（api/chat 已把超时拉到 60s，避免默认 8s 被 ngrok 拖死）
   */
  async ensureGenieSessionId(): Promise<string | null> {
    try {
      const s = wx.getStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY)
      if (typeof s === 'string' && s) {
        console.log('[chat-detail] 使用缓存 sessionId')
        return s
      }
    } catch {
      /* ignore */
    }

    console.log('[chat-detail] 拉取会话列表以复用 sessionId…')
    const listRes = await ChatApi.listSessions(
      { pageNo: 1, pageSize: 10, type: 0 },
      { showLoading: false, showError: true, auth: true },
    )
    if (listRes.code === 0 && listRes.data?.list?.length) {
      const hit = listRes.data.list.find((x) => x.sessionId)
      if (hit?.sessionId) {
        try {
          wx.setStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY, hit.sessionId)
        } catch {
          /* ignore */
        }
        console.log('[chat-detail] 复用已有会话', hit.sessionId)
        return hit.sessionId
      }
    }

    console.log('[chat-detail] 无可用会话，创建新会话…')
    const createRes = await ChatApi.createSession(
      { type: 0, title: '魔镜精灵' },
      { showLoading: false, showError: true, auth: true },
    )
    if (createRes.code !== 0 || !createRes.data?.sessionId) {
      console.warn('[chat-detail] createSession 失败', createRes)
      return null
    }
    const sid = createRes.data.sessionId
    try {
      wx.setStorageSync(MOJING_CHAT_SESSION_STORAGE_KEY, sid)
    } catch {
      /* ignore */
    }
    console.log('[chat-detail] 已创建会话', sid)
    return sid
  },

  toggleAttach() {
    if (this.data.type === 'genie' && this.data.genieChatNeedLogin) {
      wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
      return
    }
    this.setData({ showAttach: !this.data.showAttach })
  },

  /**
   * 相机入口：
   * - scope.camera === true  → 已授权，直接跳转相机页（不再弹说明框）
   * - scope.camera === false → 已拒绝，引导前往系统设置开启
   * - scope.camera === undefined → 首次使用，弹"相机唤醒中"说明框
   */
  onCamera() {
    this.setData({ showAttach: false })
    wx.getSetting({
      success: (res) => {
        const auth = res.authSetting['scope.camera']
        if (auth === true) {
          this.navigateToCamera()
        } else if (auth === false) {
          wx.showModal({
            title: '相机权限已关闭',
            content: '拍摄照片需要相机权限，请前往系统设置中开启。',
            confirmText: '去设置',
            cancelText: '取消',
            success: (m) => {
              if (m.confirm) wx.openSetting()
            },
          })
        } else {
          // 首次：展示说明弹窗
          this.setData({ showCameraModal: true, permType: 'camera' })
        }
      },
      fail: () => {
        this.setData({ showCameraModal: true, permType: 'camera' })
      },
    })
  },

  /**
   * 相册入口：
   * wx.chooseMedia 由系统处理相册权限，无需显式 authorize。
   * 仅首次展示"相册唤醒中"说明框（通过 Storage 标记），之后直接调起选图。
   */
  onAlbum() {
    this.setData({ showAttach: false })
    let explained = false
    try {
      explained = !!wx.getStorageSync('mojing-album-explained')
    } catch { /* ignore */ }
    if (explained) {
      this.pickFromAlbum()
    } else {
      this.setData({ showCameraModal: true, permType: 'album' })
    }
  },

  /** 用户在说明弹窗点击"同意唤醒" */
  onPermGrant() {
    const permType = this.data.permType
    this.setData({ showCameraModal: false })
    if (permType === 'camera') {
      this.navigateToCamera()
    } else {
      // 记录"已看过说明"，下次直接跳过弹窗
      try { wx.setStorageSync('mojing-album-explained', true) } catch { /* ignore */ }
      this.pickFromAlbum()
    }
  },

  /** 跳转相机拍摄页，监听拍照结果回调 */
  navigateToCamera() {
    wx.navigateTo({
      url: '/pages/camera/index',
      events: {
        cameraCapture: (data: { tempImagePath: string }) => {
          if (data?.tempImagePath) {
            this.applySkinAnalysisFromImage(data.tempImagePath)
          }
        },
      },
    })
  },

  /** 调起系统相册选图 */
  pickFromAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      /** 仅 compressed，禁止 original，避免原图过大拖慢 upload */
      sizeType: ['compressed'],
      success: (res) => {
        const path = res.tempFiles[0]?.tempFilePath
        if (path) this.applySkinAnalysisFromImage(path)
      },
      fail: (err) => {
        const msg = String(err?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        console.warn('[chat-detail] chooseMedia fail', err)
        wx.showToast({ title: '无法选择图片，请检查相册权限', icon: 'none' })
      },
    })
  },

  /**
   * 收到拍照/选图临时路径：与 mojing-uniapp chat 一致 —— 先展示本地图 + AI 占位，再上传 OSS，
   * 再以 messageType=image 走 /chat/message/send SSE，把真实图片 URL 交给 Agent。
   */
  async applySkinAnalysisFromImage(tempImagePath: string) {
    if (this.data.type !== 'genie') return
    if (this.data.genieSending) {
      wx.showToast({ title: '请等待上一条发送完成', icon: 'none' })
      return
    }
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
      return
    }

    this._genieLastSendAt = Date.now()
    this.setData({ genieSending: true })

    let fileToUpload = tempImagePath
    try {
      fileToUpload = await compressImageForChatUpload(tempImagePath)
    } catch (e) {
      console.warn('[chat-detail] compressImage 链失败，使用原临时路径', e)
    }

    const queryText = this.data.inputValue.trim()
    const userMsg: ChatMessage = {
      role: 'user',
      msgType: 'image',
      msgKey: `img-${Date.now()}`,
      imageUrl: fileToUpload,
    }
    /** 压缩 + upload 完成前 */
    const IMAGE_PRE_UPLOAD = '正在上传照片，请稍候...'
    /** upload 成功且已发起 send，等待 SSE 首包 */
    const IMAGE_SSE_BRIDGE =
      '收到你的照片啦！魔镜正在为你深度检测肤况...'
    const MAX_IMAGE_SSE_ATTEMPTS = 2

    const baseMessages = [...this.data.messages, userMsg]
    const aiMsgKey = `ai-${Date.now()}`
    const withAiPlaceholder: ChatMessage[] = [
      ...baseMessages,
      {
        role: 'ai',
        msgKey: aiMsgKey,
        content: IMAGE_PRE_UPLOAD,
        showThinking: false,
        thinkingOpen: false,
        showImageSseLoading: false,
      },
    ]
    const aiIdx = withAiPlaceholder.length - 1
    this.setData({
      messages: withAiPlaceholder,
      scrollToId: `msg-${aiIdx}`,
      ...(queryText ? { inputValue: '' } : {}),
    })

    const stream = createAiProtocolStream({
      initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
      firstAiMsgKey: aiMsgKey,
      onChange: (next) => {
        const display = next.map((m) => {
          if (m.role === 'ai' && !String(m.content || '').trim()) {
            return {
              ...m,
              content: '…',
              showImageSseLoading: false,
            }
          }
          return m
        }) as ChatMessage[]
        const lastIdx = display.length - 1
        this.setData({
          messages: display,
          scrollToId: lastIdx >= 0 ? `msg-${lastIdx}` : '',
        })
      },
    })

    const GENERIC_BUBBLE = '发送失败，请重试'
    const UPLOAD_FAIL_TOAST = '图片上传失败，请稍后再试'

    const setAiBubble = (text: string) => {
      this.setData({
        messages: this.data.messages.map((m) =>
          m.msgKey === aiMsgKey
            ? { ...m, content: text, showImageSseLoading: false }
            : m,
        ),
      })
    }

    const patchAiImageUi = (patch: Partial<ChatMessage>) => {
      this.setData({
        messages: this.data.messages.map((m) =>
          m.msgKey === aiMsgKey ? { ...m, ...patch } : m,
        ),
      })
    }

    try {
      const sessionId = await this.ensureGenieSessionId()
      if (!sessionId) {
        wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
        setAiBubble(GENERIC_BUBBLE)
        return
      }

      let uploadRes: ApiResponse<ChatImageUploadRespVO>
      try {
        uploadRes = await ChatApi.uploadImage({ filePath: fileToUpload, sessionId })
      } catch (uploadErr) {
        console.error('[chat-detail] uploadImage 异常（多为 HTTP 非 2xx 或 HTML 响应）', uploadErr)
        const hint =
          uploadErr instanceof Error && /未登录/.test(uploadErr.message)
            ? uploadErr.message
            : UPLOAD_FAIL_TOAST
        wx.showToast({ title: hint, icon: 'none' })
        setAiBubble(GENERIC_BUBBLE)
        return
      }

      const remoteImageUrl = pickUploadedImageUrl(uploadRes.data)
      console.log('[chat-detail] uploadImage 响应摘要', {
        code: uploadRes.code,
        msg: uploadRes.msg,
        hasData: !!uploadRes.data,
        remoteImageUrlLength: remoteImageUrl.length,
        remoteImageUrlPreview: remoteImageUrl ? `${remoteImageUrl.slice(0, 120)}${remoteImageUrl.length > 120 ? '…' : ''}` : '(empty)',
      })
      if (uploadRes.code !== 0 || !remoteImageUrl) {
        wx.showToast({ title: UPLOAD_FAIL_TOAST, icon: 'none' })
        setAiBubble(GENERIC_BUBBLE)
        return
      }

      const sendPayload: ChatAgentMessageSendReqVO = {
        sessionId,
        messageType: 'image',
        content: queryText,
        imageUrl: remoteImageUrl,
      }
      assertSafeImageSendPayload(sendPayload, fileToUpload)
      logSendMessageStreamPayload(sendPayload, '图片多模态')

      patchAiImageUi({
        content: IMAGE_SSE_BRIDGE,
        showImageSseLoading: true,
      })

      const delay = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

      for (let attempt = 1; attempt <= MAX_IMAGE_SSE_ATTEMPTS; attempt++) {
        let receivedChunk = false
        let sseFirstData = true
        try {
          await ChatApi.sendMessageStream(sendPayload, {
            onData: (chunk: string) => {
              receivedChunk = true
              if (sseFirstData) {
                sseFirstData = false
                patchAiImageUi({ showImageSseLoading: false })
              }
              stream.feed(chunk)
            },
            onDone: () => {
              stream.flush()
            },
            onError: (err) => {
              console.error('[chat-detail] 图片消息 SSE onError', err)
            },
          })
          break
        } catch (sendErr) {
          console.error('[chat-detail] sendMessageStream 异常', sendErr, 'attempt', attempt)
          const canRetry = attempt < MAX_IMAGE_SSE_ATTEMPTS && !receivedChunk
          if (canRetry) {
            stream.reset()
            patchAiImageUi({
              content: IMAGE_SSE_BRIDGE,
              showImageSseLoading: true,
            })
            wx.showToast({
              title: '连接不稳定，正在自动重试…',
              icon: 'none',
              duration: 2000,
            })
            await delay(1800)
            continue
          }
          wx.showToast({
            title: '分析中断，请检查网络或稍后重试',
            icon: 'none',
          })
          setAiBubble(GENERIC_BUBBLE)
          return
        }
      }
    } catch (e) {
      console.error('[chat-detail] applySkinAnalysisFromImage', e)
      stream.destroy()  // 异常时立即停止打字机
      wx.showToast({ title: '发送失败，请稍后重试', icon: 'none' })
      setAiBubble(GENERIC_BUBBLE)
    } finally {
      this.setData({ genieSending: false })
    }
  },

  onPermSkip() {
    this.setData({ showCameraModal: false })
  },

  /** 阻止点击弹窗内容区关闭（遮罩 bindtap 仍生效） */
  onPermModalCatch() {},

  onMore() {
    if (this.data.type === 'report') {
      this.setData({ showMenu: !this.data.showMenu })
    } else if (this.data.type === 'device') {
      this.setData({ showDeviceList: !this.data.showDeviceList })
    }
  },

  /** 分享（占位，图标 Figma 360:3303） */
  onShare() {},

  closeMenu() {
    this.setData({ showMenu: false })
  },

  goHistory() {
    this.setData({ showMenu: false })
    wx.navigateTo({ url: '/pages/report-history/index' })
  },

  closeDeviceList() {
    this.setData({ showDeviceList: false })
  },

  noopDeviceSheet() {},

  onDeviceConnect(e: WechatMiniprogram.TouchEvent) {
    const id = e.currentTarget.dataset.id as string
    wx.showToast({ title: id === 'newmirror' ? '连接新魔镜…' : '连接', icon: 'none' })
  },

  /** 与 pages/device-manage 一致：进入魔镜详情（name + deviceId） */
  goDeviceDetail(e: WechatMiniprogram.TouchEvent) {
    const name = e.currentTarget.dataset.name as string | undefined
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!name || Number.isNaN(deviceId)) {
      wx.showToast({ title: '缺少设备信息', icon: 'none' })
      return
    }
    this.setData({ showDeviceList: false })
    wx.navigateTo({
      url: `/pages/device-detail/index?name=${name}&deviceId=${deviceId}`,
    })
  },

  goReport() {
    wx.navigateTo({ url: '/pages/chat-detail/index?type=report' })
  },

  previewImage(e: WechatMiniprogram.TouchEvent) {
    const src = e.currentTarget.dataset.src as string | undefined
    if (!src) return
    this._previewOpenToken = src
    wx.getImageInfo({
      src,
      success: (info) => {
        if (this._previewOpenToken !== src) return
        const w = typeof info.width === 'number' ? info.width : 0
        const h = typeof info.height === 'number' ? info.height : 0
        const layout = this.buildPreviewLayoutStyles(w, h)
        if (!layout) {
          this.setData({
            showImagePreview: true,
            previewImageSrc: src,
            previewFrameStyle: '',
            previewImgStyle: '',
          })
          return
        }
        this.setData({
          showImagePreview: true,
          previewImageSrc: src,
          previewImgStyle: layout.previewImgStyle,
          previewFrameStyle: layout.previewFrameStyle,
        })
      },
      fail: () => {
        if (this._previewOpenToken !== src) return
        this.setData({
          showImagePreview: true,
          previewImageSrc: src,
          previewFrameStyle: '',
          previewImgStyle: '',
        })
      },
    })
  },

  closeImagePreview() {
    this._previewOpenToken = ''
    this.setData({
      showImagePreview: false,
      previewImageSrc: '',
      previewFrameStyle: '',
      previewImgStyle: '',
    })
  },

  onPreviewImageLoad(e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) {
    if (!this.data.showImagePreview) return
    if (this.data.previewImgStyle) return
    const d = e.detail
    const nw = typeof d.width === 'number' ? d.width : 0
    const nh = typeof d.height === 'number' ? d.height : 0
    const layout = this.buildPreviewLayoutStyles(nw, nh)
    if (!layout) return
    this.setData(layout)
  },

  /**
   * 按图片原始宽高在可视区内等比缩放（不放大），相框紧贴内容（含 2px 内边距 + 2px 描边）。
   */
  buildPreviewLayoutStyles(
    naturalW: number,
    naturalH: number,
  ): { previewImgStyle: string; previewFrameStyle: string } | null {
    if (!naturalW || !naturalH) return null
    const win = wx.getSystemInfoSync()
    const sw = typeof win.windowWidth === 'number' && win.windowWidth > 0 ? win.windowWidth : 375
    const sh = typeof win.windowHeight === 'number' && win.windowHeight > 0 ? win.windowHeight : 667
    const maxW = Math.max(80, sw - 48)
    const closeGapPx = (28 * sw) / 750
    const closeBtn = 44
    const verticalSlack = 56
    const maxH = Math.max(80, sh - closeGapPx - closeBtn - verticalSlack)

    let rw = naturalW
    let rh = naturalH
    const scale = Math.min(maxW / rw, maxH / rh, 1)
    rw = Math.max(1, Math.floor(rw * scale))
    rh = Math.max(1, Math.floor(rh * scale))

    const FRAME_INSET = 8
    const ow = rw + FRAME_INSET
    const oh = rh + FRAME_INSET

    return {
      previewImgStyle: `width:${rw}px;height:${rh}px`,
      previewFrameStyle: `width:${ow}px;height:${oh}px`,
    }
  },

  /** 点击图片区域不穿透关闭（遮罩单独关闭） */
  onPreviewContentCatch() {},
})
