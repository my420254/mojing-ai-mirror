import {
  SkincareCabinetApi, cabinetAccountKey,
  type SkincareProductRespVO,
  type RiskIngredientVO,
  pickCabinetProductImages,
} from '../../../api/skincare-cabinet'

interface CmpData {
  opened: boolean
  scrollMaxPx: number
  modalTopPx: number
  loading: boolean
  loadError: string
  product: SkincareProductRespVO | null
  heroImage: string
  coreIngredientText: string
  specLine: string
  hasRisk: boolean
  efficacyTags: string[]
  riskList: RiskIngredientVO[]
  confirming: boolean
  deleting: boolean
  loadSequence: number
}

function windowHeight(): number {
  const api = wx as WechatMiniprogram.Wx & { getWindowInfo?: () => { windowHeight: number } }
  return typeof api.getWindowInfo === 'function' ? api.getWindowInfo().windowHeight : api.getSystemInfoSync().windowHeight
}

function emptyVm(): Omit<CmpData, 'opened' | 'scrollMaxPx' | 'modalTopPx' | 'loadSequence'> {
  return {
    loading: true,
    loadError: '',
    product: null,
    heroImage: '',
    specLine: '',
    coreIngredientText: '',
    hasRisk: false,
    efficacyTags: [],
    riskList: [],
    confirming: false,
    deleting: false,
  }
}

Component({
  properties: {
    visible: { type: Boolean, value: false },
    productId: { type: String, value: '' },
    allowCabinetConfirm: { type: Boolean, value: false },
  },

  data: {
    opened: false,
    scrollMaxPx: 440,
    modalTopPx: 96,
    loadSequence: 0,
    ...emptyVm(),
  } as CmpData,

  observers: {
    'visible, productId'() {
      const vis = Boolean(this.properties.visible)
      const pid = String(this.properties.productId || '')
      if (!vis || !pid || pid === '0' || !/^[A-Za-z0-9_-]+$/.test(pid)) {
        if (this.data.opened) {
          this.setData({ opened: false, ...emptyVm(), loadSequence: this.data.loadSequence + 1, loading: true, loadError: '' })
        }
        return
      }
      void this.openAndLoad(pid)
    },
  },

  lifetimes: {
    attached() {
      try {
        const h = windowHeight()
        const modalTopPx = wx.getMenuButtonBoundingClientRect().bottom + 12
        const maxPx = (Number(h) || 667) - modalTopPx - 20
        this.setData({ modalTopPx, scrollMaxPx: Math.max(220, maxPx - (this.properties.allowCabinetConfirm ? 118 : 0)) })
      } catch {
        this.setData({ scrollMaxPx: 440 })
      }
    },
  },

  methods: {
    onHeroImageError() {
      const fallback = pickCabinetProductImages({
        commercialImg: this.data.product?.commercialImg,
        userPhoto: this.data.product?.userPhoto,
      }).fallbackImage
      if (fallback && fallback !== this.data.heroImage) {
        this.setData({ heroImage: fallback })
        return
      }
      this.setData({ heroImage: '' })
    },

    async openAndLoad(id: string) {
      const sequence = this.data.loadSequence + 1
      const token = cabinetAccountKey()
      const winH = windowHeight()
      const modalTopPx = wx.getMenuButtonBoundingClientRect().bottom + 12
      const maxPx = (Number(winH) || 667) - modalTopPx - 20
      this.setData({
        opened: true,
        modalTopPx,
        scrollMaxPx: Math.max(220, maxPx - (this.properties.allowCabinetConfirm ? 118 : 0)),
        ...emptyVm(),
        loadSequence: sequence,
        loading: true,
        loadError: '',
      })
      try {
        const res = await SkincareCabinetApi.getProduct(id)
        if (sequence !== this.data.loadSequence || !this.properties.visible || this.properties.productId !== id || cabinetAccountKey() !== token) return
        if (res.code !== 0 || !res.data) {
          this.setData({ loading: false, loadError: res.msg || '加载失败', product: null })
          return
        }
        this.applyProduct(res.data)
      } catch (e) {
        if (sequence !== this.data.loadSequence || !this.properties.visible || this.properties.productId !== id || cabinetAccountKey() !== token) return
        console.error('[product-detail-modal]', e)
        this.setData({ loading: false, loadError: '加载失败', product: null })
      }
    },

    applyProduct(p: SkincareProductRespVO) {
      const heroImage = pickCabinetProductImages({
        commercialImg: p.commercialImg,
        userPhoto: p.userPhoto,
      }).displayImage
      const riskList = Array.isArray(p.riskIngredients) ? p.riskIngredients : []
      const efficacyTags = (p.efficacyTags || []).map((t) => String(t).trim()).filter(Boolean)
      const coreIngredients = (p.coreIngredients || []).map((t) => String(t).trim()).filter(Boolean)
      const specLine = String(p.spec || '').trim()
      this.setData({
        loading: false,
        loadError: '',
        product: p,
        heroImage,
        specLine,
        coreIngredientText: coreIngredients.join('、'),
        hasRisk: riskList.length > 0,
        efficacyTags,
        riskList,
      })
    },

    onDeleteFromCabinet() {
      const product = this.data.product
      if (!product || this.data.deleting) return
      wx.showModal({
        title: '移出护肤柜',
        content: `确定将「${product.brand ? product.brand + ' ' : ''}${product.productName}」从护肤柜移出吗？`,
        confirmColor: '#c95f7b',
        success: async (res) => {
          if (!res.confirm || this.data.deleting) return
          this.setData({ deleting: true })
          try {
            const delRes = await SkincareCabinetApi.deleteProduct(product.id)
            if (delRes.code !== 0) throw new Error(delRes.msg || '移出失败')
            wx.showToast({ title: '已移出护肤柜', icon: 'success' })
            this.setData({ deleting: false, loadSequence: this.data.loadSequence + 1 })
            this.triggerEvent('updated', { id: product.id, deleted: true })
            this.triggerEvent('close')
          } catch (err) {
            this.setData({ deleting: false })
            wx.showToast({ title: err instanceof Error ? err.message : '移出失败', icon: 'none' })
          }
        },
      })
    },

    close() {
      if (this.data.deleting || this.data.confirming) return
      this.setData({ loadSequence: this.data.loadSequence + 1 })
      this.triggerEvent('close')
    },

    onMaskTap() {
      this.close()
    },

    onCatchMove() {},

    onPreventBubble() {},

    onAddToCabinet() {
      const product = this.data.product
      if (!product || this.data.deleting) return
      this.close()
      wx.navigateTo({ url: `/pages/skincare-cabinet/product-entry/index?id=${product.id}` })
    },

    onSkipCabinet() {
      if (this.data.confirming) return
      this.close()
    },

    async onRetry() {
      const pid = String(this.properties.productId || '')
      if (!pid || pid === '0' || !/^[A-Za-z0-9_-]+$/.test(pid)) return
      await this.openAndLoad(pid)
    },
  },
})
