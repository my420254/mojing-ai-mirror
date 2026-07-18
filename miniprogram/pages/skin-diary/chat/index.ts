// Figma: node 104-272（对话页面）
import { SkinDiaryApi, extractZoneLabel, type ChipVO, type HistoryListItem, type StepVO } from '../../../api/skin-diary'
import { SKIN_DIARY_ICON_DIARY } from '../../../constants/ui-assets'
import { bumpChatListActivityForConversationType } from '../../../utils/chat-list-activity'
import { takePendingSkinDiaryHistoryChatRecord } from '../../../utils/skin-diary-history-selection'
import { wsManager } from '../../../utils/ws-manager'
import { getAccessToken } from '../../../utils/request'
import {
  createDeferredMessageSync,
  type DeferredMessageSync,
} from '../../../utils/deferred-message-sync'
import {
  createAiProtocolStream,
  type AiProtocolStreamHandle,
} from '../../../utils/ai-protocol-stream'
import {
  mapSkinDiaryChatHistory,
  skinDiaryChatEntryRoute,
} from '../../../utils/skin-diary-chat-presentation'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type MsgType = 'text' | 'allConcerns' | 'singleConcern' | 'morningSteps' | 'eveningSteps'

type ChatChipVO = ChipVO & {
  _zoneLabels?: string[]
  _previewTexts?: string[]
}

interface ChatMsg {
  id: string
  role: 'user' | 'ai'
  type: MsgType
  /** type=text */
  text?: string
  /** user message image */
  imageUrl?: string
  /** type=singleConcern */
  chip?: ChatChipVO
  /** type=allConcerns */
  chips?: ChatChipVO[]
  /** type=morningSteps | eveningSteps */
  steps?: StepVO[]
}

