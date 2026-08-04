import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import { ChatApi } from '../../api/chat'
import DeepReportApi from '../../api/deep-report'
import {
  createAiProtocolStream,
  type AiProtocolStreamHandle,
  type AiProtocolStreamMessage,
} from '../../utils/ai-protocol-stream'
import {
  type ChatMessage,
  enrichAiBubbleFlags,
  ensureGenieSessionId,
  loadGenieSheetHistoryFromApi,
  mapPatchUserByKey,
  withTimeDividers,
} from '../../utils/genie-sheet-chat'
import { getAccessToken } from '../../utils/request'
import { sseDiag } from '../../utils/sse-diagnostics'
import { setNextPageTrigger, trackAction } from '../../utils/behavior-tracker'

const REPORT_INLINE_CHEVRON_SRC = '/assets/images/report_inline_chevron.png'
const FAB_POS_STORAGE_KEY = 'genie-fab-position'

interface StoredFabRatios {
  xRatio: number
  yRatio: number
}

function getFabLayout(): 'tab' | 'stack' | 'chatDetail' {
  const pages = getCurrentPages()
  const cur = pages[pages.length - 1]
  const route = cur?.route || ''
  if (
    route === 'pages/chat/index' ||
    route === 'pages/wiki/index' ||
    route === 'pages/profile/index' ||
    route === 'pages/skincare-cabinet/index' ||
    route === 'pages/skincare-cabinet/product-list/index'
  ) {
    return 'tab'
  }
  if (route === 'pages/chat-detail/index') {
    return 'chatDetail'
  }
  return 'stack'
}

function getPageTabBar(): { setData: (d: Record<string, unknown>) => void } | null {
  const pages = getCurrentPages()
  const page = pages[pages.length - 1] as WechatMiniprogram.Page.Instance<
    WechatMiniprogram.IAnyObject,
    WechatMiniprogram.IAnyObject
  >
  if (page && typeof page.getTabBar === 'function') {
    return page.getTabBar() as { setData: (d: Record<string, unknown>) => void }
  }
  return null
}

function fabSizePx(windowWidth: number): number {
  return (112 * windowWidth) / 750
}

function readStoredRatios(): StoredFabRatios | null {
  try {
    const raw = wx.getStorageSync(FAB_POS_STORAGE_KEY) as StoredFabRatios | string
    if (raw && typeof raw === 'object' && 'xRatio' in raw && 'yRatio' in raw) {
      const x = Number((raw as StoredFabRatios).xRatio)
      const y = Number((raw as StoredFabRatios).yRatio)
      if (!Number.isFinite(x) || !Number.isFinite(y)) return null
      return {
        xRatio: Math.min(1, Math.max(0, x)),
        yRatio: Math.min(1, Math.max(0, y)),
      }
    }
  } catch {
    /* ignore */
  }
  return null
}

function defaultFabPx(
  layout: 'tab' | 'stack' | 'chatDetail',
  ww: number,
  wh: number,
  fabPx: number,
  sys: WechatMiniprogram.SystemInfo,
): { left: number; top: number } {
  const rpx = (r: number) => (r * ww) / 750
  const safeBottom = sys.safeArea ? wh - sys.safeArea.bottom : 0
  let bottomR = 64
  if (layout === 'tab') bottomR = 200
  else if (layout === 'chatDetail') bottomR = 280
  const marginR = rpx(32)
  const bottomPx = rpx(bottomR) + safeBottom
  const left = ww - marginR - fabPx
  const top = wh - bottomPx - fabPx
  return { left, top }
}

function clampFabPosition(
  left: number,
  top: number,
  ww: number,
  wh: number,
  fabPx: number,
  sys: WechatMiniprogram.SystemInfo,
): { left: number; top: number } {
  const minL = sys.safeArea ? sys.safeArea.left : 0
  const maxL = Math.max(minL, ww - fabPx)
  const minT = sys.safeArea ? sys.safeArea.top : 0
  const maxT = Math.max(minT, wh - fabPx)
  return {
    left: Math.min(maxL, Math.max(minL, left)),
    top: Math.min(maxT, Math.max(minT, top)),
  }
}

