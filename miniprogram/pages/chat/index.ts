import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import {
  CHAT_LIST_CHEVRON,
  CHAT_LIST_DELETE_ICON,
  CHAT_LIST_DEVICE_IMAGE,
  CHAT_LIST_PIN_ICON,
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
import { formatChatListTime, parseSendTimeToMs } from '../../utils/chat-list-time'
import {
  computeGenieUnread,
  getGenieLastReadMessageId,
  setGenieLastReadMessageId,
} from '../../utils/genie-read-state'
import { getAccessToken } from '../../utils/request'
import { fetchAndPromptAccountCancellationIfNeeded } from '../../utils/account-cancel-guard'

let actionWidth = 130
/** 仅「置顶」一项时（魔镜精灵无删除）左滑露出宽度，对应 130rpx */
let actionWidthSingle = 65

const CHAT_PINS_STORAGE_KEY = 'chat_conversation_pins'
const CHAT_ACTIVITY_STORAGE_KEY = 'chat_conversation_last_activity_ms'

/**
 * Skyline 真机上 `.chat-scroll` 使用 flex:1 + height:0 时，scroll-view 可视高度常被算成 0，列表整段不可见；
 * 开发者工具与 WebView 行为不一致。改为用窗口高度减去顶栏与底部悬浮 Tab 占位，得到显式 px 高度。
 */
function computeChatScrollHeightPx(sys: WechatMiniprogram.SystemInfo): number {
  const ww = sys.windowWidth || sys.screenWidth || 375
  const wh = sys.windowHeight || sys.screenHeight || 667
  const statusBar = sys.statusBarHeight || 44
  const navBarPx = Math.ceil((126 / 750) * ww)
  const insets = sys.safeAreaInsets as { bottom?: number } | undefined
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

function readStoredActivity(): Record<string, number> {
  try {
    const raw = wx.getStorageSync(CHAT_ACTIVITY_STORAGE_KEY)
    return raw && typeof raw === 'object' ? (raw as Record<string, number>) : {}
  } catch {
    return {}
  }
}

function persistActivity(rowId: number, ms: number) {
  const o = readStoredActivity()
  o[String(rowId)] = ms
  try {
    wx.setStorageSync(CHAT_ACTIVITY_STORAGE_KEY, o)
  } catch {
    /* ignore */
  }
}

function hydrateRowsActivityFromStorage(rows: ChatRow[]): ChatRow[] {
  const act = readStoredActivity()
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

/** Figma 368:5161 魔镜精灵（网络图，不入包） */
const CHAT_HOME_FAIRY_SRC = FIGMA_FAIRY_AVATAR
const ASSETS = {
  /** Figma 341:777 放大镜：圆环 + 手柄（分文件，避免真机/工具不渲染 transform） */
  searchIconRing: '/assets/images/chat_search_a.svg',
  searchIconHandle: '/assets/images/chat_search_b.svg',
  navSparkleLeft: CHAT_NAV_SPARKLE_LEFT_8709824,
  navSparkleRight: CHAT_NAV_SPARKLE_RIGHT_8709824,
  genieImage: CHAT_HOME_FAIRY_SRC,
  reportImage: CHAT_LIST_REPORT_IMAGE,
  deviceImage: CHAT_LIST_DEVICE_IMAGE,
  skinDiaryImage: SKIN_DIARY_ICON_DIARY,
  chevron: CHAT_LIST_CHEVRON,
  pinIcon: CHAT_LIST_PIN_ICON,
  deleteIcon: CHAT_LIST_DELETE_ICON,
  chatTabIcon: TAB_BAR_CHAT_ICON,
  bookTabIcon: TAB_BAR_WIKI_ICON,
  userTabIcon: TAB_BAR_PROFILE_ICON,
}

Page({
  data: {
    statusBarHeight: 0,
    assets: ASSETS,
    fairyAvatarSrc: CHAT_HOME_FAIRY_SRC,
    conversations: [] as ChatRow[],
    refresherTriggered: false,
    /** 对话列表 scroll-view 显式高度（px），避免 Skyline 真机 flex 子项高度为 0 */
    chatScrollHeightPx: 400,
  } as Record<string, any>,

  _startX: 0,
  _startY: 0,
  _baseOffset: 0,
  _swipeIdx: -1,
  _dir: '' as '' | 'h' | 'v',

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

    const pins = readStoredPins()
    const act = readStoredActivity()
    const genieStoredMs = act['1']
    const reportMs = act['2']
    const deviceMs = act['3']
    const skinDiaryMs = act['4']
    const base: ChatRow[] = [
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
    const sorted = sortConversationsByPinAndTime(base)
    this.setData({ conversations: sorted })
    persistPins(sorted)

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

      /** bustCache：避免与发消息前发起的 getHistory 请求去重，导致列表仍无最新一条、sendTime 为空 → 显示 -- */
      const result = await loadGenieFabHistoryFull(true)
      const rawDesc = result.rawListDesc
      let conv = hydrateRowsActivityFromStorage((this.data.conversations as ChatRow[]) || []).map(
        (row) => {
          if (row.type === 'report' || row.type === 'device' || row.type === 'skin-diary') {
            const ms = row.lastActivityMs ?? 0
            return { ...row, time: ms ? formatChatListTime(ms) : '周一' }
          }
          return row
        },
      )
      if (!conv.length) return

      if (!rawDesc.length) {
        const next = conv.map((row) =>
          row.type === 'genie'
            ? { ...row, time: '--', unread: false, unreadCount: 0, lastActivityMs: 0 }
            : row,
        )
        const sorted = sortConversationsByPinAndTime(next)
        this.setData({ conversations: sorted })
        persistPins(sorted)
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

      const next = conv.map((row) => {
        if (row.type !== 'genie') return row
        return {
          ...row,
          ...(preview ? { message: preview } : {}),
          ...(timeStr ? { time: timeStr } : { time: '--' }),
          unread,
          unreadCount,
          lastActivityMs: genieActivityMs,
        }
      })
      if (genieActivityMs > 0) {
        persistActivity(1, genieActivityMs)
      }
      const sorted = sortConversationsByPinAndTime(next)
      this.setData({ conversations: sorted })
      persistPins(sorted)
    } catch (e) {
      console.error('[chat/index] loadChatHistoryFromApi', e)
    }
  },

  /** 下拉刷新：重拉魔镜会话时间；报告/设备按本地最近进入时间重排；魔镜精灵始终第一条 */
  async onRefresherRefresh() {
    this.setData({ refresherTriggered: true })
    try {
      if (getAccessToken()) {
        await this.loadChatHistoryFromApi()
      } else {
        let list = hydrateRowsActivityFromStorage(
          (this.data.conversations as ChatRow[]).map((c) => ({ ...c })),
        )
        list = list.map((row) => {
          if (row.type === 'report' || row.type === 'device' || row.type === 'skin-diary') {
            const ms = row.lastActivityMs ?? 0
            return { ...row, time: ms ? formatChatListTime(ms) : '周一' }
          }
          return row
        })
        this.setData({ conversations: sortConversationsByPinAndTime(list) })
      }
    } finally {
      this.setData({ refresherTriggered: false })
    }
  },

  onShow() {
    try {
      const sys = wx.getSystemInfoSync()
      this.setData({ chatScrollHeightPx: computeChatScrollHeightPx(sys) })
    } catch {
      /* ignore */
    }
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 0 })
    }
    this._setCustomTabBarHidden(false)
    // 登录成功后再切到本 tab 时只会走 onShow，在此补拉历史；无 token 则静默跳过。
    if (getAccessToken()) {
      void fetchAndPromptAccountCancellationIfNeeded()
      void this.loadChatHistoryFromApi()
    }
  },

  /**
   * 仅通过自定义 tabBar 组件的 hidden 控制显隐。
   * 切勿调用 wx.showTabBar：会重新拉出原生 tabBar，与 custom-tab-bar 叠成双栏。
   */
  _setCustomTabBarHidden(hidden: boolean) {
    if (typeof this.getTabBar === 'function') {
      const bar = this.getTabBar()
      if (bar) bar.setData({ hidden })
    }
  },

  /* ---- 左滑手势 ---- */

  onTouchStart(e: any) {
    const touch = e.touches[0]
    const idx = Number(e.currentTarget.dataset.index)
    this._startX = touch.clientX
    this._startY = touch.clientY
    this._swipeIdx = idx
    this._dir = ''
    this._baseOffset = this.data.conversations[idx].offsetX

    // 关闭其他已展开的项
    const updates: Record<string, any> = {}
    this.data.conversations.forEach((c: any, i: number) => {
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
    const maxW = row?.type === 'genie' ? actionWidthSingle : actionWidth

    let offset = this._baseOffset + dx
    offset = Math.max(-maxW, Math.min(0, offset))
    this.setData({ [`conversations[${this._swipeIdx}].offsetX`]: offset })
  },

  onTouchEnd() {
    if (this._dir !== 'h') return
    const idx = this._swipeIdx
    const cur = this.data.conversations[idx].offsetX
    const row = this.data.conversations[idx] as ChatRow | undefined
    const maxW = row?.type === 'genie' ? actionWidthSingle : actionWidth
    const final = cur < -maxW / 2 ? -maxW : 0
    this.setData({ [`conversations[${idx}].offsetX`]: final })
  },

  /* ---- 列表项点击 ---- */

  onChatTap(e: any) {
    if (this._dir === 'h') return
    const idx = Number(e.currentTarget.dataset.index)
    if (this.data.conversations[idx].offsetX < 0) {
      this.setData({ [`conversations[${idx}].offsetX`]: 0 })
      return
    }
    const type = e.currentTarget.dataset.type as string
    if (type === 'report' || type === 'device' || type === 'skin-diary') {
      const list = (this.data.conversations as ChatRow[]).map((c) => ({ ...c }))
      const row = list[idx]
      if (row) {
        const now = Date.now()
        persistActivity(row.id, now)
        row.lastActivityMs = now
        row.time = formatChatListTime(now)
        this.setData({ conversations: sortConversationsByPinAndTime(list) })
      }
    }
    if (type === 'report') {
      wx.navigateTo({ url: '/pages/deep-report/index' })
      return
    }
    if (type === 'skin-diary') {
      wx.navigateTo({ url: '/pages/skin-diary/chat/index' })
      return
    }
    wx.navigateTo({ url: `/pages/chat-detail/index?type=${type}` })
  },

  /** 深度报告对话页（弹窗内「深度报告」入口复用） */
  navigateToDeepReport() {
    wx.navigateTo({ url: '/pages/deep-report/index' })
  },

  /* ---- 左滑操作 ---- */

  onPin(e: any) {
    const idx = Number(e.currentTarget.dataset.index)
    const list = (this.data.conversations as ChatRow[]).map((c) => ({ ...c }))
    const item = list[idx]
    if (!item) return

    this.setData({ [`conversations[${idx}].offsetX`]: 0 })

    // 魔镜精灵永远在首位，不与其他项交换顺序；左滑「置顶」仅提示
    if (item.type === 'genie') {
      wx.showToast({ title: '魔镜精灵始终在最上方', icon: 'none' })
      return
    }

    const nextPinned = !item.pinned
    item.pinned = nextPinned
    const sorted = sortConversationsByPinAndTime(list)
    this.setData({ conversations: sorted })
    persistPins(sorted)
    wx.showToast({ title: nextPinned ? '已置顶' : '已取消置顶', icon: 'success' })
  },

  onDelete(e: any) {
    const idx = Number(e.currentTarget.dataset.index)
    const item = this.data.conversations[idx] as ChatRow | undefined
    if (item?.type === 'genie') {
      this.setData({ [`conversations[${idx}].offsetX`]: 0 })
      wx.showToast({ title: '魔镜精灵对话不可删除', icon: 'none' })
      return
    }

    this.setData({ [`conversations[${idx}].offsetX`]: 0 })
    wx.showModal({
      title: '提示',
      content: '确定删除此对话？',
      success: (res) => {
        if (res.confirm) {
          const list = (this.data.conversations as ChatRow[]).filter(
            (_: ChatRow, i: number) => i !== idx,
          )
          this.setData({ conversations: list })
          persistPins(list)
        }
      },
    })
  },

  onUnload() {
    this._setCustomTabBarHidden(false)
  },
})
