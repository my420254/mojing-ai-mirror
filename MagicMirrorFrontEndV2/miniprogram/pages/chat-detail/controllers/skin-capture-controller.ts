import {
  ChatApi,
  type ApiResponse,
  type ChatAgentMessageSendReqVO,
  type ChatImageUploadRespVO,
} from '../../../api/chat'
import {
  createAiProtocolStream,
  type AiProtocolStreamHandle,
  type AiProtocolStreamMessage,
} from '../../../utils/ai-protocol-stream'
import { mapServerFunctionCard } from '../../../utils/hub-function-card'
import { getAccessToken } from '../../../utils/request'
import {
  assertSafeImageSendPayload,
  compressImageForChatUpload,
  ensureAiMessageAfterUser,
  logSendMessageStreamPayload,
  mapPatchUserByKey,
  nextLocalAiMsgKey,
  pickUploadedImageUrl,
  resetAiReplyPlaceholder,
  withQuickJumpOnAiMessage,
  writeGenieMessagesCache,
  type ChatMessage,
} from '../session-helpers'

export interface SkinCaptureHost {
  _choosingMedia?: boolean
  _genieLastSendAt: number
  _manualStopSending: boolean
  _hubViewingHistory: boolean
  _hubHasLeftListTop: boolean
  _hubHistoryRevealBlockedUntil: number
  _hubWindowStartKey: string
  _activeSseTask: WechatMiniprogram.RequestTask | null
  _activeAiStream: AiProtocolStreamHandle | null
  data: {
    type?: string
    fromHub?: boolean
    genieSending?: boolean
    genieChatNeedLogin?: boolean
    showAttach?: boolean
    inputValue: string
    pendingImages: string[]
    pendingPhotoPath?: string
  }
  setData: (patch: Record<string, unknown>, cb?: () => void) => void
  computeInputCanSend: (val: string, pending?: string[], pendingPhotoPath?: string) => boolean
  _msgListHeightsDataForInputStrip: (hasStrip: boolean) => Record<string, unknown>
  collapsePreparation: () => void
  _ensureOnlineForHubAction: () => Promise<boolean>
  _dismissHubPreamble: (force?: boolean) => void
  _hubWorkingMessages: () => ChatMessage[]
  _setMessages: (messages: ChatMessage[], extra?: Record<string, unknown>, cb?: () => void) => void
  _withServerHubCards: (messages: ChatMessage[]) => ChatMessage[]
  _applyServerFunctionCard: (raw: unknown, occurredAtMs?: number) => void
  _hubTopicShiftPrefix: (messages: ChatMessage[], summary: string) => ChatMessage[]
  _hubPersistTurns: () => void
  ensureGenieSessionId: () => Promise<string | null>
  _requestGenerationProgressSync: (taskId?: string) => void
  _flushRealtimeMessageSync: () => void
  refreshPreparation?: () => Promise<void> | void
}

export function toggleAttachPanel(host: SkinCaptureHost): void {
  if (host.data.type === 'genie' && host.data.genieChatNeedLogin) {
    wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
    return
  }
  host.setData({ showAttach: !host.data.showAttach })
}

export function closeAttachPanel(host: SkinCaptureHost): void {
  if (!host.data.showAttach) return
  host.setData({ showAttach: false })
}

export function setPendingPhotoOnHost(host: SkinCaptureHost, tempImagePath: string): void {
  if (!tempImagePath || host.data.type !== 'genie') return
  const pendingImages = [...host.data.pendingImages, tempImagePath]
  host.setData({
    pendingImages,
    pendingPhotoPath: '',
    showAttach: false,
    inputCanSend: host.computeInputCanSend(host.data.inputValue, pendingImages, ''),
    ...host._msgListHeightsDataForInputStrip(pendingImages.length > 0),
  })
}

