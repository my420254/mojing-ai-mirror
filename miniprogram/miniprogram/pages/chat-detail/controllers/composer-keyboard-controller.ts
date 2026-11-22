/** 最新消息与输入区/键盘间距：用列表末尾占位 height 控制（非 .msg-list 底 padding 白条） */
export const MSG_LIST_TAIL_GAP_BASE_PX = 24
export const MSG_LIST_TAIL_GAP_KEYBOARD_EXTRA_PX = 22
/** 键盘收起后，原生视口 / 输入栏坐标会滞后一帧；这期间不能把压缩高度写成静息基准。 */
export const COMPOSER_KEYBOARD_SETTLE_MS = 400

export function computeMsgListTailGapPx(keyboardBottomPx: number): number {
  const kb = keyboardBottomPx || 0
  return MSG_LIST_TAIL_GAP_BASE_PX + (kb > 0 ? MSG_LIST_TAIL_GAP_KEYBOARD_EXTRA_PX : 0)
}

export interface ComposerKeyboardHost {
  data: {
    keyboardBottom: number
    msgListHeightPx: number
    msgListBaseHeightPx: number
    msgListTailGapPx: number
    messages: { role: string }[]
    scrollToId?: string
  }
  _isUnloading: boolean
  _composerFocused: boolean
  _composerKeyboardFrozenUntil: number
  _preKeyboardMsgListViewportPx: number
  _measuredMsgListViewportPx: number
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  _scheduleMessageListViewportSync: (delayMs?: number) => void
}

export function isComposerKeyboardSettling(host: ComposerKeyboardHost): boolean {
  return (
    host._composerFocused
    || (host.data.keyboardBottom || 0) > 0
    || Date.now() < host._composerKeyboardFrozenUntil
  )
}

export function snapshotComposerRestViewport(host: ComposerKeyboardHost): void {
  if ((host.data.keyboardBottom || 0) > 0) return
  const rest =
    host._measuredMsgListViewportPx > 0
      ? host._measuredMsgListViewportPx
      : host.data.msgListBaseHeightPx
  if (rest > 0) host._preKeyboardMsgListViewportPx = rest
}

export function restoreComposerRestViewport(host: ComposerKeyboardHost): number {
  const restored =
    host._preKeyboardMsgListViewportPx > 0
      ? host._preKeyboardMsgListViewportPx
      : host.data.msgListBaseHeightPx
  if (restored > 0) host._measuredMsgListViewportPx = restored
  return restored
}

export function applyComposerKeyboardHeight(host: ComposerKeyboardHost, height: number): void {
  const kb = Math.max(0, Math.round(height || 0))
  if (kb <= 0) {
    clearComposerKeyboardGeometry(host)
    return
  }
  snapshotComposerRestViewport(host)
  host._composerKeyboardFrozenUntil = 0
  const nextHeight = Math.max(100, host.data.msgListBaseHeightPx - kb)
  const nextGap = computeMsgListTailGapPx(kb)
  if (
    host.data.keyboardBottom === kb
    && host.data.msgListHeightPx === nextHeight
    && host.data.msgListTailGapPx === nextGap
  ) {
    return
  }
  host.setData(
    {
      keyboardBottom: kb,
      msgListHeightPx: nextHeight,
      msgListTailGapPx: nextGap,
    },
    () => {
      host._scheduleMessageListViewportSync(0)
    },
  )
}

export function clearComposerKeyboardGeometry(host: ComposerKeyboardHost): void {
  const restoredBase = restoreComposerRestViewport(host)
  const nextGap = computeMsgListTailGapPx(0)
  const alreadyRest =
    host.data.keyboardBottom === 0
    && host.data.msgListHeightPx === restoredBase
    && host.data.msgListBaseHeightPx === restoredBase
    && host.data.msgListTailGapPx === nextGap
  if (host._isUnloading) {
    host._composerKeyboardFrozenUntil = 0
    return
  }
  if (alreadyRest) {
    if (Date.now() < host._composerKeyboardFrozenUntil) {
      host._scheduleMessageListViewportSync(host._composerKeyboardFrozenUntil - Date.now())
    }
    return
  }
  host._composerKeyboardFrozenUntil = Date.now() + COMPOSER_KEYBOARD_SETTLE_MS
  host.setData(
    {
      keyboardBottom: 0,
      msgListHeightPx: restoredBase,
      msgListBaseHeightPx: restoredBase,
      msgListTailGapPx: nextGap,
    },
    () => {
      wx.pageScrollTo({ scrollTop: 0, duration: 0, fail() {} })
      host._scheduleMessageListViewportSync(COMPOSER_KEYBOARD_SETTLE_MS)
    },
  )
}

export function resetComposerKeyboardInset(host: ComposerKeyboardHost): void {
  host._composerFocused = false
  clearComposerKeyboardGeometry(host)
}

export function handleComposerInputFocus(
  host: ComposerKeyboardHost,
  e: WechatMiniprogram.TextareaFocus,
): void {
  host._composerFocused = true
  const keyboardHeight = (e.detail as { height?: number }).height || 0
  if (keyboardHeight > 0) applyComposerKeyboardHeight(host, keyboardHeight)
  const msgs = host.data.messages
  if (msgs.length) {
    setTimeout(() => {
      if (!host._isUnloading) {
        host.setData({ scrollToId: 'msg-list-tail-anchor' })
      }
    }, 80)
  }
}
