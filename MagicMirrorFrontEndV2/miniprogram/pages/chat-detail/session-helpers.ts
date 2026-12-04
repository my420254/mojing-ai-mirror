import { USE_LOCAL_PRIVATE_MODE } from '../../config/api'
import { compressImageToTarget } from '../../utils/image-compress'
import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import {
  CHAT_DETAIL_DEVICE_IMAGE,
  CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON,
  CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON,
  CHAT_DETAIL_REPORT_IMAGE,
} from '../../constants/ui-assets'
import {
  type ChatAgentMessageSendReqVO,
  type ChatImageUploadRespVO,
  type ChatMessageVO,
} from '../../api/chat'
import {
  splitChatHistoryAiToBubbleTexts,
  stripMojingAiProtocolForDisplay,
} from '../../utils/ai-protocol-stream'
import { type DeepReportProgressRespVO } from '../../api/deep-report'
import { type SkinDiaryProgressRespVO, type SkinDiaryRespVO } from '../../api/skin-diary'
import { type MojingTask } from '../../api/task'
import { getStoredUserDisplayName, getStoredUserId, substituteUserPlaceholders } from '../../utils/user-info'
import { isHardwarePresentationMessage } from '../../utils/hardware-dialogue-segments'
import {
  readHubDismissedInfoKeys,
} from '../../utils/hub-entry-state'
import {
  hubProcessMessageKey,
  hubResultMessageKey,
  isCompletedDecisionCard,
  isDismissedHubInfoMessage,
  isFinishedHubProcessCard,
  mapServerFunctionCard,
  type HubFunctionCardView,
} from '../../utils/hub-function-card'
import {
  buildCompletedProgressViewKeys,
  hasViewedCompletedProgress,
} from '../../utils/generation-progress-viewed'
import {
  getGenerationProgressCardPresentation,
  skincareCabinetCompletedPromptRemainingMs,
} from '../../utils/generation-progress-card'
import { externalTaskProgressCeiling, externalTaskProgressTarget } from '../../utils/external-task-progress'

export function accountStorageKey(base: string): string {
  const userId = getStoredUserId()
  return userId ? `${base}:${userId}` : `${base}:anonymous`
}

/** 与 index.scss .chat-page__nav 区域一致，用于从屏幕高度扣减 */
const GENIE_MESSAGES_CACHE_KEY = 'mojing-genie-messages-cache'
const FIRST_TOKEN_CONTEXT_PREFIX = '【已发送给用户的第一气泡，可以延续这条消息继续输出】'

export const CHAT_DETAIL_NAV_BAR_PX = 60
/** 有待传图时 .input-bar 上白边 12，与 wxml 仅此时非 input-bar--tight 一致 */
export const INPUT_BAR_TOP_PAD_WITH_PENDING_PX = 12
/** 无待传图：上沿不留白，与 .input-bar--tight 一致 */
export const INPUT_BAR_TOP_PAD_TIGHT_PX = 0
/** 单行「问问魔镜精灵」+ +/发送 行高（.input-card--single-row / .input-card__row） */
export const INPUT_ROW_PX = 48
/** 魔镜精灵：输入框上方双生成进度胶囊（Figma 253:5029）高度 + 与输入框间距 */
export const GENIE_GENERATION_PROGRESS_STRIP_PX = 41
/** 中枢对话区功能卡在输入条上方占用的高度（与卡片内容大致对齐） */
export const HUB_FUNCTION_CARD_UNIT_PX = 100
/** 魔镜有待传图：.input-card__pending 区块高度，与 index.scss 一致 */
export const PENDING_BLOCK_PX = 80
export const PENDING_PREVIEW_GAP_PX = 0
/** 列表与输入条之间不再人为减高度；此前 10px 会在底栏上方露出一条页面白底 */
export const MSG_LIST_STRIP_FUDGE_PX = 0

/** 底栏主体 66px（原稿 56px 上拉 10px）；输入框停在导航主体上方，外层再留稿面间距。 */
export const HUB_TAB_BAR_VISUAL_PX = 66
/** Figma 36:1201 → 36:1208：输入框底到 Tab 顶约 3px。 */
export const HUB_INPUT_GAP_ABOVE_TABS_PX = 3
// Figma 36:1192：建议词 29px + 到输入框的 7px 间距。
export const HUB_SUGGESTION_ROW_PX = 36
export const HUB_PREAMBLE_PX = 78
export const HUB_HARDWARE_HANDOFF_PX = 82
export const HUB_RETRY_ROW_PX = 40
export const HUB_SKELETON_ROW_PX = 28

export function computeHubChromePx(data: {
  fromHub?: boolean
  isHubTab?: boolean
  hubPreamble?: unknown
  hubPreviousRound?: unknown
  hubHardwareHandoff?: unknown
  hubViewingHistory?: boolean
  hubBootstrapFailed?: boolean
  hubBootstrapLoading?: boolean
  hubSuggestions?: string[]
  hubBottomInsetPx?: number
}): number {
  if (!data.fromHub) return 0
  // custom-tab-bar 在不同基础库/设备上可能覆盖页面，也可能带额外安全区。
  // 使用实测的底栏占位，保证消息列表与 fixed 输入栏采用同一几何基准。
  let extra = Math.max(0, Number(data.hubBottomInsetPx) || HUB_TAB_BAR_VISUAL_PX)
  if (data.hubSuggestions && data.hubSuggestions.length) extra += HUB_SUGGESTION_ROW_PX
  if (data.hubViewingHistory) return extra
  if (data.hubHardwareHandoff) extra += HUB_HARDWARE_HANDOFF_PX
  if (data.hubPreviousRound) extra += HUB_HARDWARE_HANDOFF_PX
  if (!data.hubHardwareHandoff && data.hubPreamble) extra += HUB_PREAMBLE_PX
  else if (data.hubBootstrapFailed) extra += HUB_RETRY_ROW_PX
  else if (data.hubBootstrapLoading) extra += HUB_SKELETON_ROW_PX
  return extra
}

