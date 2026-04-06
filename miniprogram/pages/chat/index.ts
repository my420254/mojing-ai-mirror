import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import {
  CHAT_LIST_CHEVRON,
  CHAT_LIST_DELETE_ICON,
  CHAT_LIST_DEVICE_IMAGE,
  CHAT_LIST_PIN_ICON,
  CHAT_LIST_REPORT_IMAGE,
  TAB_BAR_CHAT_ICON,
  TAB_BAR_PROFILE_ICON,
  TAB_BAR_WIKI_ICON,
} from '../../constants/ui-assets'
import {
  fetchGenieSessionListLastSendTime,
  loadGenieFabHistoryFull,
  pickLatestSendTimeRaw,
} from '../../utils/genie-fab-messages'
import { formatChatListTime } from '../../utils/chat-list-time'
import {
  computeGenieUnread,
  getGenieLastReadMessageId,
} from '../../utils/genie-read-state'
import { getAccessToken } from '../../utils/request'

let actionWidth = 130
/** 仅「置顶」一项时（魔镜精灵无删除）左滑露出宽度，对应 130rpx */
let actionWidthSingle = 65

const CHAT_PINS_STORAGE_KEY = 'chat_conversation_pins'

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
}

/** 魔镜精灵永远第 1 条；其下为已置顶的 report/device（报告优先于设备），再为未置顶 */
function sortConversationsByPin(items: ChatRow[]): ChatRow[] {
  const list = items.map((c) => ({ ...c, offsetX: 0 }))
  const genie = list.find((c) => c.type === 'genie')
  const rest = list.filter((c) => c.type !== 'genie')
  const rank = (t: string) => (t === 'report' ? 0 : 1)
  const pinned = rest.filter((c) => c.pinned)
  const unpinned = rest.filter((c) => !c.pinned)
  pinned.sort((a, b) => rank(a.type) - rank(b.type))
  unpinned.sort((a, b) => rank(a.type) - rank(b.type))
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
  genieImage: CHAT_HOME_FAIRY_SRC,
  reportImage: CHAT_LIST_REPORT_IMAGE,
  deviceImage: CHAT_LIST_DEVICE_IMAGE,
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
  } as Record<string, any>,

  _startX: 0,
  _startY: 0,
  _baseOffset: 0,
  _swipeIdx: -1,
  _dir: '' as '' | 'h' | 'v',

  onLoad() {
    const sys = wx.getSystemInfoSync()
    this.setData({ statusBarHeight: sys.statusBarHeight || 44 })
    // 260rpx = 置顶+删除；130rpx = 仅置顶（魔镜精灵不可删除）
    actionWidth = Math.round((260 / 750) * sys.screenWidth)
    actionWidthSingle = Math.round((130 / 750) * sys.screenWidth)

    const pins = readStoredPins()
    const base: ChatRow[] = [
      {
        id: 1,
        type: 'genie',
        avatarEmoji: '💫',
        name: '魔镜精灵',
        message: '已将「毛孔破译」和「成分检测」任务发给专属助手 ✨',
        time: '--',
        unread: false,
        unreadCount: 0,
        offsetX: 0,
        pinned: pins['1'] !== false,
      },
      {
        id: 2,
        type: 'report',
        avatarEmoji: '📄',
        name: '深度报告',
        message: '本月魔法档案已生成，点击查看秘典',
        time: '周一',
        unread: false,
        unreadCount: 0,
        offsetX: 0,
        pinned: !!pins['2'],
      },
      {
        id: 3,
        type: 'device',
        avatarEmoji: '⚙️',
        name: '设备管理',
        message: '可调节亮度、色温、音量等魔镜设置',
        time: '周一',
        unread: false,
        unreadCount: 0,
        offsetX: 0,
        pinned: !!pins['3'],
      },
    ]
    const sorted = sortConversationsByPin(base)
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
      const messageList = result.messages
      const rawDesc = result.rawListDesc
      const conv = (this.data.conversations as ChatRow[]) || []
      if (!conv.length) return

      if (!rawDesc.length) {
        const next = conv.map((row) =>
          row.type === 'genie' ? { ...row, time: '--', unread: false, unreadCount: 0 } : row,
        )
        this.setData({ conversations: next })
        return
      }

      const latest = messageList[0]
      const preview = latest
        ? latest.content.length > 36
          ? `${latest.content.slice(0, 36)}…`
          : latest.content
        : ''

      let timeStr = formatChatListTime(pickLatestSendTimeRaw(rawDesc))
      if (!timeStr) {
        timeStr = formatChatListTime(await fetchGenieSessionListLastSendTime())
      }
      const lastRead = getGenieLastReadMessageId()
      const { unread, unreadCount } = computeGenieUnread(rawDesc, lastRead)

      const next = conv.map((row) => {
        if (row.type !== 'genie') return row
        return {
          ...row,
          ...(preview ? { message: preview } : {}),
          ...(timeStr ? { time: timeStr } : { time: '--' }),
          unread,
          unreadCount,
        }
      })
      this.setData({ conversations: next })
    } catch (e) {
      console.error('[chat/index] loadChatHistoryFromApi', e)
    }
  },

  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 0 })
    }
    this._setCustomTabBarHidden(false)
    // 登录成功后再切到本 tab 时只会走 onShow，在此补拉历史；无 token 则静默跳过。
    if (getAccessToken()) {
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
    if (type === 'report') {
      wx.navigateTo({ url: '/pages/deep-report/index' })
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
    const sorted = sortConversationsByPin(list)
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
