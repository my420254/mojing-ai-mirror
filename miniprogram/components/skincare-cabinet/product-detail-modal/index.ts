import {
  SkincareCabinetApi,
  type SkincareProductRespVO,
  type RiskIngredientVO,
  type ProductUpdateReqVO,
  formatSkincareDateDisplay,
  skincareDateToPickerValue,
} from '../../../api/skincare-cabinet'

type ExpiryDateField = 'expirationDate' | 'openedDate' | 'openedExpiry'

interface CmpData {
  opened: boolean
  scrollMaxPx: number
  loading: boolean
  loadError: string
  product: SkincareProductRespVO | null
  heroImage: string
  usageStatus: '' | 'using' | 'unopened' | 'finished'
  statusPillMod: '' | 'status-pill--unopened' | 'status-pill--finished'
  statusText: string
  specLine: string
  /** 保质期卡片：未开封一行截止日；使用中仅开封日+建议用完日；已用完含截止日+两条 */
  expiryRows: ExpiryRowVm[]
  hasRisk: boolean
  efficacyTags: string[]
  coreIngredients: string[]
  riskList: RiskIngredientVO[]
  confirming: boolean
}

interface ExpiryRowVm {
  label: string
  value: string
  has: boolean
  field: ExpiryDateField
  /** picker mode=date 需要 YYYY-MM-DD；无数据时用当天占位 */
  pickerValue: string
}

