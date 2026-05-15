/**
 * 护肤柜首页 — 视觉参考 Figma「护肤柜1.0」
 * @see https://www.figma.com/design/lXQFzqg3oeQhqCAtGV0gQN/%E6%8A%A4%E8%82%A4%E6%9F%9C1.0?node-id=1-4
 * 全部产品页 node-id=16-8113
 */
import { ensureCustomTabBarVisible, syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { getAccessToken } from '../../utils/request'
import {
  getWindowLayoutMetrics,
  provisionalHeaderOffsetPx,
  syncPageHeaderOffsetPx,
} from '../../utils/window-metrics'
import {
  SkincareCabinetApi,
  SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY,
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
  activePeriod: Period
  /** 柜内已有产品涉及分类（接口实时统计，仅 count>0） */
  cabinetCategories: CategoryRespVO[]
  /** 筛选今日网格；空字符串=全部 */
  activeTodayCategory: string
  activeTodayItems: TodayProductItem[]
  totalProductCount: number
  statusBarHeight: number
  headerOffset: number
}

Page({
  data: {
    loading: false,
    error: '',
    todayData: null,
    activePeriod: 'morning' as Period,
    cabinetCategories: [] as CategoryRespVO[],
    activeTodayCategory: '',
    activeTodayItems: [] as TodayProductItem[],
    totalProductCount: 0,
    statusBarHeight: 0,
    headerOffset: 0,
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

      let activeTodayCategory = this.data.activeTodayCategory
      if (
        activeTodayCategory &&
        !cabinetCategories.some((c) => c.category === activeTodayCategory)
      ) {
        activeTodayCategory = ''
      }

      const activePeriod = this.data.activePeriod
      const baseItems = this.getTodayItemsByPeriod(todayData, activePeriod)
      const activeTodayItems = this.filterTodayByCategory(baseItems, activeTodayCategory)

      this.setData({
        todayData,
        totalProductCount,
        cabinetCategories,
        activeTodayCategory,
        activeTodayItems,
        loading: false,
      })
    } catch (e) {
      console.error('[skincare-cabinet] 加载失败', e)
      this.setData({ loading: false, error: '加载失败，请重试' })
    }
  },

  getTodayItemsByPeriod(data: TodayCustomRespVO | null, period: Period): TodayProductItem[] {
    if (!data) return []
    return period === 'morning' ? data.morning : data.evening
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
    wx.navigateTo({ url: '/pages/skin-diary/index' })
  },

  /** 点击全部产品（与护肤柜同为 tab，switchTab 保留底栏） */
  onAllProductsTap() {
    wx.switchTab({ url: '/pages/skincare-cabinet/product-list/index' })
  },

  /** 点击产品卡片 → 全部产品 tab（switchTab 无 query，用存储传 id） */
  onProductTap(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    const product = e.detail.product
    try {
      wx.setStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY, String(product.id))
    } catch {
      /* ignore */
    }
    wx.switchTab({ url: '/pages/skincare-cabinet/product-list/index' })
  },

  onRetry() {
    this.loadData()
  },
})
