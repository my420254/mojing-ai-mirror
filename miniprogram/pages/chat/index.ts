import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import {
  CHAT_LIST_CHEVRON,
  CHAT_LIST_DELETE_ICON,
  CHAT_LIST_DEVICE_IMAGE,
  CHAT_LIST_PIN_ICON,
  CHAT_LIST_REPORT_LOCK_ICON,
  CHAT_LIST_REPORT_IMAGE,
  CHAT_NAV_SPARKLE_LEFT_8709824,
  CHAT_NAV_SPARKLE_RIGHT_8709824,
  SKIN_DIARY_ICON_DIARY,
  TAB_BAR_CHAT_ICON,
  TAB_BAR_PROFILE_ICON,
  TAB_BAR_WIKI_ICON,
} from '../../constants/ui-assets'
import {
  fetchGenieSessionListLastSendTime,
  loadGenieFabHistoryFull,
  pickGenieSessionListPreview,
  pickLatestSendTimeRaw,
} from '../../utils/genie-fab-messages'
import { splitChatHistoryAiToBubbleTexts } from '../../utils/ai-protocol-stream'
import { formatChatListTime, parseSendTimeToMs } from '../../utils/chat-list-time'
import {
  computeGenieUnread,
  getGenieLastReadMessageId,
  setGenieLastReadMessageId,
} from '../../utils/genie-read-state'
import { getAccessToken } from '../../utils/request'
import { setNextPageTrigger } from '../../utils/behavior-tracker'
import { wsManager } from '../../utils/ws-manager'
import {
  ensureCustomTabBarVisible,
  isSkinDiaryTabBarUnlocked,
  syncCustomTabBarForPage,
  unlockSkinDiaryTabBar,
} from '../../utils/skin-diary-tab'
import { fetchAndPromptAccountCancellationIfNeeded } from '../../utils/account-cancel-guard'
import {
  persistChatConversationActivity,
  readChatConversationActivityMap,
} from '../../utils/chat-list-activity'
import DeepReportApi from '../../api/deep-report'
import SkinDiaryApi from '../../api/skin-diary'
import { ChatApi } from '../../api/chat'

let actionWidth = 130
/** 仅「置顶」一项时（魔镜精灵无删除）左滑露出宽度，对应 130rpx */
let actionWidthSingle = 65

const CHAT_PINS_STORAGE_KEY = 'chat_conversation_pins'

/**
 * Skyline 真机上 `.chat-scroll` 使用 flex:1 + height:0 时，scroll-view 可视高度常被算成 0，列表整段不可见；
 * 开发者工具与 WebView 行为不一致。改为用窗口高度减去顶栏与底部悬浮 Tab 占位，得到显式 px 高度。
 */
function computeChatScrollHeightPx(sys: WechatMiniprogram.SystemInfo): number {
  const ww = sys.windowWidth || sys.screenWidth || 375
  const wh = sys.windowHeight || sys.screenHeight || 667
  const statusBar = sys.statusBarHeight || 44
  const navBarPx = Math.ceil((126 / 750) * ww)
  const insets = sys.safeAreaInsets
  const safeBottom =
    typeof insets?.bottom === 'number'
      ? insets.bottom
      : sys.safeArea
        ? Math.max(0, sys.screenHeight - sys.safeArea.bottom)
        : 0
  const tabReservePx = Math.ceil(((68 + 91) / 750) * ww) + safeBottom
  return Math.max(160, Math.floor(wh - statusBar - navBarPx - tabReservePx))
}

interface ChatRow {
  id: number
  type: string
  avatarEmoji: string
  name: string
  message: string
  time: string
  unread: boolean
  unreadCount: number
  offsetX: number
  /** 置顶（魔镜精灵始终在列表最上，深度报告/设备管理置顶后紧挨其下且行背景为粉色） */
  pinned: boolean
  /** 用于列表排序：魔镜取服务端最后消息时间，报告/设备取最近一次从列表进入的时间（ms） */
  lastActivityMs?: number
}

function hydrateRowsActivityFromStorage(rows: ChatRow[]): ChatRow[] {
  const act = readChatConversationActivityMap()
  return rows.map((row) => {
    if (row.type === 'genie') return row
    const ms = act[String(row.id)]
    if (ms != null && Number.isFinite(ms)) {
      return { ...row, lastActivityMs: ms }
    }
    return row
  })
}

/** 魔镜精灵永远第 1 条；其下先置顶、后未置顶；各组内按 lastActivityMs 倒序（越新越靠上），相同时报告优先于设备 */
/** 肌肤日记始终可见（未解锁时显示锁图标）；深度报告仅在已触发后在列表中出现 */
function filterHiddenRows(rows: ChatRow[], reportUnlocked: boolean): ChatRow[] {
  if (reportUnlocked) return rows
  return rows.filter((r) => r.type !== 'report')
}

