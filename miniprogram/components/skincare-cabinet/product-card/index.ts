import type { SkincareProductRespVO } from '../../../api/skincare-cabinet'

/** 对齐 Figma 护肤柜主页 SquareProductCard 分类胶囊配色 */
function categoryTagModFromName(cat: string): string {
  const c = (cat || '').trim()
  const map: Record<string, string> = {
    洁面: 'category-tag--cleanse',
    爽肤水: 'category-tag--toner',
    眼霜: 'category-tag--eye',
    精华: 'category-tag--serum',
    面霜: 'category-tag--cream',
    防晒: 'category-tag--sun',
    乳液: 'category-tag--toner',
    面膜: 'category-tag--serum',
  }
  if (map[c]) return map[c]
  if (c.includes('洁面')) return 'category-tag--cleanse'
  if (c.includes('爽肤') || c.includes('化妆水')) return 'category-tag--toner'
  if (c.includes('眼')) return 'category-tag--eye'
  if (c.includes('精华')) return 'category-tag--serum'
  if (c.includes('面霜') || c.includes('乳霜')) return 'category-tag--cream'
  if (c.includes('防晒')) return 'category-tag--sun'
  return 'category-tag--default'
}

Component({
  properties: {
    product: {
      type: Object,
      /** 未传入时为 undefined，避免 null 与小程序组件 property 类型不兼容 */
      value: undefined as unknown as SkincareProductRespVO | undefined,
    },
    /** 紧凑模式（用于3列网格） */
    compact: {
      type: Boolean,
      value: false,
    },
    /** 护肤柜主页 Figma 方卡（描边、阴影、彩色分类胶囊） */
    cabinetHome: {
      type: Boolean,
      value: false,
    },
    /** 全部产品页 Figma 16:5549：浅底方图、图上储存胶囊、无分类角标 */
    productList: {
      type: Boolean,
      value: false,
    },
  },

  data: {
    displayImage: '',
    expiryLabel: '',
    showExpiry: false,
    categoryTagClass: '',
    storagePillText: '',
  },

  observers: {
    'product, cabinetHome, productList'() {
      const product = this.properties.product as SkincareProductRespVO | undefined
      if (!product) return
      wx.nextTick(() => {
        const displayImage = product.commercialImg || product.userPhoto || ''
        let expiryLabel = ''
        let showExpiry = false

        if (product.daysUntilExpiry != null && product.daysUntilExpiry <= 30) {
          expiryLabel = product.daysUntilExpiry <= 0
            ? '已过期'
            : `还有${product.daysUntilExpiry}天过期`
          showExpiry = true
        } else if (product.expirationDate) {
          expiryLabel = product.expirationDate
          showExpiry = true
        }

        const cabinetHome = Boolean(this.properties.cabinetHome)
        const productList = Boolean(this.properties.productList)
        const categoryTagClass = cabinetHome
          ? `category-tag--pill ${categoryTagModFromName(product.category || '')}`
          : ''

        let storagePillText = ''
        if (productList) {
          const s = String(product.storageCond || '').trim()
          if (s) storagePillText = s.length > 8 ? `${s.slice(0, 8)}…` : s
        }

        this.setData({ displayImage, expiryLabel, showExpiry, categoryTagClass, storagePillText })
      })
    },
  },

  methods: {
    onTap() {
      this.triggerEvent('tap', { product: this.properties.product })
    },
  },
})
