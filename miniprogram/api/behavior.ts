import request, { refreshAccessTokenForRequest } from '../utils/request'
import { shouldRefreshAccessToken } from '../utils/auth-response'
import type { BehaviorBatchResult, BehaviorEvent } from '../utils/behavior-tracker-core'

interface BehaviorBatchResponse {
  result?: BehaviorBatchResult
  accepted_count?: number
  duplicate_count?: number
  rejected?: BehaviorBatchResult['rejected']
}

function postBatch(events: BehaviorEvent[]) {
  return request<BehaviorBatchResponse>({
    url: '/v1/app-events/batch',
    method: 'POST',
    data: { events },
    custom: {
      auth: true,
      isToken: true,
      showLoading: false,
      showError: false,
      showSuccess: false,
      // 埋点是后台请求：不走通用的"刷新失败即登出跳转"，由下方自行单飞刷新并重试一次。
      refreshOnAuthFailure: false,
    },
  })
}

export async function uploadBehaviorEvents(events: BehaviorEvent[]): Promise<BehaviorBatchResult> {
  let response = await postBatch(events)
  if (response.code !== 0 && shouldRefreshAccessToken(response.code, response.msg ?? response.message)) {
    // 冷启动时本地 access token 可能已过期：复用全局单飞刷新，成功后重试一次；
    // 刷新失败则抛错，事件保留在本地队列等待下次登录后上报。
    const refreshed = await refreshAccessTokenForRequest()
    if (!refreshed) {
      throw new Error('BEHAVIOR_UPLOAD_AUTH_REFRESH_FAILED')
    }
    response = await postBatch(events)
  }
  if (response.code !== 0) {
    throw new Error(response.msg || response.message || 'BEHAVIOR_EVENT_UPLOAD_FAILED')
  }
  const data = response.data?.result || response.data || {}
  return {
    accepted_count: Number(data.accepted_count || 0),
    duplicate_count: Number(data.duplicate_count || 0),
    rejected: data.rejected,
  }
}
