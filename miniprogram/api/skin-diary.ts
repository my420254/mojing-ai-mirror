/**
 * 肌肤日记 API —— 对齐 AppSkinDiaryController（@RequestMapping("/skin-diary")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /skin-diary/...
 *
 * 注意：chips[].image_url 和 steps[].focus_area 在后端以 snake_case 返回
 * （JacksonTypeHandler 原样返回 DB JSON 键名，不会转 camelCase）
 */

import request, {
  HTTP_BASE_URL,
  HTTP_API_PATH,
  type RequestCustom,
} from '../utils/request'

import {
  buildSseOrUploadHeaders,
  createUtf8StreamDecoder,
  parseAndEmitSse,
  type SseStreamHandlers,
} from './chat'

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
  image_urls?: string[]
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

/** GET /skin-diary/chat/init 响应 VO */
export interface SkinDiaryChatInitRespVO {
  conversationId: string
  recentMessages: Array<{
    role: string   // 'user' | 'assistant'
    content: string
  }>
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

  /** GET /skin-diary/chat/init — 初始化对话，返回 conversationId 和历史消息 */
  chatInit(custom?: Partial<RequestCustom>) {
    return request<SkinDiaryChatInitRespVO>({
      url: '/skin-diary/chat/init',
      method: 'GET',
      custom: {
        showLoading: false,
        showError: false,
        auth: true,
        ...custom,
      },
    })
  },

  /**
   * POST /skin-diary/chat/message/send — SSE 流式对话
   * 复用 api/chat.ts 中已导出的 SSE 工具函数
   */
  skinDiaryChat(message: string, handlers: SseStreamHandlers): void {
    const base = HTTP_BASE_URL.replace(/\/$/, '')
    const url = `${base}${HTTP_API_PATH}/skin-diary/chat/message/send`
    const headers = buildSseOrUploadHeaders({ includeAuth: true })
    const utf8 = createUtf8StreamDecoder()
    let buf = ''
    let doneFired = false

    const safeOnDone = () => {
      if (!doneFired) {
        doneFired = true
        handlers.onDone?.()
      }
    }

    const safeOnError = (err: unknown) => {
      if (!doneFired) {
        doneFired = true
        handlers.onError?.(err)
      }
    }

    /** 自定义 buffer 处理：先检测 event: error，再调用 parseAndEmitSse */
    const processBuf = (buffer: string): string => {
      // 完整事件块以 \n\n 分隔，找到 event: error 时触发 onError
      const parts = buffer.replace(/\r\n/g, '\n').split('\n\n')
      const tail = parts.pop() ?? ''
      let errorFound = false
      const normalParts: string[] = []

      for (const part of parts) {
        const trimmedPart = part.trimEnd()
        if (/(?:^|\n)event:\s*error(?:\s|$)/.test(trimmedPart)) {
          const dataMatch = trimmedPart.match(/\ndata:\s*(.*)/) ?? trimmedPart.match(/^data:\s*(.*)/)
          const msg = dataMatch?.[1]?.trim() || '服务异常'
          safeOnError(new Error(msg))
          errorFound = true
          break
        }
        normalParts.push(part)
      }

      if (errorFound) return ''
      // 重组非错误的完整事件块 + 未完整的尾部
      const reassembled = normalParts.length > 0 ? normalParts.join('\n\n') + '\n\n' + tail : tail
      return parseAndEmitSse(reassembled, handlers.onData, safeOnDone, undefined)
    }

    const task = wx.request({
      url,
      method: 'POST',
      data: { message },
      header: headers,
      enableChunked: true,
      enableHttp2: false,
      enableQuic: false,
      responseType: 'arraybuffer',
      timeout: 600000,
      success(res) {
        try {
          if (res && typeof res.statusCode === 'number' && res.statusCode >= 400) {
            safeOnError(new Error(`HTTP ${res.statusCode}`))
            return
          }
          if (res?.data) {
            const all =
              typeof res.data === 'string'
                ? res.data
                : utf8.decode(res.data as ArrayBuffer, true)
            buf += all
            buf = processBuf(buf)
          }
          const rest = utf8.decode(undefined, true)
          if (rest) {
            buf += rest
            buf = processBuf(buf)
          }
        } catch (e) {
          safeOnError(e)
          return
        }
        safeOnDone()
      },
      fail(err) {
        safeOnError(err)
      },
    })

    task.onChunkReceived((res) => {
      const chunk = utf8.decode(res.data, false)
      buf += chunk
      buf = processBuf(buf)
    })
  },
}

export default SkinDiaryApi