function buildBaseChatRows(
  pins: Record<string, boolean> = {},
  act: Record<string, number> = {},
): ChatRow[] {
  const genieStoredMs = act['1']
  const reportMs = act['2']
  const deviceMs = act['3']
  const skinDiaryMs = act['4']
  return [
    {
      id: 1,
      type: 'genie',
      avatarEmoji: '💫',
      name: '魔镜精灵',
      message: '已将「毛孔破译」和「成分检测」任务发给专属助手 ✨',
      time: genieStoredMs ? formatChatListTime(genieStoredMs) : '--',
      unread: false,
      unreadCount: 0,
      offsetX: 0,
      pinned: pins['1'] !== false,
      lastActivityMs: genieStoredMs ?? 0,
    },
    {
      id: 2,
      type: 'report',
      avatarEmoji: '📄',
      name: '深度报告',
      message: '本月魔法档案已生成，点击查看秘典',
      time: reportMs ? formatChatListTime(reportMs) : '周一',
      unread: false,
      unreadCount: 0,
      offsetX: 0,
      pinned: !!pins['2'],
      lastActivityMs: reportMs ?? 0,
    },
    {
      id: 3,
      type: 'device',
      avatarEmoji: '⚙️',
      name: '设备管理',
      message: '可调节亮度、色温、音量等魔镜设置',
      time: deviceMs ? formatChatListTime(deviceMs) : '周一',
      unread: false,
      unreadCount: 0,
      offsetX: 0,
      pinned: !!pins['3'],
      lastActivityMs: deviceMs ?? 0,
    },
    {
      id: 4,
      type: 'skin-diary',
      avatarEmoji: '📷',
      name: '肌肤日记',
      message: '动态记录皮肤状态，提供护肤步骤',
      time: skinDiaryMs ? formatChatListTime(skinDiaryMs) : '周一',
      unread: false,
      unreadCount: 0,
      offsetX: 0,
      pinned: !!pins['4'],
      lastActivityMs: skinDiaryMs ?? 0,
    },
  ]
}

function readBaseChatRowsFromStore(): ChatRow[] {
  return buildBaseChatRows(readStoredPins(), readChatConversationActivityMap())
}

function sortConversationsByPinAndTime(items: ChatRow[]): ChatRow[] {
  const list = items.map((c) => ({ ...c, offsetX: 0 }))
  const genie = list.find((c) => c.type === 'genie')
  const rest = list.filter((c) => c.type !== 'genie')
  const rank = (t: string) => (t === 'report' ? 0 : 1)
  const byTimeThenType = (a: ChatRow, b: ChatRow) => {
    const da = a.lastActivityMs ?? 0
    const db = b.lastActivityMs ?? 0
    if (db !== da) return db - da
    return rank(a.type) - rank(b.type)
  }
  const pinned = rest.filter((c) => c.pinned)
  const unpinned = rest.filter((c) => !c.pinned)
  pinned.sort(byTimeThenType)
  unpinned.sort(byTimeThenType)
  return genie ? [genie, ...pinned, ...unpinned] : [...pinned, ...unpinned]
}

function readStoredPins(): Record<string, boolean> {
  try {
    const raw = wx.getStorageSync(CHAT_PINS_STORAGE_KEY)
    return raw && typeof raw === 'object' ? (raw as Record<string, boolean>) : {}
  } catch {
    return {}
  }
}

function persistPins(rows: ChatRow[]) {
  const o: Record<string, boolean> = {}
  rows.forEach((c) => {
    o[String(c.id)] = !!c.pinned
  })
  try {
    wx.setStorageSync(CHAT_PINS_STORAGE_KEY, o)
  } catch {
    /* ignore */
  }
}

/** 魔镜精灵头像：`figma-assets` 包内 PNG */
const CHAT_HOME_FAIRY_SRC = FIGMA_FAIRY_AVATAR
const ASSETS = {
  navSparkleLeft: CHAT_NAV_SPARKLE_LEFT_8709824,
  navSparkleRight: CHAT_NAV_SPARKLE_RIGHT_8709824,
  genieImage: CHAT_HOME_FAIRY_SRC,
  reportImage: CHAT_LIST_REPORT_IMAGE,
  reportLockIcon: CHAT_LIST_REPORT_LOCK_ICON,
  deviceImage: CHAT_LIST_DEVICE_IMAGE,
  skinDiaryImage: SKIN_DIARY_ICON_DIARY,
  chevron: CHAT_LIST_CHEVRON,
  pinIcon: CHAT_LIST_PIN_ICON,
  deleteIcon: CHAT_LIST_DELETE_ICON,
  chatTabIcon: TAB_BAR_CHAT_ICON,
  bookTabIcon: TAB_BAR_WIKI_ICON,
  userTabIcon: TAB_BAR_PROFILE_ICON,
}

