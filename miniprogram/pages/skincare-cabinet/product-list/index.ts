/**
 * 全部产品 — Figma「护肤柜1.0」node 16:5549
 * @see https://www.figma.com/design/lXQFzqg3oeQhqCAtGV0gQN/%E6%8A%A4%E8%82%A4%E6%9F%9C1.0?node-id=16-5549
 */
import {
  getWindowLayoutMetrics,
  provisionalHeaderOffsetPx,
  syncPageHeaderOffsetPx,
} from '../../../utils/window-metrics'
import { ensureCustomTabBarVisible, syncCustomTabBarForPage } from '../../../utils/skin-diary-tab'
import { getAccessToken } from '../../../utils/request'
import {
  SkincareCabinetApi,
  SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY,
  type SkincareProductRespVO,
  type CategoryRespVO,
} from '../../../api/skincare-cabinet'

interface PageData {
  loading: boolean
  products: SkincareProductRespVO[]
  categories: CategoryRespVO[]
  activeCategory: string
  totalCount: number
  pageNo: number
  hasMore: boolean
  statusBarHeight: number
  headerOffset: number
}

const PAGE_SIZE = 20

Page({
  data: {
    loading: false,
    products: [] as SkincareProductRespVO[],
    categories: [] as CategoryRespVO[],
    activeCategory: '',
    totalCount: 0,
    pageNo: 1,
    hasMore: true,
    statusBarHeight: 0,
    headerOffset: 0,
  } as PageData,

  onLoad() {
    const { statusBarHeight, windowWidth } = getWindowLayoutMetrics()
    /* index.scss `.nav-bar` min-height 72rpx + padding-bottom 22rpx */
    this.setData({
      statusBarHeight,
      headerOffset: provisionalHeaderOffsetPx(statusBarHeight, windowWidth, 72 + 22),
    })
    this.loadCategories()
    this.loadProducts()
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
    this.applyPendingFocusProduct()
  },

  async loadCategories() {
    try {
      const res = await SkincareCabinetApi.listCategories()
      const raw = res.data ?? []
      const categories = [...raw]
        .filter((c) => (c.count ?? 0) > 0 && String(c.category || '').trim() !== '')
        .sort((a, b) => String(a.category).localeCompare(String(b.category), 'zh-Hans-CN'))
      this.setData({ categories })
    } catch (e) {
      console.error('[skincare-cabinet] 加载分类失败', e)
    }
  },

  async loadProducts(reset = true) {
    if (this.data.loading) return
    if (!reset && !this.data.hasMore) return

    const pageNo = reset ? 1 : this.data.pageNo + 1
    this.setData({ loading: true })

    try {
      const res = await SkincareCabinetApi.listProducts({
        category: this.data.activeCategory || undefined,
        pageNo,
        pageSize: PAGE_SIZE,
      })
      const list = res.data?.list ?? []
      const total = res.data?.total ?? 0

      this.setData({
        products: reset ? list : [...this.data.products, ...list],
        totalCount: total,
        pageNo,
        hasMore: list.length >= PAGE_SIZE,
        loading: false,
      })
    } catch (e) {
      console.error('[skincare-cabinet] 加载产品失败', e)
      this.setData({ loading: false })
    }
  },

  onCategoryTap(e: WechatMiniprogram.TouchEvent) {
    const category = String(e.currentTarget?.dataset?.category ?? '')
    if (category === this.data.activeCategory) return
    this.setData({ activeCategory: category, products: [], pageNo: 1, hasMore: true })
    this.loadProducts(true)
  },

  onCategoryAllTap() {
    if (this.data.activeCategory === '') return
    this.setData({ activeCategory: '', products: [], pageNo: 1, hasMore: true })
    this.loadProducts(true)
  },

  onProductTap(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    const product = e.detail.product
    // 详情弹窗暂用 navigateTo，后续改为组件内弹窗
    wx.showModal({
      title: `${product.brand} - ${product.productName}`,
      content: `分类: ${product.category}\n状态: ${product.usageStatus}`,
      showCancel: false,
    })
  },

  onBack() {
    wx.switchTab({ url: '/pages/skincare-cabinet/index' })
  },

  /** 护肤柜首页 switchTab 前写入的 focus product id，弹出与旧 navigateTo+query 一致的简介 */
  applyPendingFocusProduct() {
    let raw: string | number | undefined
    try {
      raw = wx.getStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY) as string | number
      wx.removeStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY)
    } catch {
      return
    }
    if (raw == null || raw === '') return
    const id = Number(raw)
    if (!Number.isFinite(id)) return
    void SkincareCabinetApi.getProduct(id)
      .then((res) => {
        const p = res.data
        if (!p) return
        wx.showModal({
          title: `${p.brand} - ${p.productName}`,
          content: `分类: ${p.category}\n状态: ${p.usageStatus}`,
          showCancel: false,
        })
      })
      .catch(() => {
        /* ignore */
      })
  },

  onReachBottom() {
    this.loadProducts(false)
  },
})
