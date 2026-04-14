/**
 * 肌肤日记 API —— 对齐 AppSkinDiaryController（@RequestMapping("/skin-diary")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skin-diary/...
 *
 * 注意：chips[].image_url 和 steps[].focus_area 在后端以 snake_case 返回
 * （JacksonTypeHandler 原样返回 DB JSON 键名，不会转 camelCase）
 */

import request, { type RequestCustom } from '../utils/request'

// ---------------------------------------------------------------------------
// Response VO
// ---------------------------------------------------------------------------

export interface StepVO {
  order: number
  title: string
  usage: string
  effect: string
  focus_area?: string
}

export interface ChipVO {
  label: string
  isNew: boolean
  image_url?: string
  analysis?: string
  suggestion?: string
}

export interface SkinDiaryRespVO {
  id?: number
  state: 'concern' | 'fluctuating' | 'stable' | 'improving' | 'excellent'
  stateLabel: string
  summary: string
  isYesterday: boolean
  analyzedAt: string
  chips: ChipVO[]
  morningSteps: StepVO[]
  eveningSteps: StepVO[]
}

const defaultCustom: Partial<RequestCustom> = {
  showLoading: true,
  loadingMsg: '加载中',
}

export const SkinDiaryApi = {
  /** GET /skin-diary/latest */
  getLatest(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryRespVO | null>({
      url: '/skin-diary/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /**
   * 肌肤日记独立 Agent SSE 对话接口（后端暂未接入，预留占位）
   * 后端接入后替换为实际 SSE 实现，参考 pages/chat/ 的 SSE 模式
   */
  chat(_message: string): void {
    console.log('[SkinDiaryApi.chat] SSE 接口后端暂未接入，message=', _message)
  },
}

export default SkinDiaryApi
