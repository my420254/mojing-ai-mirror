/**
 * 护肤柜 API —— HotGo `/api/mojing/skincare-cabinet*`
 * 页面内容保持不变，本文件只负责把 HotGo DTO 适配成现有页面使用的字段。
 */
import request, { type RequestCustom } from '../utils/request'

/** switchTab 不能带 query，从护肤柜首页点产品进「全部产品」时用本地存储传 id */
export const SKINCARE_PRODUCT_LIST_FOCUS_ID_STORAGE_KEY = 'skincare_cabinet_pl_focus_product_id'

/** switchTab 不能带 query，完成卡进入待入柜产品页时用本地存储传范围 */
export const SKINCARE_PRODUCT_LIST_PENDING_SCOPE_STORAGE_KEY = 'skincare_cabinet_pl_pending_scope_v1'

export type SkincareProductListScope = 'in_cabinet' | 'researched_not_recorded' | 'all_researched'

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

type HotGoProductListDTO = {
  list?: SkincareProductRespVO[]
  total?: number
}

type HotGoCategoryListDTO = {
  list?: CategoryRespVO[]
}

type HotGoProductCountDTO = {
  count?: number
}

const PATCH_METHOD = 'PATCH' as WechatMiniprogram.RequestOption['method']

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

function normalizeProductId(raw: unknown): number {
  const value = Number(raw)
  return Number.isFinite(value) ? value : 0
}

function normalizeProduct(raw: SkincareProductRespVO | null | undefined): SkincareProductRespVO | null {
  if (!raw) return null
  return {
    ...raw,
    id: normalizeProductId(raw.id),
  }
}

function normalizeProductList(raw: HotGoProductListDTO | null | undefined): PageResult<SkincareProductRespVO> {
  const list = Array.isArray(raw?.list)
    ? raw.list.map((item) => normalizeProduct(item)).filter((item): item is SkincareProductRespVO => !!item)
    : []
  return {
    list,
    total: Number(raw?.total ?? list.length) || 0,
  }
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

export const SkincareCabinetApi = {
  /** POST /mojing/skincare-cabinet/products — 录入产品 */
  createProduct(data: ProductCreateReqVO) {
    return request<SkincareProductRespVO>({
      url: '/mojing/skincare-cabinet/products',
      method: 'POST',
      data: data as unknown as Record<string, unknown>,
      custom: { showLoading: true, loadingMsg: '录入中' },
    }).then((resp) => ({
      ...resp,
      data: normalizeProduct(resp.data)?.id || 0,
    }))
  },

  /** PATCH /mojing/skincare-cabinet/products/{id} — 更新产品 */
  updateProduct(id: number, data: ProductUpdateReqVO) {
    return request<SkincareProductRespVO>({
      url: `/mojing/skincare-cabinet/products/${id}`,
      method: PATCH_METHOD,
      data: data as unknown as Record<string, unknown>,
      custom: { showLoading: true, loadingMsg: '更新中' },
    }).then((resp) => ({
      ...resp,
      data: resp.code === 0,
    }))
  },

  /** POST /mojing/skincare-cabinet/products/{id}/confirm — 确认产品状态 */
  confirmProduct(id: number, usageStatus: SkincareProductRespVO['usageStatus'] = 'finished') {
    return request<SkincareProductRespVO>({
      url: `/mojing/skincare-cabinet/products/${id}/confirm`,
      method: 'POST',
      data: { usageStatus },
      custom: { showLoading: true, loadingMsg: '更新中' },
    }).then((resp) => ({
      ...resp,
      data: resp.code === 0,
    }))
  },

  /** DELETE /mojing/skincare-cabinet/products/{id} — 删除产品 */
  deleteProduct(id: number) {
    return request<{ deleted?: boolean }>({
      url: `/mojing/skincare-cabinet/products/${id}`,
      method: 'DELETE',
      custom: { showLoading: true, loadingMsg: '删除中' },
    }).then((resp) => ({
      ...resp,
      data: Boolean(resp.data?.deleted ?? resp.code === 0),
    }))
  },

  /** GET /mojing/skincare-cabinet/products/{id} — 产品详情 */
  getProduct(id: number, custom?: Partial<RequestCustom>) {
    return request<SkincareProductRespVO>({
      url: `/mojing/skincare-cabinet/products/${id}`,
      method: 'GET',
      custom: { showLoading: true, ...(custom || {}) },
    }).then((resp) => ({
      ...resp,
      data: normalizeProduct(resp.data) as SkincareProductRespVO,
    }))
  },

  /** GET /mojing/skincare-cabinet/products — 产品列表（支持分类和数据范围筛选） */
  listProducts(params: {
    category?: string
    pageNo?: number
    pageSize?: number
    scope?: SkincareProductListScope
  } = {}) {
    const pageNo = params.pageNo ?? 1
    const pageSize = params.pageSize ?? 20
    return request<HotGoProductListDTO>({
      url: '/mojing/skincare-cabinet/products',
      method: 'GET',
      params: {
        category: params.category,
        scope: params.scope,
        limit: pageSize,
        offset: Math.max(0, (pageNo - 1) * pageSize),
      },
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    }).then((resp) => ({
      ...resp,
      data: normalizeProductList(resp.data),
    }))
  },

  /** GET /mojing/skincare-cabinet/categories — 分类统计 */
  listCategories() {
    return request<HotGoCategoryListDTO>({
      url: '/mojing/skincare-cabinet/categories',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    }).then((resp) => ({
      ...resp,
      data: Array.isArray(resp.data?.list) ? resp.data.list : [],
    }))
  },

  /** GET /mojing/skincare-cabinet/today — 今日定制 */
  getToday() {
    return request<TodayCustomRespVO>({
      url: '/mojing/skincare-cabinet/today',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    }).then((resp) => ({
      ...resp,
      data: resp.data ? {
        ...resp.data,
        morning: Array.isArray(resp.data.morning)
          ? resp.data.morning.map((item) => ({ ...item, product: normalizeProduct(item.product) as SkincareProductRespVO }))
          : [],
        evening: Array.isArray(resp.data.evening)
          ? resp.data.evening.map((item) => ({ ...item, product: normalizeProduct(item.product) as SkincareProductRespVO }))
          : [],
      } : resp.data,
    }))
  },

  /** GET /mojing/skincare-cabinet/products/count — 产品总数 */
  getProductCount() {
    return request<HotGoProductCountDTO>({
      url: '/mojing/skincare-cabinet/products/count',
      method: 'GET',
      custom: { showLoading: false, showError: false },
      timeout: 30000,
    }).then((resp) => ({
      ...resp,
      data: Number(resp.data?.count ?? 0) || 0,
    }))
  },
}

export default SkincareCabinetApi
