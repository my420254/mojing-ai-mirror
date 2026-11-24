import request, { type ApiResponse } from '../utils/request'
import {
  trimmedString as stringValue,
  unwrapHotGoResult,
} from '../utils/type-guards'

export interface RealtimeTokenData {
  token: string
  userId: string
  channels: string[]
  expiresAt: string
}

function normalizeTokenResponse(resp: ApiResponse<unknown>): ApiResponse<RealtimeTokenData> {
  const result = unwrapHotGoResult(resp.data)
  return {
    ...resp,
    data: {
      token: stringValue(result.token),
      userId: stringValue(result.user_id || result.userId),
      channels: Array.isArray(result.channels)
        ? result.channels.map(stringValue).filter(Boolean)
        : [],
      expiresAt: stringValue(result.expires_at || result.expiresAt),
    },
  }
}

export const RealtimeApi = {
  getToken(customChannels: string[] = []) {
    return request<Record<string, unknown>>({
      url: '/mojing/realtime/token',
      method: 'POST',
      data: { channels: customChannels },
      custom: { showLoading: false, showError: false, auth: true },
    }).then(normalizeTokenResponse)
  },
}

export default RealtimeApi
