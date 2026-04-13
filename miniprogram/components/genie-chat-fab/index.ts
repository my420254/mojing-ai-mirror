import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import { loadGenieFabMessageList, type GenieFabMessageItem } from '../../utils/genie-fab-messages'
import { getAccessToken } from '../../utils/request'
import DeepReportApi from '../../api/deep-report'

const REPORT_INLINE_CHEVRON_SRC = '/assets/images/report_inline_chevron.png'
const FAB_POS_STORAGE_KEY = 'genie-fab-position'

/** 存比例 [0,1]，避免换机/横竖屏时像素失效 */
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
    route === 'pages/profile/index'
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

Component({
  data: {
    fairyAvatarSrc: FIGMA_FAIRY_AVATAR,
    reportInlineChevronSrc: REPORT_INLINE_CHEVRON_SRC,
    messageList: [] as GenieFabMessageItem[],
    /** 半屏 scroll-view 滚至最后一条（时间正序后最新在底部） */
    fabScrollIntoView: '',
    showChatBottomSheet: false,
    chatBottomSheetActive: false,
    fabLeftPx: 0,
    fabTopPx: 0,
    /** 未登录时半屏内展示登录说明，点击入口跳转激活页 */
    fabNeedLogin: false,
    /**
     * 深度报告生成进度（-1 = 未触发/不显示；0-100 = 生成进度百分比）。
     * 后端当前仅在报告已生成时返回数据，故存在报告时置 100；
     * 若后端后续提供进度字段（如 progress），直接读取即可。
     */
    reportProgress: -1 as number,
  },

  lifetimes: {
    /**
     * 勿在 attached 里读 Storage + setData：Skyline/glass-easel 首帧尚未就绪时易触发
     * 渲染层 getGlobalStorage / setGlobalStorage fail: too early，Tab 切换进「我的」会像错乱。
     */
    ready() {
      this.syncFabPosition()
      this.syncFabNeedLogin()
    },
  },

  pageLifetimes: {
    show() {
      this.syncFabPosition()
      this.syncFabNeedLogin()
      if (getAccessToken()) {
        void loadGenieFabMessageList().then((list) => this.applyFabMessageList(list))
        void this.syncReportProgress()
      } else {
        this.setData({ messageList: [], fabScrollIntoView: '', reportProgress: -1 })
      }
    },
    hide() {
      if (this.data.showChatBottomSheet) {
        this.setData({ chatBottomSheetActive: false, showChatBottomSheet: false })
        const bar = getPageTabBar()
        if (bar) bar.setData({ hidden: false })
      }
    },
  },

  methods: {
    syncFabNeedLogin() {
      this.setData({ fabNeedLogin: !getAccessToken() })
    },

    /**
     * 查询最新深度报告状态，更新 reportProgress：
     * - 未触发/后端无数据 → -1（隐藏报告条目）
     * - 报告已生成      → 100（后端若新增 progress 字段可直接读取替换）
     */
    async syncReportProgress() {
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
          // 后端返回报告对象时视为已生成；若后续 VO 增加 progress 字段，改为 res.data.progress
          this.setData({ reportProgress: 100 })
        } else {
          this.setData({ reportProgress: -1 })
        }
      } catch {
        this.setData({ reportProgress: -1 })
      }
    },

    /** 半屏列表：时间正序后最新在底部，滚至最后一条 */
    applyFabMessageList(list: GenieFabMessageItem[]) {
      this.setData({ messageList: list, fabScrollIntoView: '' })
      const n = list.length
      if (n > 0) {
        setTimeout(() => {
          this.setData({ fabScrollIntoView: `fab-msg-${n - 1}` })
        }, 80)
      }
    },

    syncFabPosition() {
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

    persistFabRatios(left: number, top: number) {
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

    onFabTouchStart(e: WechatMiniprogram.TouchEvent) {
      if (this.data.showChatBottomSheet) return
      const t = e.touches[0]
      ;(this as any)._fabDragStartX = t.clientX
      ;(this as any)._fabDragStartY = t.clientY
      ;(this as any)._fabDragOrigLeft = this.data.fabLeftPx
      ;(this as any)._fabDragOrigTop = this.data.fabTopPx
      ;(this as any)._fabDragMoved = false
    },

    onFabTouchMove(e: WechatMiniprogram.TouchEvent) {
      if (this.data.showChatBottomSheet) return
      const t = e.touches[0]
      const sx = (this as any)._fabDragStartX as number
      const sy = (this as any)._fabDragStartY as number
      const dx = t.clientX - sx
      const dy = t.clientY - sy
      if (Math.abs(dx) > 8 || Math.abs(dy) > 8) {
        ;(this as any)._fabDragMoved = true
      }
      const sys = wx.getSystemInfoSync()
      const ww = sys.windowWidth || sys.screenWidth
      const wh = sys.windowHeight || sys.screenHeight
      const fabPx = fabSizePx(ww)
      const ol = (this as any)._fabDragOrigLeft as number
      const ot = (this as any)._fabDragOrigTop as number
      const c = clampFabPosition(ol + dx, ot + dy, ww, wh, fabPx, sys)
      this.setData({ fabLeftPx: c.left, fabTopPx: c.top })
    },

    onFabTouchEnd() {
      if (this.data.showChatBottomSheet) return
      const moved = (this as any)._fabDragMoved as boolean
      if (moved) {
        this.persistFabRatios(this.data.fabLeftPx, this.data.fabTopPx)
      } else {
        this.openChatBottomSheet()
      }
    },

    openChatBottomSheet() {
      if (this.data.showChatBottomSheet) return
      this.syncFabNeedLogin()
      const bar = getPageTabBar()
      if (bar) bar.setData({ hidden: true })
      this.setData({ showChatBottomSheet: true })
      setTimeout(() => this.setData({ chatBottomSheetActive: true }), 50)
      if (getAccessToken()) {
        void loadGenieFabMessageList().then((list) => this.applyFabMessageList(list))
        void this.syncReportProgress()
      }
    },

    closeChatBottomSheet() {
      this.setData({ chatBottomSheetActive: false })
      setTimeout(() => {
        this.setData({ showChatBottomSheet: false })
        const bar = getPageTabBar()
        if (bar) bar.setData({ hidden: false })
      }, 300)
    },

    goGenieChat() {
      if (!getAccessToken()) {
        wx.showToast({
          title: '请先登录后使用魔镜精灵',
          icon: 'none',
          duration: 2200,
        })
        wx.navigateTo({ url: '/pages/activate/index?from=chat' })
        return
      }
      this.closeChatBottomSheet()
      wx.navigateTo({ url: '/pages/chat-detail/index?type=genie' })
    },

    goReportChat() {
      this.closeChatBottomSheet()
      wx.navigateTo({ url: '/pages/chat-detail/index?type=report' })
    },
  },
})