export function removePendingPhotoOnHost(host: SkinCaptureHost): void {
  if (host.data.pendingImages.length > 0) {
    host.setData({
      pendingImages: [],
      inputCanSend: host.computeInputCanSend(host.data.inputValue, []),
      ...host._msgListHeightsDataForInputStrip(false),
    })
    return
  }
  if (!host.data.pendingPhotoPath) return
  host.setData({
    pendingPhotoPath: '',
    inputCanSend: host.computeInputCanSend(host.data.inputValue, [], ''),
    ...host._msgListHeightsDataForInputStrip(false),
  })
}

/** 跳转相机拍摄页，监听拍照结果回调 */
export function navigateToSkinCamera(host: SkinCaptureHost): void {
  wx.navigateTo({
    url: '/pages/camera/index',
    events: {
      cameraCapture: (data: { tempImagePath: string }) => {
        if (data?.tempImagePath) {
          setPendingPhotoOnHost(host, data.tempImagePath)
        }
      },
    },
  })
}

/** 相机入口：走微信 `getSetting` / `authorize` / 系统授权，无自定义「唤醒」弹窗 */
export function handleCameraEntry(host: SkinCaptureHost): void {
  host.setData({ showAttach: false })
  wx.getSetting({
    success: (res) => {
      const auth = res.authSetting['scope.camera']
      if (auth === true) {
        navigateToSkinCamera(host)
      } else if (auth === false) {
        wx.showModal({
          title: '相机权限已关闭',
          content: '拍摄照片需要相机权限，请前往系统设置中开启。',
          confirmText: '去设置',
          cancelText: '取消',
          success: (m) => {
            if (m.confirm) wx.openSetting()
          },
        })
      } else {
        wx.authorize({
          scope: 'scope.camera',
          success: () => navigateToSkinCamera(host),
          fail: () => {
            wx.showModal({
              title: '需要相机权限',
              content: '拍摄需要相机权限。若此前拒绝过，请在设置中开启「相机」。',
              confirmText: '去设置',
              cancelText: '取消',
              success: (m) => {
                if (m.confirm) wx.openSetting()
              },
            })
          },
        })
      }
    },
    fail: () => {
      wx.authorize({
        scope: 'scope.camera',
        success: () => navigateToSkinCamera(host),
        fail: () => wx.showToast({ title: '需要相机权限', icon: 'none' }),
      })
    },
  })
}

/** 调起系统相册选图 */
export function pickSkinPhotoFromAlbum(host: SkinCaptureHost): void {
  host._choosingMedia = true
  wx.chooseMedia({
    count: 1,
    mediaType: ['image'],
    sourceType: ['album'],
    /** 仅 compressed，禁止 original，避免原图过大拖慢 upload */
    sizeType: ['compressed'],
    success: (res) => {
      const path = res.tempFiles[0]?.tempFilePath
      if (path) setPendingPhotoOnHost(host, path)
    },
    fail: (err) => {
      const msg = String(err?.errMsg || '')
      if (/cancel|取消/i.test(msg)) return
      console.warn('[chat-detail] chooseMedia fail', err)
      wx.showToast({ title: '无法选择图片，请检查相册权限', icon: 'none' })
    },
    complete: () => {
      setTimeout(() => {
        host._choosingMedia = false
      }, 400)
    },
  })
}

/** 相册入口：直接调起系统选图（权限由系统处理） */
export function handleAlbumEntry(host: SkinCaptureHost): void {
  host.setData({ showAttach: false })
  pickSkinPhotoFromAlbum(host)
}

/**
 * 收到拍照/选图临时路径：先展示本地图 + AI 占位，再上传 OSS，
 * 再以 messageType=image 走 /chat/message/send SSE，把真实图片 URL 交给 Agent。
 */
