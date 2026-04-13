/**
 * 肌肤日记 API —— 对齐 AppSkinDiaryController（@RequestMapping("/skin-diary")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skin-diary/...
 */

import request, { type RequestCustom } from '../utils/request'

// ---------------------------------------------------------------------------
// Response VO
// ---------------------------------------------------------------------------

export interface StepVO {
  name: string
  iconUrl?: string
  envLabel?: string
}

export interface ChipVO {
  label: string
  severity: 'high' | 'low'
  isNew: boolean
  imageUrl: string
  analysis?: string
  suggestion?: string
}

export interface SkinDiaryRespVO {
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
}

export default SkinDiaryApi
