/**
 * 护肤柜 API —— 对齐 AppSkincareCabinetController（@RequestMapping("/skincare-cabinet")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skincare-cabinet/...
 */
import request from '../utils/request'

/** switchTab 不能带 query，从护肤柜首页点产品进「全部产品」时用本地存储传 id */
export const SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY = 'skincare_cabinet_pl_focus_product_id'

/**
 * 「拍照识别」拍/选图后跳转魔镜精灵会话，以图片发送；redirectTo 无法带临时路径，用本地存储传递。
 */
export const SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY = 'skincare_recognize_pending_image_v1'

// ---------------------------------------------------------------------------
// VO 类型定义
// ---------------------------------------------------------------------------

export interface RiskIngredientVO {
  name: string
  desc: string
}

export interface SkincareProductRespVO {
  id: number
  brand: string
  productName: string
  spec?: string
  category: string
  usageStatus: 'using' | 'unopened' | 'finished'
  efficacyTags?: string[]
  coreIngredients?: string[]
  riskIngredients?: RiskIngredientVO[]
  commercialImg?: string
  userPhoto: string
  openedDate?: string
  openedExpiry?: string
  expirationDate?: string
  storageCond?: string
  daysUntilExpiry?: number
  createTime: string
}

export interface TodayProductItem {
  stepOrder: number
  stepTitle: string
  product: SkincareProductRespVO
}

export interface TodayCustomRespVO {
  diaryId: number | null
  diaryStateLabel: string | null
  morning: TodayProductItem[]
  evening: TodayProductItem[]
  hasPlacement: boolean
}

export interface CategoryRespVO {
  category: string
  count: number
}

export interface ProductCreateReqVO {
  brand: string
  productName: string
  spec?: string
  category: string
  usageStatus?: string
  efficacyTags?: string[]
  coreIngredients?: string[]
  riskIngredients?: RiskIngredientVO[]
  commercialImg?: string
  userPhoto: string
  openedDate?: string
  openedExpiry?: string
  expirationDate?: string
  storageCond?: string
}

export interface ProductUpdateReqVO {
  brand?: string
  productName?: string
  spec?: string
  category?: string
  usageStatus?: string
  efficacyTags?: string[]
  coreIngredients?: string[]
  riskIngredients?: RiskIngredientVO[]
  commercialImg?: string
  userPhoto?: string
  openedDate?: string
  openedExpiry?: string
  expirationDate?: string
  storageCond?: string
}

export interface PageResult<T> {
  list: T[]
  total: number
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

export const SkincareCabinetApi = {
  /** POST /skincare-cabinet/product/create — 录入产品 */
  createProduct(data: ProductCreateReqVO) {
    return request<number>({
      url: '/skincare-cabinet/product/create',
      method: 'POST',
      data: data as unknown as Record<string, unknown>,
      custom: { showLoading: true, loadingMsg: '录入中' },
    })
  },

  /** PUT /skincare-cabinet/product/{id} — 更新产品 */
  updateProduct(id: number, data: ProductUpdateReqVO) {
    return request<boolean>({
      url: `/skincare-cabinet/product/${id}`,
      method: 'PUT',
      data: data as unknown as Record<string, unknown>,
      custom: { showLoading: true, loadingMsg: '更新中' },
    })
  },

  /** DELETE /skincare-cabinet/product/{id} — 删除产品 */
  deleteProduct(id: number) {
    return request<boolean>({
      url: `/skincare-cabinet/product/${id}`,
      method: 'DELETE',
      custom: { showLoading: true, loadingMsg: '删除中' },
    })
  },

  /** POST /skincare-cabinet/product/{id}/restore — 恢复已删除产品 */
  restoreProduct(id: number) {
    return request<boolean>({
      url: `/skincare-cabinet/product/${id}/restore`,
      method: 'POST',
      custom: { showLoading: true, loadingMsg: '恢复中' },
    })
  },

  /** GET /skincare-cabinet/product/{id} — 产品详情 */
  getProduct(id: number) {
    return request<SkincareProductRespVO>({
      url: `/skincare-cabinet/product/${id}`,
      method: 'GET',
    })
  },

  /** GET /skincare-cabinet/products — 产品列表（支持分类筛选） */
  listProducts(params: { category?: string; pageNo?: number; pageSize?: number } = {}) {
    return request<PageResult<SkincareProductRespVO>>({
      url: '/skincare-cabinet/products',
      method: 'GET',
      params,
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    })
  },

  /** GET /skincare-cabinet/categories — 分类统计 */
  listCategories() {
    return request<CategoryRespVO[]>({
      url: '/skincare-cabinet/categories',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    })
  },

  /** GET /skincare-cabinet/today — 今日定制 */
  getToday() {
    return request<TodayCustomRespVO>({
      url: '/skincare-cabinet/today',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    })
  },

  /** GET /skincare-cabinet/product/count — 产品总数 */
  getProductCount() {
    return request<number>({
      url: '/skincare-cabinet/product/count',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    })
  },
}

export default SkincareCabinetApi