export async function applySkinAnalysisFromImage(
  host: SkinCaptureHost,
  tempImagePath: string,
  queryTextOverride?: string,
  opt?: { retryUserMsgKey?: string },
): Promise<void> {
  host.collapsePreparation()
  if (host.data.type !== 'genie') return
  if (host.data.genieSending) {
    wx.showToast({ title: '请等待上一条发送完成', icon: 'none' })
    return
  }
  if (!getAccessToken()) {
    wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
    return
  }
  if (host.data.fromHub) {
    const online = await host._ensureOnlineForHubAction()
    if (!online) return
    host._hubViewingHistory = false
    host._hubHasLeftListTop = false
    host._hubHistoryRevealBlockedUntil = Date.now() + 1200
  }
  host._dismissHubPreamble(true)

  host._genieLastSendAt = Date.now()
  host._manualStopSending = false
  host.setData({
    genieSending: true,
    geniePreparingRequest: true,
    genieAwaitingFirstVisibleToken: false,
    inputCanSend: false,
  })

  const queryText = queryTextOverride != null ? String(queryTextOverride).trim() : host.data.inputValue.trim()
  const IMAGE_PRE_UPLOAD = '正在上传照片，请稍候...'
  const IMAGE_SSE_BRIDGE = '图片已发送，正在查看...'
  const MAX_IMAGE_SSE_ATTEMPTS = 2

  let fileToUpload: string
  let userMsg: ChatMessage
  let withAiPlaceholder: ChatMessage[]
  let aiMsgKey = ''

  if (opt?.retryUserMsgKey) {
    const raw0 = host._hubWorkingMessages()
    const uix = raw0.findIndex(
      (m) => m.msgKey === opt.retryUserMsgKey && m.role === 'user',
    )
    if (uix < 0) {
      host.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: host.computeInputCanSend(host.data.inputValue),
      })
      return
    }
    const u0 = raw0[uix]
    const retrySourceUrl = String(u0.imageUrl || u0.remoteImageUrl || '').trim()
    if (u0.sendStatus !== 'failed' || u0.msgType !== 'image' || !retrySourceUrl) {
      host.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: host.computeInputCanSend(host.data.inputValue),
      })
      return
    }
    const isRemoteRetry =
      /^https?:\/\//i.test(retrySourceUrl)
      && !/^http:\/\/tmp\//i.test(retrySourceUrl)
      && !/^https?:\/\/usr\//i.test(retrySourceUrl)
    fileToUpload = retrySourceUrl
    if (!isRemoteRetry) {
      try {
        fileToUpload = await compressImageForChatUpload(retrySourceUrl)
      } catch (e) {
        console.warn('[chat-detail] 重试 compress 失败，用原图路径', e)
      }
    }
    if (host._manualStopSending) return
    const { sendStatus: _s1, ...u0Rest } = u0
    userMsg = { ...u0Rest, imageUrl: fileToUpload, content: queryText || u0.content, imageProcess: 'recognizing' }
    const base = raw0.map((m, i) => (i === uix ? userMsg : m))
    const ensured = ensureAiMessageAfterUser(
      base,
      userMsg.msgKey,
      (existing) => resetAiReplyPlaceholder(existing, IMAGE_PRE_UPLOAD, {
        showImageSseLoading: false,
      }),
    )
    withAiPlaceholder = ensured.messages
    aiMsgKey = ensured.aiMsgKey
    host._setMessages(withAiPlaceholder, { genieSending: true })
  } else {
    fileToUpload = tempImagePath
    try {
      fileToUpload = await compressImageForChatUpload(tempImagePath)
    } catch (e) {
      console.warn('[chat-detail] compressImage 链失败，使用原临时路径', e)
    }
    if (host._manualStopSending) return

    userMsg = {
      role: 'user',
      msgType: 'image',
      msgKey: `img-${Date.now()}`,
      imageUrl: fileToUpload,
      content: queryText || '',
      sentAtMs: Date.now(),
      imageProcess: 'uploading',
    }
    const withoutTime = host._hubWorkingMessages()
    const hubTurnPrefix = host._hubTopicShiftPrefix(
      withoutTime,
      queryText || '上传新的照片',
    )
    const turnBase = withoutTime
    if (!turnBase.length && hubTurnPrefix[0]?.msgKey) {
      host._hubWindowStartKey = hubTurnPrefix[0].msgKey
      host._hubViewingHistory = false
    }
    const baseMessages = [
      ...turnBase,
      ...hubTurnPrefix,
      userMsg,
    ]
    const newAiKey = nextLocalAiMsgKey()
    aiMsgKey = newAiKey
    withAiPlaceholder = [
      ...baseMessages,
      {
        role: 'ai',
        msgKey: newAiKey,
        content: IMAGE_PRE_UPLOAD,
        showThinking: false,
        thinkingOpen: false,
        showImageSseLoading: false,
        sentAtMs: Date.now(),
      },
    ]
    host._setMessages(withAiPlaceholder, {
      scrollToId: 'msg-list-tail-anchor',
      genieSending: true,
      ...(queryText ? { inputValue: '', inputCanSend: false } : {}),
    })
    host._hubPersistTurns()
  }

  if (!aiMsgKey || !withAiPlaceholder.some((m) => m.role === 'ai' && m.msgKey === aiMsgKey)) {
    const ensured = ensureAiMessageAfterUser(
      withAiPlaceholder,
      userMsg.msgKey,
      (existing) => resetAiReplyPlaceholder(existing, IMAGE_PRE_UPLOAD, {
        showImageSseLoading: false,
      }),
    )
    withAiPlaceholder = ensured.messages
    aiMsgKey = ensured.aiMsgKey
  }

  const userKey = userMsg.msgKey as string
  let uploadedPhotoUrl = ''
  const markUserImageFailed = () => {
    host._setMessages(mapPatchUserByKey(
      host._hubWorkingMessages(),
      userKey,
      (m) => ({ ...m, sendStatus: 'failed' as const, imageProcess: 'failed' as const }),
      { genieSending: false },
    ))
  }
  const clearUserImageAfterSse = () => {
    host._setMessages(mapPatchUserByKey(
      host._hubWorkingMessages(),
      userKey,
      (m) => {
        const o: ChatMessage = { ...m, imageProcess: 'sent' }
        delete o.sendStatus
        return o
      },
      { genieSending: host.data.genieSending },
    ))
  }

  const stream = createAiProtocolStream({
    initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
    firstAiMsgKey: aiMsgKey,
    onChange: (next) => {
      const display = next.map((m) => {
        if (m.msgKey === userKey && uploadedPhotoUrl) {
          const current = host._hubWorkingMessages().find((item) => item.msgKey === userKey)
          return { ...m, ...current, imageUrl: uploadedPhotoUrl }
        }
        if (m.role === 'ai' && !String(m.content || '').trim()) {
          return {
            ...m,
            content: '…',
            showImageSseLoading: false,
          }
        }
        return m
      }) as ChatMessage[]
      host._setMessages(host._withServerHubCards(display), {
        genieSending: host.data.genieSending,
        scrollToId: host.data.fromHub ? 'msg-list-tail-anchor' : '',
      })
    },
  })
  host._activeAiStream = stream

  const GENERIC_BUBBLE = '发送失败，请重试'
  const UPLOAD_FAIL_TOAST = '图片上传失败，请稍后再试'

  const setAiBubble = (text: string) => {
    host._setMessages(host._hubWorkingMessages().map((m) =>
      m.msgKey === aiMsgKey
        ? { ...m, content: text, showImageSseLoading: false }
        : m,
    ) as ChatMessage[])
  }

  const dropEmptyAiBubble = () => {
    host._setMessages(host._hubWorkingMessages().filter((m) => m.msgKey !== aiMsgKey) as ChatMessage[])
  }

  const patchAiImageUi = (patch: Partial<ChatMessage>) => {
    host._setMessages(host._hubWorkingMessages().map((m) =>
      m.msgKey === aiMsgKey ? { ...m, ...patch } : m,
    ) as ChatMessage[])
  }

  try {
    const sessionId = await host.ensureGenieSessionId()
    if (host._manualStopSending) return
    if (!sessionId) {
      wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
      markUserImageFailed()
      dropEmptyAiBubble()
      return
    }

    const cachedRemoteUrl =
      opt?.retryUserMsgKey
      && userMsg.remoteImageUrl
      && /^https?:\/\//i.test(userMsg.remoteImageUrl)
        ? userMsg.remoteImageUrl
        : (/^https?:\/\//i.test(fileToUpload) && !/^http:\/\/tmp\//i.test(fileToUpload) && !/^https?:\/\/usr\//i.test(fileToUpload)
          ? fileToUpload
          : '')
    let remoteImageUrl = cachedRemoteUrl
    let uploadedAssetId = userMsg.mediaAssetId
    if (!remoteImageUrl) {
      let uploadRes: ApiResponse<ChatImageUploadRespVO>
      try {
        uploadRes = await ChatApi.uploadImage({ filePath: fileToUpload, sessionId })
      } catch (uploadErr) {
        console.error('[chat-detail] uploadImage 异常（多为 HTTP 非 2xx 或 HTML 响应）', uploadErr)
        const hint =
          uploadErr instanceof Error && /未登录/.test(uploadErr.message)
            ? uploadErr.message
            : UPLOAD_FAIL_TOAST
        wx.showToast({ title: hint, icon: 'none' })
        markUserImageFailed()
        dropEmptyAiBubble()
        return
      }

      remoteImageUrl = pickUploadedImageUrl(uploadRes.data)
      uploadedAssetId = uploadRes.data?.fileId || uploadedAssetId
      if (host._manualStopSending) return
      console.log('[chat-detail] uploadImage 响应摘要', {
        code: uploadRes.code,
        msg: uploadRes.msg,
        hasData: !!uploadRes.data,
        remoteImageUrlLength: remoteImageUrl.length,
        remoteImageUrlPreview: remoteImageUrl ? `${remoteImageUrl.slice(0, 120)}${remoteImageUrl.length > 120 ? '…' : ''}` : '(empty)',
      })
      if (uploadRes.code !== 0 || !remoteImageUrl) {
        wx.showToast({ title: UPLOAD_FAIL_TOAST, icon: 'none' })
        markUserImageFailed()
        setAiBubble(GENERIC_BUBBLE)
        return
      }
    }

    const sendPayload: ChatAgentMessageSendReqVO = {
      sessionId,
      messageType: 'image',
      content: queryText,
      mediaAssetId: uploadedAssetId,
      imageUrl: remoteImageUrl,
      idempotencyKey: `client_img_${userKey}`,
    }
    const hasLocalPreview =
      !/^https?:\/\//i.test(fileToUpload)
      || /^http:\/\/tmp\//i.test(fileToUpload)
      || /^https?:\/\/usr\//i.test(fileToUpload)
    uploadedPhotoUrl = hasLocalPreview ? fileToUpload : remoteImageUrl
    const postUploadNowMs = Date.now()
    host._setMessages(host._hubWorkingMessages().map((message) => {
      if (message.msgKey === userKey) {
        return {
          ...message,
          imageUrl: uploadedPhotoUrl,
          remoteImageUrl,
          mediaAssetId: uploadedAssetId,
          imageProcess: 'recognizing' as const,
          sentAtMs: postUploadNowMs,
        }
      }
      if (message.msgKey === aiMsgKey) {
        return {
          ...message,
          sentAtMs: postUploadNowMs + 1,
        }
      }
      return message
    }))
    assertSafeImageSendPayload(sendPayload, hasLocalPreview ? fileToUpload : '')
    logSendMessageStreamPayload(sendPayload, '图片多模态')

    patchAiImageUi({
      content: IMAGE_SSE_BRIDGE,
      showImageSseLoading: true,
    })
    host.setData({
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: true,
    })

    const delay = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

    for (let attempt = 1; attempt <= MAX_IMAGE_SSE_ATTEMPTS; attempt++) {
      let receivedChunk = false
      let sseFirstData = true
      try {
        await ChatApi.sendMessageStream(sendPayload, {
          onCard: (raw) => {
            const card = mapServerFunctionCard(raw)
            if (card) {
              receivedChunk = true
              host._setMessages(host._hubWorkingMessages().map((message) => (message.msgKey === userKey
                ? {
                    ...message,
                    photoTaskId: card.taskId || message.photoTaskId,
                    photoDecisionId: card.cardKind === 'decision' ? card.cardId : message.photoDecisionId,
                  }
                : message)))
            }
            host._applyServerFunctionCard(raw)
          },
          onFirstChunk: () => {
            host.setData({
              geniePreparingRequest: false,
              genieAwaitingFirstVisibleToken: true,
            })
          },
          onData: (chunk: string) => {
            receivedChunk = true
            if (sseFirstData) {
              sseFirstData = false
              host.setData({
                geniePreparingRequest: false,
                genieAwaitingFirstVisibleToken: false,
              })
              clearUserImageAfterSse()
              patchAiImageUi({ showImageSseLoading: false })
            }
            stream.feed(chunk)
          },
          onTask: (task) => {
            host._activeSseTask = task
          },
          onDone: () => {
            stream.flush()
            clearUserImageAfterSse()
            if (sseFirstData && receivedChunk) {
              host._setMessages(host._hubWorkingMessages().filter((message) => message.msgKey !== aiMsgKey))
            } else {
              const jumped = withQuickJumpOnAiMessage(host._hubWorkingMessages(), aiMsgKey, queryText)
              if (jumped) host._setMessages(jumped)
            }
            writeGenieMessagesCache(host._hubWorkingMessages())
            if (typeof host.refreshPreparation === 'function') {
              host.refreshPreparation()
            }
          },
          onError: (err) => {
            if (host._manualStopSending) return
            console.error('[chat-detail] 图片消息 SSE onError', err)
          },
        })
        break
      } catch (sendErr) {
        console.error('[chat-detail] sendMessageStream 异常', sendErr, 'attempt', attempt)
        if (receivedChunk) {
          clearUserImageAfterSse()
          if (sseFirstData) {
            host._setMessages(host._hubWorkingMessages().filter((message) => message.msgKey !== aiMsgKey))
          }
          host._requestGenerationProgressSync()
          break
        }
        const canRetry = attempt < MAX_IMAGE_SSE_ATTEMPTS && !receivedChunk
        if (canRetry) {
          stream.reset()
          patchAiImageUi({
            content: IMAGE_SSE_BRIDGE,
            showImageSseLoading: true,
          })
          wx.showToast({
            title: '连接不稳定，正在自动重试…',
            icon: 'none',
            duration: 2000,
          })
          await delay(1800)
          continue
        }
        wx.showToast({
          title: '分析中断，请检查网络或稍后重试',
          icon: 'none',
        })
        markUserImageFailed()
        setAiBubble(GENERIC_BUBBLE)
        return
      }
    }
  } catch (e) {
    if (host._manualStopSending) return
    console.error('[chat-detail] applySkinAnalysisFromImage', e)
    markUserImageFailed()
    stream.destroy()
    wx.showToast({ title: '发送失败，请稍后重试', icon: 'none' })
    setAiBubble(GENERIC_BUBBLE)
  } finally {
    host._activeSseTask = null
    host._activeAiStream = null
    host._manualStopSending = false
    host._setMessages(host._hubWorkingMessages(), {
      genieSending: false,
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: host.computeInputCanSend(host.data.inputValue),
    }, () => {
      host._flushRealtimeMessageSync()
    })
    writeGenieMessagesCache(host._hubWorkingMessages())
  }
}
