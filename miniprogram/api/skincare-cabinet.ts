/**
 * 护肤柜 API —— 对齐 AppSkincareCabinetController（@RequestMapping("/skincare-cabinet")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skincare-cabinet/...
 */
import request, { type RequestCustom } from '../utils/request'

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
  /** yyyy-MM-dd 或 Jackson 数组 [y,m,d]；展示请用 formatSkincareDateDisplay */
  openedDate?: string | number[]
  openedExpiry?: string | number[]
  expirationDate?: string | number[]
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

/**
 * 后端 `LocalDate` 常序列化为 JSON 数组 [year, month, day]；`String(数组)` 会变成 `2026,5,17`，
 * 直接用 `{{字段}}` 也会像逗号分隔。统一格式化为 `YYYY.MM.DD`（月日补零）。
 */
function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

function tryYmdParts(raw: unknown): { y: number; m: number; d: number } | null {
  if (raw == null || raw === '') return null
  if (Array.isArray(raw) && raw.length >= 3) {
    const y = Number(raw[0])
    const m = Number(raw[1])
    const d = Number(raw[2])
    if (!Number.isFinite(y) || !Number.isFinite(m) || !Number.isFinite(d)) return null
    return { y, m, d }
  }
  const s = String(raw).trim()
  if (!s) return null
  const comma = s.match(/^(\d{4}),(\d{1,2}),(\d{1,2})$/)
  if (comma) {
    return { y: Number(comma[1]), m: Number(comma[2]), d: Number(comma[3]) }
  }
  return null
}

export function formatSkincareDateDisplay(raw: unknown): string {
  const parts = tryYmdParts(raw)
  if (parts) {
    return `${parts.y}.${pad2(parts.m)}.${pad2(parts.d)}`
  }
  const s = String(raw ?? '').trim()
  if (!s) return ''
  const dotted = s.match(/^(\d{4})\.(\d{1,2})\.(\d{1,2})$/)
  if (dotted) {
    return `${dotted[1]}.${dotted[2].padStart(2, '0')}.${dotted[3].padStart(2, '0')}`
  }
  const m = s.match(/^(\d{4})[-/.年](\d{1,2})[-/.月/](\d{1,2})/)
  if (m) {
    return `${m[1]}.${m[2].padStart(2, '0')}.${m[3].padStart(2, '0')}`
  }
  const iso = s.match(/^(\d{4}-\d{2}-\d{2})/)
  if (iso) {
    const [y, mo, day] = iso[1].split('-')
    return `${y}.${mo}.${day}`
  }
  return s
}

/** 供微信 `picker mode="date"` 的 value：`YYYY-MM-DD` */
export function skincareDateToPickerValue(raw: unknown): string {
  const parts = tryYmdParts(raw)
  if (parts) {
    return `${parts.y}-${pad2(parts.m)}-${pad2(parts.d)}`
  }
  const s = String(raw ?? '').trim()
  if (!s) return ''
  const dot = s.match(/^(\d{4})\.(\d{1,2})\.(\d{1,2})$/)
  if (dot) {
    return `${dot[1]}-${dot[2].padStart(2, '0')}-${dot[3].padStart(2, '0')}`
  }
  const sep = s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/)
  if (sep) {
    return `${sep[1]}-${sep[2].padStart(2, '0')}-${sep[3].padStart(2, '0')}`
  }
  const iso = s.match(/^(\d{4}-\d{2}-\d{2})/)
  if (iso) return iso[1]
  return ''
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
  getProduct(id: number, custom?: Partial<RequestCustom>) {
    return request<SkincareProductRespVO>({
      url: `/skincare-cabinet/product/${id}`,
      method: 'GET',
      custom: { showLoading: true, ...(custom || {}) },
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