export function hubBottomInsetForPage(fromHub?: boolean, isHubTab?: boolean): number {
  if (!fromHub) return 0
  // 首帧先按 66px 导航主体避让。Tab 根页渲染后会用真实高度
  // （含设备安全区）覆盖该值，避免固定猜高度在不同设备上漂移。
  void isHubTab
  return HUB_TAB_BAR_VISUAL_PX
}

export function hubInputBottomPadPx(
  fromHub: boolean | undefined,
  safeAreaBottom: number,
  keyboardBottom = 0,
): number {
  if (keyboardBottom > 0) return 12
  if (fromHub) return HUB_INPUT_GAP_ABOVE_TABS_PX
  return Math.max(safeAreaBottom, 8)
}

/**
 * 根据底栏占用反推消息列表高度（有待传图：上 12 + 预览块 + 输入行 + safe；无上白边时 top pad=0）。
 * 列表与底栏衔接处不再预留 MSG_LIST_STRIP_FUDGE（避免露白）。
 */
export function computeMsgListHeights(
  win: WechatMiniprogram.SystemInfo,
  safeAreaBottom: number,
  hasPendingPhoto: boolean,
  pageType: string,
  hasGenerationProgress: boolean,
  hubChromePx = 0,
  hubFunctionCardCount = 0,
): { msgListHeightPx: number; msgListBaseHeightPx: number } {
  const { statusBarHeight, screenHeight, windowHeight } = win
  const safeB = Math.max(safeAreaBottom, 8)
  const cardInnerPx =
    pageType === 'genie' && hasPendingPhoto
      ? PENDING_BLOCK_PX + PENDING_PREVIEW_GAP_PX + INPUT_ROW_PX
      : INPUT_ROW_PX
  const inputBarTopPadPx =
    pageType === 'genie' && hasPendingPhoto
      ? INPUT_BAR_TOP_PAD_WITH_PENDING_PX
      : INPUT_BAR_TOP_PAD_TIGHT_PX
  const generationProgressPx =
    pageType === 'genie' && hasGenerationProgress ? GENIE_GENERATION_PROGRESS_STRIP_PX : 0
  const hubCardsPx =
    pageType === 'genie' && hubFunctionCardCount > 0
      ? hubFunctionCardCount * HUB_FUNCTION_CARD_UNIT_PX
      : 0
  const inputStripPx =
    inputBarTopPadPx + generationProgressPx + hubCardsPx + cardInnerPx + safeB + MSG_LIST_STRIP_FUDGE_PX
  // windowHeight 是小程序页面真正可布局的 viewport 高度；screenHeight
  // 包含系统底部区域，在 fixed 输入栏 + 自定义 Tab 场景会把列表算高，
  // 导致滚到底部时最后一条消息被输入栏盖住。
  const screenH = windowHeight || screenHeight || 667
  const statusH = statusBarHeight || 0
  const msgListHeightPx = Math.max(
    120,
    Math.floor(screenH - statusH - CHAT_DETAIL_NAV_BAR_PX - inputStripPx - hubChromePx),
  )
  return { msgListHeightPx, msgListBaseHeightPx: msgListHeightPx }
}

/** 魔镜发图 upload 目标上限，超出则继续降 `wx.compressImage` 的 quality */
/** 聊天图片上传优先压缩至 500KB 以内 */
export async function compressImageForChatUpload(src: string): Promise<string> {
  return compressImageToTarget(src)
}

/** 从上传接口 JSON 取出远端图片地址（禁止把本地路径写入 send） */
export function pickUploadedImageUrl(data: ChatImageUploadRespVO | undefined): string {
  if (!data) return ''
  const fromUrl = String(data.imageUrl || '').trim()
  if (fromUrl) return fromUrl
  const fid = String(data.fileId || '').trim()
  if (fid) {
    console.error(
      '[chat-detail] upload 响应仅有 fileId，缺少可请求的 http(s) imageUrl，请在后端返回直链或在前端配置 fileId→URL 规则',
      fid,
    )
  }
  return ''
}

export const MAX_REASONABLE_URL_LEN = 8192
export const MAX_REASONABLE_TEXT_LEN = 32000

/** 确保 send 里不会出现 wxfile / base64 / 本地路径，避免 HTTP/2 大包或网关错误 */
export function assertSafeImageSendPayload(
  payload: Pick<ChatAgentMessageSendReqVO, 'content' | 'imageUrl'>,
  localTempPath: string,
): void {
  if (USE_LOCAL_PRIVATE_MODE) {
    return
  }
  const imageUrl = String(payload.imageUrl || '').trim()
  const content = payload.content != null ? String(payload.content) : ''

  if (!imageUrl) {
    throw new Error('imageUrl 为空，请检查 upload 响应中的 imageUrl')
  }
  if (imageUrl.length > MAX_REASONABLE_URL_LEN) {
    throw new Error(`imageUrl 过长（${imageUrl.length}），疑似 Base64，应为短链接`)
  }
  if (imageUrl === localTempPath || /wxfile:\/\//i.test(imageUrl) || /^file:\/\//i.test(imageUrl)) {
    throw new Error('imageUrl 不能使用本地临时路径')
  }
  if (/^data:/i.test(imageUrl)) {
    throw new Error('imageUrl 不能为 data: Base64')
  }
  if (content.length > MAX_REASONABLE_TEXT_LEN) {
    throw new Error('content 过长，疑似误塞入图片数据')
  }
  if (/^data:/i.test(content) || /wxfile:\/\//i.test(content)) {
    throw new Error('content 不能包含本地路径或 data: 数据')
  }
}

