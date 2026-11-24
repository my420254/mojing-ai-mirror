/** Product-first cabinet: direct active product view + barcode/photo/manual entry. */
import { ensureCustomTabBarVisible, syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { getAccessToken } from '../../utils/request'
import { trackPageContentReady } from '../../utils/behavior-tracker'
import { getWindowLayoutMetrics } from '../../utils/window-metrics'
import {
  SkincareCabinetApi,
  SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY,
  SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY,
  type TodayCustomRespVO,
  type SkincareProductRespVO,
} from '../../api/skincare-cabinet'
import { photoEntryActionLabel, photoEntryResumeUrl, restorePhotoEntrySessionFromCabinet, subscribePhotoEntrySession } from '../../services/skincare-photo-entry'

Page({
  requestSequence: 0,
  detailReturnRoute: '',
  data: {
    loading: false, error: '', batchBusy: false,
    todayData: null as TodayCustomRespVO | null,
    searchText: '', activeAllCategory: '',
    cabinetCategories: [] as string[],
    inlineAllProducts: [] as SkincareProductRespVO[],
    visibleProducts: [] as Array<{ id: string; product: SkincareProductRespVO; subtitle: string; stateLabel: string }>,
    inlineSelectableMode: false, inlineSelectedIds: [] as string[], inlineSelectedCount: 0,
    inlineSelectedIdMap: {} as Record<string, boolean>,
    totalProductCount: 0, statusBarHeight: 0, navHeight: 44,
    productDetailModalVisible: false, productDetailModalProductId: '',
    photoEntryActive: false, photoEntryStage: '' as '' | 'recognizing' | 'review' | 'error',
    photoEntryImage: '', photoEntryCta: '查看识别进度',
  },
  unsubscribePhotoEntry: undefined as undefined | (() => void),
  onLoad() {
    const { statusBarHeight } = getWindowLayoutMetrics()
    const capsule = wx.getMenuButtonBoundingClientRect()
    this.setData({ statusBarHeight, navHeight: Math.max(44, (capsule.top - statusBarHeight) * 2 + capsule.height) })
  },
  onShow() {
    if (!getAccessToken()) { wx.switchTab({ url: '/pages/profile/index' }); return }
    syncCustomTabBarForPage(this, 'cabinet')
    ensureCustomTabBarVisible()
    this.unsubscribePhotoEntry?.()
    this.unsubscribePhotoEntry = subscribePhotoEntrySession((session) => {
      this.setData({
        photoEntryActive: !!session,
        photoEntryStage: session?.stage || '',
        photoEntryImage: session?.image || '',
        photoEntryCta: photoEntryActionLabel(session?.stage || ''),
      })
    })
    void restorePhotoEntrySessionFromCabinet()
    this.applyPendingFocusProduct()
    void this.loadData()
  },
  applyPendingFocusProduct() {
    let raw: string | number | undefined
    let returnRoute = ''
    try {
      raw = wx.getStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY) as string | number
      returnRoute = String(wx.getStorageSync(SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY) || '')
      wx.removeStorageSync(SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY)
      wx.removeStorageSync(SKINCARE_CABINET_FOCUS_RETURN_ROUTE_STORAGE_KEY)
    } catch {
      return
    }
    const id = String(raw ?? '').trim()
    if (!id) return
    this.detailReturnRoute = returnRoute === '/pages/chat-detail/index' ? returnRoute : ''
    this.setData({ productDetailModalVisible: true, productDetailModalProductId: id })
  },
  onHide() {
    this.unsubscribePhotoEntry?.()
    this.unsubscribePhotoEntry = undefined
  },
  onUnload() {
    this.requestSequence += 1
    this.unsubscribePhotoEntry?.()
    this.unsubscribePhotoEntry = undefined
  },
  async fetchProducts(): Promise<SkincareProductRespVO[]> {
    const products = new Map<string, SkincareProductRespVO>()
    for (let pageNo = 1; ; pageNo += 1) {
      const res = await SkincareCabinetApi.listProducts({ pageNo, pageSize: 100 })
      if (res.code !== 0 || !res.data) throw new Error('Product list unavailable')
      const before = products.size
      res.data.list.forEach((p) => products.set(p.id, p))
      if (pageNo * 100 >= res.data.total || res.data.list.length === 0) break
      if (products.size === before) throw new Error('Product pagination did not advance')
    }
    return this.sortProductsByUsage(Array.from(products.values()).filter((p) => p.inCabinet !== false))
  },
  async loadData() {
    const sequence = ++this.requestSequence
    this.setData({ loading: this.data.inlineAllProducts.length === 0, error: '' })
    const [products, diary] = await Promise.allSettled([this.fetchProducts(), SkincareCabinetApi.getToday()])
    if (sequence !== this.requestSequence) return
    if (products.status === 'rejected') {
      this.setData({ loading: false, error: '护肤品加载失败，请重试' })
      return
    }
    const todayData = diary.status === 'fulfilled' && diary.value.code === 0 ? diary.value.data : null
    const inlineAllProducts = products.value.filter((p) => p.usageStatus !== 'finished')
    const selected = this.pruneInlineSelectedIds(inlineAllProducts)
    this.setData({
      loading: false, inlineAllProducts, todayData,
      totalProductCount: inlineAllProducts.length,
      cabinetCategories: Array.from(new Set(inlineAllProducts.map((p) => p.category).filter(Boolean))),
      inlineSelectedIds: selected, inlineSelectedCount: selected.length, inlineSelectedIdMap: this.buildIdMap(selected),
    })
    this.refreshDisplay()
    trackPageContentReady(this, 'cabinet_home.content_ready')
  },
  refreshDisplay() {
    const { inlineAllProducts, todayData, searchText } = this.data
    const activeAllCategory = this.data.cabinetCategories.includes(this.data.activeAllCategory) ? this.data.activeAllCategory : ''
    const periods = new Map<string, Set<string>>()
    if (todayData?.planStatus === 'ready') {
      ;(['morning', 'evening'] as const).forEach((period) => {
        ;(todayData[period] || []).forEach((row) => {
          if (!row.cabinetProductId || row.availability !== 'available' || !row.product) return
          const key = String(row.cabinetProductId)
          const value = periods.get(key) || new Set<string>()
          value.add(period); periods.set(key, value)
        })
      })
    }
    const query = searchText.trim().toLocaleLowerCase()
    const visibleProducts = inlineAllProducts.filter((p) => {
      if (p.usageStatus === 'finished') return false
      if (activeAllCategory && p.category !== activeAllCategory) return false
      if (!query) return true
      const haystack = [p.brand, p.productName, ...(p.coreIngredients || [])].join(' ').toLocaleLowerCase()
      return haystack.includes(query)
    }).map((product) => {
      const linked = periods.get(String(product.id))
      const periodLabel = linked?.size === 2 ? '早间 · 晚间' : linked?.has('morning') ? '早间' : linked?.has('evening') ? '晚间' : ''
      const subtitle = [product.brand, periodLabel || product.category].filter(Boolean).join(' · ')
      return { id: product.id, product, subtitle, stateLabel: '' }
    })
    this.setData({ visibleProducts, activeAllCategory })
  },
  onSearchInput(e: WechatMiniprogram.Input) { this.setData({ searchText: e.detail.value }); this.refreshDisplay() },
  onAllCategoryTap(e: WechatMiniprogram.TouchEvent) {
    this.setData({ activeAllCategory: String(e.currentTarget.dataset.category || '') }); this.refreshDisplay()
  },
  onInlineProductLongPress(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    if (this.data.inlineSelectableMode || this.data.batchBusy) return
    const id = String(e.detail?.product?.id || '')
    const initialSelected = id ? [id] : []
    this.setData({
      inlineSelectableMode: true,
      inlineSelectedIds: initialSelected,
      inlineSelectedCount: initialSelected.length,
      inlineSelectedIdMap: this.buildIdMap(initialSelected),
    })
  },
  onInlineToggleSelect(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    if (!this.data.inlineSelectableMode || this.data.batchBusy) return
    const id = String(e.detail?.product?.id || '')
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
    if (this.data.batchBusy) return
    this.setData({
      inlineSelectableMode: false,
      inlineSelectedIds: [],
      inlineSelectedCount: 0,
      inlineSelectedIdMap: {},
    })
  },
  onInlineBatchDelete() {
    if (this.data.batchBusy) return
    const ids = [...this.data.inlineSelectedIds]
    if (!ids.length) { wx.showToast({ title: '请先选择产品', icon: 'none' }); return }
    wx.showModal({
      title: '移出护肤柜', content: `确认移出已选的 ${ids.length} 件产品？`, confirmColor: '#b27885',
      success: async (result) => {
        if (!result.confirm || this.data.batchBusy) return
        this.requestSequence += 1
        this.setData({ batchBusy: true })
        const succeeded = new Set<string>()
        const settled = await Promise.allSettled(ids.map((id) => SkincareCabinetApi.deleteProduct(id)))
        settled.forEach((resItem, idx) => {
          const id = ids[idx]
          if (resItem.status === 'fulfilled' && resItem.value.code === 0) succeeded.add(id)
        })
        const failed = ids.filter((id) => !succeeded.has(id))
        const products = this.data.inlineAllProducts.filter((p) => !succeeded.has(p.id))
        this.setData({
          inlineAllProducts: products,
          totalProductCount: products.length,
          cabinetCategories: Array.from(new Set(products.map((p) => p.category).filter(Boolean))),
          inlineSelectedIds: failed,
          inlineSelectedCount: failed.length,
          inlineSelectedIdMap: this.buildIdMap(failed),
          inlineSelectableMode: failed.length > 0,
          batchBusy: false,
        })
        this.refreshDisplay()
        wx.showToast({ title: failed.length ? `已移出 ${succeeded.size} 件，失败 ${failed.length} 件` : '已移出', icon: failed.length ? 'none' : 'success' })
      },
    })
  },

  /** 入口操作：扫条形码 / 拍照识别 / 手动录入，或继续当前识别流程。 */
  onCameraTap() {
    const resumeUrl = photoEntryResumeUrl()
    if (resumeUrl) {
      wx.navigateTo({ url: resumeUrl })
      return
    }
    wx.showActionSheet({
      itemList: ['扫条形码录入', '拍照识别录入', '手动录入'],
      success: (res) => {
        if (res.tapIndex === 0) {
          this.onScanBarcodeTap()
        } else if (res.tapIndex === 1) {
          wx.navigateTo({
            url: '/pages/skincare-cabinet/recognize/index',
            fail: () => wx.showToast({ title: '无法打开拍照页', icon: 'none' }),
          })
        } else if (res.tapIndex === 2) {
          wx.navigateTo({
            url: '/pages/skincare-cabinet/product-entry/index?mode=manual',
            fail: () => wx.showToast({ title: '无法打开录入页', icon: 'none' }),
          })
        }
      },
    })
  },

  onScanBarcodeTap() {
    wx.scanCode({
      scanType: ['barCode'],
      success: (scanRes) => {
        const barcode = String(scanRes.result || '').trim()
        if (!barcode) {
          wx.showToast({ title: '未识别到有效条形码', icon: 'none' })
          return
        }
        wx.navigateTo({
          url: `/pages/skincare-cabinet/product-entry/index?barcode=${encodeURIComponent(barcode)}`,
          fail: () => wx.showToast({ title: '无法打开录入页', icon: 'none' }),
        })
      },
      fail: (err) => {
        const msg = String((err as { errMsg?: string })?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        wx.showToast({ title: '扫码失败，可改为手动录入', icon: 'none' })
      },
    })
  },

  onProductTap(e: WechatMiniprogram.CustomEvent<{ product: SkincareProductRespVO }>) {
    const product = e.detail?.product
    if (!product || this.data.inlineSelectableMode || this.data.batchBusy) return
    this.setData({
      productDetailModalVisible: true,
      productDetailModalProductId: product.id,
    })
  },

  onProductDetailModalClose() {
    const returnRoute = this.detailReturnRoute
    this.detailReturnRoute = ''
    this.setData({ productDetailModalVisible: false, productDetailModalProductId: '' })
    if (returnRoute) wx.switchTab({ url: returnRoute })
  },

  onProductDetailUpdated() {
    void this.loadData()
  },

  onRetry() {
    this.loadData()
  },

  sortProductsByUsage(list: SkincareProductRespVO[]): SkincareProductRespVO[] {
    return [...list].sort((a, b) => b.id.length - a.id.length || b.id.localeCompare(a.id))
  },

  buildIdMap(ids: string[]): Record<string, boolean> {
    const map: Record<string, boolean> = {}
    ids.forEach((id) => { map[id] = true })
    return map
  },

  pruneInlineSelectedIds(list: SkincareProductRespVO[]): string[] {
    const idSet = new Set(list.map((p) => String(p.id)).filter(Boolean))
    return this.data.inlineSelectedIds.filter((id) => idSet.has(id))
  },
})