/**
 * 拉取硬件对话会话最新一条（type=1），用于合并进魔镜精灵行预览。
 * 硬件对话与小程序端聊天同在魔镜精灵页展示，因此最新预览/时间应落在魔镜精灵行，
 * 而非设备管理行。
 */
async function fetchHardwareDialoguePreview(): Promise<{
  preview: string
  activityMs: number
} | null> {
  /** 历史遗留：first-token 内部控制标记不应出现在列表预览 */
  const FIRST_TOKEN_PREFIX = '【已发送给用户的第一气泡，可以延续这条消息继续输出】'
  try {
    if (!getAccessToken()) return null
    const result = await ChatApi.listSessions(
      { pageNo: 1, pageSize: 1, type: 1 },
      { showLoading: false, showError: false, auth: true },
    )
    const latest = result.code === 0 ? result.data?.list?.[0] : undefined
    if (!latest) return null
    const last = latest.lastMessage
    let rawContent = String(last?.content || '').trim()
    if (rawContent.startsWith(FIRST_TOKEN_PREFIX)) {
      rawContent = rawContent.slice(FIRST_TOKEN_PREFIX.length).trimStart()
    }
    let preview = ''
    if (rawContent) {
      // 与小程序端聊天预览一致：按协议切分，取最后一个气泡文本
      const bubbles = splitChatHistoryAiToBubbleTexts(rawContent, last?.messageType)
      const lastBubble = bubbles[bubbles.length - 1] || ''
      preview = lastBubble.trim() || rawContent
    }
    if (!preview && last?.messageType === 'image') preview = '[图片]'
    const activityRaw = last?.sendTime || latest.updateTime || latest.createTime
    const activityMs = parseSendTimeToMs(activityRaw) ?? 0
    return { preview: preview || '', activityMs }
  } catch (e) {
    console.error('[chat/index] fetchHardwareDialoguePreview', e)
    return null
  }
}

/**
 * 魔镜精灵行 = 小程序端聊天 + 硬件对话 合并：
 * 取两者最新活动时间对应的预览与时间，活动时间持久化到魔镜精灵 key（1）。
 */
function mergeGenieRowPreview(
  appPreview: string,
  appActivityMs: number,
  appTimeStr: string,
  hw: { preview: string; activityMs: number } | null,
): { preview: string; activityMs: number; timeStr: string } {
  const hwMs = hw?.activityMs ?? 0
  if (hwMs > appActivityMs) {
    return {
      preview: hw?.preview || appPreview,
      activityMs: hwMs,
      timeStr: formatChatListTime(hwMs),
    }
  }
  return {
    preview: appPreview,
    activityMs: appActivityMs,
    timeStr: appTimeStr,
  }
}

