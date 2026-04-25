/**
 * 深度报告 API —— 对齐 AppReportController（@RequestMapping("/report")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /report/...
 *
 * 说明：ui-merge 分支里 `services/deepreport.js` 曾使用 `/report/list`、`/report/:id`，
 * 与当前后端不一致；请统一使用本文件的 `/report/*`。
 */

import request, { type RequestCustom } from '../utils/request'

// ---------------------------------------------------------------------------
// Response VO（与 Java DeepReportSimpleVO / DeepReportRespVO 字段名一致）
// ---------------------------------------------------------------------------

export interface DeepReportSimpleVO {
  reportId: string
  summary?: string
  /** 0-未读 1-已读 */
  readStatus?: number
  /** LocalDateTime → ISO 字符串 */
  createTime?: string
}

export interface DeepReportRespVO {
  reportId: string
  summary?: string
  /** 后端为 Markdown；若实际存 JSON 字符串，页面侧可自行 JSON.parse */
  content: string
  readStatus?: number
  createTime?: string
}

const defaultCustom: Partial<RequestCustom> = {
  showLoading: true,
  loadingMsg: '加载中',
}

export const DeepReportApi = {
  /** GET /report/list?limit= */
  getReportList(limit = 1, custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO[]>({
      url: '/report/list',
      method: 'GET',
      params: { limit },
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/{reportId} */
  getReport(reportId: string, custom?: Partial<RequestCustom>) {
    return request<DeepReportRespVO>({
      url: `/report/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/unread */
  getUnreadReports(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO[]>({
      url: '/report/unread',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /report/latest — 最新未读（弹窗等） */
  getLatestUnreadReport(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO | null>({
      url: '/report/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** PUT /report/{reportId}/read */
  markAsRead(reportId: string, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: `/report/${encodeURIComponent(reportId)}/read`,
      method: 'PUT',
      custom: {
        showLoading: false,
        showSuccess: false,
        showError: false,
        ...custom,
      },
    })
  },
}

export default DeepReportApi

export type { ApiResponse } from '../utils/request'
