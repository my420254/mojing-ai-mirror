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
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

let _msgIdSeed = 0
function nextId(): string {
  return `msg_${Date.now()}_${++_msgIdSeed}`
}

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
  } as PageData,

  onLoad() {
    const { statusBarHeight } = wx.getSystemInfoSync()
    this.setData({ statusBarHeight })
    this._init()
  },

  async _init() {
    // Show opening message immediately (Figma: node 104-302)
    const opening: ChatMsg = {
      id: nextId(),
      role: 'ai',
      type: 'text',
      text: '你好！我是你肌肤日记助手，可以帮你记录每天的皮肤状态和护肤步骤，追踪肌肤变化趋势。快来告诉我你今天的护肤情况吧！',
    }
    this.setData({ messages: [opening], scrollIntoId: opening.id })

    // Load latest diary data once
    try {
      const res = await SkinDiaryApi.getLatest({ showLoading: false })
      const diary = res.data
      if (!diary) return

      this.setData({
        chips: Array.isArray(diary.chips) ? diary.chips : [],
        morningSteps: Array.isArray(diary.morningSteps) ? diary.morningSteps : [],
        eveningSteps: Array.isArray(diary.eveningSteps) ? diary.eveningSteps : [],
      })
    } catch (e) {
      console.error('[skin-diary/chat] 加载日记数据失败', e)
      wx.showToast({ title: '加载失败，请重试', icon: 'none' })
    }
  },

  /** 追加消息并自动滚动到最新 */
  _push(...msgs: ChatMsg[]) {
    const messages = [...this.data.messages, ...msgs]
    const last = msgs[msgs.length - 1]
    this.setData({ messages, scrollIntoId: last.id })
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
    if (!text) return

    this.setData({ inputValue: '' })
    SkinDiaryApi.chat(text)

    this._push(
      { id: nextId(), role: 'user', type: 'text', text },
      { id: nextId(), role: 'ai', type: 'text', text: '功能即将上线，敬请期待～' },
    )
  },

  onBack() {
    wx.navigateBack()
  },

  /** NavBar 右侧 → 按钮 → 跳转状态页（Story 2.2） */
  onNavigateToStatus() {
    wx.navigateTo({ url: '/pages/skin-diary/index' })
  },
})