interface PageData {
  statusBarHeight: number
  safeAreaBottom: number
  navRightPadding: number
  chips: ChatChipVO[]
  morningSteps: StepVO[]
  eveningSteps: StepVO[]
  messages: ChatMsg[]
  inputValue: string
  scrollIntoId: string
  scrollWithAnimation: boolean
  diaryIconUrl: string
  /** 当前 SSE 是否正在流式输出 */
  streaming: boolean
  /** 上次发送是否出错（用于显示重试按钮） */
  sendError: boolean
  /** 从状态页带入的 auto render 参数 */
  autoSource: string
  autoLabel: string
  autoTab: string
  /** 图片预览 */
  previewImages: string[]
  previewCurrent: number
  previewCaptions: string[]
  previewCaptionTexts: string[]
  showImagePreview: boolean
  keyboardHeight: number
  bottomHeightPx: number
  bottomSpacerPx: number
  showAttach: boolean
  pendingImages: string[]
  inputCanSend: boolean
  historyLoading: boolean
  /** 当前对话绑定的正式肌肤日记页面投影 ID */
  diaryRecordId: string
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

let _msgIdSeed = 0
function nextId(): string {
  return `msg_${Date.now()}_${++_msgIdSeed}`
}

function safeDecode(value: string): string {
  if (!value) return ''
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

function enrichChipZoneLabels(chip: ChipVO): ChatChipVO {
  if (!chip.image_urls?.length) return chip
  const zoneLabels = chip.image_urls.map((url) => extractZoneLabel(url))
  const previewTexts = chip.image_urls.map(() => chip.label || '')
  return { ...chip, _zoneLabels: zoneLabels, _previewTexts: previewTexts }
}

function enrichChipsZoneLabels(chips: ChipVO[]): ChatChipVO[] {
  return chips.map((chip) => enrichChipZoneLabels(chip))
}

const OPENING_TEXT = '你好！我是你肌肤日记助手，可以帮你记录每天的皮肤状态和护肤步骤，追踪肌肤变化趋势。快来告诉我你今天的护肤情况吧！'

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

Page({
  _keyboardHeightHandler: null as ((res: WechatMiniprogram.OnKeyboardHeightChangeCallbackResult) => void) | null,
  _historySourceRecord: null as HistoryListItem | null,
  /** WebSocket 新消息监听卸载函数 */
  _unsubscribeWs: null as (() => void) | null,
  /** SSE 期间合并 messages.changed，结束后只补一次增量同步 */
  _messageSyncGate: null as DeferredMessageSync | null,
  /** 当前肌肤日记 SSE 的协议解析器；负责过滤控制标记并按 BREAK 拆气泡 */
  _activeAiStream: null as AiProtocolStreamHandle | null,
  /** Event Hub SSE 监听卸载函数 */

  data: {
    statusBarHeight: 0,
    safeAreaBottom: 0,
    navRightPadding: 16,
    chips: [],
    morningSteps: [],
    eveningSteps: [],
    messages: [],
    inputValue: '',
    scrollIntoId: '',
    scrollWithAnimation: false,
    diaryIconUrl: SKIN_DIARY_ICON_DIARY,
    streaming: false,
    sendError: false,
    autoSource: '',
    autoLabel: '',
    autoTab: '',
    previewImages: [],
    previewCurrent: 0,
    previewCaptions: [],
    previewCaptionTexts: [],
    showImagePreview: false,
    keyboardHeight: 0,
    bottomHeightPx: 0,
    bottomSpacerPx: 220,
    showAttach: false,
    pendingImages: [] as string[],
    inputCanSend: false,
    historyLoading: true,
    diaryRecordId: '',
  } as PageData,

  onLoad(options) {
    const sys = wx.getSystemInfoSync()
    const { statusBarHeight, safeArea, screenHeight, windowWidth } = sys
    const source = safeDecode((options?.source ?? '') as string)
    const label = safeDecode((options?.label ?? '') as string)
    const tab = safeDecode((options?.tab ?? '') as string)
    const historyRecordId = safeDecode((options?.historyRecordId ?? '') as string)
    const safeAreaBottom = safeArea ? Math.max(screenHeight - safeArea.bottom, 0) : 0
    const menu = wx.getMenuButtonBoundingClientRect()
    const navRightPadding = Math.max(16, Math.round(windowWidth - menu.left + 8))
    this._historySourceRecord = takePendingSkinDiaryHistoryChatRecord(historyRecordId)
    this.setData({
      statusBarHeight,
      safeAreaBottom,
      navRightPadding,
      autoSource: source,
      autoLabel: label,
      autoTab: tab,
      diaryRecordId: String(this._historySourceRecord?.historyRecordId || historyRecordId || ''),
    })
    this._init()
  },

  onReady() {
    this._refreshBottomLayout()
  },

  onShow() {
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
    }

    this._keyboardHeightHandler = (res) => {
      const keyboardHeight = res.height || 0
      this.setData({ keyboardHeight }, () => {
        this._refreshBottomLayout()
        if (keyboardHeight > 0) {
          this._scrollToLatest(false)
        }
      })
    }

    wx.onKeyboardHeightChange(this._keyboardHeightHandler)

    // 后台切回/从其他页返回时增量刷新新消息（不在流式输出中且无错误时）
    if (!this.data.streaming && !this.data.sendError) {
      void this.refreshMessagesIncremental()
    }

    // 连接 WebSocket，监听新消息推送
    if (getAccessToken()) {
      wsManager.connect()
      this._unsubscribeWs = wsManager.onNewMessage(() => {
        this._requestRealtimeMessageSync()
      })
      this._flushRealtimeMessageSync()
    }
  },

  _ensureMessageSyncGate(): DeferredMessageSync {
    if (!this._messageSyncGate) {
      this._messageSyncGate = createDeferredMessageSync({
        isBlocked: () => this.data.streaming,
        sync: () => this.refreshMessagesIncremental(),
      })
    }
    return this._messageSyncGate
  },

  _requestRealtimeMessageSync() {
    void this._ensureMessageSyncGate().request().catch((error: unknown) => {
      console.warn('[skin-diary/chat] deferred message sync failed', error)
    })
  },

  _flushRealtimeMessageSync() {
    if (!this._messageSyncGate) return
    void this._messageSyncGate.flush().catch((error: unknown) => {
      console.warn('[skin-diary/chat] deferred message sync failed', error)
    })
  },

  onHide() {
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
    }
    if (this._unsubscribeWs) {
      this._unsubscribeWs()
      this._unsubscribeWs = null
    }
  },

  onUnload() {
    this._activeAiStream?.destroy()
    this._activeAiStream = null
    this._messageSyncGate?.reset()
  },

  /**
   * onShow 时的增量刷新：只追加新 text 消息，不覆盖卡片消息，不强制滚动。
   */
  async refreshMessagesIncremental() {
    try {
      const initRes = await SkinDiaryApi.chatInit()
      const recent = initRes.data?.recentMessages
      if (!Array.isArray(recent) || recent.length === 0) return

      const currentMsgs = this.data.messages

      // 有非 text 消息（卡片消息）时不刷新，避免覆盖用户交互状态
      const hasNonText = currentMsgs.some((m) => m.type !== 'text')
      if (hasNonText) return

      // 先按协议拆成展示气泡再比较数量；一条后端 AI 记录可能含多个 [BREAK] 气泡。
      const historyMsgs: ChatMsg[] = mapSkinDiaryChatHistory(recent).map((m) => ({
        id: nextId(),
        role: m.role,
        type: 'text' as MsgType,
        text: m.text,
      }))
      if (historyMsgs.length <= currentMsgs.length) return

      this.setData({ messages: historyMsgs })
    } catch (e) {
      console.error('[skin-diary/chat] refreshMessagesIncremental', e)
    }
  },

  async _init() {
    const hasAutoSource = Boolean(this.data.autoSource)
    const historySourceRecord = this._historySourceRecord

    // 并行发起 diary latest / chat init；但 source 跳转优先本地卡片，避免首屏等待+滚动抖动
    const initPromise = SkinDiaryApi.chatInit()

    // (1) 加载日记数据
    if (historySourceRecord) {
      this.setData({
        chips: enrichChipsZoneLabels(historySourceRecord.chips.slice().sort((a, b) => (b.isNew ? 1 : 0) - (a.isNew ? 1 : 0))),
        morningSteps: historySourceRecord.morningSteps,
        eveningSteps: historySourceRecord.eveningSteps,
      })
      if (hasAutoSource) {
        this._autoRenderCard()
      }
    } else {
      const latestResult = await SkinDiaryApi.getLatest({ showLoading: false }).then(
        (value) => ({ status: 'fulfilled', value } as const),
        (reason) => ({ status: 'rejected', reason } as const),
      )
      if (latestResult.status === 'fulfilled') {
        const diary = latestResult.value.data
        if (diary) {
          const nextData = {
            chips: enrichChipsZoneLabels((Array.isArray(diary.chips) ? diary.chips : []).slice().sort((a, b) => (b.isNew ? 1 : 0) - (a.isNew ? 1 : 0))),
            morningSteps: Array.isArray(diary.morningSteps) ? diary.morningSteps : [],
            eveningSteps: Array.isArray(diary.eveningSteps) ? diary.eveningSteps : [],
          }
          this.setData({
            ...nextData,
            diaryRecordId: String(diary.id ?? ''),
          })
          if (hasAutoSource) {
            this._autoRenderCard()
          }
        }
      } else {
        console.error('[skin-diary/chat] 加载日记数据失败', latestResult.reason)
      }
    }

    // (2) 加载历史消息，source 跳转时不覆盖已直达的首屏卡片
    const initResult = await initPromise.then(
      (value) => ({ status: 'fulfilled', value } as const),
      (reason) => ({ status: 'rejected', reason } as const),
    )
    if (initResult.status === 'fulfilled') {
      const initData = initResult.value?.data
      const recent = initData?.recentMessages
      // EC-5: 若用户已开始流式对话，不覆盖 messages
      if (!hasAutoSource && !this.data.streaming && Array.isArray(recent) && recent.length > 0) {
        const historyMsgs: ChatMsg[] = mapSkinDiaryChatHistory(recent).map((m) => ({
          id: nextId(),
          role: m.role,
          type: 'text' as MsgType,
          text: m.text,
        }))
        const last = historyMsgs[historyMsgs.length - 1]
        this.setData({
          messages: historyMsgs,
          scrollIntoId: last.id,
          scrollWithAnimation: false,
        })
      }
      // 空 recentMessages 时保留开场白，不做任何操作
    } else {
      console.warn('[skin-diary/chat] chat init 失败，使用固定开场白', initResult.reason)
    }

    // 若无历史消息则补充开场白
    if (this.data.messages.length === 0) {
      const opening: ChatMsg = {
        id: nextId(),
        role: 'ai',
        type: 'text',
        text: OPENING_TEXT,
      }
      this.setData({
        messages: [opening],
        historyLoading: false,
        scrollIntoId: opening.id,
      })
    } else {
      this.setData({ historyLoading: false })
    }

    if (!hasAutoSource) {
      this._autoRenderCard()
    }

    this._refreshBottomLayout()
    this._enableScrollAnimationLater()
  },

  /** 根据状态页传入的 source 参数自动渲染对应卡片 */
  _autoRenderCard() {
    const { autoSource, autoLabel, autoTab } = this.data
    if (!autoSource) return

    if (autoSource === 'chip' && autoLabel) {
      const normalizedLabel = safeDecode(autoLabel)
      const chip = this.data.chips.find((c) => safeDecode(c.label) === normalizedLabel)
      if (chip) {
        this._push({ id: nextId(), role: 'ai', type: 'singleConcern', chip }, { animate: false })
      } else {
        console.warn('[skin-diary/chat] auto chip not found', { autoLabel: normalizedLabel })
      }
    } else if (autoSource === 'wonder') {
      if (this.data.chips.length > 0) {
        this._push({ id: nextId(), role: 'ai', type: 'allConcerns', chips: this.data.chips }, { animate: false })
      }
    } else if (autoSource === 'step') {
      const isMorning = autoTab !== 'evening'
      const steps = isMorning ? this.data.morningSteps : this.data.eveningSteps
      const msgType: MsgType = isMorning ? 'morningSteps' : 'eveningSteps'
      if (steps && steps.length > 0) {
        this._push({ id: nextId(), role: 'ai', type: msgType, steps }, { animate: false })
      }
    }

    // 消费后清空，防止重复触发
    this.setData({ autoSource: '', autoLabel: '', autoTab: '' })
  },

  /** 追加消息并自动滚动到最新 */
  _push(...args: Array<ChatMsg | { animate?: boolean }>) {
    let options: { animate?: boolean } | undefined
    const msgs = args.filter((item) => {
      const isMsg = typeof item === 'object' && item != null && 'id' in item
      if (!isMsg && typeof item === 'object' && item != null) {
        options = item as { animate?: boolean }
      }
      return isMsg
    }) as ChatMsg[]
    if (msgs.length === 0) return

    const animate = options?.animate ?? true
    const messages = [...this.data.messages, ...msgs]
    const last = msgs[msgs.length - 1]
    this.setData({
      messages,
      scrollIntoId: last.id,
      scrollWithAnimation: animate,
    }, () => {
      this._refreshBottomLayout()
      if (!animate) {
        this._enableScrollAnimationLater()
      }
    })
  },

  _scrollToLatest(animate = true) {
    if (this.data.messages.length === 0) return
    this.setData({
      scrollIntoId: 'msg-list-tail-anchor',
      scrollWithAnimation: animate,
    }, () => {
      if (!animate) {
        this._enableScrollAnimationLater()
      }
    })
  },

  _enableScrollAnimationLater() {
    setTimeout(() => {
      if (!this.data.scrollWithAnimation) {
        this.setData({ scrollWithAnimation: true })
      }
    }, 80)
  },

  _refreshBottomLayout() {
    wx.nextTick(() => {
      const query = wx.createSelectorQuery()
      query.select('.input-bar').boundingClientRect()
      query.exec((res) => {
        const rect = res?.[0] as WechatMiniprogram.BoundingClientRectCallbackResult | undefined
        const bottomHeightPx = rect?.height ? Math.ceil(rect.height) : this.data.bottomHeightPx
        const bottomSpacerPx = bottomHeightPx + this.data.keyboardHeight + 24
        this.setData({
          bottomHeightPx,
          bottomSpacerPx,
        })
      })
    })
  },

  // ---- Current concerns tap (Figma: node 1-4115 entry) ----
  onAllConcernsTap() {
    if (this.data.chips.length === 0) return

    this._push(
      { id: nextId(), role: 'user', type: 'text', text: '查看当前关注' },
      { id: nextId(), role: 'ai', type: 'allConcerns', chips: this.data.chips },
    )
    bumpChatListActivityForConversationType('skin-diary')
  },

  // ---- Chip tap (Figma: chips row node 104-278) ----
  onChipTap(e: WechatMiniprogram.CustomEvent<{ label: string }>) {
    const { label } = e.detail
    const chip = this.data.chips.find((c) => c.label === label)
    if (!chip) return

    this._push(
      { id: nextId(), role: 'user', type: 'text', text: `查看${label}` },
      { id: nextId(), role: 'ai', type: 'singleConcern', chip },
    )
    bumpChatListActivityForConversationType('skin-diary')
  },

  // ---- Tab tap (Figma: tab row node 104-834) ----
  onTabTap(e: WechatMiniprogram.TouchEvent) {
    const tabType = (e.currentTarget.dataset as { type: string }).type as 'morning' | 'evening'
    const isMorning = tabType === 'morning'
    const steps = isMorning ? this.data.morningSteps : this.data.eveningSteps
    const userText = isMorning ? '查看晨间护理' : '查看晚间护理'
    const msgType: MsgType = isMorning ? 'morningSteps' : 'eveningSteps'

    this._push(
      { id: nextId(), role: 'user', type: 'text', text: userText },
      { id: nextId(), role: 'ai', type: msgType, steps },
    )
    bumpChatListActivityForConversationType('skin-diary')
  },

  // ---- Input (Figma: input box node 104-839) ----
  _computeInputCanSend(value: string, pendingImages?: string[]): boolean {
    const imgs = pendingImages !== undefined ? pendingImages : this.data.pendingImages
    return value.trim().length > 0 || imgs.length > 0
  },

  onInputChange(e: WechatMiniprogram.Input) {
    const value = e.detail.value
    this.setData({
      inputValue: value,
      inputCanSend: this._computeInputCanSend(value),
    })
  },

  onInputFocus() {
    this._scrollToLatest(false)
  },

  onInputBlur() {
    if (this.data.keyboardHeight !== 0) {
      this.setData({ keyboardHeight: 0 }, () => {
        this._refreshBottomLayout()
      })
    }
  },

  onSendAction() {
    if (this.data.streaming) {
      this.setData({ streaming: false }, () => {
        this._flushRealtimeMessageSync()
      }) // stop streaming
      return
    }
    this.onSend()
  },

  onSend() {
    const text = this.data.inputValue.trim()
    const hasPendingImages = this.data.pendingImages.length > 0
    if (!text && !hasPendingImages) return
    if (this.data.streaming) return

    // TODO: handle image upload similar to main agent chat
    if (hasPendingImages) {
      console.log('[skin-diary/chat] pending images:', this.data.pendingImages)
    }

    this.setData({ inputValue: '', sendError: false, streaming: true, inputCanSend: false }, () => {
      this._refreshBottomLayout()
    })

    // Push user bubble
    const userMsg: ChatMsg = { id: nextId(), role: 'user', type: 'text', text }
    // Push AI placeholder bubble
    const aiMsgId = nextId()
    const aiMsg: ChatMsg = { id: aiMsgId, role: 'ai', type: 'text', text: '' }
    this._push(userMsg, aiMsg)

    const messagesBeforeAiReply = this.data.messages.filter((message) => message.id !== aiMsgId)
    this._activeAiStream?.destroy()
    const protocolStream = createAiProtocolStream({
      initialMessages: [{ role: 'ai', msgKey: aiMsgId, content: '' }],
      firstAiMsgKey: aiMsgId,
      onChange: (protocolMessages) => {
        const aiBubbles: ChatMsg[] = protocolMessages
          .filter((message) => message.role === 'ai')
          .map((message) => ({
            id: message.msgKey,
            role: 'ai',
            type: 'text',
            text: message.content || '',
          }))
        const last = aiBubbles[aiBubbles.length - 1]
        this.setData({
          messages: [...messagesBeforeAiReply, ...aiBubbles],
          scrollIntoId: last?.id || aiMsgId,
        })
      },
    })
    this._activeAiStream = protocolStream

    SkinDiaryApi.skinDiaryChat(text, {
      onData: (chunk: string) => {
        protocolStream.feed(chunk)
      },
      onDone: () => {
        protocolStream.flush()
        this._activeAiStream = null
        this.setData({ streaming: false }, () => {
          this._flushRealtimeMessageSync()
        })
        bumpChatListActivityForConversationType('skin-diary')
      },
      onError: (err: unknown) => {
        console.error('[skin-diary/chat] SSE 失败', err)
        protocolStream.destroy()
        this._activeAiStream = null
        // 将 AI 占位 bubble 改为错误提示
        const messages = this.data.messages
        const idx = messages.findIndex((m) => m.id === aiMsgId)
        if (idx !== -1) {
          const updated = [...messages]
          updated[idx] = { ...updated[idx], text: '发送失败，请点击重试' }
          this.setData({ messages: updated, streaming: false, sendError: true }, () => {
            this._refreshBottomLayout()
            this._flushRealtimeMessageSync()
          })
        } else {
          this.setData({ streaming: false, sendError: true }, () => {
            this._refreshBottomLayout()
            this._flushRealtimeMessageSync()
          })
        }
      },
    })
  },

  /** 重试：取最后一条 user bubble 的文本，重走 onSend 流程 */
  onRetry() {
    if (this.data.streaming) return   // EC-4: 防止 streaming 中重复触发
    const messages = this.data.messages
    // 从末尾往前找最后一条 user 消息
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === 'user' && messages[i].type === 'text') {
        const text = messages[i].text ?? ''
        if (!text) break
        // 移除最后一条 user 消息 和 其后的 AI 占位/错误消息，再重新发送
        const trimmed = messages.slice(0, i)
        const last = trimmed[trimmed.length - 1]
        this.setData({
          messages: trimmed,
          scrollIntoId: last?.id ?? '',
          inputValue: text,
          sendError: false,
        }, () => {
          this._refreshBottomLayout()
        })
        this.onSend()
        return
      }
    }
  },

  onImageTap(e: WechatMiniprogram.TouchEvent) {
    const ds = e.currentTarget.dataset as {
      images: string[]
      index: number
      captions?: string[]
      captionTexts?: string[]
    }
    this.setData({
      previewImages: ds.images,
      previewCurrent: Number(ds.index) || 0,
      previewCaptions: ds.captions ?? [],
      previewCaptionTexts: ds.captionTexts ?? [],
      showImagePreview: true,
    })
  },

  onPreviewClose() {
    this.setData({
      showImagePreview: false,
      previewImages: [],
      previewCurrent: 0,
      previewCaptions: [],
      previewCaptionTexts: [],
    })
  },

  onPreviewChange(e: WechatMiniprogram.CustomEvent<{ current: number }>) {
    this.setData({ previewCurrent: e.detail.current })
  },

  // ── 附件面板 ───────────────────────────────────────────────────────────────

  toggleAttach() {
    if (this.data.streaming) {
      wx.showToast({ title: '肌肤日记正在思考，请稍候', icon: 'none' })
      return
    }
    this.setData({ showAttach: !this.data.showAttach })
  },

  closeAttach() {
    if (!this.data.showAttach) return
    this.setData({ showAttach: false })
  },

  onAttachPanelTap() {},

  handleRemoveImage(e: WechatMiniprogram.TouchEvent) {
    const index = e.currentTarget.dataset.index
    const pendingImages = [...this.data.pendingImages]
    pendingImages.splice(index, 1)
    this.setData({
      pendingImages,
      inputCanSend: this._computeInputCanSend(this.data.inputValue, pendingImages),
    })
  },

  setPendingPhoto(tempImagePath: string) {
    if (!tempImagePath) return
    const pendingImages = [...this.data.pendingImages, tempImagePath]
    this.setData({
      pendingImages,
      showAttach: false,
      inputCanSend: this._computeInputCanSend(this.data.inputValue, pendingImages),
    })
  },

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
            success: (m) => { if (m.confirm) wx.openSetting() },
          })
        } else {
          wx.authorize({
            scope: 'scope.camera',
            success: () => this.navigateToCamera(),
            fail: () => {
              wx.showModal({
                title: '需要相机权限',
                content: '拍摄需要相机权限。若此前拒绝过，请在设置中开启「相机」。',
                confirmText: '去设置',
                cancelText: '取消',
                success: (m) => { if (m.confirm) wx.openSetting() },
              })
            },
          })
        }
      },
      fail: () => {
        wx.authorize({
          scope: 'scope.camera',
          success: () => this.navigateToCamera(),
          fail: () => wx.showToast({ title: '需要相机权限', icon: 'none' }),
        })
      },
    })
  },

  navigateToCamera() {
    wx.navigateTo({
      url: '/pages/camera/index',
      events: {
        cameraCapture: (data: { tempImagePath: string }) => {
          if (data?.tempImagePath) this.setPendingPhoto(data.tempImagePath)
        },
      },
    })
  },

  onAlbum() {
    this.setData({ showAttach: false })
    this.pickFromAlbum()
  },

  pickFromAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      sizeType: ['compressed'],
      success: (res) => {
        const path = res.tempFiles[0]?.tempFilePath
        if (path) this.setPendingPhoto(path)
      },
      fail: (err) => {
        const msg = String(err?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        console.warn('[skin-diary/chat] chooseMedia fail', err)
        wx.showToast({ title: '无法选择图片，请检查相册权限', icon: 'none' })
      },
    })
  },

  /** @deprecated 保留以兼容旧调用，新逻辑见 toggleAttach + onCamera/onAlbum */
  onImageUpload() {
    this.toggleAttach()
  },

  onBack() {
    wx.navigateBack()
  },

  onOpenHistory() {
    wx.navigateTo({ url: '/pages/report-history/index' })
  },

  /** NavBar 右侧 → 按钮 → 跳转状态页（Story 2.2） */
  onNavigateToStatus() {
    const url = skinDiaryChatEntryRoute(this.data.diaryRecordId)
    if (!url) {
      wx.showToast({ title: '暂无可查看的肌肤日记', icon: 'none' })
      return
    }
    wx.navigateTo({
      url,
      fail: (err) => {
        console.error('[skin-diary/chat] open diary detail failed', err)
        wx.showToast({ title: '暂时无法打开肌肤日记', icon: 'none' })
      },
    })
  },
})
