/**
 * 深度报告 API —— 对齐 AppDeepReportController（@RequestMapping("/deep-report")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /deep-report/...
 *
 * 说明：ui-merge 分支里 `services/deepreport.js` 曾使用 `/report/list`、`/report/:id`，
 * 与当前后端不一致；请统一使用本文件的 `/deep-report/*`。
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
  /** GET /deep-report/{reportId} */
  getReport(reportId: string, custom?: Partial<RequestCustom>) {
    return request<DeepReportRespVO>({
      url: `/deep-report/${encodeURIComponent(reportId)}`,
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /deep-report/unread */
  getUnreadReports(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO[]>({
      url: '/deep-report/unread',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** GET /deep-report/latest — 最新未读（弹窗等） */
  getLatestUnreadReport(custom?: Partial<RequestCustom>) {
    return request<DeepReportSimpleVO | null>({
      url: '/deep-report/latest',
      method: 'GET',
      custom: { ...defaultCustom, ...custom },
    })
  },

  /** PUT /deep-report/{reportId}/read */
  markAsRead(reportId: string, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: `/deep-report/${encodeURIComponent(reportId)}/read`,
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