export function logSendMessageStreamPayload(payload: ChatAgentMessageSendReqVO, label: string) {
  const clip = (s: string | undefined, max: number) => {
    if (s == null) return '(undefined)'
    if (s.length <= max) return s
    return `${s.slice(0, max)}…[len=${s.length}]`
  }
  const imageUrl = payload.imageUrl || ''
  const content = payload.content ?? ''
  console.log(`[chat-detail] ${label} sendMessageStream 最终 payload（字段摘要）:`, {
    sessionId: payload.sessionId,
    messageType: payload.messageType,
    content: clip(content, 200),
    contentLength: content.length,
    imageUrl: clip(imageUrl, 240),
    imageUrlLength: imageUrl.length,
    analysisId: payload.analysisId,
    cardId: payload.cardId,
    optionId: payload.optionId,
    idempotencyKey: payload.idempotencyKey,
  })
  console.log(
    `[chat-detail] ${label} sendMessageStream 最终 payload JSON:`,
    JSON.stringify(payload),
  )
}

/** 首条 Bot 文案中的 {username}/{nickname} 等与本地昵称对齐（无昵称时用「你」） */
export function applyFirstAiWelcomeNickname(messages: ChatMessage[]): ChatMessage[] {
  const idx = messages.findIndex((m) => m.role === 'ai')
  if (idx < 0) return messages
  const m = messages[idx]
  const raw = String(m.content || '')
  const next = substituteUserPlaceholders(raw, getStoredUserDisplayName())
  if (next === raw) return messages
  const copy = messages.slice()
  copy[idx] = { ...m, content: next }
  return copy
}

