import { SkincareCabinetApi, cabinetAccountKey, pickCabinetProductImages, type SkincareProductRespVO, type ProductCreateReqVO, type RiskIngredientVO } from '../../../api/skincare-cabinet'
import { uploadInfraFile } from '../../../api/member-user'
import { clearPhotoEntrySession, getPhotoEntrySession, photoEntryImageForOpen, setPhotoEntrySession, startOrJoinPhotoRecognize } from '../../../services/skincare-photo-entry'

const categories = ['洁面', '卸妆', '爽肤水/化妆水', '精华', '局部精华', '眼霜', '面霜', '乳液', '防晒', '面膜', '身体护理', '其他']
function normalizeEntryCategory(raw?: string): string {
  const clean = String(raw || '').trim()
  if (clean === '化妆水' || clean === '爽肤水') return '爽肤水/化妆水'
  if (clean === '护肤品' || !clean) return '其他'
  return categories.includes(clean) ? clean : '其他'
}
const emptyForm = () => ({
  brand: '',
  productName: '',
  spec: '',
  category: '其他',
  efficacyInput: '',
  ingredientInput: '',
  riskInput: '',
})

function splitTerms(raw: string): string[] {
  return String(raw || '')
    .split(/[、，,;/\n]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

function parseRiskItems(raw: string, existing: RiskIngredientVO[]): RiskIngredientVO[] {
  const parts = splitTerms(raw)
  if (!parts.length) return []
  return parts.map((text) => {
    const idx = text.indexOf('：') >= 0 ? text.indexOf('：') : text.indexOf(':')
    if (idx > 0) {
      return { name: text.slice(0, idx).trim(), desc: text.slice(idx + 1).trim() }
    }
    const matched = existing.find((item) => item.name === text)
    return matched ? matched : { name: text, desc: '' }
  })
}

function formatRiskInput(items: RiskIngredientVO[]): string {
  return (items || [])
    .map((item) => (item.desc ? `${item.name}：${item.desc}` : item.name))
    .filter(Boolean)
    .join('；')
}

function buildDraftFormPatch(product: SkincareProductRespVO) {
  const efficacyTags = product.efficacyTags || []
  const coreIngredients = product.coreIngredients || []
  const riskIngredients = product.riskIngredients || []
  return {
    commercialImg: product.commercialImg || '',
    form: {
      brand: product.brand || '',
      productName: product.productName || '',
      spec: product.spec || '',
      category: normalizeEntryCategory(product.category),
      efficacyInput: efficacyTags.join('、'),
      ingredientInput: coreIngredients.join('、'),
      riskInput: formatRiskInput(riskIngredients),
    },
    efficacyTags,
    coreIngredients,
    coreText: coreIngredients.join('、'),
    riskIngredients,
  }
}

Page({
  data: {
    navTop: 80,
    stage: 'review',
    error: '',
    saving: false,
    image: '',
    productId: '',
    version: 0,
    barcode: '',
    manualMode: false,
    recognized: false,
    editing: false,
    alreadyInCabinet: false,
    form: emptyForm(),
    categories,
    efficacyTags: [] as string[],
    coreIngredients: [] as string[],
    coreText: '',
    riskIngredients: [] as RiskIngredientVO[],
    commercialImg: '',
    storageCond: '',
  },
  _sessionToken: '',
  _active: true,
  _fromPhoto: false,
  _fromAgent: false,
  _generation: 0,
  _uploadedImage: '',
  onLoad(query: Record<string, string>) {
    this._fromAgent = query.from === 'agent'
    this._sessionToken = cabinetAccountKey()
    this._active = true
    this.setData({ navTop: wx.getMenuButtonBoundingClientRect().bottom + 12 })
    if (!this._sessionToken) { this.setData({ stage: 'error', error: '请先登录后再录入产品' }); return }
    const fromPhoto = query.from === 'photo'
    if (query.id && !/^\s*$/.test(query.id)) {
      this._fromPhoto = fromPhoto
      const session = getPhotoEntrySession()
      this.setData({
        productId: query.id,
        editing: !fromPhoto && !this._fromAgent,
        image: session?.productId === query.id ? session.image : '',
      })
      void this.loadProduct(query.id)
      return
    }
    if (query.image) {
      const session = getPhotoEntrySession()
      const image = photoEntryImageForOpen(decodeURIComponent(query.image))
      this._fromPhoto = true
      this.setData({ image })
      if (session?.productId && session.image === image && session.stage === 'review') {
        this.setData({ productId: session.productId, editing: false })
        void this.loadProduct(session.productId)
      } else if (session?.stage === 'error' && session.image === image) {
        this.setData({ stage: 'error', error: session.error || '识别失败，请重拍后再试' })
      } else {
        void this.recognize()
      }
      return
    }
    if (query.barcode) {
      const barcode = decodeURIComponent(query.barcode).trim()
      void this.loadByBarcode(barcode)
      return
    }
    if (query.mode === 'manual') {
      this.setData({ stage: 'review', manualMode: true, recognized: false })
      return
    }
    this.setData({ stage: 'error', error: '请选择扫码、拍照或手动方式录入产品' })
  },
  onUnload() { this._active = false; this._generation++ },
  isCurrent(generation: number) { return this._active && this._generation === generation && cabinetAccountKey() === this._sessionToken },
  async loadProduct(id: string) {
    const generation = ++this._generation
    this.setData({ stage: 'loading', error: '' })
    try {
      const response = await SkincareCabinetApi.getProduct(id)
      if (!this.isCurrent(generation)) return
      if (response.code !== 0 || !response.data) throw new Error(response.msg || '产品加载失败')
      this.applyDraft(response.data)
    } catch (error) { if (this.isCurrent(generation)) this.setData({ stage: 'error', error: error instanceof Error ? error.message : '产品加载失败' }) }
  },
  async recognize(imageOverride?: string) {
    const generation = ++this._generation
    this._fromPhoto = true
    const image = imageOverride || this.data.image
    this.setData({ stage: 'recognizing', error: '', image })
    try {
      const product = await startOrJoinPhotoRecognize(image)
      if (!this.isCurrent(generation)) return
      this.applyDraft(product)
    } catch (error) {
      if (!this.isCurrent(generation)) return
      const failed = getPhotoEntrySession()
      this.setData({
        stage: 'error',
        image: failed?.stage === 'error' && failed.image ? failed.image : image,
        error: error instanceof Error ? error.message : '识别失败，请重拍后再试',
      })
    }
  },
  async loadByBarcode(barcode: string) {
    const generation = ++this._generation
    this.setData({ stage: 'loading', error: '', barcode, productId: '', alreadyInCabinet: false })
    try {
      const response = await SkincareCabinetApi.lookupBarcode(barcode)
      if (!this.isCurrent(generation)) return
      if (response.code === 0 && response.data?.found && response.data.product) {
        const product = response.data.product
        this.setData({
          stage: 'review',
          recognized: true,
          manualMode: false,
          productId: '',
          alreadyInCabinet: false,
          version: 0,
          image: pickCabinetProductImages({
            userPhoto: product.userPhoto,
            commercialImg: product.commercialImg,
          }).displayImage,
          ...buildDraftFormPatch(product),
          storageCond: product.storageCond || `条形码:${barcode}`,
        })
        return
      }
      const message = String(response.data?.message || response.msg || '').trim()
      this.setData({
        stage: 'review',
        manualMode: true,
        recognized: false,
        productId: '',
        error: '',
      })
      wx.showToast({
        title: message && message.length <= 18 ? message : '未收录该条码，可手动填写',
        icon: 'none',
      })
    } catch {
      if (!this.isCurrent(generation)) return
      this.setData({
        stage: 'review',
        manualMode: true,
        recognized: false,
        productId: '',
        error: '',
      })
      wx.showToast({ title: '条码查询失败，可手动填写', icon: 'none' })
    }
  },
  onManualEntry() {
    this._generation += 1
    this.setData({
      stage: 'review',
      error: '',
      manualMode: true,
      recognized: false,
      editing: false,
      alreadyInCabinet: false,
    })
  },
  applyDraft(product: SkincareProductRespVO) {
    const image = pickCabinetProductImages({
      preferred: /^https?:\/\//i.test(product.userPhoto || '') ? product.userPhoto : this.data.image,
      userPhoto: product.userPhoto,
      commercialImg: product.commercialImg,
    }).displayImage
    if (this._fromPhoto) setPhotoEntrySession({ image, productId: product.id, stage: 'review', error: '' })
    this.setData({
      stage: 'review',
      recognized: true,
      productId: product.id,
      alreadyInCabinet: product.inCabinet === true,
      version: product.version || 0,
      ...(this._fromAgent ? { editing: product.inCabinet === true } : {}),
      image,
      ...buildDraftFormPatch(product),
      storageCond: product.storageCond || '',
    })
  },
  onFieldInput(event: WechatMiniprogram.Input) {
    const field = String(event.currentTarget.dataset.field)
    if (!['brand', 'productName', 'spec', 'efficacyInput', 'ingredientInput', 'riskInput'].includes(field) || this.data.saving) return
    const val = event.detail.value
    const patch: Record<string, unknown> = { [`form.${field}`]: val, error: '' }
    if (field === 'efficacyInput') patch.efficacyTags = splitTerms(val)
    if (field === 'ingredientInput') {
      const list = splitTerms(val)
      patch.coreIngredients = list
      patch.coreText = list.join('、')
    }
    if (field === 'riskInput') patch.riskIngredients = parseRiskItems(val, this.data.riskIngredients)
    this.setData(patch)
  },
  onCategoryChange(event: WechatMiniprogram.PickerChange) {
    if (!this.data.saving) this.setData({ 'form.category': categories[Number(event.detail.value)] })
  },
  onHeroError() {
    if (this.data.image && this.data.commercialImg && this.data.image !== this.data.commercialImg) {
      this.setData({ image: this.data.commercialImg })
    }
  },
  onRetry() {
    if (this.data.productId) return this.loadProduct(this.data.productId)
    if (this.data.barcode) return this.loadByBarcode(this.data.barcode)
    const session = getPhotoEntrySession()
    const image = session?.stage === 'error' && session.image ? session.image : this.data.image
    if (!image) return
    return this.recognize(image)
  },
  onRetake() {
    if (this.data.saving) return
    clearPhotoEntrySession()
    wx.redirectTo({ url: `/pages/skincare-cabinet/recognize/index${this._fromAgent ? '?from=agent' : ''}` })
  },
  onBack() {
    if (this.data.saving) return
    if (this._fromAgent) {
      this.returnToAgent()
      return
    }
    if (this._fromPhoto) {
      wx.switchTab({ url: '/pages/skincare-cabinet/index' })
      return
    }
    wx.navigateBack({ fail: () => wx.switchTab({ url: '/pages/skincare-cabinet/index' }) })
  },
  returnToAgent() {
    wx.navigateBack({ fail: () => wx.switchTab({ url: '/pages/chat-detail/index' }) })
  },
  async onSave() {
    if (this.data.saving || this.data.stage !== 'review') return
    if (cabinetAccountKey() !== this._sessionToken) { this.setData({ error: '登录状态已变化，请重新打开录入页' }); return }
    const form = this.data.form
    if (!form.brand.trim() || !form.productName.trim()) { this.setData({ error: '请填写品牌和产品名称' }); return }
    const efficacyTags = splitTerms(form.efficacyInput)
    const coreIngredients = splitTerms(form.ingredientInput)
    const riskIngredients = parseRiskItems(form.riskInput, this.data.riskIngredients)
    const generation = this._generation
    this.setData({ saving: true, error: '' })
    try {
      let photo = this.data.image
      if (photo && !/^https?:\/\//i.test(photo)) {
        if (!this._uploadedImage) {
          const upload = await uploadInfraFile({ filePath: photo, directory: 'skincare' })
          if (upload.code !== 0 || !upload.data) throw new Error(upload.msg || '图片保存失败，请重试')
          this._uploadedImage = upload.data
        }
        photo = this._uploadedImage
      }
      if (!this.isCurrent(generation)) return
      const payload: ProductCreateReqVO = {
        brand: form.brand.trim(),
        productName: form.productName.trim(),
        spec: form.spec.trim(),
        category: form.category,
        usageStatus: 'using',
        userPhoto: photo || '',
        commercialImg: this.data.commercialImg,
        efficacyTags,
        coreIngredients,
        riskIngredients,
        storageCond: this.data.storageCond || (this.data.barcode ? `条形码:${this.data.barcode}` : ''),
        clearFields: !form.spec.trim() ? ['spec'] : [],
      }
      const response = this.data.productId
        ? await SkincareCabinetApi.updateProduct(this.data.productId, { ...payload, expectedVersion: this.data.version, confirmInCabinet: true })
        : await SkincareCabinetApi.createProduct(payload)
      if (!this.isCurrent(generation)) return
      if (response.code !== 0 || !response.data?.id) throw new Error(response.msg || '录入失败，请重试')
      const session = getPhotoEntrySession()
      if (!session || session.productId === this.data.productId || session.image === this.data.image) clearPhotoEntrySession()
      wx.showToast({ title: this.data.alreadyInCabinet ? '已保存产品信息' : '已加入我的护肤品', icon: 'success' })
      if (this._fromAgent) this.returnToAgent()
      else wx.switchTab({ url: '/pages/skincare-cabinet/index' })
    } catch (error) {
      if (this.isCurrent(generation)) this.setData({ error: error instanceof Error ? error.message : '录入失败，请重试' })
    } finally {
      if (this._active) this.setData({ saving: false })
    }
  },
})