function defaultPickerDate(): string {
  const d = new Date()
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function expiryRow(
  label: string,
  raw: unknown,
  field: ExpiryDateField,
): ExpiryRowVm {
  const value = formatSkincareDateDisplay(raw)
  const pv = skincareDateToPickerValue(raw)
  return {
    label,
    value,
    has: Boolean(value),
    field,
    pickerValue: pv || defaultPickerDate(),
  }
}

function buildExpiryRows(
  usage: 'using' | 'unopened' | 'finished',
  p: SkincareProductRespVO,
): ExpiryRowVm[] {
  if (usage === 'unopened') {
    return [expiryRow('保质期截止日', p.expirationDate, 'expirationDate')]
  }
  if (usage === 'using') {
    return [
      expiryRow('开封日期', p.openedDate, 'openedDate'),
      expiryRow('开封后建议用完日期', p.openedExpiry, 'openedExpiry'),
    ]
  }
  return [
    expiryRow('保质期截止日', p.expirationDate, 'expirationDate'),
    expiryRow('开封日期', p.openedDate, 'openedDate'),
    expiryRow('开封后建议用完日期', p.openedExpiry, 'openedExpiry'),
  ]
}

function productDateRaw(p: SkincareProductRespVO, field: ExpiryDateField): unknown {
  if (field === 'expirationDate') return p.expirationDate
  if (field === 'openedDate') return p.openedDate
  return p.openedExpiry
}

function normalizeUsage(raw: unknown): 'using' | 'unopened' | 'finished' {
  const s = String(raw ?? '').trim()
  const low = s.toLowerCase()
  if (low === 'using' || s.includes('使用中')) return 'using'
  if (low === 'unopened' || s.includes('未开封')) return 'unopened'
  if (low === 'finished' || s.includes('已用完') || s.includes('用完')) return 'finished'
  return 'using'
}

function emptyVm(): Omit<CmpData, 'opened' | 'scrollMaxPx'> {
  return {
    loading: true,
    loadError: '',
    product: null,
    heroImage: '',
    usageStatus: '',
    statusPillMod: '',
    statusText: '',
    specLine: '',
    expiryRows: [] as ExpiryRowVm[],
    hasRisk: false,
    efficacyTags: [],
    coreIngredients: [],
    riskList: [],
    confirming: false,
  }
}

Component({
  properties: {
    visible: { type: Boolean, value: false },
    /** 商品 id；与 visible 同时为真时拉取详情 */
    productId: { type: Number, value: 0 },
    /** 待入柜产品详情显示确认操作 */
    allowCabinetConfirm: { type: Boolean, value: false },
  },

  data: {
    opened: false,
    scrollMaxPx: 440,
    ...emptyVm(),
  } as CmpData,

  observers: {
    'visible, productId'() {
      const vis = Boolean(this.properties.visible)
      const pid = Number(this.properties.productId)
      if (!vis || !Number.isFinite(pid) || pid <= 0) {
        if (this.data.opened) {
          this.setData({ opened: false, ...emptyVm(), loading: true, loadError: '' })
        }
        return
      }
      void this.openAndLoad(pid)
    },
  },

  lifetimes: {
    attached() {
      try {
        const h = wx.getSystemInfoSync().windowHeight
        /* 整体弹框偏矮：主内容滚动区约占屏高 62%（另加底部「了解更多」区） */
        const maxPx = Math.floor((Number(h) || 667) * 0.62)
        this.setData({ scrollMaxPx: Math.max(280, maxPx - 118) })
      } catch {
        this.setData({ scrollMaxPx: 440 })
      }
    },
  },

  methods: {
    async openAndLoad(id: number) {
      const winH = wx.getSystemInfoSync().windowHeight
      const maxPx = Math.floor((Number(winH) || 667) * 0.62)
      this.setData({
        opened: true,
        scrollMaxPx: Math.max(280, maxPx - 118),
        ...emptyVm(),
        loading: true,
        loadError: '',
      })
      try {
        const res = await SkincareCabinetApi.getProduct(id)
        if (res.code !== 0 || !res.data) {
          this.setData({
            loading: false,
            loadError: res.msg || '加载失败',
            product: null,
          })
          return
        }
        this.applyProduct(res.data)
      } catch (e) {
        console.error('[product-detail-modal]', e)
        this.setData({ loading: false, loadError: '加载失败', product: null })
      }
    },

    applyProduct(p: SkincareProductRespVO) {
      const heroImage = p.commercialImg || p.userPhoto || ''
      const usage = normalizeUsage(p.usageStatus)

      let statusText = '使用中'
      let statusPillMod: CmpData['statusPillMod'] = ''
      if (usage === 'unopened') {
        statusText = '未开封'
        statusPillMod = 'status-pill--unopened'
      } else if (usage === 'finished') {
        statusText = '已用完'
        statusPillMod = 'status-pill--finished'
      }

      const riskList = Array.isArray(p.riskIngredients) ? p.riskIngredients : []
      const hasRisk = riskList.length > 0
      const efficacyTags = (p.efficacyTags || []).map((t) => String(t).trim()).filter(Boolean)
      const coreIngredients = (p.coreIngredients || []).map((t) => String(t).trim()).filter(Boolean)
      const specLine = String(p.spec || '').trim()
      const expiryRows = buildExpiryRows(usage, p)

      this.setData({
        loading: false,
        loadError: '',
        product: p,
        heroImage,
        usageStatus: usage,
        statusPillMod,
        statusText,
        specLine,
        expiryRows,
        hasRisk,
        efficacyTags,
        coreIngredients,
        riskList,
      })
    },

    close() {
      this.triggerEvent('close')
    },

    onMaskTap() {
      this.close()
    },

    /** 点击左上角状态 → 选项 → PUT 持久化 usageStatus */
    onStatusPillTap() {
      if (this.data.loading || this.data.loadError || !this.data.product) return

      wx.showActionSheet({
        itemList: ['使用中', '未开封', '已用完'],
        success: (res) => {
          const map: Array<'using' | 'unopened' | 'finished'> = ['using', 'unopened', 'finished']
          const next = map[res.tapIndex]
          if (!next) return
          void this.persistUsageStatus(next)
        },
      })
    },

    async persistUsageStatus(next: 'using' | 'unopened' | 'finished') {
      if (next === this.data.usageStatus) {
        wx.showToast({ title: '已是当前状态', icon: 'none' })
        return
      }
      const p = this.data.product
      if (!p?.id) return

      let up: Awaited<ReturnType<typeof SkincareCabinetApi.updateProduct>>
      try {
        up = next === 'finished'
          ? await SkincareCabinetApi.confirmProduct(p.id, next)
          : await SkincareCabinetApi.updateProduct(p.id, {
            usageStatus: next,
          })
      } catch (e) {
        console.error('[product-detail-modal] 更新状态失败', e)
        wx.showToast({ title: '网络异常，更新失败', icon: 'none' })
        return
      }
      /** `request()` 业务码非 0 仍会 resolve（见 utils/request.ts），必须先判 code */
      if (up.code !== 0) {
        return
      }

      try {
        const fresh = await SkincareCabinetApi.getProduct(p.id, {
          showLoading: false,
          showError: false,
        })
        if (fresh.code === 0 && fresh.data) {
          this.applyProduct(fresh.data)
        } else {
          wx.showToast({
            title: fresh.msg || '已保存，刷新详情失败',
            icon: 'none',
          })
          this.triggerEvent('updated', { id: p.id })
          return
        }
      } catch {
        wx.showToast({ title: '已保存，刷新详情失败', icon: 'none' })
        this.triggerEvent('updated', { id: p.id })
        return
      }

      wx.showToast({ title: '已更新', icon: 'success' })
      this.triggerEvent('updated', { id: p.id })
    },

    onCatchMove() {
      /* catchtouchmove 阻止穿透，无需逻辑 */
    },

    onPreventBubble() {
      /* catchtap：仅阻止冒泡到 mask */
    },

    async onAddToCabinet() {
      if (this.data.loading || this.data.loadError || this.data.confirming) return
      const product = this.data.product
      if (!product?.id) return

      this.setData({ confirming: true })
      try {
        const res = await SkincareCabinetApi.confirmProduct(product.id, 'using')
        if (res.code !== 0) {
          wx.showToast({ title: res.msg || '加入失败，请重试', icon: 'none' })
          return
        }
        this.triggerEvent('updated', { id: product.id, action: 'added' })
        this.close()
        wx.showToast({ title: '已加入护肤柜', icon: 'success' })
      } catch (e) {
        console.error('[product-detail-modal] 加入护肤柜失败', e)
        wx.showToast({ title: '网络异常，加入失败', icon: 'none' })
      } finally {
        this.setData({ confirming: false })
      }
    },

    onSkipCabinet() {
      if (this.data.confirming) return
      this.close()
    },

    async onRetry() {
      const pid = Number(this.properties.productId)
      if (!Number.isFinite(pid) || pid <= 0) return
      await this.openAndLoad(pid)
    },

    async persistDateField(field: ExpiryDateField, yyyyMmDd: string) {
      if (this.data.loading || this.data.loadError || !this.data.product?.id) return
      const p = this.data.product
      const curPick = skincareDateToPickerValue(productDateRaw(p, field))
      if (curPick === yyyyMmDd) return

      const patch: ProductUpdateReqVO = {}
      patch[field] = yyyyMmDd

      let up: Awaited<ReturnType<typeof SkincareCabinetApi.updateProduct>>
      try {
        up = await SkincareCabinetApi.updateProduct(p.id, patch)
      } catch (e) {
        console.error('[product-detail-modal] 更新日期失败', e)
        wx.showToast({ title: '网络异常，保存失败', icon: 'none' })
        return
      }
      if (up.code !== 0) {
        return
      }

      try {
        const fresh = await SkincareCabinetApi.getProduct(p.id, {
          showLoading: false,
          showError: false,
        })
        if (fresh.code === 0 && fresh.data) {
          this.applyProduct(fresh.data)
        } else {
          wx.showToast({
            title: fresh.msg || '已保存，刷新详情失败',
            icon: 'none',
          })
          this.triggerEvent('updated', { id: p.id })
          return
        }
      } catch {
        wx.showToast({ title: '已保存，刷新详情失败', icon: 'none' })
        this.triggerEvent('updated', { id: p.id })
        return
      }

      wx.showToast({ title: '已保存', icon: 'success' })
      this.triggerEvent('updated', { id: p.id })
    },

    onExpiryDatePickChange(e: WechatMiniprogram.PickerChange) {
      const field = e.currentTarget.dataset.field as ExpiryDateField | undefined
      const val = String(e.detail?.value ?? '').trim()
      if (!field || !val) return
      void this.persistDateField(field, val)
    },

    onLearnMore() {
      this.close()
      wx.switchTab({ url: '/pages/chat-detail/index' })
    },
  },
})