export function extractMediaAssetIdFromUrl(url?: string): string {
  const value = String(url || '').trim()
  if (!value) return ''
  const match = value.match(/\/media\/assets\/([^/?#]+)/i)
  return match ? match[1] : ''
}

export function isOptimisticPhotoMatch(row: ChatMessage, vo: ChatMessageVO): boolean {
  const voUrl = String(vo.imageUrl || '').trim()
  if (!voUrl) return false
  if (row.imageUrl === voUrl) return true
  if (row.remoteImageUrl && row.remoteImageUrl === voUrl) return true
  const rowAssetId = String(row.mediaAssetId || '').trim() || extractMediaAssetIdFromUrl(row.remoteImageUrl || row.imageUrl)
  const voAssetId = extractMediaAssetIdFromUrl(voUrl)
  return Boolean(rowAssetId && voAssetId && rowAssetId === voAssetId)
}

export function resolveHistoryRowTimes(rows: ChatMessageVO[]): number[] {
  const times = (rows || []).map((row) => parseSendTimeMs(row.sendTime))
  let cursor = 0
  while (cursor < times.length) {
    if (times[cursor] > 0) {
      cursor += 1
      continue
    }

    const start = cursor
    while (cursor < times.length && times[cursor] <= 0) cursor += 1
    const end = cursor
    const previous = start > 0 ? times[start - 1] : 0
    const next = end < times.length ? times[end] : 0
    const count = end - start

    for (let i = 0; i < count; i += 1) {
      if (previous > 0 && next > previous) {
        // 在相邻的真实时间之间均匀补齐，保持历史接口返回的顺序。
        times[start + i] = previous + Math.floor(((next - previous) * (i + 1)) / (count + 1))
      } else if (previous > 0) {
        // 缺失时间发生在历史末尾：接在上一条真实消息之后。
        times[start + i] = previous + i + 1
      } else if (next > 0) {
        // 缺失时间发生在历史开头：放在下一条真实消息之前。
        times[start + i] = next - (count - i)
      }
      // 整批历史都没有时间时保持 0；后续不会再伪造当前时间。
    }
  }
  return times
}

export function mapHistoryVosToMessages(rows: ChatMessageVO[]): ChatMessage[] {
  const out: ChatMessage[] = []
  const rowTimes = resolveHistoryRowTimes(rows)
  let lastUserText = ''
  ;(rows || []).forEach((m, i) => {
    const isUser = m.senderType === 'user'
    const sentAtMs = rowTimes[i] || 0
    if (isUser) {
      const userText = String(m.content || '').trim()
      if (userText && userText !== '[图片]' && userText !== '[语音]') lastUserText = userText
    }
    let content = (m.content || '').trim()
    // 历史遗留：first-token 内部控制标记不应展示给用户
    if (!isUser && content.startsWith(FIRST_TOKEN_CONTEXT_PREFIX)) {
      content = content.slice(FIRST_TOKEN_CONTEXT_PREFIX.length).trimStart()
    }
    if (!content && m.voiceText) content = m.voiceText
    if (!content && (m.imageUrl || m.messageType === 'image')) content = '[图片]'
    if (!content && m.voiceUrl) content = '[语音]'

    const serverCard = mapServerFunctionCard(m.card)
    if (serverCard) {
      const hideCompletedDecision = isCompletedDecisionCard(serverCard)
      const hideFinishedProcess = isFinishedHubProcessCard(serverCard)
      const hideDismissedInfo = isDismissedHubInfoMessage({
        role: 'hub_card',
        msgKey: hubProcessMessageKey(serverCard),
        hubFunctionCard: serverCard,
      }, readHubDismissedInfoKeys())
      if (!hideCompletedDecision && !hideFinishedProcess && !hideDismissedInfo) {
        const isResult = serverCard.cardKind === 'result'
        const cardTime = isResult ? (serverCard.occurredAtMs || sentAtMs) : sentAtMs
        const timedCard = cardTime > 0 ? { ...serverCard, occurredAtMs: cardTime } : serverCard
        out.push({
          role: isResult ? 'hub_result' : 'hub_card',
          msgKey: isResult ? hubResultMessageKey(serverCard) : hubProcessMessageKey(serverCard),
          sentAtMs: cardTime,
          content: serverCard.body,
          hubFunctionCard: isResult ? undefined : timedCard,
          hubResultCard: isResult ? timedCard : undefined,
          hubResultCollapsed: false,
        })
        const normalizedContent = content.replace(/\s+/g, ' ').trim()
        const normalizedBody = String(serverCard.body || '').replace(/\s+/g, ' ').trim()
        if (
          isUser
          || !content
          || content === '[图片]'
          || content === '[语音]'
          || (normalizedBody && normalizedContent === normalizedBody)
        ) return
      } else if (isUser || !content || content === '[图片]' || content === '[语音]') {
        return
      }
    }

    // Agent lifecycle / tool events may legitimately have no display text.
    // Do not turn those records into a blank AI bubble just to preserve a
    // historical row; a visible reply must contain text, media, or a card.
    if (!isUser && !content) return

    const base: ChatMessage = {
      role: isUser ? 'user' : 'ai',
      msgKey: m.messageId || `hist-${i}`,
      showThinking: false,
      thinkingOpen: false,
      sentAtMs,
      hardwareTurnId: m.turnId,
      hardwareSegmentId: m.segmentId,
    }

    if (isUser && (m.imageUrl || m.messageType === 'image')) {
      out.push({
        ...base,
        msgType: 'image',
        imageUrl: m.imageUrl || '',
        content: content || '',
      })
      return
    }

    if (!isUser && content) {
      const parts = splitChatHistoryAiToBubbleTexts(m.content || '', m.messageType)
      const idBase = String(m.messageId || `hist-${i}`)
      if (!parts.length) {
        return
      }
      const visibleParts = parts.map((part) => part.trim()).filter(Boolean)
      if (!visibleParts.length) return
      visibleParts.forEach((part, j) => {
        const quickJump = quickJumpForGenieReply(lastUserText, part)
        out.push({
          ...base,
          msgType: 'text',
          msgKey: visibleParts.length > 1 ? `${idBase}~${j}` : idBase,
          content: part,
          ...(quickJump ? { quickJump } : {}),
        })
      })
      return
    }

    out.push({
      ...base,
      msgType: 'text',
      content: content || ' ',
    })
  })
  return out
}

/** 仅魔镜：用户条发送失败（Figma 1613:3324 点击重试） */
export type UserMessageSendStatus = 'failed'

export interface ChatMessage {
  hardwareTurnId?: string
  hardwareSegmentId?: string
  hardwareSegment?: { segmentId: string; title: string; preview: string; timeLabel: string; roundLabel: string; expanded: boolean; loading: boolean; more: boolean }
  photoTaskId?: string
  photoDecisionId?: string
  photoLabel?: string
  photoCompact?: boolean
  role: 'ai' | 'user' | 'analysis' | 'time' | 'hub_turn' | 'hub_card' | 'hub_result'
  /** 列表项稳定 key */
  msgKey?: string
  /** 用户消息类型：图片 / 文本（用于 WXML 分支） */
  msgType?: 'text' | 'image'
  /** 换题开场：点击滚动到的上一轮消息 */
  scrollTargetMsgKey?: string
  content?: string
  /** 回复仍缺自拍或入柜时，气泡下的直达按钮 */
  quickJump?: GenieQuickJump
  /** 用户发送的图片（本地临时路径或远端持久化链接） */
  imageUrl?: string
  /** 图片上传后获得的持久化远端地址（用于写入持久化缓存与重发复用） */
  remoteImageUrl?: string
  /** 图片上传后获得的资产 ID（用于重发免二次上传） */
  mediaAssetId?: string
  /** 魔镜 type=genie：用户气泡发送中 / 失败，用于 发送中/点击重试 UI */
  sendStatus?: UserMessageSendStatus
  /** 3.13 发图四态：识别中遮罩；失败与 sendStatus 同时出现 */
  imageProcess?: 'uploading' | 'sent' | 'recognizing' | 'failed'
  /** 对话区结果卡（可回访，不钉在输入条） */
  hubResultCard?: HubFunctionCardView
  /** 对话区过程卡（固定在消息流中，随任务进度原位更新） */
  hubFunctionCard?: HubFunctionCardView
  /** 决策确认：随用户消息重试时回传给 send */
  decisionCardId?: string
  decisionOptionId?: string
  decisionIdempotencyKey?: string
  /** 新主题开始后，上一张结果卡折叠为可回访摘要 */
  hubResultCollapsed?: boolean
  /** hub_turn 的视觉变体；默认是镜端会话摘要 */
  hubSummaryVariant?: 'conversation' | 'function-result'
  /** 分析卡片内标题下的说明文案 */
  cardIntro?: string
  showThinking?: boolean
  thinkingOpen?: boolean
  /** 图片消息：upload 完成至 SSE 首包前，展示桥接文案 + 闪烁 loading */
  showImageSseLoading?: boolean
  /** SSE 流中正处于 <think> 块内，显示思考中动画 */
  thinkingActive?: boolean
  /** genieSending 开始到首包内容到达前，展示"魔镜正在思考"气泡 */
  showThinkingBubble?: boolean
  results?: Array<{ label: string; value: string; color: string }>
  advice?: string
  /** 消息时间（ms）用于插入时间分隔；role=time 时可为空 */
  sentAtMs?: number
  /** role=time 时显示的分隔文案 */
  timeLabel?: string
  /** 魔镜流式：占位/思考块内展示「魔镜正在思考」灰气泡（Figma 1613:3964） */
  mirrorThinkingUi?: boolean
  /** 同一轮连续 AI 句只给首句带头像 */
  showAiAvatar?: boolean
}

export interface GenieMessagesCache {
  accountId: string
  savedAt: number
  messages: ChatMessage[]
}

/** 读取魔镜精灵页消息缓存：只要有缓存就先渲染（新旧都行），后台始终会刷新 */
export function readGenieMessagesCache(): GenieMessagesCache | null {
  try {
    const raw = wx.getStorageSync(accountStorageKey(GENIE_MESSAGES_CACHE_KEY))
    if (!raw || typeof raw !== 'object') return null
    const c = raw as GenieMessagesCache
    if (!Array.isArray(c.messages) || !c.messages.length) return null
    if (!USE_LOCAL_PRIVATE_MODE && c.accountId !== String(getStoredUserId() || '')) return null
    return { ...c, messages: c.messages.filter((item) => !isHardwarePresentationMessage(item)) }
  } catch {
    return null
  }
}

/** 写入魔镜精灵页消息缓存（含时间分隔，恢复时可直接渲染） */
export function writeGenieMessagesCache(messages: ChatMessage[]) {
  try {
    if (!Array.isArray(messages) || messages.length === 0) return
    const filtered = messages
      .filter((item) => !isHardwarePresentationMessage(item))
      .map((item) => (
        item.remoteImageUrl
          ? { ...item, imageUrl: item.remoteImageUrl }
          : item
      ))
    if (!filtered.length) return
    wx.setStorageSync(accountStorageKey(GENIE_MESSAGES_CACHE_KEY), {
      accountId: String(getStoredUserId() || '1'),
      savedAt: Date.now(),
      messages: filtered,
    })
  } catch (err) { console.debug('[session-helpers]', err) }
}

export type GenerationProgressKind = 'deep-report' | 'skin-diary' | 'skincare-cabinet'

export interface GenerationProgressCard {
  kind: GenerationProgressKind
  title: string
  label: string
  progress: number
  tone: 'deep' | 'diary' | 'cabinet'
  status?: string
  taskId?: string
  reportId?: string
  resultId?: string
  createdAt?: string
  updatedAt?: string
  interactive: boolean
}

export const GENERATION_DISPLAY_INITIAL_PROGRESS = 2
export const GENERATION_DISPLAY_CHASE_STEP = 3
export const GENERATION_DISPLAY_CHASE_INTERVAL_MS = 1200


export type GenerationProgressDisplayTarget = {
  storageKey: string
  target: number
}

export function isCompletedGenerationProgressCard(card?: GenerationProgressCard | null): boolean {
  if (!card) return false
  return card.status === 'completed'
}

export function isSkinAnalysisResultCard(card?: HubFunctionCardView): card is HubFunctionCardView {
  if (!card || card.cardKind !== 'result') return false
  if (card.sourceKind === 'skin-analysis') return true
  return /肤况|肤质|肌肤检测|图片分析|skin\s*analysis/i.test(card.title)
}

export function completedGenerationProgressViewKeys(card?: GenerationProgressCard | null): string[] {
  if (!card) return []
  if (!isCompletedGenerationProgressCard(card)) return []
  return buildCompletedProgressViewKeys(card.kind, {
    taskId: card.taskId,
    reportId: card.reportId,
    resultId: card.resultId,
  })
}

export function filterViewedCompletedProgressCards(cards: GenerationProgressCard[]): GenerationProgressCard[] {
  return cards.filter((card) => {
    const keys = completedGenerationProgressViewKeys(card)
    return !keys.length || !hasViewedCompletedProgress(keys)
  })
}

export function buildGenerationProgressCards(
  deepProgress?: DeepReportProgressRespVO | null,
  deepDisplayPercent?: number,
  skinProgress?: SkinDiaryProgressRespVO | null,
  skinDisplayPercent?: number,
  cabinetTask?: MojingTask | null,
): GenerationProgressCard[] {
  const cards: GenerationProgressCard[] = []
  const deepPercent = normalizePercent(
    deepDisplayPercent ?? generationTargetPercentForProgress('deep-report', deepProgress),
  )
  const deepFailed = isGenerationProgressFailed(deepProgress?.status)
  const shouldShowDeep =
    !!deepProgress &&
    !dismissedFailureProgress(deepProgress) &&
    Boolean(deepProgress.taskId || deepProgress.reportId || deepProgress.resultId)
  if (shouldShowDeep) {
    const presentation = getGenerationProgressCardPresentation('deep-report', deepProgress.title)
    const deepCompleted = deepProgress.status === 'completed'
    const deepDisplayProgress = deepCompleted ? 100 : Math.min(deepPercent, 99)
    cards.push({
      kind: 'deep-report',
      title: presentation.title,
      label: deepCompleted
        ? `${presentation.title} · 100%`
        : deepFailed
          ? `${presentation.title} · 生成失败`
          : `${presentation.title} · ${deepDisplayProgress}%`,
      progress: deepFailed ? 0 : deepDisplayProgress,
      tone: 'deep',
      status: deepProgress.status,
      taskId: deepProgress.taskId,
      reportId: deepProgress.reportId || deepProgress.resultId,
      resultId: deepProgress.resultId,
      createdAt: deepProgress.createdAt,
      updatedAt: deepProgress.updatedAt,
      interactive: presentation.interactive,
    })
  }
  const skinPercent = normalizePercent(
    skinDisplayPercent ?? generationTargetPercentForProgress('skin-diary', skinProgress),
  )
  const shouldShowSkin =
    !!skinProgress &&
    !dismissedFailureProgress(skinProgress) &&
    Boolean(skinProgress.taskId || skinProgress.resultId)
  if (shouldShowSkin) {
    const presentation = getGenerationProgressCardPresentation('skin-diary', skinProgress.title)
    const skinTitle = presentation.title
    const skinCompleted = skinProgress.status === 'completed'
    const skinFailed = skinProgress.status === 'failed'
    const skinDisplayProgress = skinCompleted ? 100 : Math.min(skinPercent, 99)
    cards.push({
      kind: 'skin-diary',
      title: skinTitle,
      label: skinCompleted
        ? `${skinTitle} · 100%`
        : skinFailed
          ? `${skinTitle} · 生成失败`
          : `${skinTitle} · ${skinDisplayProgress}%`,
      progress: skinDisplayProgress,
      tone: 'diary',
      status: skinProgress.status,
      taskId: skinProgress.taskId,
      resultId: skinProgress.resultId,
      createdAt: skinProgress.createdAt,
      updatedAt: skinProgress.updatedAt,
      interactive: presentation.interactive,
    })
  }
  const cabinetCompleted = cabinetTask?.status === 'completed'
  const shouldShowCabinet = Boolean(
    cabinetTask &&
    !dismissedFailureProgress(cabinetTask) &&
    (!cabinetCompleted || skincareCabinetCompletedPromptRemainingMs(cabinetTask.updatedAt) > 0),
  )
  if (cabinetTask && shouldShowCabinet) {
    const presentation = getGenerationProgressCardPresentation('skincare-cabinet', cabinetTask.title)
    const progress = externalTaskProgressTarget(
      'skincare-cabinet',
      cabinetTask.stage,
      cabinetTask.status,
    )
    const statusText = cabinetTask.status === 'completed'
      ? '识别完成'
      : cabinetTask.status === 'failed' || cabinetTask.status === 'cancelled'
        ? (cabinetTask.failureMessage || '识别失败')
        : (cabinetTask.message || cabinetTask.stageLabel || '正在识别')
    cards.push({
      kind: 'skincare-cabinet',
      title: presentation.title,
      label: `护肤品识别 · ${statusText}`,
      progress,
      tone: 'cabinet',
      status: cabinetTask.status,
      taskId: cabinetTask.taskId,
      createdAt: cabinetTask.createdAt,
      updatedAt: cabinetTask.updatedAt,
      interactive: presentation.interactive,
    })
  }
  return cards
}

export function buildCompletedSkinProgressFromLatest(
  latest?: SkinDiaryRespVO | null,
): SkinDiaryProgressRespVO | null {
  if (!latest || latest.isYesterday || latest.id === undefined || latest.id === null) {
    return null
  }
  return {
    taskType: 'skin_diary',
    status: 'completed',
    stageCode: 'completed',
    stageName: '生成完成',
    resultId: String(latest.id),
    title: '今日肌肤日记',
    statusLabel: '已完成',
    currentTitle: '生成完成',
    eta: '已完成',
    updatedAt: latest.analyzedAt,
  }
}

export function normalizePercent(raw: unknown): number {
  const value = typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
  return Math.max(0, Math.min(100, Math.round(value)))
}

export function isGenerationProgressCompleted(status?: string): boolean {
  return status === 'completed'
}

export function isGenerationProgressFailed(status?: string): boolean {
  return status === 'failed' || status === 'cancelled'
}

export function dismissedFailureProgress(card?: { cardDismissed?: boolean; status?: string } | null): boolean {
  return Boolean(card?.cardDismissed) && isGenerationProgressFailed(card?.status)
}

export function hasAuthoritativeProgressPercent(
  progress?: { progressPercent?: number; status?: string } | null,
): boolean {
  if (!progress || typeof progress.progressPercent !== 'number' || !Number.isFinite(progress.progressPercent)) {
    return false
  }
  if (isGenerationProgressCompleted(progress.status) || isGenerationProgressFailed(progress.status)) {
    return true
  }
  // HotGo 任务表默认写入 0。进行中的 0 不是真实进度，否则进度条会停住、假动画也不会启动。
  return progress.progressPercent > 0
}

export function generationTargetPercentForProgress(
  kind: GenerationProgressKind,
  progress?: DeepReportProgressRespVO | SkinDiaryProgressRespVO | null,
): number {
  if (!progress) return 0
  if (hasAuthoritativeProgressPercent(progress)) return normalizePercent(progress.progressPercent)
  return externalTaskProgressTarget(kind, progress.stageCode, progress.status)
}

export function isSkinDiaryGenerationIntent(text: string): boolean {
  const normalized = String(text || '').replace(/\s+/g, '')
  if (!normalized.includes('肌肤日记')) return false
  return /(生成|制作|创建|写一份|写个|做一份|做个|刷新|更新)/.test(normalized)
}

export function isDeepReportGenerationIntent(text: string): boolean {
  const normalized = String(text || '').replace(/\s+/g, '')
  if (!/(深度报告|深度研究)/.test(normalized)) return false
  return /(生成|制作|创建|提交|开始|做一份|做个)/.test(normalized)
}

/**
 * 日记任务也可能由多轮对话的最后一句触发：例如用户回答“直接沿用之前的吧”，
 * 随后 Agent 才在回复里确认“请求已提交”。这时不能只依赖用户输入判断，需从
 * Agent 的明确提交回执补一次任务投影刷新。
 */
export function isSkinDiaryProgressSubmission(text: string): boolean {
  const normalized = String(text || '').replace(/\s+/g, '')
  if (!normalized.includes('肌肤日记')) return false
  return /(请求(?:已经|已)?(?:提交|受理)|(?:已经|已|正在|开始)生成|生成完成后)/.test(normalized)
}

export function generationDisplayTargetPercent(target: number): number {
  return Math.max(GENERATION_DISPLAY_INITIAL_PROGRESS, Math.min(normalizePercent(target), 99))
}

export function generationAnimationCeiling(
  kind: GenerationProgressKind,
  stage: string | undefined,
  status: string | undefined,
  rawTarget: number,
  completed: boolean,
): number {
  if (completed) return 100
  if (kind === 'skin-diary') return externalTaskProgressCeiling(kind, stage, status)
  if (kind === 'deep-report') {
    return Math.max(
      generationDisplayTargetPercent(rawTarget),
      externalTaskProgressCeiling(kind, stage, status),
    )
  }
  return generationDisplayTargetPercent(rawTarget)
}

export function generationDisplayStartPercent(current: number, target: number): number {
  if (target >= 100) return 100
  const cap = generationDisplayTargetPercent(target)
  const existing = normalizePercent(current)
  if (existing > 0) return Math.min(Math.max(existing, GENERATION_DISPLAY_INITIAL_PROGRESS), 99)
  return Math.min(GENERATION_DISPLAY_INITIAL_PROGRESS, cap)
}

/** 魔镜精灵头像：包内 PNG（见 `constants/figma-assets`） */
export const FAIRY_AVATAR_SRC = FIGMA_FAIRY_AVATAR

/** 与首页对话列表 `pages/chat` 中 report / device 头像一致（包内资源） */
export const REPORT_IMAGE_SRC = CHAT_DETAIL_REPORT_IMAGE
export const DEVICE_IMAGE_SRC = CHAT_DETAIL_DEVICE_IMAGE
export const DEVICE_SHEET_SPARK_ICON = CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON
export const DEVICE_SHEET_GEAR_ICON = CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON

export interface DeviceSheetItem {
  id: string
  name: string
  connected: boolean
}

export interface ChatConfig {
  title: string
  subtitle: string
  placeholder: string
  messages: ChatMessage[]
}

export function parseSendTimeMs(raw: unknown): number {
  if (raw === undefined || raw === null || raw === '') return 0

  if (typeof raw === 'number') {
    if (!Number.isFinite(raw)) return 0
    return raw < 1e12 ? raw * 1000 : raw
  }

  if (Array.isArray(raw)) {
    const parts = raw.map((item) => Number(item))
    if (parts.length >= 3 && parts.slice(0, 3).every(Number.isFinite)) {
      const [year, month, day, hour = 0, minute = 0, second = 0, millisecond = 0] = parts
      const date = new Date(year, month - 1, day, hour, minute, second, millisecond)
      const ms = date.getTime()
      return Number.isFinite(ms) ? ms : 0
    }
    return 0
  }

  const value = String(raw).trim()
  if (!value) return 0

  // 兼容部分 JSON 序列化器把 LocalDateTime 变成 [年,月,日,时,分,秒]；
  // 经过 API 的字符串兜底后可能表现为 "年,月,日,时,分,秒"。
  const arrayLike = value.replace(/^\[|\]$/g, '').split(',').map((item) => Number(item.trim()))
  if (arrayLike.length >= 3 && arrayLike.slice(0, 3).every(Number.isFinite)) {
    const [year, month, day, hour = 0, minute = 0, second = 0, millisecond = 0] = arrayLike
    const date = new Date(year, month - 1, day, hour, minute, second, millisecond)
    const arrayMs = date.getTime()
    if (Number.isFinite(arrayMs)) return arrayMs
  }

  // 兼容后端偶发返回的 Unix 秒/毫秒数字字符串。
  if (/^\d+(?:\.\d+)?$/.test(value)) {
    const numeric = Number(value)
    if (Number.isFinite(numeric)) return numeric < 1e12 ? numeric * 1000 : numeric
  }

  // iOS / 小程序基础库对「YYYY-MM-DD HH:mm:ss」的解析不一致，统一成 ISO 形式。
  const normalized = value.replace(
    /^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}(?::\d{2}(?:\.\d{1,3})?)?)/,
    '$1T$2',
  )
  const ms = new Date(normalized).getTime()
  return Number.isFinite(ms) ? ms : 0
}

export function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n)
}

