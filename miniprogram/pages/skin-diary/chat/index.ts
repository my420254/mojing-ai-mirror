// Figma: node 104-272（对话页面）
import { SkinDiaryApi, type ChipVO, type StepVO } from '../../../api/skin-diary'
import { SKIN_DIARY_ICON_DIARY } from '../../../constants/ui-assets'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type MsgType = 'text' | 'allConcerns' | 'singleConcern' | 'morningSteps' | 'eveningSteps'

interface ChatMsg {
  id: string
  role: 'user' | 'ai'
  type: MsgType
  /** type=text */
  text?: string
  /** type=singleConcern */
  chip?: ChipVO
  /** type=allConcerns */
  chips?: ChipVO[]
  /** type=morningSteps | eveningSteps */
  steps?: StepVO[]
}

interface PageData {
  statusBarHeight: number
  chips: ChipVO[]
  morningSteps: StepVO[]
  eveningSteps: StepVO[]
  messages: ChatMsg[]
  inputValue: string
  scrollIntoId: string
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
  showImagePreview: boolean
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

const OPENING_TEXT = '你好！我是你肌肤日记助手，可以帮你记录每天的皮肤状态和护肤步骤，追踪肌肤变化趋势。快来告诉我你今天的护肤情况吧！'

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

Page({
  data: {
    statusBarHeight: 0,
    chips: [],
    morningSteps: [],
    eveningSteps: [],
    messages: [],
    inputValue: '',
    scrollIntoId: '',
    diaryIconUrl: SKIN_DIARY_ICON_DIARY,
    streaming: false,
    sendError: false,
    autoSource: '',
    autoLabel: '',
    autoTab: '',
    previewImages: [],
    previewCurrent: 0,
    showImagePreview: false,
  } as PageData,

  onLoad(options) {
    const { statusBarHeight } = wx.getSystemInfoSync()
    const source = safeDecode((options?.source ?? '') as string)
    const label = safeDecode((options?.label ?? '') as string)
    const tab = safeDecode((options?.tab ?? '') as string)
    this.setData({ statusBarHeight, autoSource: source, autoLabel: label, autoTab: tab })
    this._init()
  },

  async _init() {
    // 先展示固定开场白（init 失败时保留）
    const opening: ChatMsg = {
      id: nextId(),
      role: 'ai',
      type: 'text',
      text: OPENING_TEXT,
    }
    this.setData({ messages: [opening], scrollIntoId: opening.id })

    // 并行发起：(1) diary latest  (2) chat init
    const [latestResult, initResult] = await Promise.allSettled([
      SkinDiaryApi.getLatest({ showLoading: false }),
      SkinDiaryApi.chatInit(),
    ])

    // (1) 加载日记数据
    if (latestResult.status === 'fulfilled') {
      const diary = latestResult.value.data
      if (diary) {
        this.setData({
          chips: Array.isArray(diary.chips) ? diary.chips : [],
          morningSteps: Array.isArray(diary.morningSteps) ? diary.morningSteps : [],
          eveningSteps: Array.isArray(diary.eveningSteps) ? diary.eveningSteps : [],
        })
      }
    } else {
      console.error('[skin-diary/chat] 加载日记数据失败', latestResult.reason)
    }

    // (2) 加载历史消息，非空时替换开场白
      if (initResult.status === 'fulfilled') {
      const initData = initResult.value?.data
      const recent = initData?.recentMessages
      // EC-5: 若用户已开始流式对话，不覆盖 messages
      if (!this.data.streaming && Array.isArray(recent) && recent.length > 0) {
        const historyMsgs: ChatMsg[] = recent.map((m) => ({
          id: nextId(),
          role: m.role === 'user' ? 'user' : 'ai',
          type: 'text' as MsgType,
          text: m.content,
        }))
        const last = historyMsgs[historyMsgs.length - 1]
        this.setData({ messages: historyMsgs, scrollIntoId: last.id })
      }
      // 空 recentMessages 时保留开场白，不做任何操作
    } else {
      console.warn('[skin-diary/chat] chat init 失败，使用固定开场白', initResult.reason)
      // 已有开场白，降级展示，页面不崩溃
    }

    // Story 2.2：根据 source 参数自动渲染本地卡片（直接展示，不发送 AI 消息）
    this._autoRenderCard()
  },

  /** 根据状态页传入的 source 参数自动渲染对应卡片 */
  _autoRenderCard() {
    const { autoSource, autoLabel, autoTab } = this.data
    if (!autoSource) return

    if (autoSource === 'chip' && autoLabel) {
      const normalizedLabel = safeDecode(autoLabel)
      const chip = this.data.chips.find((c) => safeDecode(c.label) === normalizedLabel)
      if (chip) {
        this._push({ id: nextId(), role: 'ai', type: 'singleConcern', chip })
      } else {
        console.warn('[skin-diary/chat] auto chip not found', { autoLabel: normalizedLabel })
      }
    } else if (autoSource === 'wonder') {
      if (this.data.chips.length > 0) {
        this._push({ id: nextId(), role: 'ai', type: 'allConcerns', chips: this.data.chips })
      }
    } else if (autoSource === 'step') {
      const isMorning = autoTab !== 'evening'
      const steps = isMorning ? this.data.morningSteps : this.data.eveningSteps
      const msgType: MsgType = isMorning ? 'morningSteps' : 'eveningSteps'
      if (steps && steps.length > 0) {
        this._push({ id: nextId(), role: 'ai', type: msgType, steps })
      }
    }

    // 消费后清空，防止重复触发
    this.setData({ autoSource: '', autoLabel: '', autoTab: '' })
  },

  /** 追加消息并自动滚动到最新 */
  _push(...msgs: ChatMsg[]) {
    const messages = [...this.data.messages, ...msgs]
    const last = msgs[msgs.length - 1]
    this.setData({ messages, scrollIntoId: last.id })
  },

  // ---- Current concerns tap (Figma: node 1-4115 entry) ----
  onAllConcernsTap() {
    if (this.data.chips.length === 0) return

    this._push(
      { id: nextId(), role: 'user', type: 'text', text: '查看当前关注' },
      { id: nextId(), role: 'ai', type: 'allConcerns', chips: this.data.chips },
    )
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
  },

  // ---- Input (Figma: input box node 104-839) ----
  onInputChange(e: WechatMiniprogram.Input) {
    this.setData({ inputValue: e.detail.value })
  },

  onSend() {
    const text = this.data.inputValue.trim()
    if (!text || this.data.streaming) return

    this.setData({ inputValue: '', sendError: false, streaming: true })

    // Push user bubble
    const userMsg: ChatMsg = { id: nextId(), role: 'user', type: 'text', text }
    // Push AI placeholder bubble
    const aiMsgId = nextId()
    const aiMsg: ChatMsg = { id: aiMsgId, role: 'ai', type: 'text', text: '' }
    this._push(userMsg, aiMsg)

    SkinDiaryApi.skinDiaryChat(text, {
      onData: (chunk: string) => {
        // 追加到最后一条 AI 消息
        const messages = this.data.messages
        const idx = messages.findIndex((m) => m.id === aiMsgId)
        if (idx === -1) return
        const updated = [...messages]
        updated[idx] = { ...updated[idx], text: (updated[idx].text ?? '') + chunk }
        this.setData({ messages: updated, scrollIntoId: aiMsgId })
      },
      onDone: () => {
        this.setData({ streaming: false })
      },
      onError: (err: unknown) => {
        console.error('[skin-diary/chat] SSE 失败', err)
        // 将 AI 占位 bubble 改为错误提示
        const messages = this.data.messages
        const idx = messages.findIndex((m) => m.id === aiMsgId)
        if (idx !== -1) {
          const updated = [...messages]
          updated[idx] = { ...updated[idx], text: '发送失败，请点击重试' }
          this.setData({ messages: updated, streaming: false, sendError: true })
        } else {
          this.setData({ streaming: false, sendError: true })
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
        })
        this.onSend()
        return
      }
    }
  },

  onImageTap(e: WechatMiniprogram.TouchEvent) {
    const { images, index } = e.currentTarget.dataset as { images: string[]; index: number }
    this.setData({ previewImages: images, previewCurrent: index, showImagePreview: true })
  },

  onPreviewClose() {
    this.setData({ showImagePreview: false, previewImages: [], previewCurrent: 0 })
  },

  onPreviewChange(e: WechatMiniprogram.CustomEvent<{ current: number }>) {
    this.setData({ previewCurrent: e.detail.current })
  },

  onImageUpload() {
    wx.chooseMedia({
      mediaType: ['image'],
      count: 1,
      success: (res) => {
        // TODO: 上传逻辑待确认接口后补充
        console.log('选图成功', res.tempFiles)
      },
    })
  },

  onBack() {
    wx.navigateBack()
  },

  /** NavBar 右侧 → 按钮 → 跳转状态页（Story 2.2） */
  onNavigateToStatus() {
    wx.navigateTo({ url: '/pages/skin-diary/index' })
  },
})