Page({
  data: {
    statusBarHeight: 0,
    assets: ASSETS,
    fairyAvatarSrc: CHAT_HOME_FAIRY_SRC,
    conversations: [] as ChatRow[],
    /** 与 conversations 相同顺序，但未解锁时去掉「肌肤日记」行，供 wxml 渲染 */
    conversationsView: [] as ChatRow[],
    skinDiaryUnlocked: false,
    refresherTriggered: false,
    /** 对话列表 scroll-view 显式高度（px），避免 Skyline 真机 flex 子项高度为 0 */
    chatScrollHeightPx: 400,
    reportEntryUnlocked: false,
    showReportLockedModal: false,
    showSkinDiaryLockedModal: false,
  } as Record<string, any>,

  _startX: 0,
  _startY: 0,
  _baseOffset: 0,
  _swipeIdx: -1,
  _dir: '' as '' | 'h' | 'v',
  /** WebSocket 新消息监听卸载函数 */
  _unsubscribeWs: null as (() => void) | null,
  _lastAccountGuardAt: 0,
  _pageVisible: false,
  _onShowSetupTimer: 0,

  /**
   * 全量 4 行排序结果写入；同时生成 conversationsView，与底部「肌肤日记」Tab 同步解锁。
   */
  commitConversationsSorted(sorted: ChatRow[], options?: { persistPins?: boolean }) {
    this.setData({
      conversations: sorted,
      conversationsView: filterHiddenRows(sorted, this.data.reportEntryUnlocked as boolean),
      skinDiaryUnlocked: isSkinDiaryTabBarUnlocked(),
    })
    if (options?.persistPins) persistPins(sorted)
  },

  onLoad() {
    const sys = wx.getSystemInfoSync()
    const chatScrollHeightPx = computeChatScrollHeightPx(sys)
    this.setData({
      statusBarHeight: sys.statusBarHeight || 44,
      chatScrollHeightPx,
    })
    // 260rpx = 置顶+删除；130rpx = 仅置顶（魔镜精灵不可删除）
    actionWidth = Math.round((260 / 750) * sys.screenWidth)
    actionWidthSingle = Math.round((130 / 750) * sys.screenWidth)

    const base = buildBaseChatRows()
    const sorted = sortConversationsByPinAndTime(base)
    this.commitConversationsSorted(sorted)

    // 不在 onLoad 拉历史：app.json 将本页设为首页时，冷启动会在 token 写入前执行 onLoad；
    // 见 loadChatHistoryFromApi 与 onShow。
  },

  /**
   * 与 genie-chat-fab 共用 loadGenieFabHistoryFull（内部去重）：
   * 更新预览文案、最后一条 sendTime 格式化时间、未读角标（对比本地已读 messageId）。
   */
  async loadChatHistoryFromApi() {
    try {
      if (!getAccessToken()) return

      void this.autoUnlockSkinDiaryIfHasRecords()

      /** bustCache：避免与发消息前发起的 getHistory 请求去重，导致列表仍无最新一条、sendTime 为空 → 显示 -- */
      const [result, hw] = await Promise.all([
        loadGenieFabHistoryFull(true),
        fetchHardwareDialoguePreview(),
      ])
      const rawDesc = result.rawListDesc
      let rawRows = (this.data.conversations as ChatRow[]) || []
      if (!rawRows.length) rawRows = readBaseChatRowsFromStore()
      let conv = hydrateRowsActivityFromStorage(rawRows).map((row) => {
        if (row.type === 'report' || row.type === 'device' || row.type === 'skin-diary') {
          const ms = row.lastActivityMs ?? 0
          return { ...row, time: ms ? formatChatListTime(ms) : '周一' }
        }
        return row
      })
      if (!conv.length) return

      if (!rawDesc.length) {
        // 无小程序端聊天历史时：若硬件对话有消息，预览仍应展示在魔镜精灵行
        if (hw?.preview) {
          const next = conv.map((row) =>
            row.type === 'genie'
              ? {
                  ...row,
                  message: hw.preview,
                  time: hw.activityMs ? formatChatListTime(hw.activityMs) : '--',
                  unread: false,
                  unreadCount: 0,
                  lastActivityMs: hw.activityMs,
                }
              : row,
          )
          if (hw.activityMs > 0) persistChatConversationActivity(1, hw.activityMs)
          const sorted = sortConversationsByPinAndTime(next)
          this.commitConversationsSorted(sorted)
          return
        }
        const next = conv.map((row) =>
          row.type === 'genie'
            ? { ...row, time: '--', unread: false, unreadCount: 0, lastActivityMs: 0 }
            : row,
        )
        const sorted = sortConversationsByPinAndTime(next)
        this.commitConversationsSorted(sorted)
        return
      }

      const preview = pickGenieSessionListPreview(rawDesc)

      const rawSend = pickLatestSendTimeRaw(rawDesc)
      let genieActivityMs = parseSendTimeToMs(rawSend) ?? 0
      let timeStr = formatChatListTime(rawSend)
      if (!timeStr || !genieActivityMs) {
        const fallback = await fetchGenieSessionListLastSendTime()
        if (!timeStr) timeStr = formatChatListTime(fallback)
        if (!genieActivityMs) genieActivityMs = parseSendTimeToMs(fallback) ?? 0
      }
      const lastRead = getGenieLastReadMessageId()
      // 首次加载（lastRead 为空）时，将当前最新消息设为已读基准：
      // 避免把所有历史 AI 消息都算作未读，导致角标显示全量消息数。
      // 此后只有比这条更新的消息才会被计为未读。
      if (!lastRead && rawDesc.length > 0) {
        const newestId = rawDesc[0]?.messageId
        if (newestId) setGenieLastReadMessageId(newestId)
      }
      const effectiveLastRead = lastRead || (rawDesc[0]?.messageId ?? '')
      const { unread, unreadCount } = computeGenieUnread(rawDesc, effectiveLastRead)

      const merged = mergeGenieRowPreview(preview || '', genieActivityMs, timeStr, hw)
      const next = conv.map((row) => {
        if (row.type !== 'genie') return row
        return {
          ...row,
          ...(merged.preview ? { message: merged.preview } : {}),
          ...(merged.timeStr ? { time: merged.timeStr } : { time: '--' }),
          unread,
          unreadCount,
          lastActivityMs: merged.activityMs,
        }
      })
      if (merged.activityMs > 0) {
        persistChatConversationActivity(1, merged.activityMs)
      }
      const sorted = sortConversationsByPinAndTime(next)
      this.commitConversationsSorted(sorted)
    } catch (e) {
      console.error('[chat/index] loadChatHistoryFromApi', e)
    }
  },

  /**
   * 轮询/onShow 时的静默刷新：只做字段级差异更新，数据不变时零 setData，无闪烁。
   */
  async silentRefreshGenieRow() {
    try {
      if (!getAccessToken()) return

      const [result, hw] = await Promise.all([
        loadGenieFabHistoryFull(true),
        fetchHardwareDialoguePreview(),
      ])
      const rawDesc = result.rawListDesc
      const conv = this.data.conversations as ChatRow[]
      const view = this.data.conversationsView as ChatRow[]
      const genieIdx = conv.findIndex((r) => r.type === 'genie')
      if (genieIdx < 0) return
      const viewIdx = view.findIndex((r) => r.type === 'genie')
      const current = conv[genieIdx]

      // 无小程序端聊天历史时：硬件对话预览仍展示在魔镜精灵行；无硬件消息才重置为初始状态
      if (!rawDesc.length) {
        const defaultMsg = '已将「毛孔破译」和「成分检测」任务发给专属助手 ✨'
        const hwPreview = hw?.preview || ''
        const hwMs = hw?.activityMs ?? 0
        const newMessage = hwPreview || defaultMsg
        const newTime = hwMs ? formatChatListTime(hwMs) : '--'
        if (
          current.message === newMessage &&
          current.time === newTime &&
          current.unreadCount === 0 &&
          current.lastActivityMs === hwMs
        ) {
          return
        }
        const u: Record<string, any> = {}
        u[`conversations[${genieIdx}].message`] = newMessage
        u[`conversations[${genieIdx}].time`] = newTime
        u[`conversations[${genieIdx}].unread`] = false
        u[`conversations[${genieIdx}].unreadCount`] = 0
        u[`conversations[${genieIdx}].lastActivityMs`] = hwMs
        if (viewIdx >= 0) {
          u[`conversationsView[${viewIdx}].message`] = newMessage
          u[`conversationsView[${viewIdx}].time`] = newTime
          u[`conversationsView[${viewIdx}].unread`] = false
          u[`conversationsView[${viewIdx}].unreadCount`] = 0
          u[`conversationsView[${viewIdx}].lastActivityMs`] = hwMs
        }
        if (hwMs > 0) persistChatConversationActivity(1, hwMs)
        this.setData(u)
        return
      }

      const preview = pickGenieSessionListPreview(rawDesc) || ''
      const rawSend = pickLatestSendTimeRaw(rawDesc)
      let genieActivityMs = parseSendTimeToMs(rawSend) ?? 0
      let timeStr = formatChatListTime(rawSend)
      if (!timeStr || !genieActivityMs) {
        const fallback = await fetchGenieSessionListLastSendTime()
        if (!timeStr) timeStr = formatChatListTime(fallback)
        if (!genieActivityMs) genieActivityMs = parseSendTimeToMs(fallback) ?? 0
      }
      const lastRead = getGenieLastReadMessageId()
      const effectiveLastRead = lastRead || (rawDesc[0]?.messageId ?? '')
      const { unread, unreadCount } = computeGenieUnread(rawDesc, effectiveLastRead)

      const merged = mergeGenieRowPreview(preview, genieActivityMs, timeStr, hw)
      const newMessage = merged.preview || current.message
      const newTime = merged.timeStr || '--'
      const newActivityMs = merged.activityMs

      // 快速短路：全部未变则零 setData
      if (
        current.message === newMessage &&
        current.time === newTime &&
        current.unread === unread &&
        current.unreadCount === unreadCount &&
        current.lastActivityMs === newActivityMs
      ) {
        return
      }

      const u: Record<string, any> = {}
      if (current.message !== newMessage) {
        u[`conversations[${genieIdx}].message`] = newMessage
        if (viewIdx >= 0) u[`conversationsView[${viewIdx}].message`] = newMessage
      }
      if (current.time !== newTime) {
        u[`conversations[${genieIdx}].time`] = newTime
        if (viewIdx >= 0) u[`conversationsView[${viewIdx}].time`] = newTime
      }
      if (current.unread !== unread) {
        u[`conversations[${genieIdx}].unread`] = unread
        if (viewIdx >= 0) u[`conversationsView[${viewIdx}].unread`] = unread
      }
      if (current.unreadCount !== unreadCount) {
        u[`conversations[${genieIdx}].unreadCount`] = unreadCount
        if (viewIdx >= 0) u[`conversationsView[${viewIdx}].unreadCount`] = unreadCount
      }
      if (current.lastActivityMs !== newActivityMs) {
        u[`conversations[${genieIdx}].lastActivityMs`] = newActivityMs
        if (viewIdx >= 0) u[`conversationsView[${viewIdx}].lastActivityMs`] = newActivityMs
        if (newActivityMs > 0) persistChatConversationActivity(1, newActivityMs)
      }
      this.setData(u)
    } catch (e) {
      console.error('[chat/index] silentRefreshGenieRow', e)
    }
  },

  /** 下拉刷新：重拉魔镜会话时间；报告/设备按本地最近进入时间重排；魔镜精灵始终第一条 */
  async onRefresherRefresh() {
    this.setData({ refresherTriggered: true })
    try {
      if (getAccessToken()) {
        await this.loadChatHistoryFromApi()
      } else {
        const base =
          (this.data.conversations as ChatRow[]).length > 0
            ? (this.data.conversations as ChatRow[]).map((c) => ({ ...c }))
            : readBaseChatRowsFromStore()
        let list = hydrateRowsActivityFromStorage(base)
        list = list.map((row) => {
          if (row.type === 'report' || row.type === 'device' || row.type === 'skin-diary') {
            const ms = row.lastActivityMs ?? 0
            return { ...row, time: ms ? formatChatListTime(ms) : '周一' }
          }
          return row
        })
        this.commitConversationsSorted(sortConversationsByPinAndTime(list))
      }
    } finally {
      this.setData({ refresherTriggered: false })
    }
  },

  onShow() {
    this._pageVisible = true
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
    }
    this._onShowSetupTimer = setTimeout(() => {
      this._onShowSetupTimer = 0
      if (!this._pageVisible) return
      this._runOnShowSetup()
    }, 250) as unknown as number
  },

  _runOnShowSetup() {
    try {
      const sys = wx.getSystemInfoSync()
      this.setData({ chatScrollHeightPx: computeChatScrollHeightPx(sys) })
    } catch {
      /* ignore */
    }
    syncCustomTabBarForPage(this, 'chat')
    ensureCustomTabBarVisible()
    this._setCustomTabBarHidden(false)
    void this.autoUnlockSkinDiaryIfHasRecords()
    // 与底部栏同步：从深度报告「唤醒」返回后，首页应出现「肌肤日记」行；有记录时自动解锁
    const conv = (this.data.conversations as ChatRow[]) || []
    if (conv.length) {
      this.setData({
        conversationsView: filterHiddenRows(conv, this.data.reportEntryUnlocked as boolean),
        skinDiaryUnlocked: isSkinDiaryTabBarUnlocked(),
      })
    } else {
      this.commitConversationsSorted(sortConversationsByPinAndTime(readBaseChatRowsFromStore()))
    }
    // 登录成功后再切到本 tab 时只会走 onShow，在此静默刷新；无 token 则静默跳过。
    if (getAccessToken()) {
      const now = Date.now()
      if (now - this._lastAccountGuardAt > 60000) {
        this._lastAccountGuardAt = now
        void fetchAndPromptAccountCancellationIfNeeded()
      }
      void this.silentRefreshGenieRow()
      // 连接 WebSocket，监听新消息推送
      wsManager.connect()
      if (!this._unsubscribeWs) {
        this._unsubscribeWs = wsManager.onNewMessage(() => {
          void this.silentRefreshGenieRow()
          void this.syncReportEntryLockState()
          void this.autoUnlockSkinDiaryIfHasRecords()
        })
      }
    }
    void this.syncReportEntryLockState()
  },

  onHide() {
    this._pageVisible = false
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
      this._onShowSetupTimer = 0
    }
    // 注销 WebSocket 监听（页面隐藏时保持连接，由全局管理器重连）
    if (this._unsubscribeWs) {
      this._unsubscribeWs()
      this._unsubscribeWs = null
    }
  },

  async syncReportEntryLockState() {
    if (!getAccessToken()) {
      this.setData({ reportEntryUnlocked: false })
      return
    }
    try {
      const res = await DeepReportApi.getReportList(1, {
        showLoading: false,
        showError: false,
        showSuccess: false,
      })
      const unlocked = res.code === 0 && !!res.data?.length
      if (this.data.reportEntryUnlocked !== unlocked) {
        const conv = (this.data.conversations as ChatRow[]) || []
        this.setData({
          reportEntryUnlocked: unlocked,
          ...(conv.length ? { conversationsView: filterHiddenRows(conv, unlocked) } : {}),
        })
      }
    } catch {
      this.setData({ reportEntryUnlocked: false })
    }
  },

  /** 如果后端已有肌肤日记记录，自动解锁（无需从深度报告 P5 手动点击"唤醒肌肤日记"） */
  async autoUnlockSkinDiaryIfHasRecords() {
    if (isSkinDiaryTabBarUnlocked()) return
    if (!getAccessToken()) return
    try {
      const res = await SkinDiaryApi.getLatest({
        showLoading: false,
        showError: false,
        showSuccess: false,
      })
      if (res.code === 0 && res.data) {
        unlockSkinDiaryTabBar()
        const conv = (this.data.conversations as ChatRow[]) || []
        if (conv.length) {
          this.setData({
            conversationsView: filterHiddenRows(conv, this.data.reportEntryUnlocked as boolean),
            skinDiaryUnlocked: true,
          })
        }
      }
    } catch {
      /* 静默失败，用户仍可通过深度报告 P5 手动解锁 */
    }
  },

  /**
   * 仅通过自定义 tabBar 组件的 hidden 控制显隐。
   * 切勿调用 wx.showTabBar：会重新拉出原生 tabBar，与 custom-tab-bar 叠成双栏。
   */
  _setCustomTabBarHidden(hidden: boolean) {
    const run = () => {
      if (typeof this.getTabBar === 'function') {
        const bar = this.getTabBar()
        if (bar) bar.setData({ hidden })
      }
    }
    setTimeout(() => {
      if (typeof wx.nextTick === 'function') {
        wx.nextTick(run)
        return
      }
      run()
    }, 120)
  },

  /* ---- 左滑手势 ---- */

  onTouchStart(e: any) {
    const touch = e.touches[0]
    const id = Number(e.currentTarget.dataset.id)
    const conv = this.data.conversations as ChatRow[]
    const idx = conv.findIndex((c) => c.id === id)
    if (idx < 0) return
    this._startX = touch.clientX
    this._startY = touch.clientY
    this._swipeIdx = idx
    this._dir = ''
    this._baseOffset = conv[idx].offsetX

    // 关闭其他已展开的项
    const updates: Record<string, any> = {}
    conv.forEach((c: any, i: number) => {
      if (i !== idx && c.offsetX !== 0) {
        updates[`conversations[${i}].offsetX`] = 0
      }
    })
    if (Object.keys(updates).length) this.setData(updates)
  },

  onTouchMove(e: any) {
    const touch = e.touches[0]
    const dx = touch.clientX - this._startX
    const dy = touch.clientY - this._startY

    if (!this._dir) {
      if (Math.abs(dx) > 5 || Math.abs(dy) > 5) {
        this._dir = Math.abs(dx) >= Math.abs(dy) ? 'h' : 'v'
      }
      return
    }
    if (this._dir !== 'h') return

    const row = this.data.conversations[this._swipeIdx] as ChatRow | undefined
    const maxW =
      row?.type === 'genie' || row?.type === 'report' ? actionWidthSingle : actionWidth

    let offset = this._baseOffset + dx
    offset = Math.max(-maxW, Math.min(0, offset))
    this.setData({ [`conversations[${this._swipeIdx}].offsetX`]: offset })
  },

  onTouchEnd() {
    if (this._dir !== 'h') return
    const idx = this._swipeIdx
    const cur = this.data.conversations[idx].offsetX
    const row = this.data.conversations[idx] as ChatRow | undefined
    const maxW =
      row?.type === 'genie' || row?.type === 'report' ? actionWidthSingle : actionWidth
    const final = cur < -maxW / 2 ? -maxW : 0
    this.setData({ [`conversations[${idx}].offsetX`]: final })
  },

  /* ---- 列表项点击 ---- */

  onChatTap(e: any) {
    if (this._dir === 'h') return
    const id = Number(e.currentTarget.dataset.id)
    const conv = this.data.conversations as ChatRow[]
    const idx = conv.findIndex((c) => c.id === id)
    if (idx < 0) return
    if (conv[idx].offsetX < 0) {
      this.setData({ [`conversations[${idx}].offsetX`]: 0 })
      return
    }
    const type = e.currentTarget.dataset.type as string
    if (type === 'report') {
      if (!this.data.reportEntryUnlocked) {
        this.setData({ showReportLockedModal: true })
        return
      }
      setNextPageTrigger('chat_home.item_report', 'page.chat_detail.report')
      wx.navigateTo({ url: '/pages/chat-detail/index?type=report' })
      return
    }
    if (type === 'skin-diary') {
      if (!isSkinDiaryTabBarUnlocked()) {
        this.setData({ showSkinDiaryLockedModal: true })
        return
      }
      setNextPageTrigger('chat_home.item_skin_diary', 'page.skin_diary_chat')
      wx.navigateTo({ url: '/pages/skin-diary/chat/index' })
      return
    }
    setNextPageTrigger(
      type === 'device' ? 'chat_home.item_device' : 'chat_home.item_genie',
      type === 'device' ? 'page.chat_detail.device' : 'page.chat_detail.genie',
    )
    wx.navigateTo({ url: `/pages/chat-detail/index?type=${type}` })
  },

  /** 深度报告对话页（弹窗内「深度报告」入口复用） */
  navigateToDeepReport() {
    if (!this.data.reportEntryUnlocked) {
      this.setData({ showReportLockedModal: true })
      return
    }
    setNextPageTrigger('chat_home.deep_report_entry', 'page.deep_report')
    wx.navigateTo({ url: '/pages/deep-report/index' })
  },

  closeReportLockedModal() {
    this.setData({ showReportLockedModal: false })
  },

  onReportLockedPrimary() {
    this.setData({ showReportLockedModal: false })
    if (!getAccessToken()) {
      setNextPageTrigger('chat_home.report_locked_login', 'page.activate')
      wx.navigateTo({ url: '/pages/activate/index?from=chat' })
      return
    }
    setNextPageTrigger('chat_home.report_locked_genie', 'page.chat_detail.genie')
    wx.navigateTo({ url: '/pages/chat-detail/index?type=genie' })
  },

  closeSkinDiaryLockedModal() {
    this.setData({ showSkinDiaryLockedModal: false })
  },

  onSkinDiaryLockedPrimary() {
    this.setData({ showSkinDiaryLockedModal: false })
    if (!getAccessToken()) {
      setNextPageTrigger('chat_home.skin_diary_locked_login', 'page.activate')
      wx.navigateTo({ url: '/pages/activate/index?from=chat' })
      return
    }
    setNextPageTrigger('chat_home.skin_diary_locked_genie', 'page.chat_detail.genie')
    wx.navigateTo({ url: '/pages/chat-detail/index?type=genie' })
  },

  /* ---- 左滑操作 ---- */

  onPin(e: any) {
    const id = Number(e.currentTarget.dataset.id)
    const list = (this.data.conversations as ChatRow[]).map((c) => ({ ...c }))
    const item = list.find((c) => c.id === id)
    const idx = list.findIndex((c) => c.id === id)
    if (!item || idx < 0) return

    this.setData({ [`conversations[${idx}].offsetX`]: 0 })

    // 魔镜精灵永远在首位，不与其他项交换顺序；左滑「置顶」仅提示
    if (item.type === 'genie') {
      wx.showToast({ title: '魔镜精灵始终在最上方', icon: 'none' })
      return
    }

    const nextPinned = !item.pinned
    item.pinned = nextPinned
    const sorted = sortConversationsByPinAndTime(list)
    this.commitConversationsSorted(sorted, { persistPins: true })
    wx.showToast({ title: nextPinned ? '已置顶' : '已取消置顶', icon: 'success' })
  },

  onDelete(e: any) {
    const id = Number(e.currentTarget.dataset.id)
    const conv = this.data.conversations as ChatRow[]
    const idx = conv.findIndex((c) => c.id === id)
    const item = idx >= 0 ? conv[idx] : undefined
    if (item?.type === 'genie') {
      this.setData({ [`conversations[${idx}].offsetX`]: 0 })
      wx.showToast({ title: '魔镜精灵对话不可删除', icon: 'none' })
      return
    }

    if (idx < 0) return
    this.setData({ [`conversations[${idx}].offsetX`]: 0 })
    wx.showModal({
      title: '提示',
      content: '确定删除此对话？',
      success: (res) => {
        if (res.confirm) {
          const list = (this.data.conversations as ChatRow[]).filter((c) => c.id !== id)
          this.commitConversationsSorted(sortConversationsByPinAndTime(list))
        }
      },
    })
  },

  onUnload() {
    if (this._unsubscribeWs) {
      this._unsubscribeWs()
      this._unsubscribeWs = null
    }
    this._setCustomTabBarHidden(false)
  },

  noop() {
    // 占位：用于阻止蒙层内层点击事件冒泡
  },
})
