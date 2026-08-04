/**
 * 护肤柜首页 — 视觉参考 Figma「护肤柜1.0」
 * @see https://www.figma.com/design/lXQFzqg3oeQhqCAtGV0gQN/%E6%8A%A4%E8%82%A4%E6%9F%9C1.0?node-id=1-4
 * 全部产品页 node-id=16-8113
 */
import { ensureCustomTabBarVisible, syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { getAccessToken } from '../../utils/request'
import { trackPageContentReady } from '../../utils/behavior-tracker'
import {
  getWindowLayoutMetrics,
  provisionalHeaderOffsetPx,
  syncPageHeaderOffsetPx,
} from '../../utils/window-metrics'
import {
  SkincareCabinetApi,
  type TodayCustomRespVO,
  type TodayProductItem,
  type SkincareProductRespVO,
  type CategoryRespVO,
} from '../../api/skincare-cabinet'

type Period = 'morning' | 'evening'

interface PageData {
  loading: boolean
  error: string
  todayData: TodayCustomRespVO | null
  /**
   * 是否真正展示今日定制：hasPlacement === true 且 morning/evening 至少一项非空。
   * 后端在用户未触发肌肤日记时也可能返回 hasPlacement=true 但列表为空，前端兜底，
   * 避免落入"有方案空网格"的死角，确保此时也内嵌全部产品。
   */
  hasTodayPlacement: boolean
  activePeriod: Period
  /** 柜内已有产品涉及分类（接口实时统计，仅 count>0） */
  cabinetCategories: CategoryRespVO[]
  /** 筛选今日网格；空字符串=全部 */
  activeTodayCategory: string
  activeTodayItems: TodayProductItem[]
  /** 无今日定制时，首页内嵌「全部商品」分类筛选 */
  activeAllCategory: string
  /** 无今日定制时，首页内嵌「全部商品」卡片列表 */
  inlineAllProducts: SkincareProductRespVO[]
  /** 无今日定制时，首页内嵌列表批量模式 */
  inlineSelectableMode: boolean
  inlineSelectedIds: number[]
  inlineSelectedCount: number
  inlineSelectedIdMap: Record<number, boolean>
  inlineFinishedDateMap: Record<number, string>
  totalProductCount: number
  statusBarHeight: number
  headerOffset: number
  productDetailModalVisible: boolean
  productDetailModalProductId: number
}

Page({
  data: {
    loading: false,
    error: '',
    todayData: null,
    hasTodayPlacement: false,
    activePeriod: 'morning' as Period,
    cabinetCategories: [] as CategoryRespVO[],
    activeTodayCategory: '',
    activeTodayItems: [] as TodayProductItem[],
    activeAllCategory: '',
    inlineAllProducts: [] as SkincareProductRespVO[],
    inlineSelectableMode: false,
    inlineSelectedIds: [] as number[],
    inlineSelectedCount: 0,
    inlineSelectedIdMap: {} as Record<number, boolean>,
    inlineFinishedDateMap: {} as Record<number, string>,
    totalProductCount: 0,
    statusBarHeight: 0,
    headerOffset: 0,
    productDetailModalVisible: false,
    productDetailModalProductId: 0,
  } as PageData,

  onLoad() {
    const { statusBarHeight, windowWidth } = getWindowLayoutMetrics()
    /* 顶栏占位与 DOM 对齐：index.scss `.nav-bar` min-height 88rpx + padding-bottom 26rpx（勿用稿面 px 缩放，否则会大于真实栏高出现白带） */
    this.setData({
      statusBarHeight,
      headerOffset: provisionalHeaderOffsetPx(statusBarHeight, windowWidth, 88 + 26),
    })
    this.loadData()
  },

  onReady() {
    syncPageHeaderOffsetPx(this, '.nav-bar-wrap')
  },

  onShow() {
    if (!getAccessToken()) {
      wx.switchTab({ url: '/pages/profile/index' })
      return
    }
    syncCustomTabBarForPage(this, 'cabinet')
    ensureCustomTabBarVisible()
    this.loadData()
  },

  async loadData() {
    this.setData({ loading: true, error: '' })
    try {
      const [todayRes, countRes, catRes] = await Promise.all([
        SkincareCabinetApi.getToday(),
        SkincareCabinetApi.getProductCount(),
        SkincareCabinetApi.listCategories(),
      ])
      const todayData = todayRes.data ?? null
      const totalProductCount = countRes.data ?? 0
      const rawCats = catRes.data ?? []
      const cabinetCategories = [...rawCats]
        .filter((c) => (c.count ?? 0) > 0 && String(c.category || '').trim() !== '')
        .sort((a, b) => String(a.category).localeCompare(String(b.category), 'zh-Hans-CN'))

      const activePeriod = this.data.activePeriod
      const baseItems = this.getTodayItemsByPeriod(todayData, activePeriod)
      const activeTodayItems = baseItems
      let activeAllCategory = this.data.activeAllCategory
      if (
        activeAllCategory &&
        !cabinetCategories.some((c) => c.category === activeAllCategory)
      ) {
        activeAllCategory = ''
      }
      const hasTodayPlacement = Boolean(todayData && todayData.hasPlacement)
        && (
          this.getTodayItemsByPeriod(todayData, 'morning').length > 0
          || this.getTodayItemsByPeriod(todayData, 'evening').length > 0
        )
      let inlineAllProducts: SkincareProductRespVO[] = []
      if (!hasTodayPlacement) {
        const allRes = await SkincareCabinetApi.listProducts({
          category: activeAllCategory || undefined,
          pageNo: 1,
          pageSize: 200,
        })
        inlineAllProducts = this.sortProductsByUsage(allRes.data?.list ?? [])
      }
      const inlineSelectedIds = this.pruneInlineSelectedIds(inlineAllProducts)

      this.setData({
        todayData,
        hasTodayPlacement,
        totalProductCount,
        cabinetCategories,
        activeTodayCategory: '',
        activeTodayItems,
        activeAllCategory,
        inlineAllProducts,
        inlineSelectableMode: hasTodayPlacement ? false : this.data.inlineSelectableMode,
        inlineSelectedIds: hasTodayPlacement ? [] : inlineSelectedIds,
        inlineSelectedCount: hasTodayPlacement ? 0 : inlineSelectedIds.length,
        inlineSelectedIdMap: hasTodayPlacement ? {} : this.buildIdMap(inlineSelectedIds),
        inlineFinishedDateMap: hasTodayPlacement
          ? {}
          : this.pruneInlineFinishedDateMap(inlineAllProducts),
        loading: false,
      })
      trackPageContentReady(this, 'cabinet_home.content_ready')
    } catch (e) {
      console.error('[skincare-cabinet] 加载失败', e)
      this.setData({ loading: false, error: '加载失败，请重试' })
    }
  },

  getTodayItemsByPeriod(data: TodayCustomRespVO | null, period: Period): TodayProductItem[] {
    if (!data) return []
    const list = period === 'morning' ? data.morning : data.evening
    /** 已用完产品不再出现在「今日定制」中，但仍保留在「全部产品」列表 */
    return list.filter((row) => String(row.product?.usageStatus || '') !== 'finished')
  },

  filterTodayByCategory(items: TodayProductItem[], category: string): TodayProductItem[] {
    const cat = String(category || '').trim()
    if (!cat) return items
    return items.filter((row) => String(row.product?.category || '').trim() === cat)
  },

  onPeriodSwitch(e: WechatMiniprogram.TouchEvent) {
    const p = e.currentTarget?.dataset?.period
    if (p !== 'morning' && p !== 'evening') return
    const period = p as Period
    const base = this.getTodayItemsByPeriod(this.data.todayData, period)
    const activeTodayItems = this.filterTodayByCategory(base, this.data.activeTodayCategory)
    this.setData({ activePeriod: period, activeTodayItems })
  },

  onTodayCategoryTap(e: WechatMiniprogram.TouchEvent) {
    const raw = e.currentTarget?.dataset?.category
    const category = raw === undefined || raw === null ? '' : String(raw)
    const base = this.getTodayItemsByPeriod(this.data.todayData, this.data.activePeriod)
    const activeTodayItems = this.filterTodayByCategory(base, category)
    this.setData({ activeTodayCategory: category, activeTodayItems })
  },

  /** 「全部」：部分基础库对 data-category="" 解析不稳定，单独入口 */
  onTodayCategoryAllTap() {
    const base = this.getTodayItemsByPeriod(this.data.todayData, this.data.activePeriod)
    this.setData({ activeTodayCategory: '', activeTodayItems: base })
  },

  onAllCategoryTap(e: WechatMiniprogram.TouchEvent) {
    const category = String(e.currentTarget?.dataset?.category ?? '')
    if (category === this.data.activeAllCategory) return
    this.setData({ activeAllCategory: category })
    void this.loadInlineAllProducts(category)
  },

  onAllCategoryAllTap() {
    if (this.data.activeAllCategory === '') return
    this.setData({ activeAllCategory: '' })
    void this.loadInlineAllProducts('')
  },

  async loadInlineAllProducts(category: string) {
    if (this.data.hasTodayPlacement) return
    try {
      const res = await SkincareCabinetApi.listProducts({
        category: category || undefined,
        pageNo: 1,
        pageSize: 200,
      })
      const inlineAllProducts = this.sortProductsByUsage(res.data?.list ?? [])
      const inlineSelectedIds = this.pruneInlineSelectedIds(inlineAllProducts)
      this.setData({
        inlineAllProducts,
        inlineSelectedIds,
        inlineSelectedCount: inlineSelectedIds.length,
        inlineSelectedIdMap: this.buildIdMap(inlineSelectedIds),
        inlineFinishedDateMap: this.pruneInlineFinishedDateMap(inlineAllProducts),
      })
    } catch (e) {
      console.error('[skincare-cabinet] 首页内嵌全部商品加载失败', e)
      this.setData({ inlineAllProducts: [] })
    }
  },

  onInlineProductLongPress(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    if (this.data.inlineSelectableMode) return
    const id = Number(e.detail?.product?.id || 0)
    const initialSelected = id ? [id] : []
    this.setData({
      inlineSelectableMode: true,
      inlineSelectedIds: initialSelected,
      inlineSelectedCount: initialSelected.length,
      inlineSelectedIdMap: this.buildIdMap(initialSelected),
    })
  },

  onInlineToggleSelect(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    if (!this.data.inlineSelectableMode) return
    const id = Number(e.detail?.product?.id || 0)
    if (!id) return
    const set = new Set(this.data.inlineSelectedIds)
    if (set.has(id)) set.delete(id)
    else set.add(id)
    const ids = Array.from(set)
    this.setData({
      inlineSelectedIds: ids,
      inlineSelectedCount: ids.length,
      inlineSelectedIdMap: this.buildIdMap(ids),
    })
  },

  onInlineExitSelectableMode() {
    this.setData({
      inlineSelectableMode: false,
      inlineSelectedIds: [],
      inlineSelectedCount: 0,
      inlineSelectedIdMap: {},
    })
  },

  async onInlineBatchMarkFinished() {
    const ids = this.data.inlineSelectedIds
    if (!ids.length) {
      wx.showToast({ title: '请先选择商品', icon: 'none' })
      return
    }
    let ok = 0
    for (const id of ids) {
      try {
        const res = await SkincareCabinetApi.confirmProduct(id, 'finished')
        if (res.code === 0) ok += 1
      } catch (e) {
        console.error('[skincare-cabinet] 首页内嵌标记用完失败', id, e)
      }
    }
    if (ok <= 0) {
      wx.showToast({ title: '操作失败，请重试', icon: 'none' })
      return
    }
    const now = this.todayText()
    const inlineFinishedDateMap = { ...this.data.inlineFinishedDateMap }
    ids.forEach((id) => {
      inlineFinishedDateMap[id] = now
    })
    const inlineAllProducts = this.sortProductsByUsage(
      this.data.inlineAllProducts.map((p) => (
        ids.includes(p.id)
          ? ({ ...p, usageStatus: 'finished' as SkincareProductRespVO['usageStatus'] })
          : p
      )),
    )
    this.setData({
      inlineAllProducts,
      inlineFinishedDateMap,
      inlineSelectableMode: false,
      inlineSelectedIds: [],
      inlineSelectedCount: 0,
      inlineSelectedIdMap: {},
    })
    wx.showToast({ title: '已标记用完', icon: 'success' })
  },

  onInlineBatchDelete() {
    const ids = this.data.inlineSelectedIds
    if (!ids.length) {
      wx.showToast({ title: '请先选择商品', icon: 'none' })
      return
    }
    wx.showModal({
      title: '删除商品',
      content: `确认删除已选 ${ids.length} 个商品吗？`,
      confirmColor: '#d94b4b',
      success: async (r) => {
        if (!r.confirm) return
        let ok = 0
        for (const id of ids) {
          try {
            const res = await SkincareCabinetApi.deleteProduct(id)
            if (res.code === 0) ok += 1
          } catch (e) {
            console.error('[skincare-cabinet] 首页内嵌删除失败', id, e)
          }
        }
        if (ok <= 0) {
          wx.showToast({ title: '删除失败，请重试', icon: 'none' })
          return
        }
        this.setData({
          inlineSelectableMode: false,
          inlineSelectedIds: [],
          inlineSelectedCount: 0,
          inlineSelectedIdMap: {},
        })
        void this.loadInlineAllProducts(this.data.activeAllCategory)
        wx.showToast({ title: `已删除${ok}个`, icon: 'success' })
      },
    })
  },

  /** 拍照录入产品：进拍照识别页（Figma 7:2226），完成后跳转魔镜精灵并自动发图 */
  onCameraTap() {
    wx.navigateTo({
      url: '/pages/skincare-cabinet/recognize/index',
      fail: (e) => {
        console.error('[skincare-cabinet] 打开识别页失败', e)
        wx.showToast({ title: '无法打开拍照页', icon: 'none' })
      },
    })
  },

  /** 点击完整方案 → 跳转肌肤日记 */
  onFullPlanTap() {
    wx.switchTab({ url: '/pages/skin-diary/index' })
  },

  /** 点击全部产品（与护肤柜同为 tab，switchTab 保留底栏） */
  onAllProductsTap() {
    wx.switchTab({ url: '/pages/skincare-cabinet/product-list/index' })
  },

  /** 今日定制格子内卡片 → 商品详情弹窗（Figma 7:1753 / 7:3869 / 7:4153） */
  onProductTap(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    const product = e.detail.product
    this.setData({
      productDetailModalVisible: true,
      productDetailModalProductId: product.id,
    })
  },

  onProductDetailModalClose() {
    this.setData({ productDetailModalVisible: false, productDetailModalProductId: 0 })
  },

  /** 详情内改了使用状态后，刷新今日方案与计数 */
  onProductDetailUpdated() {
    void this.loadData()
  },

  onRetry() {
    this.loadData()
  },

  sortProductsByUsage(list: SkincareProductRespVO[]): SkincareProductRespVO[] {
    const rank = (usage: string): number => (usage === 'finished' ? 1 : 0)
    return [...list].sort((a, b) => {
      const diff = rank(String(a.usageStatus || '')) - rank(String(b.usageStatus || ''))
      if (diff !== 0) return diff
      return Number(b.id || 0) - Number(a.id || 0)
    })
  },

  buildIdMap(ids: number[]): Record<number, boolean> {
    const map: Record<number, boolean> = {}
    ids.forEach((id) => { map[id] = true })
    return map
  },

  pruneInlineSelectedIds(list: SkincareProductRespVO[]): number[] {
    const idSet = new Set(list.map((p) => Number(p.id)).filter(Boolean))
    return this.data.inlineSelectedIds.filter((id) => idSet.has(id))
  },

  pruneInlineFinishedDateMap(list: SkincareProductRespVO[]): Record<number, string> {
    const idSet = new Set(list.map((p) => Number(p.id)).filter(Boolean))
    const next: Record<number, string> = {}
    Object.keys(this.data.inlineFinishedDateMap).forEach((k) => {
      const id = Number(k)
      if (idSet.has(id) && this.data.inlineFinishedDateMap[id]) next[id] = this.data.inlineFinishedDateMap[id]
    })
    return next
  },

  todayText(): string {
    const d = new Date()
    const y = d.getFullYear()
    const m = String(d.getMonth() + 1).padStart(2, '0')
    const day = String(d.getDate()).padStart(2, '0')
    return `${y}.${m}.${day}`
  },
})