/** 真机与开发者工具对 vh 口径常不一致，用 windowHeight 算弹层像素更稳 */
function sheetPopupLayoutPx(whRaw: number): { panelPx: number; bodyInnerGuessPx: number } {
  const wh = Math.max(400, Math.floor(whRaw || 640))
  const panelPx = Math.max(360, Math.min(Math.round(wh * 0.75), Math.round(wh * 0.88)))
  const chromePx = Math.round(Math.min(280, wh * 0.22))
  const bodyInnerGuessPx = Math.max(200, panelPx - chromePx)
  return { panelPx, bodyInnerGuessPx }
}

type FabThis = WechatMiniprogram.Component.TrivialInstance & {
  data: Record<string, unknown>
  setData: (d: Record<string, unknown>) => void
}

Component({
  data: {
    fairyAvatarSrc: FIGMA_FAIRY_AVATAR,
    reportInlineChevronSrc: REPORT_INLINE_CHEVRON_SRC,
    /** 半屏内与 chat-detail 同结构的会话消息 */
    sheetMessages: [] as ChatMessage[],
    sheetScrollIntoView: '',
    sheetInputValue: '',
    sheetInputCanSend: false,
    sheetGenieSending: false,
    sheetHistoryLoading: false,
    /** scroll-view 内层 min-height（px）；辅以测量/兜底，避免真机 boundingClientRect 偏小留白板 */
    sheetBodyInnerMinPx: 0,
    /** 半屏白底高度（px），勿用 vh：真机与开发者工具差异大 */
    sheetPanelHeightPx: 0,
    /** 点击全屏时，先执行底部向上拓展动画 */
    sheetExpandingToFull: false,
    showChatBottomSheet: false,
    chatBottomSheetActive: false,
    fabLeftPx: 0,
    fabTopPx: 0,
    fabNeedLogin: false,
    reportProgress: -1 as number,
    sendArrowIdle: '../../assets/icons/send-arrow-idle-figma-80873.svg',
    sendArrowActive: '../../assets/icons/send-arrow-active-figma-80873.svg',
  },

  lifetimes: {
    ready() {
      this.syncFabPosition()
      this.syncFabNeedLogin()
    },
    detached() {
      this.cleanupSheetStream()
    },
  },

  pageLifetimes: {
    show() {
      this.syncFabPosition()
      this.syncFabNeedLogin()
      if (getAccessToken()) {
        void this.syncReportProgress()
        if (this.data.showChatBottomSheet) {
          void this.loadSheetHistory()
          setTimeout(() => this.measureSheetScrollBody(), 120)
        }
      } else {
        this.setData({ sheetMessages: [], sheetScrollIntoView: '', reportProgress: -1 })
      }
    },
    hide() {
      if (this.data.showChatBottomSheet) {
        this.cleanupSheetStream()
        this.setData({
          chatBottomSheetActive: false,
          showChatBottomSheet: false,
          sheetGenieSending: false,
          sheetBodyInnerMinPx: 0,
          sheetPanelHeightPx: 0,
          sheetExpandingToFull: false,
        })
        const bar = getPageTabBar()
        if (bar) bar.setData({ hidden: false })
      }
    },
  },

  methods: {
    cleanupSheetStream(this: FabThis) {
      ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = true
      try {
        ;(this as unknown as { _activeSseTask?: { abort?: () => void } })._activeSseTask?.abort?.()
      } catch {
        /* ignore */
      }
      ;(this as unknown as { _activeSseTask?: unknown })._activeSseTask = null
      ;(this as unknown as { _activeAiStream?: { destroy?: () => void } })._activeAiStream?.destroy?.()
      ;(this as unknown as { _activeAiStream?: unknown })._activeAiStream = null
      ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = false
    },

    syncFabNeedLogin() {
      this.setData({ fabNeedLogin: !getAccessToken() })
    },

    computeSheetInputCanSend(this: FabThis, nextValue?: string): boolean {
      if (this.data.sheetGenieSending) return false
      const text = (nextValue != null ? nextValue : String(this.data.sheetInputValue || '')).trim()
      return text.length > 0
    },

    /** 附件（拍照等）与完整输入体验一致：引导全屏会话页 */
    onSheetAttachTap(this: FabThis) {
      if (!getAccessToken()) {
        wx.showToast({ title: '请先登录', icon: 'none' })
        return
      }
      wx.showToast({ title: '拍照、相册请在全屏对话中使用', icon: 'none', duration: 2000 })
      void Promise.resolve().then(() => this.openFullChatPage())
    },

    openFullChatPage(this: FabThis) {
      if (!getAccessToken()) {
        wx.navigateTo({ url: '/pages/activate/index?from=chat' })
        return
      }
      if (this.data.sheetExpandingToFull) return
      this.cleanupSheetStream()
      const sys = wx.getSystemInfoSync()
      const wh = sys.windowHeight || sys.screenHeight || 640
      const chromePx = Math.round(Math.min(280, wh * 0.22))
      this.setData({
        sheetExpandingToFull: true,
        sheetPanelHeightPx: wh,
        sheetBodyInnerMinPx: Math.max(200, wh - chromePx),
      })
      const bar = getPageTabBar()
      if (bar) bar.setData({ hidden: false })
      setTimeout(() => {
        wx.navigateTo({
          url: '/pages/chat-detail/index?type=genie',
          animationType: 'none',
          animationDuration: 0,
        } as WechatMiniprogram.NavigateToOption)
      }, 260)
    },

    onSheetHandleTouchStart(this: FabThis, e: WechatMiniprogram.TouchEvent) {
      ;(this as unknown as { _sheetHandleY0?: number })._sheetHandleY0 = e.touches[0].clientY
      ;(this as unknown as { _sheetHandleExpandArm?: boolean })._sheetHandleExpandArm = false
    },

    onSheetHandleTouchMove(this: FabThis, e: WechatMiniprogram.TouchEvent) {
      const y0 = (this as unknown as { _sheetHandleY0?: number })._sheetHandleY0 ?? e.touches[0].clientY
      const dy = y0 - e.touches[0].clientY
      if (dy > 40) {
        ;(this as unknown as { _sheetHandleExpandArm?: boolean })._sheetHandleExpandArm = true
      }
    },

    onSheetHandleTouchEnd(this: FabThis) {
      const arm = (this as unknown as { _sheetHandleExpandArm?: boolean })._sheetHandleExpandArm
      ;(this as unknown as { _sheetHandleExpandArm?: boolean })._sheetHandleExpandArm = false
      if (arm) {
        this.openFullChatPage()
      }
    },

    onSheetInput(this: FabThis, e: WechatMiniprogram.TextareaInput) {
      const next = e.detail.value || ''
      this.setData({
        sheetInputValue: next,
        sheetInputCanSend: this.computeSheetInputCanSend(next),
      })
    },

    onSheetConfirmSend(this: FabThis) {
      this.onSheetSendAction()
    },

    onStopSheetThinking(this: FabThis) {
      if (!this.data.sheetGenieSending) return
      ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = true
      this.cleanupSheetStream()
      const msgs = (this.data.sheetMessages as ChatMessage[]).map((m) =>
        m.role === 'ai' && m.thinkingActive ? { ...m, thinkingActive: false } : m,
      )
      const lastAiIdx = [...msgs].reverse().findIndex((m) => m.role === 'ai')
      if (lastAiIdx >= 0) {
        const idx = msgs.length - 1 - lastAiIdx
        const target = msgs[idx]
        msgs[idx] = {
          ...target,
          content: String(target.content || '').trim() || '已停止思考',
          thinkingActive: false,
          showImageSseLoading: false,
        }
      }
      this.setData({
        sheetMessages: enrichAiBubbleFlags(msgs, { genieSending: false }),
        sheetGenieSending: false,
        sheetInputCanSend: this.computeSheetInputCanSend(),
      })
      ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = false
    },

    onSheetSendAction(this: FabThis) {
      if (this.data.sheetGenieSending) {
        this.onStopSheetThinking()
        return
      }
      const text = String(this.data.sheetInputValue || '').trim()
      if (!text) return
      void this.sendSheetTextMessage(text)
    },

    onRetrySheetUserMessage(this: FabThis, e: WechatMiniprogram.TouchEvent) {
      const k = (e.currentTarget as { dataset?: { msgKey?: string } })?.dataset?.msgKey
      if (!k) return
      const raw = (this.data.sheetMessages as ChatMessage[]).filter((m) => m.role !== 'time')
      const m = raw.find((x) => x.msgKey === k && x.role === 'user')
      if (!m || m.sendStatus !== 'failed' || m.msgType !== 'text') return
      void this.sendSheetTextMessage(String(m.content || ''), { retryUserMsgKey: k })
    },

    async syncReportProgress(this: FabThis) {
      if (!getAccessToken()) {
        this.setData({ reportProgress: -1 })
        return
      }
      try {
        const res = await DeepReportApi.getLatestUnreadReport({
          showLoading: false,
          showError: false,
          auth: true,
        })
        if (res.code === 0 && res.data != null) {
          this.setData({ reportProgress: 100 })
        } else {
          this.setData({ reportProgress: -1 })
        }
      } catch {
        this.setData({ reportProgress: -1 })
      }
    },

    async loadSheetHistory(this: FabThis) {
      if (!getAccessToken()) return
      const loadStartedAt = Date.now()
      this.setData({ sheetHistoryLoading: true })
      try {
        const msgs = await loadGenieSheetHistoryFromApi()
        const lastSend = (this as unknown as { _sheetGenieLastSendAt?: number })._sheetGenieLastSendAt || 0
        if (lastSend > loadStartedAt) {
          this.setData({ sheetHistoryLoading: false })
          return
        }
        const n = msgs.length
        this.setData(
          {
            sheetMessages: msgs,
            sheetHistoryLoading: false,
            sheetScrollIntoView: '',
          },
          () => {
            this.measureSheetScrollBody()
            if (n > 0) {
              setTimeout(() => {
                this.setData({ sheetScrollIntoView: `fab-msg-${n - 1}` })
              }, 80)
            }
          },
        )
      } catch {
        this.setData({ sheetHistoryLoading: false })
      }
    },

    _scrollSheetToEnd(this: FabThis) {
      const msgs = this.data.sheetMessages as ChatMessage[]
      const n = msgs.length
      this.setData({ sheetScrollIntoView: '' })
      if (n > 0) {
        setTimeout(() => this.setData({ sheetScrollIntoView: `fab-msg-${n - 1}` }), 80)
      }
    },

    measureSheetScrollBody(this: FabThis) {
      if (!this.data.showChatBottomSheet) return
      const sys = wx.getSystemInfoSync()
      const wh = sys.windowHeight || sys.screenHeight || 640
      const { bodyInnerGuessPx } = sheetPopupLayoutPx(wh)
      const panelPx = this.data.sheetPanelHeightPx as number
      const chromePx = Math.round(Math.min(280, wh * 0.22))
      const fallbackInner =
        panelPx > 0 ? Math.max(200, panelPx - chromePx) : bodyInnerGuessPx

      wx.nextTick(() => {
        this.createSelectorQuery()
          .in(this)
          .select('.chat-popup-sheet__body')
          .boundingClientRect((rect) => {
            const hRaw = rect && typeof rect.height === 'number' ? Math.round(rect.height) : 0
            let h = hRaw
            if (hRaw <= 1) {
              h = fallbackInner
            } else if (hRaw < fallbackInner * 0.92) {
              h = fallbackInner
            }
            const prev = this.data.sheetBodyInnerMinPx as number
            if (h === prev) return
            this.setData({ sheetBodyInnerMinPx: h }, () => {
              if ((this.data.sheetMessages as ChatMessage[]).length > 0) {
                this._scrollSheetToEnd()
              }
            })
          })
          .exec()
      })
    },

    syncFabPosition(this: FabThis) {
      const sys = wx.getSystemInfoSync()
      const ww = sys.windowWidth || sys.screenWidth
      const wh = sys.windowHeight || sys.screenHeight
      const fabPx = fabSizePx(ww)
      const stored = readStoredRatios()
      let left: number
      let top: number
      if (stored) {
        const minL = sys.safeArea ? sys.safeArea.left : 0
        const minT = sys.safeArea ? sys.safeArea.top : 0
        const maxL = Math.max(minL, ww - fabPx)
        const maxT = Math.max(minT, wh - fabPx)
        left = minL + stored.xRatio * (maxL - minL)
        top = minT + stored.yRatio * (maxT - minT)
      } else {
        const pos = defaultFabPx(getFabLayout(), ww, wh, fabPx, sys)
        left = pos.left
        top = pos.top
      }
      const c = clampFabPosition(left, top, ww, wh, fabPx, sys)
      this.setData({ fabLeftPx: c.left, fabTopPx: c.top })
    },

    persistFabRatios(this: FabThis, left: number, top: number) {
      const sys = wx.getSystemInfoSync()
      const ww = sys.windowWidth || sys.screenWidth
      const wh = sys.windowHeight || sys.screenHeight
      const fabPx = fabSizePx(ww)
      const minL = sys.safeArea ? sys.safeArea.left : 0
      const minT = sys.safeArea ? sys.safeArea.top : 0
      const maxL = Math.max(minL + 1, ww - fabPx)
      const maxT = Math.max(minT + 1, wh - fabPx)
      const xRatio = (left - minL) / Math.max(1, maxL - minL)
      const yRatio = (top - minT) / Math.max(1, maxT - minT)
      try {
        wx.setStorageSync(FAB_POS_STORAGE_KEY, {
          xRatio: Math.min(1, Math.max(0, xRatio)),
          yRatio: Math.min(1, Math.max(0, yRatio)),
        })
      } catch {
        /* ignore */
      }
    },

    onFabTouchStart(this: FabThis, e: WechatMiniprogram.TouchEvent) {
      if (this.data.showChatBottomSheet) return
      const t = e.touches[0]
      ;(this as unknown as { _fabDragStartX?: number })._fabDragStartX = t.clientX
      ;(this as unknown as { _fabDragStartY?: number })._fabDragStartY = t.clientY
      ;(this as unknown as { _fabDragOrigLeft?: number })._fabDragOrigLeft = this.data.fabLeftPx as number
      ;(this as unknown as { _fabDragOrigTop?: number })._fabDragOrigTop = this.data.fabTopPx as number
      ;(this as unknown as { _fabDragMoved?: boolean })._fabDragMoved = false
    },

    onFabTouchMove(this: FabThis, e: WechatMiniprogram.TouchEvent) {
      if (this.data.showChatBottomSheet) return
      const t = e.touches[0]
      const sx = (this as unknown as { _fabDragStartX?: number })._fabDragStartX ?? 0
      const sy = (this as unknown as { _fabDragStartY?: number })._fabDragStartY ?? 0
      const dx = t.clientX - sx
      const dy = t.clientY - sy
      if (Math.abs(dx) > 8 || Math.abs(dy) > 8) {
        ;(this as unknown as { _fabDragMoved?: boolean })._fabDragMoved = true
      }
      const sys = wx.getSystemInfoSync()
      const ww = sys.windowWidth || sys.screenWidth
      const wh = sys.windowHeight || sys.screenHeight
      const fabPx = fabSizePx(ww)
      const ol = (this as unknown as { _fabDragOrigLeft?: number })._fabDragOrigLeft ?? 0
      const ot = (this as unknown as { _fabDragOrigTop?: number })._fabDragOrigTop ?? 0
      const c = clampFabPosition(ol + dx, ot + dy, ww, wh, fabPx, sys)
      this.setData({ fabLeftPx: c.left, fabTopPx: c.top })
    },

    onFabTouchEnd(this: FabThis) {
      if (this.data.showChatBottomSheet) return
      const moved = (this as unknown as { _fabDragMoved?: boolean })._fabDragMoved
      if (moved) {
        this.persistFabRatios(this.data.fabLeftPx as number, this.data.fabTopPx as number)
      } else {
        this.openChatBottomSheet()
      }
    },

    openChatBottomSheet(this: FabThis) {
      if (this.data.showChatBottomSheet) return
      this.syncFabNeedLogin()
      const bar = getPageTabBar()
      if (bar) bar.setData({ hidden: true })
      const sys = wx.getSystemInfoSync()
      const wh = sys.windowHeight || sys.screenHeight || 600
      const { panelPx, bodyInnerGuessPx } = sheetPopupLayoutPx(wh)
      this.setData({
        showChatBottomSheet: true,
        sheetInputCanSend: this.computeSheetInputCanSend(),
        sheetPanelHeightPx: panelPx,
        sheetBodyInnerMinPx: bodyInnerGuessPx,
        sheetExpandingToFull: false,
      })
      setTimeout(() => this.setData({ chatBottomSheetActive: true }), 50)
      ;[80, 200, 380, 520, 720].forEach((ms) => setTimeout(() => this.measureSheetScrollBody(), ms))
      if (getAccessToken()) {
        void this.loadSheetHistory()
        void this.syncReportProgress()
      }
    },

    closeChatBottomSheet(this: FabThis) {
      if (this.data.sheetExpandingToFull) return
      this.cleanupSheetStream()
      this.setData({ chatBottomSheetActive: false, sheetGenieSending: false })
      setTimeout(() => {
        this.setData({
          showChatBottomSheet: false,
          sheetInputCanSend: this.computeSheetInputCanSend(),
          sheetBodyInnerMinPx: 0,
          sheetPanelHeightPx: 0,
          sheetExpandingToFull: false,
        })
        const bar = getPageTabBar()
        if (bar) bar.setData({ hidden: false })
      }, 300)
    },

    goReportChat(this: FabThis) {
      trackAction('genie_sheet.result_card_click', { value: 'deep_report' })
      setNextPageTrigger('genie_sheet.result_card_click', 'page.chat_detail.report')
      this.cleanupSheetStream()
      this.setData({
        chatBottomSheetActive: false,
        showChatBottomSheet: false,
        sheetBodyInnerMinPx: 0,
        sheetPanelHeightPx: 0,
        sheetExpandingToFull: false,
      })
      const bar = getPageTabBar()
      if (bar) bar.setData({ hidden: false })
      wx.navigateTo({ url: '/pages/chat-detail/index?type=report' })
    },

    async sendSheetTextMessage(this: FabThis, text: string, opt?: { retryUserMsgKey?: string }) {
      if (!getAccessToken()) {
        wx.showToast({ title: '请先登录后再发送', icon: 'none' })
        return
      }
      const stripped = String(text || '').trim()
      if (!stripped) {
        this.setData({
          sheetGenieSending: false,
          sheetInputCanSend: this.computeSheetInputCanSend(),
        })
        return
      }
      sseDiag.markSend()
      ;(this as unknown as { _sheetGenieLastSendAt?: number })._sheetGenieLastSendAt = Date.now()
      ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = false
      this.setData({ sheetGenieSending: true, sheetInputCanSend: false })

      let userMsg: ChatMessage
      let withAiPlaceholder: ChatMessage[]

      if (opt?.retryUserMsgKey) {
        const raw = (this.data.sheetMessages as ChatMessage[]).filter((m) => m.role !== 'time')
        const uidx = raw.findIndex((m) => m.msgKey === opt.retryUserMsgKey && m.role === 'user')
        if (uidx < 0) {
          this.setData({ sheetGenieSending: false, sheetInputCanSend: this.computeSheetInputCanSend() })
          return
        }
        const u = raw[uidx]
        if (u.sendStatus !== 'failed' || u.msgType !== 'text') {
          this.setData({ sheetGenieSending: false, sheetInputCanSend: this.computeSheetInputCanSend() })
          return
        }
        const { sendStatus: _rs, ...uRest } = u
        userMsg = { ...uRest, content: stripped }
        const next = raw.map((m, i) => {
          if (i === uidx) return userMsg
          if (i === uidx + 1 && m.role === 'ai') {
            return {
              ...m,
              msgType: 'text' as const,
              content: '…',
              showThinking: false,
              thinkingOpen: false,
              sentAtMs: Date.now(),
              thinkingActive: false,
              showThinkingBubble: true,
            } as ChatMessage
          }
          return m
        })
        withAiPlaceholder = next
        this.setData({
          sheetMessages: withTimeDividers(enrichAiBubbleFlags(withAiPlaceholder, { genieSending: true })),
        })
      } else {
        userMsg = {
          role: 'user',
          msgType: 'text' as const,
          msgKey: `txt-${Date.now()}`,
          content: stripped,
          sentAtMs: Date.now(),
        }
        const baseMessages = [
          ...(this.data.sheetMessages as ChatMessage[]).filter((m) => m.role !== 'time'),
          userMsg,
        ]
        const aiMsgKeyN = `ai-${Date.now()}`
        withAiPlaceholder = [
          ...baseMessages,
          {
            role: 'ai',
            msgType: 'text' as const,
            msgKey: aiMsgKeyN,
            content: '…',
            showThinking: false,
            thinkingOpen: false,
            sentAtMs: Date.now(),
            showThinkingBubble: true,
          },
        ]
        const withAiDisplay0 = withTimeDividers(
          enrichAiBubbleFlags(withAiPlaceholder, { genieSending: true }),
        )
        this.setData({
          sheetMessages: withAiDisplay0,
          sheetInputValue: '',
          sheetInputCanSend: false,
        })
        this._scrollSheetToEnd()
      }

      const uIdx = withAiPlaceholder.findIndex((m) => m.msgKey === userMsg.msgKey && m.role === 'user')
      const afterAi = uIdx >= 0 ? withAiPlaceholder[uIdx + 1] : undefined
      const aiMsgKey: string =
        afterAi && afterAi.role === 'ai' && afterAi.msgKey ? afterAi.msgKey : `ai-${Date.now()}`

      const userMsgKey = userMsg.msgKey as string
      const clearUserFailedAfterFirstChunk = () => {
        this.setData({
          sheetMessages: mapPatchUserByKey(
            this.data.sheetMessages as ChatMessage[],
            userMsgKey,
            (m) => {
              const o: ChatMessage = { ...m }
              delete o.sendStatus
              return o
            },
            { genieSending: this.data.sheetGenieSending },
          ),
        })
      }
      const markUserFailed = () => {
        this.setData({
          sheetMessages: mapPatchUserByKey(
            this.data.sheetMessages as ChatMessage[],
            userMsgKey,
            (m) => ({ ...m, sendStatus: 'failed' as const }),
            { genieSending: false },
          ),
        })
      }

      const stream = createAiProtocolStream({
        initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
        firstAiMsgKey: aiMsgKey,
        onChange: (next) => {
          const display = next.map((m) => {
            if (m.role === 'ai' && !String(m.content || '').trim()) {
              return { ...m, content: '…', showThinkingBubble: true }
            }
            return { ...m, showThinkingBubble: false }
          }) as ChatMessage[]
          const displayWithTime = withTimeDividers(
            enrichAiBubbleFlags(display, { genieSending: this.data.sheetGenieSending }),
          )
          this.setData({ sheetMessages: displayWithTime })
          this._scrollSheetToEnd()
        },
      })
      ;(this as unknown as { _activeAiStream?: AiProtocolStreamHandle })._activeAiStream = stream
      let gotFirstData = false

      const sessionId = await ensureGenieSessionId()
      if ((this as unknown as { _manualStopSending?: boolean })._manualStopSending) return
      if (!sessionId) {
        wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
        stream.destroy()
        this.setData({
          sheetGenieSending: false,
          sheetInputCanSend: this.computeSheetInputCanSend(),
          sheetMessages: mapPatchUserByKey(
            this.data.sheetMessages as ChatMessage[],
            userMsgKey,
            (m) => ({ ...m, sendStatus: 'failed' as const }),
            { genieSending: false },
          ),
        })
        ;(this as unknown as { _activeAiStream?: unknown })._activeAiStream = null
        return
      }

      try {
        sseDiag.markRequestStart()
        await ChatApi.sendMessageStream(
          {
            sessionId,
            messageType: 'text',
            content: stripped,
          },
          {
            onData: (chunk: string) => {
              if (!gotFirstData) {
                gotFirstData = true
                sseDiag.markFirstSseEvent()
                clearUserFailedAfterFirstChunk()
              }
              sseDiag.recordSseEvent('data')
              if (!sseDiag.hasFirstContentShown()) {
                const visible = chunk.replace(/^\[(CHAT|TOOL|BREAK|NEED_TOOL)\]\d*/g, '').trim()
                if (visible) sseDiag.markFirstContentShown()
              }
              stream.feed(chunk)
            },
            onTask: (task) => {
              ;(this as unknown as { _activeSseTask?: unknown })._activeSseTask = task
            },
            onDone: () => {
              sseDiag.markDone()
              stream.flush()
              if (!gotFirstData) markUserFailed()
            },
            onError: (err) => {
              if ((this as unknown as { _manualStopSending?: boolean })._manualStopSending) return
              console.error('[genie-chat-fab] SSE onError', err)
              markUserFailed()
              wx.showToast({ title: '回复失败，请重试', icon: 'none' })
            },
          },
        )
      } catch (e) {
        if ((this as unknown as { _manualStopSending?: boolean })._manualStopSending) return
        console.error('[genie-chat-fab] sendMessageStream 异常', e)
        stream.destroy()
        markUserFailed()
        wx.showToast({ title: '网络异常', icon: 'none' })
      } finally {
        sseDiag.printReport()
        ;(this as unknown as { _activeSseTask?: unknown })._activeSseTask = null
        ;(this as unknown as { _activeAiStream?: unknown })._activeAiStream = null
        ;(this as unknown as { _manualStopSending?: boolean })._manualStopSending = false
        this.setData({
          sheetGenieSending: false,
          sheetInputCanSend: this.computeSheetInputCanSend(),
          sheetMessages: enrichAiBubbleFlags(this.data.sheetMessages as ChatMessage[], {
            genieSending: false,
          }),
        })
      }
    },
  },
})