export function formatDividerTimeLabel(ts: number): string {
  const d = new Date(ts)
  const now = new Date()
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const todayStart = startOf(now)
  const targetStart = startOf(d)
  const diffDays = Math.floor((todayStart - targetStart) / (24 * 60 * 60 * 1000))
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  if (diffDays === 0) return `今天 ${hm}`
  if (diffDays === 1) return `昨天 ${hm}`
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`
}

export function minuteBucket(ms: number): number {
  return Math.floor(ms / 60000)
}

export function normalizeMessageTextForDedupe(value: unknown): string {
  return stripMojingAiProtocolForDisplay(String(value || ''))
    .replace(/\s+/g, '')
    .trim()
}

export function isTempUserMessageKey(key: string | undefined): boolean {
  return String(key || '').startsWith('txt-')
}

export function isTempAiMessageKey(key: string | undefined): boolean {
  const text = String(key || '')
  return text.startsWith('ai-') || text.startsWith('ai-proto-')
}

export function messageKeyBase(key: string | undefined): string {
  const text = String(key || '')
  const splitAt = text.indexOf('~')
  return splitAt === -1 ? text : text.slice(0, splitAt)
}

export function isVisibleAiStreamContent(value: unknown): boolean {
  const text = String(value || '').trim()
  return Boolean(text && text !== '…' && text !== '正在思考中...')
}

let localAiMsgSeq = 0

export function nextLocalAiMsgKey(): string {
  localAiMsgSeq += 1
  return `ai-${Date.now()}-${localAiMsgSeq}`
}

export function resetAiReplyPlaceholder(
  existing: ChatMessage | undefined,
  content: string,
  patch?: Partial<ChatMessage>,
): ChatMessage {
  return {
    ...(existing || {}),
    role: 'ai',
    msgKey: existing?.msgKey || nextLocalAiMsgKey(),
    content,
    showThinking: false,
    thinkingOpen: false,
    sentAtMs: Date.now(),
    ...patch,
  }
}

export function ensureAiMessageAfterUser(
  messages: ChatMessage[],
  userMsgKey: string | undefined,
  buildAiMessage: (existing?: ChatMessage) => ChatMessage,
): { messages: ChatMessage[]; aiMsgKey: string } {
  const userIndex = messages.findIndex((m) => m.role === 'user' && m.msgKey === userMsgKey)
  if (userIndex < 0) {
    return { messages, aiMsgKey: '' }
  }
  const next = [...messages]
  const maybeAi = next[userIndex + 1]
  if (maybeAi?.role === 'ai') {
    const patched = buildAiMessage(maybeAi)
    next[userIndex + 1] = patched
    return { messages: next, aiMsgKey: String(patched.msgKey || maybeAi.msgKey || '') }
  }
  const inserted = buildAiMessage()
  next.splice(userIndex + 1, 0, inserted)
  return { messages: next, aiMsgKey: String(inserted.msgKey || '') }
}

/** 流式展示用：仅在本轮仍「等待流式 / 回复」且占位为 … 时显示「魔镜正在思考」；失败态（genieSending 已为 false 或传入 false）不显示 */
export function enrichAiBubbleFlags(
  messages: ChatMessage[],
  opts?: { genieSending?: boolean; awaitingFirstVisibleToken?: boolean },
): ChatMessage[] {
  const g = opts?.genieSending ?? false
  const awaitingFirstVisibleToken = opts?.awaitingFirstVisibleToken ?? g
  let lastUserText = ''
  return messages.map((m, i) => {
    if (m.role === 'user') {
      lastUserText = String(m.content || '')
      return m
    }
    if (m.role !== 'ai') return m
    const mm = { ...m }
    const mirrorThinkingUi =
      !mm.showImageSseLoading &&
      (!!mm.thinkingActive ||
        mm.content === '正在思考中...' ||
        (mm.content === '…' && g && awaitingFirstVisibleToken))
    let prev = i - 1
    while (prev >= 0 && messages[prev].role === 'time') prev -= 1
    const showAiAvatar = prev < 0 || messages[prev].role !== 'ai'
    const quickJump =
      mm.quickJump ||
      (!g && !mm.hubFunctionCard && !mm.showThinkingBubble && !mirrorThinkingUi && !mm.showImageSseLoading
        ? quickJumpForGenieReply(lastUserText, String(mm.content || ''))
        : undefined)
    return { ...mm, mirrorThinkingUi, showAiAvatar, ...(quickJump ? { quickJump } : {}) }
  })
}

export function mapPatchUserByKey(
  messages: ChatMessage[],
  key: string,
  patch: (m: ChatMessage) => ChatMessage,
  opts?: { genieSending?: boolean },
): ChatMessage[] {
  return enrichAiBubbleFlags(
    messages.map((m) => (m.msgKey === key && m.role === 'user' ? patch(m) : m)) as ChatMessage[],
    { genieSending: opts?.genieSending ?? false },
  )
}

export function withTimeDividers(messages: ChatMessage[]): ChatMessage[] {
  const out: ChatMessage[] = []
  let prevBucket = -1
  messages.forEach((msg, idx) => {
    if (msg.role === 'time') return
    const ts = msg.sentAtMs || 0
    const curBucket = ts > 0 ? minuteBucket(ts) : prevBucket
    if (ts > 0 && (idx === 0 || curBucket !== prevBucket)) {
      out.push({
        role: 'time',
        msgKey: `time-${msg.msgKey || idx}-${ts || idx}`,
        timeLabel: formatDividerTimeLabel(ts),
      })
    }
    out.push(msg)
    if (ts > 0) prevBucket = curBucket
  })
  return out
}

/**
 * 去掉时间分隔，按消息时间升序排序（旧在上、新在下）。
 * App 会话与硬件会话共用一条真实时间线：新消息永远在底部。
 */
export function sortConversationByTime(messages: ChatMessage[]): ChatMessage[] {
  return messages
    .filter((m) => m.role !== 'time')
    .sort((a, b) => {
      const aTime = a.sentAtMs || 0
      const bTime = b.sentAtMs || 0
      // 无法解析时间的历史消息不能被当成 1970 年消息排到最前；
      // 保持它们在接口顺序中的相对位置，并放到有真实时间的消息之后。
      if (aTime <= 0 && bTime <= 0) return 0
      if (aTime <= 0) return 1
      if (bTime <= 0) return -1
      return aTime - bTime
    })
}

/** New hardware wakes use main:<device>:rtc:<room>; app messages do not. */
export function isRtcHardwareDialogueSessionId(value: unknown): boolean {
  return /^main:[^:]+(?::rtc:[^:]+)?$/.test(String(value || '').trim())
}

export type GenieQuickJump = {
  label: string
  action: 'navigate' | 'switchTab' | 'camera'
  url?: string
}

/** Jump chip shown when a genie turn still needs a photo or a cabinet entry. */
export function quickJumpForGenieReply(userText: string, replyText: string): GenieQuickJump | undefined {
  const reply = String(replyText || '')
  const combined = `${String(userText || '')} ${reply}`
  if (
    /(?:添加|录入|新增|加入).*(?:化妆品|护肤品|护肤柜)|没有待入柜|还没.*入柜|没有记录/.test(combined)
    && !/已经(?:正式|成功)?加入/.test(reply)
  ) {
    return {
      label: '去拍照 / 手动录入护肤品',
      action: 'navigate',
      url: '/pages/skincare-cabinet/product-entry/index?from=agent',
    }
  }
  if (/(?:补一张|先拍一张|上传.*自拍|拍.*自拍|先完成.*肌肤检测)/.test(reply)) {
    return {
      label: '去拍今日自拍测肤',
      action: 'camera',
    }
  }
  return undefined
}

/** Attach the jump chip to one live AI bubble. Returns undefined when no chip applies. */
export function withQuickJumpOnAiMessage(
  messages: ChatMessage[],
  aiMsgKey: string,
  userText: string,
): ChatMessage[] | undefined {
  const targetIdx = (messages || []).findIndex((m) => m.role === 'ai' && m.msgKey === aiMsgKey)
  if (targetIdx < 0) return undefined
  const quickJump = quickJumpForGenieReply(userText, String(messages[targetIdx].content || ''))
  if (!quickJump) return undefined
  const next = messages.slice()
  next[targetIdx] = { ...next[targetIdx], quickJump }
  return next
}
