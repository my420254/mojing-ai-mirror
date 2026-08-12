import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import { setNextPageTrigger, trackAction } from '../../utils/behavior-tracker'
import {
  CHAT_DETAIL_DEVICE_IMAGE,
  CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON,
  CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON,
  CHAT_DETAIL_REPORT_IMAGE,
} from '../../constants/ui-assets'
import {
  ChatApi,
  type ApiResponse,
  type ChatAgentMessageSendReqVO,
  type ChatImageUploadRespVO,
  type ChatMessageVO,
} from '../../api/chat'
import { SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY } from '../../api/skincare-cabinet'
import {
  createAiProtocolStream,
  splitChatHistoryAiToBubbleTexts,
  stripMojingAiProtocolForDisplay,
  type AiProtocolStreamHandle,
  type AiProtocolStreamMessage,
} from '../../utils/ai-protocol-stream'
import { mapDeepReportChatHistory } from '../../utils/deep-report-chat-presentation'
import DeviceApi from '../../api/device'
import DeepReportApi, { DeepReportChatApi, type DeepReportProgressRespVO } from '../../api/deep-report'
import SkinDiaryApi, {
  type SkinDiaryProgressRespVO,
  type SkinDiaryRespVO,
} from '../../api/skin-diary'
import TaskApi, { type MojingTask } from '../../api/task'
import { mapDeviceListToSheetItems } from '../../utils/device-display-names'
import { setGenieLastReadMessageId } from '../../utils/genie-read-state'
import { getStoredUserDisplayName, getStoredUserId, substituteUserPlaceholders } from '../../utils/user-info'
import { getAccessToken } from '../../utils/request'
import { bumpChatListActivityForConversationType } from '../../utils/chat-list-activity'
import { sseDiag } from '../../utils/sse-diagnostics'
import { wsManager } from '../../utils/ws-manager'
import {
  createDeferredMessageSync,
  type DeferredMessageSync,
} from '../../utils/deferred-message-sync'
import {
  createLatestRequestGuard,
  historyContainsPendingTurn,
  shouldApplyHardwareHistory,
} from '../../utils/hardware-dialogue-refresh'
import {
  createDeferredTaskSync,
  type DeferredTaskSync,
} from '../../utils/deferred-task-sync'
import {
  taskRealtimeManager,
  type TaskChangedEvent,
  type TaskSyncSignal,
} from '../../utils/task-realtime-manager'
import {
  GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
  GENERATION_PROGRESS_DISPLAY_SURFACE,
  getGenerationProgressDisplayStorageKey,
  readDeepReportDisplayProgress,
  saveDeepReportDisplayProgress,
} from '../../utils/generation-progress-display'
import {
  getGenerationProgressCardPresentation,
  resolveDeepReportDetailId,
  resolveSkinDiaryDetailIds,
  skincareCabinetCompletedPromptRemainingMs,
} from '../../utils/generation-progress-card'
import { externalTaskProgressTarget } from '../../utils/external-task-progress'

/** Agent first-token 内部控制标记：历史遗留数据可能带此前缀，展示前必须剥离 */
const FIRST_TOKEN_CONTEXT_PREFIX = '【已发送给用户的第一气泡，可以延续这条消息继续输出】'

/** 硬件对话流式增量事件（来自 Centrifuge messages.chunk） */
interface MessageChunkEvent {
  sessionId: string
  messageId?: string
  text: string
  userText?: string
  final: boolean
  persisted?: boolean
  ingressId?: string
  seq?: number
}

interface PendingHardwareTurn {
  sessionId: string
  messageId: string
  ingressId: string
  userText: string
  assistantText: string
  startedAt: number
  retryIndex: number
}

interface HardwareHistoryFetchResult {
  ok: boolean
  sessionFound: boolean
  sessionId: string
  messages: ChatMessage[]
  msgKeys: Set<string>
}
import {
  buildCompletedProgressViewKeys,
  hasViewedCompletedProgress,
  markCompletedProgressViewed,
} from '../../utils/generation-progress-viewed'
import { unlockSkinDiaryTabBar } from '../../utils/skin-diary-tab'

/** 与 pages/chat/index 一致，用于 /chat/history */
const MOJING_CHAT_SESSION_STORAGE_KEY = 'mojing-chat-active-session-id'

/** 魔镜精灵页消息缓存：进入页面先渲染缓存再后台刷新，避免每次都要等接口返回 */
const GENIE_MESSAGES_CACHE_KEY = 'mojing-genie-messages-cache'

function accountStorageKey(base: string): string {
  const userId = getStoredUserId()
  return userId ? `${base}:${userId}` : `${base}:anonymous`
}

/** 与 index.scss .chat-page__nav 区域一致，用于从屏幕高度扣减 */
const CHAT_DETAIL_NAV_BAR_PX = 60
/** 有待传图时 .input-bar 上白边 12，与 wxml 仅此时非 input-bar--tight 一致 */
const INPUT_BAR_TOP_PAD_WITH_PENDING_PX = 12
/** 无待传图：上沿不留白，与 .input-bar--tight 一致 */
const INPUT_BAR_TOP_PAD_TIGHT_PX = 0
/** 单行「问问魔镜精灵」+ +/发送 行高（.input-card--single-row / .input-card__row） */
const INPUT_ROW_PX = 48
/** 魔镜精灵：输入框上方双生成进度胶囊（Figma 253:5029）高度 + 与输入框间距 */
const GENIE_GENERATION_PROGRESS_STRIP_PX = 41
/** 魔镜有待传图：.input-card__pending 区块高度，与 index.scss 一致 */
const PENDING_BLOCK_PX = 80
const PENDING_PREVIEW_GAP_PX = 0
/** 列表与输入条之间不再人为减高度；此前 10px 会在底栏上方露出一条页面白底 */
const MSG_LIST_STRIP_FUDGE_PX = 0

/** 最新消息与输入区/键盘间距：用列表末尾占位 height 控制（非 .msg-list 底 padding 白条） */
const MSG_LIST_TAIL_GAP_BASE_PX = 14
const MSG_LIST_TAIL_GAP_KEYBOARD_EXTRA_PX = 22
/** messages.changed 丢失时的兜底等待；Agent 修复后 final 发出前已完成落库 */
const HARDWARE_HISTORY_RETRY_DELAYS_MS = [1000, 2000, 4000, 8000]
/** 魔镜精灵页合并展示的硬件消息条数上限，避免整段硬件历史淹没 App 对话、把临时气泡顶出屏幕 */
const MAX_HARDWARE_MESSAGES_MERGED = 20

function computeMsgListTailGapPx(keyboardBottomPx: number): number {
  const kb = keyboardBottomPx || 0
  return MSG_LIST_TAIL_GAP_BASE_PX + (kb > 0 ? MSG_LIST_TAIL_GAP_KEYBOARD_EXTRA_PX : 0)
}

/**
 * 根据底栏占用反推消息列表高度（有待传图：上 12 + 预览块 + 输入行 + safe；无上白边时 top pad=0）。
 * 列表与底栏衔接处不再预留 MSG_LIST_STRIP_FUDGE（避免露白）。
 */
function computeMsgListHeights(
  win: WechatMiniprogram.SystemInfo,
  safeAreaBottom: number,
  hasPendingPhoto: boolean,
  pageType: string,
  hasGenerationProgress: boolean,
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
  const inputStripPx =
    inputBarTopPadPx + generationProgressPx + cardInnerPx + safeB + MSG_LIST_STRIP_FUDGE_PX
  const screenH = screenHeight || windowHeight || 667
  const statusH = statusBarHeight || 0
  const msgListHeightPx = Math.max(
    120,
    Math.floor(screenH - statusH - CHAT_DETAIL_NAV_BAR_PX - inputStripPx),
  )
  return { msgListHeightPx, msgListBaseHeightPx: msgListHeightPx }
}

/** 过短视为误触，不进入上传 / STT */
const VOICE_MIN_DURATION_MS = 500

/**
 * 麦克风授权：已拒绝则弹窗引导 `wx.openSetting`；未请求过则 `wx.authorize`
 */
function ensureRecordPermission(): Promise<boolean> {
  return new Promise((resolve) => {
    wx.getSetting({
      success: (res) => {
        const st = res.authSetting['scope.record']
        if (st === true) {
          resolve(true)
          return
        }
        if (st === false) {
          wx.showModal({
            title: '需要麦克风权限',
            content: '你此前拒绝了麦克风授权。使用语音输入需在设置中开启麦克风。',
            confirmText: '去设置',
            cancelText: '取消',
            success: (m) => {
              if (!m.confirm) {
                resolve(false)
                return
              }
              wx.openSetting({
                success: (s) => resolve(s.authSetting['scope.record'] === true),
                fail: () => resolve(false),
              })
            },
          })
          return
        }
        wx.authorize({
          scope: 'scope.record',
          success: () => resolve(true),
          fail: () => {
            wx.showModal({
              title: '需要麦克风权限',
              content: '使用语音输入需要麦克风权限，请在设置中开启。',
              confirmText: '去设置',
              cancelText: '取消',
              success: (m) => {
                if (!m.confirm) {
                  resolve(false)
                  return
                }
                wx.openSetting({
                  success: (s) => resolve(s.authSetting['scope.record'] === true),
                  fail: () => resolve(false),
                })
              },
            })
          },
        })
      },
      fail: () => resolve(false),
    })
  })
}

/** 魔镜发图 upload 目标上限，超出则继续降 `wx.compressImage` 的 quality */
const MAX_CHAT_IMAGE_UPLOAD_BYTES = 500 * 1024
/** 优先 80，仍超限则逐级降质（仅对 JPG 等生效，见微信文档） */
const CHAT_IMAGE_COMPRESS_QUALITIES: readonly number[] = [80, 65, 50, 35]

function getLocalFileSizeBytes(filePath: string): Promise<number> {
  return new Promise((resolve) => {
    try {
      wx.getFileSystemManager().getFileInfo({
        filePath,
        success: (r) => resolve(typeof r.size === 'number' ? r.size : 0),
        fail: () => resolve(0),
      })
    } catch {
      resolve(0)
    }
  })
}

function compressImageOnce(src: string, quality: number): Promise<string> {
  return new Promise((resolve) => {
    wx.compressImage({
      src,
      quality,
      success: (res) => resolve(res.tempFilePath || src),
      fail: () => resolve(src),
    })
  })
}

/**
 * `chooseMedia` 已用 compressed 后，再用 `compressImage` 压到约 80 质量；
 * 若仍大于 500KB，按 CHAT_IMAGE_COMPRESS_QUALITIES 继续降质，尽量控制上传体积。
 */
async function compressImageForChatUpload(src: string): Promise<string> {
  let path = src
  for (let i = 0; i < CHAT_IMAGE_COMPRESS_QUALITIES.length; i++) {
    const q = CHAT_IMAGE_COMPRESS_QUALITIES[i]
    path = await compressImageOnce(path, q)
    const bytes = await getLocalFileSizeBytes(path)
    if (bytes === 0 || bytes <= MAX_CHAT_IMAGE_UPLOAD_BYTES) {
      break
    }
  }
  return path
}

/** 从上传接口 JSON 取出远端图片地址（禁止把本地路径写入 send） */
function pickUploadedImageUrl(data: ChatImageUploadRespVO | undefined): string {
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

const MAX_REASONABLE_URL_LEN = 8192
const MAX_REASONABLE_TEXT_LEN = 32000

/** 确保 send 里不会出现 wxfile / base64 / 本地路径，避免 HTTP/2 大包或网关错误 */
function assertSafeImageSendPayload(
  payload: Pick<ChatAgentMessageSendReqVO, 'content' | 'imageUrl'>,
  localTempPath: string,
): void {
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

function logSendMessageStreamPayload(payload: ChatAgentMessageSendReqVO, label: string) {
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
  })
  console.log(
    `[chat-detail] ${label} sendMessageStream 最终 payload JSON:`,
    JSON.stringify(payload),
  )
}

/** 首条 Bot 文案中的 {username}/{nickname} 等与本地昵称对齐（无昵称时用「你」） */
function applyFirstAiWelcomeNickname(messages: ChatMessage[]): ChatMessage[] {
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

function mapHistoryVosToMessages(rows: ChatMessageVO[]): ChatMessage[] {
  const out: ChatMessage[] = []
  ;(rows || []).forEach((m, i) => {
    const isUser = m.senderType === 'user'
    let content = (m.content || '').trim()
    // 历史遗留：first-token 内部控制标记不应展示给用户
    if (!isUser && content.startsWith(FIRST_TOKEN_CONTEXT_PREFIX)) {
      content = content.slice(FIRST_TOKEN_CONTEXT_PREFIX.length).trimStart()
    }
    if (!content && m.voiceText) content = m.voiceText
    if (!content && (m.imageUrl || m.messageType === 'image')) content = '[图片]'
    if (!content && m.voiceUrl) content = '[语音]'

    const base: ChatMessage = {
      role: isUser ? 'user' : 'ai',
      msgKey: m.messageId || `hist-${i}`,
      showThinking: false,
      thinkingOpen: false,
      sentAtMs: parseSendTimeMs(m.sendTime),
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
        out.push({ ...base, msgType: 'text', content: ' ' })
        return
      }
      parts.forEach((part, j) => {
        out.push({
          ...base,
          msgType: 'text',
          msgKey: parts.length > 1 ? `${idBase}~${j}` : idBase,
          content: part.trim() || ' ',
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
type UserMessageSendStatus = 'failed'

interface ChatMessage {
  role: 'ai' | 'user' | 'analysis' | 'time'
  /** 列表项稳定 key */
  msgKey?: string
  /** 用户消息类型：图片 / 文本（用于 WXML 分支） */
  msgType?: 'text' | 'image'
  content?: string
  /** 用户发送的图片（本地临时路径） */
  imageUrl?: string
  /** 魔镜 type=genie：用户气泡发送中 / 失败，用于 发送中/点击重试 UI */
  sendStatus?: UserMessageSendStatus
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
}

interface GenieMessagesCache {
  savedAt: number
  messages: ChatMessage[]
}

/** 读取魔镜精灵页消息缓存：只要有缓存就先渲染（新旧都行），后台始终会刷新 */
function readGenieMessagesCache(): GenieMessagesCache | null {
  try {
    const raw = wx.getStorageSync(accountStorageKey(GENIE_MESSAGES_CACHE_KEY))
    if (!raw || typeof raw !== 'object') return null
    const c = raw as GenieMessagesCache
    if (!Array.isArray(c.messages) || !c.messages.length) return null
    return c
  } catch {
    return null
  }
}

/** 写入魔镜精灵页消息缓存（含时间分隔，恢复时可直接渲染） */
function writeGenieMessagesCache(messages: ChatMessage[]) {
  try {
    wx.setStorageSync(accountStorageKey(GENIE_MESSAGES_CACHE_KEY), {
      savedAt: Date.now(),
      messages,
    })
  } catch {
    /* ignore */
  }
}

type GenerationProgressKind = 'deep-report' | 'skin-diary' | 'skincare-cabinet'

interface GenerationProgressCard {
  kind: GenerationProgressKind
  title: string
  label: string
  progress: number
  tone: 'deep' | 'diary' | 'cabinet'
  status?: string
  taskId?: string
  reportId?: string
  resultId?: string
  updatedAt?: string
  interactive: boolean
}

const GENERATION_DISPLAY_INITIAL_PROGRESS = 2
const GENERATION_DISPLAY_CHASE_STEP = 3
const GENERATION_DISPLAY_CHASE_INTERVAL_MS = 1200


type GenerationProgressDisplayTarget = {
  storageKey: string
  target: number
}

function isCompletedGenerationProgressCard(card?: GenerationProgressCard | null): boolean {
  if (!card) return false
  return card.status === 'completed'
}

function completedGenerationProgressViewKeys(card?: GenerationProgressCard | null): string[] {
  if (!card) return []
  if (!isCompletedGenerationProgressCard(card)) return []
  return buildCompletedProgressViewKeys(card.kind, {
    taskId: card.taskId,
    reportId: card.reportId,
    resultId: card.resultId,
  })
}

function filterViewedCompletedProgressCards(cards: GenerationProgressCard[]): GenerationProgressCard[] {
  return cards.filter((card) => {
    const keys = completedGenerationProgressViewKeys(card)
    return !keys.length || !hasViewedCompletedProgress(keys)
  })
}

function buildGenerationProgressCards(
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
    !deepFailed &&
    Boolean(deepProgress.taskId || deepProgress.reportId || deepProgress.resultId)
  if (shouldShowDeep) {
    const presentation = getGenerationProgressCardPresentation('deep-report', deepProgress.title)
    cards.push({
      kind: 'deep-report',
      title: presentation.title,
      label: `${presentation.title} · ${deepPercent}%`,
      progress: deepPercent,
      tone: 'deep',
      status: deepProgress.status,
      taskId: deepProgress.taskId,
      reportId: deepProgress.reportId || deepProgress.resultId,
      resultId: deepProgress.resultId,
      updatedAt: deepProgress.updatedAt,
      interactive: presentation.interactive,
    })
  }
  const skinPercent = normalizePercent(
    skinDisplayPercent ?? generationTargetPercentForProgress('skin-diary', skinProgress),
  )
  const shouldShowSkin =
    !!skinProgress &&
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
      updatedAt: skinProgress.updatedAt,
      interactive: presentation.interactive,
    })
  }
  const cabinetCompleted = cabinetTask?.status === 'completed'
  const shouldShowCabinet = Boolean(
    cabinetTask &&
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
      updatedAt: cabinetTask.updatedAt,
      interactive: presentation.interactive,
    })
  }
  return cards
}

function buildCompletedSkinProgressFromLatest(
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

function normalizePercent(raw: unknown): number {
  const value = typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
  return Math.max(0, Math.min(100, Math.round(value)))
}

function isGenerationProgressCompleted(status?: string): boolean {
  return status === 'completed'
}

function isGenerationProgressFailed(status?: string): boolean {
  return status === 'failed' || status === 'cancelled'
}

function generationTargetPercentForProgress(
  kind: GenerationProgressKind,
  progress?: DeepReportProgressRespVO | SkinDiaryProgressRespVO | null,
): number {
  if (!progress) return 0
  return externalTaskProgressTarget(kind, progress.stageCode, progress.status)
}

function isSkinDiaryGenerationIntent(text: string): boolean {
  const normalized = String(text || '').replace(/\s+/g, '')
  if (!normalized.includes('肌肤日记')) return false
  return /(重新生成|重生成|再生成|生成一份|生成新版|刷新|更新|再来一版)/.test(normalized)
}

function generationDisplayTargetPercent(target: number): number {
  return Math.max(GENERATION_DISPLAY_INITIAL_PROGRESS, Math.min(normalizePercent(target), 99))
}

function generationDisplayStartPercent(current: number, target: number): number {
  if (target >= 100) return 100
  const cap = generationDisplayTargetPercent(target)
  const existing = normalizePercent(current)
  if (existing > 0) return Math.min(Math.max(existing, GENERATION_DISPLAY_INITIAL_PROGRESS), 99)
  return Math.min(GENERATION_DISPLAY_INITIAL_PROGRESS, cap)
}

/** 魔镜精灵头像：包内 PNG（见 `constants/figma-assets`） */
const FAIRY_AVATAR_SRC = FIGMA_FAIRY_AVATAR

/** 与首页对话列表 `pages/chat` 中 report / device 头像一致（包内资源） */
const REPORT_IMAGE_SRC = CHAT_DETAIL_REPORT_IMAGE
const DEVICE_IMAGE_SRC = CHAT_DETAIL_DEVICE_IMAGE
const DEVICE_SHEET_SPARK_ICON = CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON
const DEVICE_SHEET_GEAR_ICON = CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON

interface DeviceSheetItem {
  id: string
  name: string
  connected: boolean
}

interface ChatConfig {
  title: string
  subtitle: string
  placeholder: string
  messages: ChatMessage[]
}

function parseSendTimeMs(raw: string | undefined): number {
  if (!raw) return 0
  const ms = new Date(raw).getTime()
  return Number.isFinite(ms) ? ms : 0
}

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n)
}

function formatDividerTimeLabel(ts: number): string {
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

function minuteBucket(ms: number): number {
  return Math.floor(ms / 60000)
}

function normalizeMessageTextForDedupe(value: unknown): string {
  return stripMojingAiProtocolForDisplay(String(value || ''))
    .replace(/\s+/g, '')
    .trim()
}

function isTempUserMessageKey(key: string | undefined): boolean {
  return String(key || '').startsWith('txt-')
}

function isTempAiMessageKey(key: string | undefined): boolean {
  const text = String(key || '')
  return text.startsWith('ai-') || text.startsWith('ai-proto-')
}

function isVisibleAiStreamContent(value: unknown): boolean {
  const text = String(value || '').trim()
  return Boolean(text && text !== '…' && text !== '正在思考中...')
}

let localAiMsgSeq = 0

function nextLocalAiMsgKey(): string {
  localAiMsgSeq += 1
  return `ai-${Date.now()}-${localAiMsgSeq}`
}

function resetAiReplyPlaceholder(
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

function ensureAiMessageAfterUser(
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
function enrichAiBubbleFlags(
  messages: ChatMessage[],
  opts?: { genieSending?: boolean; awaitingFirstVisibleToken?: boolean },
): ChatMessage[] {
  const g = opts?.genieSending ?? false
  const awaitingFirstVisibleToken = opts?.awaitingFirstVisibleToken ?? g
  return messages.map((m) => {
    if (m.role !== 'ai') return m
    const mm = { ...m }
    const mirrorThinkingUi =
      !mm.showImageSseLoading &&
      (!!mm.thinkingActive ||
        mm.content === '正在思考中...' ||
        (mm.content === '…' && g && awaitingFirstVisibleToken))
    return { ...mm, mirrorThinkingUi }
  })
}

function mapPatchUserByKey(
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

function withTimeDividers(messages: ChatMessage[]): ChatMessage[] {
  const out: ChatMessage[] = []
  let prevBucket = -1
  messages.forEach((msg, idx) => {
    if (msg.role === 'time') return
    const ts = msg.sentAtMs || 0
    const curBucket = ts > 0 ? minuteBucket(ts) : prevBucket
    if (idx === 0 || (ts > 0 && curBucket !== prevBucket)) {
      out.push({
        role: 'time',
        msgKey: `time-${msg.msgKey || idx}-${ts || idx}`,
        timeLabel: formatDividerTimeLabel(ts || Date.now()),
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
function sortConversationByTime(messages: ChatMessage[]): ChatMessage[] {
  return messages
    .filter((m) => m.role !== 'time')
    .sort((a, b) => (a.sentAtMs || 0) - (b.sentAtMs || 0))
}

const chatConfig: Record<string, ChatConfig> = {
  genie: {
    title: '魔镜精灵',
    subtitle: '内容由AI生成，请谨慎甄别',
    placeholder: '问问魔镜精灵',
    /** 首屏消息由 GET /chat/history 填充；勿在此写占位会话（会先闪假数据） */
    messages: [],
  },
  report: {
    title: '深度报告',
    subtitle: '',
    placeholder: '问问深度报告',
    messages: [
      {
        role: 'ai',
        content: '你好！我是深度报告助手，可以为你提供详细的皮肤分析报告。有什么想了解的吗？',
        showThinking: true,
        thinkingOpen: false,
      },
    ],
  },
  device: {
    title: '设备管理',
    subtitle: '',
    placeholder: '问问设备管理',
    messages: [],
  },
}

Page({
  /**
   * 最近一次魔镜精灵发送开始时间（ms）。用于判断：异步 getHistory 若在本次发送之后才结束，则不应 setData，以免冲掉流式 UI。
   */
  _genieLastSendAt: 0,
  /** 防止连续点开多张图时异步 getImageInfo 乱序写回 */
  _previewOpenToken: '',
  _recorderManager: null as WechatMiniprogram.RecorderManager | null,
  _voiceFingerDown: false,
  _voiceRecordStarted: false,
  _voiceStartPending: false,
  _activeSseTask: null as WechatMiniprogram.RequestTask | null,
  _activeAiStream: null as AiProtocolStreamHandle | null,
  _manualStopSending: false,
  _isUnloading: false,
  /** 键盘高度监听回调引用，用于 onHide 时精确注销 */
  _keyboardHeightHandler: null as ((res: WechatMiniprogram.OnKeyboardHeightChangeCallbackResult) => void) | null,
  /** WebSocket 新消息监听卸载函数 */
  _unsubscribeWs: null as (() => void) | null,
  /** SSE 期间合并 messages.changed，结束后只补一次增量同步 */
  _messageSyncGate: null as DeferredMessageSync | null,
  /** SSE 期间合并 task.changed，结束后只补一次权威任务快照 */
  _taskSyncGate: null as DeferredTaskSync | null,
  /** Event Hub SSE 监听卸载函数 */
  /** 页面可见态；开发者工具/快速返回时 onShow 可能连发，用它避免重复注册监听 */
  _pageVisible: false,
  _onShowSetupTimer: 0,
  _lastDeviceSheetRefreshAt: 0,
  /** 当前会话 ID，用于分页加载历史 */
  _historySessionId: '',
  /** 魔镜精灵页合并展示的硬件会话 ID */
  _hardwareSessionId: '',
  /** 当前展示的硬件消息 msgKey 集合（刷新时整体替换） */
  _hardwareMsgKeys: new Set<string>(),
  /** 正在流式生成的硬件气泡 msgKey */
  _streamingHardwareKey: '',
  /** 硬件本轮流式已累积文本（用于按换行实时切分气泡） */
  _hardwareStreamText: '',
  /** 本轮硬件用户文本；每个 chunk 重绘时都要重新放回用户气泡 */
  _hardwareUserText: '',
  /** 当前实时硬件轮次；历史明确包含该轮后才允许移除临时气泡。 */
  _hardwarePendingTurn: null as PendingHardwareTurn | null,
  /** final 已到达但尚未收到落库后的 messages.changed */
  _hardwareAwaitingPersistence: false,
  /** 最近一片硬件 chunk 到达时间，防止首屏旧请求覆盖新流式 */
  _hardwareLastChunkAt: 0,
  /** messages.changed 丢失时的延迟历史刷新 */
  _hardwareRefreshFallbackTimer: 0,
  /** 只允许最新的历史请求写回页面 */
  _hardwareRefreshGuard: createLatestRequestGuard(),
  /** 首次全量加载期间硬件流式结束触发的刷新被跳过时，标记加载结束后补刷一次 */
  _hardwareRefreshQueued: false,
  /** WebSocket chunk 监听卸载函数 */
  _unsubscribeChunk: null as (() => void) | null,
  /** 待执行的实时同步范围（按事件来源分流，避免 App 消息同步误触发硬件历史整体合并） */
  _syncAppPending: false,
  _syncHardwarePending: false,
  /** 上滑加载锁，防止并发 */
  _loadingMoreLock: false,
  /** 首次全量历史加载进行中（缓存秒开后后台并行刷新），期间跳过增量刷新避免重复请求 */
  _historyLoadInFlight: null as Promise<void> | null,
  _unsubscribeTaskRealtime: null as (() => void) | null,
  _generationProgressAnimateTimer: 0,
  _cabinetCompletedProgressTimer: 0,
  _generationProgressRequestSeq: 0,
  _generationProgressDisplayTargets: {} as Record<string, GenerationProgressDisplayTarget>,
  _generationProgressNavigating: false,

  data: {
    statusBarHeight: 0,
    safeAreaBottom: 24,
    type: 'genie' as string,
    title: '',
    subtitle: '',
    fairyAvatarSrc: FAIRY_AVATAR_SRC,
    reportImageSrc: REPORT_IMAGE_SRC,
    deviceImageSrc: DEVICE_IMAGE_SRC,
    placeholder: '',
    messages: [] as ChatMessage[],
    inputValue: '',
    inputCanSend: false,
    scrollToId: '',
    /** 消息区高度（px），避免开发者工具里 calc(100vh) 与 Skyline 导致列表高度为 0 */
    msgListHeightPx: 400,
    showAttach: false,
    /** 待发送图片（当前仅支持单张） */
    pendingPhotoPath: '',
    showMenu: false,
    showDeviceList: false,
    /** Figma 360:2866 全屏图片预览 */
    showImagePreview: false,
    previewImageSrc: '',
    /** 预览相框 / 图片显示尺寸（px，由图片真实比例在可视区内等比算出） */
    previewFrameStyle: '',
    previewImgStyle: '',
    /** 避让微信胶囊，避免导航栏右侧按钮被挡 */
    navRightPadding: 16,
    deviceSparkIcon: DEVICE_SHEET_SPARK_ICON,
    deviceGearIcon: DEVICE_SHEET_GEAR_ICON,
    deviceList: [] as DeviceSheetItem[],
    /** 魔镜精灵：正在请求 SSE，防止重复发送 */
    genieSending: false,
    /** 魔镜精灵：正在获取/恢复会话或刷新登录态，尚未进入后端 SSE 思考阶段 */
    geniePreparingRequest: false,
    /** 魔镜精灵：SSE 已发送但还没有任何可见 token 到达；只在这个阶段显示“正在思考” */
    genieAwaitingFirstVisibleToken: false,
    /** 待发图片临时路径列表（用户选图后暂存，点发送时一并发出） */
    pendingImages: [] as string[],
    /** 魔镜精灵：正在拉取 /chat/history，首屏不展示 chatConfig 占位假数据 */
    historyLoading: false,
    /** 魔镜精灵：未登录时展示登录引导，禁止发消息 */
    genieChatNeedLogin: false,
    /** 魔镜精灵：输入框上方前端临时生成任务进度入口；不写入聊天消息 */
    generationProgressCards: [] as GenerationProgressCard[],
    /** 精灵服务内登录弹层（保持当前页底图） */
    showLoginSheet: false,
    /** 深度报告：SSE 发送中，禁止重复提交 */
    reportSending: false,
    /** 深度报告：当前要解读的报告 ID（来自 onLoad URL 参数）；空 → Agent 读最新一份 */
    reportId: '',
    /** 魔镜精灵：长按麦克风录音中 */
    voiceRecording: false,
    /** 键盘弹起高度（px），用于将 input-bar 上移至键盘上方 */
    keyboardBottom: 0,
    /** 消息列表基准高度（键盘收起时），用于键盘弹起/收起时恢复 */
    msgListBaseHeightPx: 400,
    /** 列表底部占位高度（px），撑开最后一条与输入框/可视区底端的距离 */
    msgListTailGapPx: MSG_LIST_TAIL_GAP_BASE_PX,
    /** 历史分页：当前页码 */
    historyPageNo: 1,
    /** 是否还有更早的历史记录 */
    hasMoreHistory: false,
    /** 正在加载更早的历史 */
    loadingMoreHistory: false,
  },

  onLoad(options: Record<string, string>) {
    this._isUnloading = false
    this._hardwareRefreshGuard.invalidate()
    this._clearHardwareRefreshFallback()
    this._hardwareAwaitingPersistence = false
    this._hardwarePendingTurn = null
    this._hardwareLastChunkAt = 0
    this._hardwareStreamText = ''
    this._hardwareUserText = ''
    // 开发阶段开启 SSE 首 Token 延迟诊断（上线前可删除此行）
    sseDiag.enable()
    const type = (options.type || 'genie') as string
    const config = chatConfig[type] || chatConfig.genie
    const win = wx.getSystemInfoSync()
    const { statusBarHeight, safeArea, screenHeight, windowWidth: ww } = win
    const windowWidth = typeof ww === 'number' ? ww : 375
    const safeAreaBottom = safeArea ? screenHeight - safeArea.bottom : 24

    const menu = wx.getMenuButtonBoundingClientRect()
    const navRightPadding = Math.max(
      16,
      Math.round(windowWidth - menu.left + 8),
    )

    const isGenie = type === 'genie'
    const genieLoggedIn = Boolean(getAccessToken())
    const genieChatNeedLogin = isGenie && !genieLoggedIn
    const generationProgressCards = isGenie && genieLoggedIn
      ? buildGenerationProgressCards(null)
      : []
    const { msgListHeightPx, msgListBaseHeightPx: initialMsgListBase } = computeMsgListHeights(
      win,
      Math.max(safeAreaBottom, 8),
      false,
      type,
      generationProgressCards.length > 0,
    )

    const messages = isGenie
      ? []
      : (config.messages || []).map((m, i) => ({
          ...m,
          msgKey: m.msgKey || `init-${i}`,
        }))

    // 深度报告：URL 携带 reportId 时只解读这一份；为空则保持空字符串，由 Agent 默认读最新报告
    const reportId = type === 'report' ? String(options.reportId || '').trim() : ''

    this.setData({
      statusBarHeight,
      safeAreaBottom: Math.max(safeAreaBottom, 8),
      navRightPadding,
      msgListHeightPx,
      msgListBaseHeightPx: initialMsgListBase,
      type,
      ...config,
      messages,
      genieChatNeedLogin,
      historyLoading:
        (isGenie && genieLoggedIn) ||
        (type === 'report' && Boolean(getAccessToken())),
      generationProgressCards,
      deviceList: [],
      inputCanSend: false,
      reportId,
    })

    // 魔镜精灵：已登录才拉历史；未登录仅展示登录引导
    if (isGenie && genieLoggedIn) {
      this.startGenerationProgressSubscription()
      void this.loadChatHistoryForGenie()
    }
    // 深度报告：加载历史对话
    if (type === 'report' && getAccessToken()) {
      void this.loadDeepReportHistory()
    }

    const rm = wx.getRecorderManager()
    this._recorderManager = rm
    rm.onStart(() => {
      if (!this._voiceFingerDown) {
        try {
          rm.stop()
        } catch {
          /* 尚未就绪时 stop 可能无效，忽略 */
        }
        return
      }
      this._voiceRecordStarted = true
      this._voiceStartPending = false
      this.setData({ voiceRecording: true })
      wx.showToast({ title: '正在录音…', icon: 'none', duration: 60000 })
    })
    rm.onStop((res) => {
      this._onRecorderManagerStop(res)
    })
    rm.onError((err) => {
      console.error('[chat-detail] RecorderManager.onError', err)
      wx.hideToast()
      this._voiceRecordStarted = false
      this._voiceStartPending = false
      this.setData({ voiceRecording: false })
      const msg = err && typeof (err as WechatMiniprogram.GeneralCallbackResult).errMsg === 'string'
        ? (err as WechatMiniprogram.GeneralCallbackResult).errMsg
        : ''
      const title =
        /not support|不支持|fail system|interrupted|operate.*too\s*frequent/i.test(msg)
          ? '当前机型请尝试松手稍等再录'
          : /auth|deny|permission|authorize/i.test(msg)
            ? '请允许麦克风权限后重试'
            : '录音失败，请长按麦克风说话'
      wx.showToast({ title, icon: 'none' })
    })

  },

  shouldShowGenerationProgressStrip(): boolean {
    return (
      this.data.type === 'genie' &&
      !this.data.genieChatNeedLogin &&
      (this.data.generationProgressCards || []).length > 0
    )
  },

  /**
   * 待传图条显隐时重算消息区高度，使列表底部与底栏上沿对齐；键盘弹起时仍按新基准减去 keyboardBottom。
   */
  _msgListHeightsDataForInputStrip(
    hasPendingPhoto: boolean,
    hasGenerationProgressOverride?: boolean,
  ): { msgListHeightPx: number; msgListBaseHeightPx: number } {
    const hasGenerationProgress =
      hasGenerationProgressOverride !== undefined
        ? hasGenerationProgressOverride
        : this.shouldShowGenerationProgressStrip()
    const win = wx.getSystemInfoSync()
    const { msgListHeightPx: base, msgListBaseHeightPx: baseH } = computeMsgListHeights(
      win,
      this.data.safeAreaBottom,
      hasPendingPhoto,
      this.data.type,
      hasGenerationProgress,
    )
    const kb = this.data.keyboardBottom || 0
    return {
      msgListBaseHeightPx: baseH,
      msgListHeightPx: kb > 0 ? Math.max(100, base - kb) : base,
    }
  },

  startGenerationProgressSubscription() {
    if (this.data.type !== 'genie' || this.data.genieChatNeedLogin || !getAccessToken()) return
    this._requestGenerationProgressSync()
    if (!this._unsubscribeTaskRealtime) {
      this._unsubscribeTaskRealtime = taskRealtimeManager.onSyncRequired((signal: TaskSyncSignal) => {
        if (!this._pageVisible || this.data.type !== 'genie') return
        if (signal.reason === 'reconnected' || (
          signal.reason === 'task.changed' && this.shouldRefreshGenerationProgress(signal.event)
        )) {
          this._requestGenerationProgressSync(
            signal.reason === 'task.changed' ? signal.event?.taskId : undefined,
          )
        }
      })
    }
    void taskRealtimeManager.connect().catch((err: unknown) => {
      console.warn('[chat-detail][generation-progress] connect task realtime failed', err)
    })
  },

  shouldRefreshGenerationProgress(event: TaskChangedEvent | undefined) {
    if (!event || !event.serviceDomain) return true
    return event.serviceDomain === 'deep_research' ||
      event.serviceDomain === 'skin_diary' ||
      event.serviceDomain === 'skincare_cabinet'
  },

  stopGenerationProgressSubscription() {
    if (this._unsubscribeTaskRealtime) {
      this._unsubscribeTaskRealtime()
      this._unsubscribeTaskRealtime = null
    }
    this.stopGenerationProgressAnimation()
    this.clearCabinetCompletedProgressTimer()
    this._taskSyncGate?.reset()
    this._generationProgressRequestSeq += 1
  },

  _ensureTaskSyncGate(): DeferredTaskSync {
    if (!this._taskSyncGate) {
      this._taskSyncGate = createDeferredTaskSync({
        isBlocked: () => Boolean(
          this.data.genieSending || this._activeSseTask || this._activeAiStream,
        ),
        refresh: async (request) => {
          if (this._isUnloading || !this._pageVisible || this.data.type !== 'genie') return
          if (request.fullSync || !request.taskIds.length) {
            await this.refreshGenerationProgressCards()
            return
          }
          await Promise.all(request.taskIds.map((taskId) => this.refreshGenerationProgressTask(taskId)))
        },
      })
    }
    return this._taskSyncGate
  },

  _requestGenerationProgressSync(taskId?: string) {
    void this._ensureTaskSyncGate().request(taskId).catch((error: unknown) => {
      console.warn('[chat-detail][generation-progress] deferred task sync failed', error)
    })
  },

  _flushGenerationProgressSync() {
    if (!this._taskSyncGate) return
    void this._taskSyncGate.flush().catch((error: unknown) => {
      console.warn('[chat-detail][generation-progress] deferred task sync failed', error)
    })
  },

  startGenerationProgressAnimation() {
    if (this._generationProgressAnimateTimer) return
    this._generationProgressAnimateTimer = setInterval(() => {
      const cards = this.data.generationProgressCards || []
      let hasActiveTarget = false
      const updates: Record<string, number | string> = {}
      cards.forEach((card, idx) => {
        const target = this._generationProgressDisplayTargets[card.kind]
        if (!target || !target.storageKey || card.status === 'completed' || card.status === 'failed') return
        const current = normalizePercent(card.progress)
        if (current >= target.target) return
        hasActiveTarget = true
        const nextProgress = saveDeepReportDisplayProgress(
          target.storageKey,
          Math.min(target.target, current + GENERATION_DISPLAY_CHASE_STEP),
          target.target,
        )
        updates[`generationProgressCards[${idx}].progress`] = nextProgress
        updates[`generationProgressCards[${idx}].label`] = `${card.title} · ${nextProgress}%`
      })
      if (!hasActiveTarget) {
        this.stopGenerationProgressAnimation()
        return
      }
      this.setData(updates)
    }, GENERATION_DISPLAY_CHASE_INTERVAL_MS) as unknown as number
  },

  stopGenerationProgressAnimation() {
    if (this._generationProgressAnimateTimer) {
      clearInterval(this._generationProgressAnimateTimer)
      this._generationProgressAnimateTimer = 0
    }
  },

  async refreshGenerationProgressTask(taskId: string) {
    const response = await TaskApi.get(taskId, { showLoading: false, showError: false })
    const task = response.code === 0 ? response.data : null
    if (!task) return

    const kind: GenerationProgressKind | '' = task.taskType === 'skin_diary'
      ? 'skin-diary'
      : task.taskType === 'skincare_cabinet'
        ? 'skincare-cabinet'
        : task.taskType === 'deep_report' || task.taskType === 'deep_research'
          ? 'deep-report'
          : ''
    if (!kind) return

    const existingCard = (this.data.generationProgressCards || [])
      .find((item) => item.kind === kind)
    const incomingTime = Date.parse(task.updatedAt || task.createdAt || '')
    const existingTime = Date.parse(existingCard?.updatedAt || '')
    if (
      existingCard?.taskId !== task.taskId &&
      Number.isFinite(incomingTime) &&
      Number.isFinite(existingTime) &&
      incomingTime < existingTime
    ) return

    const completed = isGenerationProgressCompleted(task.status)
    const failed = isGenerationProgressFailed(task.status)
    const rawTarget = externalTaskProgressTarget(kind, task.stage, task.status)
    const target = completed ? 100 : generationDisplayTargetPercent(rawTarget)
    const storageKey = kind !== 'skincare-cabinet' && !completed && !failed
      ? getGenerationProgressDisplayStorageKey(kind, {
        taskId: task.taskId,
        reportId: kind === 'deep-report' ? task.taskId : undefined,
        resultId: task.renderViewId || task.contentId,
        stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
        surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
      })
      : ''
    const storedProgress = readDeepReportDisplayProgress(storageKey)
    const currentProgress = existingCard?.taskId === task.taskId
      ? normalizePercent(existingCard.progress)
      : 0
    const displayProgress = completed
      ? 100
      : failed
        ? rawTarget
        : saveDeepReportDisplayProgress(
          storageKey,
          generationDisplayStartPercent(Math.max(currentProgress, storedProgress), target),
          target,
        )

    const deepProgress: DeepReportProgressRespVO | null = kind === 'deep-report' ? {
      taskId: task.taskId,
      taskType: task.taskType,
      status: task.status,
      stageCode: task.stage,
      stageName: task.stageLabel,
      reportId: task.taskId,
      resultId: task.renderViewId || task.taskId,
      title: task.title,
      statusLabel: task.statusLabel,
      currentTitle: task.stageLabel || task.message,
      createdAt: task.createdAt,
      updatedAt: task.updatedAt,
    } : null
    const skinProgress: SkinDiaryProgressRespVO | null = kind === 'skin-diary' ? {
      taskId: task.taskId,
      taskType: task.taskType,
      status: task.status,
      stageCode: task.stage,
      stageName: task.stageLabel,
      resultId: task.renderViewId || task.contentId,
      contentId: task.contentId,
      renderViewId: task.renderViewId,
      title: task.title,
      statusLabel: task.statusLabel,
      currentTitle: task.stageLabel || task.message,
      createdAt: task.createdAt,
      updatedAt: task.updatedAt,
    } : null
    const incomingCards = buildGenerationProgressCards(
      deepProgress,
      kind === 'deep-report' ? displayProgress : undefined,
      skinProgress,
      kind === 'skin-diary' ? displayProgress : undefined,
      kind === 'skincare-cabinet' ? task : null,
    )
    const incomingCard = incomingCards.find((item) => item.kind === kind)
    const cards = filterViewedCompletedProgressCards([
      ...(this.data.generationProgressCards || []).filter((item) => item.kind !== kind),
      ...(incomingCard ? [incomingCard] : []),
    ])

    const displayTargets = { ...this._generationProgressDisplayTargets }
    if (!completed && !failed && storageKey && incomingCard) {
      displayTargets[kind] = { storageKey, target }
    } else {
      delete displayTargets[kind]
    }
    this._generationProgressDisplayTargets = displayTargets
    this.setData({
      generationProgressCards: cards,
      ...this._msgListHeightsDataForInputStrip(this.data.pendingImages.length > 0, cards.length > 0),
    })
    this.scheduleCabinetCompletedProgressDismiss()
    if (Object.keys(displayTargets).length) this.startGenerationProgressAnimation()
    else this.stopGenerationProgressAnimation()
  },

  async refreshGenerationProgressCards() {
    if (this.data.type !== 'genie' || this.data.genieChatNeedLogin || !getAccessToken()) return
    if (this.data.genieSending || this._activeSseTask || this._activeAiStream) {
      this._requestGenerationProgressSync()
      return
    }
    const seq = ++this._generationProgressRequestSeq
    try {
      const currentCards = this.data.generationProgressCards || []
      const currentDeepCard = currentCards.find((item) => item.kind === 'deep-report')
      const requestedDeepReportId =
        currentDeepCard && currentDeepCard.status !== 'completed' && currentDeepCard.status !== 'failed'
          ? String(currentDeepCard.reportId || '').trim()
          : ''
      const [deepResult, skinResult, cabinetResult] = await Promise.all([
        (
          requestedDeepReportId
            ? DeepReportApi.getProgress(requestedDeepReportId, { showLoading: false, showError: false })
            : DeepReportApi.getProgress({ showLoading: false, showError: false })
        )
          .then((res) => ({ ok: true as const, res }))
          .catch((err) => ({ ok: false as const, err })),
        SkinDiaryApi.getProgress({ showLoading: false, showError: false })
          .then((res) => ({ ok: true as const, res }))
          .catch((err) => ({ ok: false as const, err })),
        TaskApi.getLatestForType('skincare_cabinet')
          .then((res) => ({ ok: true as const, res }))
          .catch((err) => ({ ok: false as const, err })),
      ])
      if (seq !== this._generationProgressRequestSeq) return
      if (this.data.type !== 'genie' || this.data.genieChatNeedLogin || !getAccessToken()) return
      if (!deepResult.ok) {
        console.warn('[chat-detail][generation-progress] refresh deep report failed', deepResult.err)
      }
      if (!skinResult.ok) {
        console.warn('[chat-detail][generation-progress] refresh skin diary failed', skinResult.err)
      }
      if (!cabinetResult.ok) {
        console.warn('[chat-detail][generation-progress] refresh skincare cabinet failed', cabinetResult.err)
      }
      const deepProgress = deepResult.ok && deepResult.res.code === 0 ? deepResult.res.data : null
      const skinProgress = skinResult.ok && skinResult.res.code === 0 ? skinResult.res.data : null
      const cabinetTask = cabinetResult.ok && cabinetResult.res.code === 0 ? cabinetResult.res.data : null
      let skinLatest: SkinDiaryRespVO | null = null
      let skinLatestFailed = false
      if (!skinProgress) {
        try {
          const skinLatestResp = await SkinDiaryApi.getLatest({ showLoading: false, showError: false })
          if (seq !== this._generationProgressRequestSeq) return
          if (this.data.type !== 'genie' || this.data.genieChatNeedLogin || !getAccessToken()) return
          skinLatest = skinLatestResp.code === 0 ? skinLatestResp.data : null
        } catch (err) {
          skinLatestFailed = true
          console.warn('[chat-detail][generation-progress] refresh skin diary latest failed', err)
        }
      }
      const effectiveSkinProgress = skinProgress || buildCompletedSkinProgressFromLatest(skinLatest)
      const rawDeepPercent = normalizePercent(
        generationTargetPercentForProgress('deep-report', deepProgress),
      )
      const rawSkinPercent = normalizePercent(
        generationTargetPercentForProgress('skin-diary', effectiveSkinProgress),
      )
      const currentSkinCard = currentCards
        .find((item) => item.kind === 'skin-diary')
      const deepDone = isGenerationProgressCompleted(deepProgress?.status)
      const deepFailed = isGenerationProgressFailed(deepProgress?.status)
      const deepTerminal = deepDone || deepFailed
      const deepStorageKey = deepProgress
        ? getGenerationProgressDisplayStorageKey('deep-report', {
          taskId: deepProgress.taskId,
          reportId: deepProgress.reportId,
          resultId: deepProgress.resultId,
          stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
          surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
        })
        : ''
      const deepTargetProgress = deepDone ? 100 : generationDisplayTargetPercent(rawDeepPercent)
      const storedDeepProgress = readDeepReportDisplayProgress(deepStorageKey)
      const currentDeepProgress = this._generationProgressDisplayTargets['deep-report']?.storageKey === deepStorageKey
        ? normalizePercent(currentDeepCard?.progress)
        : 0
      const deepDisplayPercent = deepProgress
        ? generationDisplayStartPercent(Math.max(currentDeepProgress, storedDeepProgress), deepTargetProgress)
        : undefined
      const effectiveDeepDisplayPercent = deepProgress
        ? deepDone
          ? 100
          : deepFailed
            ? rawDeepPercent
            : deepStorageKey
              ? saveDeepReportDisplayProgress(
                deepStorageKey,
                deepDisplayPercent || GENERATION_DISPLAY_INITIAL_PROGRESS,
                deepTargetProgress,
              )
              : rawDeepPercent
        : undefined
      const skinCompleted = isGenerationProgressCompleted(effectiveSkinProgress?.status)
      const skinFailed = isGenerationProgressFailed(effectiveSkinProgress?.status)
      const skinStorageKey = effectiveSkinProgress && !skinCompleted && !skinFailed
        ? getGenerationProgressDisplayStorageKey('skin-diary', {
          taskId: effectiveSkinProgress.taskId,
          resultId: effectiveSkinProgress.resultId,
          stageCode: GENERATION_PROGRESS_DISPLAY_STAGE_CODE,
          surface: GENERATION_PROGRESS_DISPLAY_SURFACE,
        })
        : ''
      const skinTargetProgress = skinCompleted ? 100 : generationDisplayTargetPercent(rawSkinPercent)
      const storedSkinProgress = readDeepReportDisplayProgress(skinStorageKey)
      const currentSkinProgress = this._generationProgressDisplayTargets['skin-diary']?.storageKey === skinStorageKey
        ? normalizePercent(currentSkinCard?.progress)
        : 0
      const skinDisplayPercent = effectiveSkinProgress
        ? skinCompleted
          ? 100
          : skinFailed
            ? rawSkinPercent
            : saveDeepReportDisplayProgress(
              skinStorageKey,
              generationDisplayStartPercent(Math.max(currentSkinProgress, storedSkinProgress), skinTargetProgress),
              skinTargetProgress,
            )
        : undefined
      const cards = filterViewedCompletedProgressCards(buildGenerationProgressCards(
        deepProgress || null,
        effectiveDeepDisplayPercent,
        effectiveSkinProgress || null,
        skinDisplayPercent,
        cabinetTask,
      ))
      if ((!skinResult.ok || skinLatestFailed) && !cards.some((item) => item.kind === 'skin-diary')) {
        const existingSkinCard = (this.data.generationProgressCards || [])
          .find((item) => item.kind === 'skin-diary')
        if (
          existingSkinCard &&
          !hasViewedCompletedProgress(completedGenerationProgressViewKeys(existingSkinCard))
        ) {
          cards.push(existingSkinCard)
        }
      }
      const displayTargets: Record<string, GenerationProgressDisplayTarget> = {}
      if (deepProgress && !deepTerminal && deepStorageKey) {
        displayTargets['deep-report'] = {
          storageKey: deepStorageKey,
          target: deepTargetProgress,
        }
      }
      if (effectiveSkinProgress && !skinCompleted && !skinFailed && skinStorageKey) {
        displayTargets['skin-diary'] = {
          storageKey: skinStorageKey,
          target: skinTargetProgress,
        }
      }
      this._generationProgressDisplayTargets = displayTargets
      this.setData({
        generationProgressCards: cards,
        ...this._msgListHeightsDataForInputStrip(this.data.pendingImages.length > 0, cards.length > 0),
      })
      this.scheduleCabinetCompletedProgressDismiss()
      if (Object.keys(displayTargets).length) {
        this.startGenerationProgressAnimation()
      } else {
        this.stopGenerationProgressAnimation()
      }
    } catch (err) {
      console.warn('[chat-detail][generation-progress] refresh failed', err)
    }
  },

  onUnload() {
    this._isUnloading = true
    this._clearHardwareRefreshFallback()
    this._hardwareRefreshGuard.invalidate()
    this.stopGenerationProgressSubscription()
    wx.hideToast()
    try {
      if (this._voiceRecordStarted && this._recorderManager) {
        this._recorderManager.stop()
      }
    } catch {
      /* ignore */
    }
    this._voiceRecordStarted = false
    this._voiceFingerDown = false
    this._voiceStartPending = false
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
      this._keyboardHeightHandler = null
    }
    this._teardownRealtimeListeners()
  },

  _onRecorderManagerStop(res: { tempFilePath: string; duration: number; fileSize?: number }) {
    wx.hideToast()
    this.setData({ voiceRecording: false })
    this._voiceRecordStarted = false
    const durationMs = typeof res.duration === 'number' ? res.duration : 0
    if (durationMs < VOICE_MIN_DURATION_MS) {
      wx.showToast({ title: '说话时间太短', icon: 'none' })
      return
    }
    const path = res.tempFilePath
    if (!path) return
    if (this.data.type === 'genie' && !this.data.genieChatNeedLogin) {
      this.handleVoiceRecord(path, durationMs)
    }
  },

  /**
   * TODO：将本地录音交给后端 STT 或直接随会话发送。
   * - 上传：`ChatApi.uploadVoice({ filePath, duration: 秒, sessionId })` → `POST /chat/voice/upload`
   * - 发消息：`ChatApi.sendMessageStream({ sessionId, messageType: 'voice', voiceUrl, voiceDuration, content? })`
   * - 若接口返回 `voiceText`，可像文本一样展示或再发给 Agent
   */
  handleVoiceRecord(_tempFilePath: string, _durationMs: number) {
    // 对接后端前无 UI；需要联调时删除下方 void 并接入上传 / SSE
    void _tempFilePath
    void _durationMs
  },

  onVoiceTouchStart() {
    if (
      this.data.type !== 'genie' ||
      this.data.genieChatNeedLogin ||
      this.data.genieSending ||
      this.data.showAttach
    ) {
      return
    }
    this._voiceFingerDown = true
    this._voiceStartPending = true
    void this._tryStartVoiceRecord()
  },

  async _tryStartVoiceRecord() {
    if (
      this.data.type !== 'genie' ||
      this.data.genieChatNeedLogin ||
      this.data.genieSending
    ) {
      this._voiceStartPending = false
      return
    }
    const ok = await ensureRecordPermission()
    if (!this._voiceFingerDown || !this._voiceStartPending) return
    if (!ok) {
      this._voiceStartPending = false
      return
    }
    const rm = this._recorderManager
    if (!rm) return
    try {
      /**
       * 真机上 `mp3` + 自定义 sampleRate/encodeBitRate 常触发 onError；
       * `aac` + 仅 duration 兼容性最好（与微信文档推荐一致）。
       */
      rm.start({
        duration: 60000,
        format: 'aac',
      })
    } catch (e) {
      console.error('[chat-detail] recorder.start', e)
      this._voiceStartPending = false
      wx.showToast({ title: '无法启动录音', icon: 'none' })
      return
    }
    // 须等 onStart 再置 _voiceRecordStarted / 展示「正在录音」，避免未就绪就 stop 导致失败
  },

  onVoiceTouchEnd() {
    this._voiceFingerDown = false
    if (!this._voiceRecordStarted) {
      this._voiceStartPending = false
      return
    }
    wx.hideToast()
    this.setData({ voiceRecording: false })
    try {
      this._recorderManager?.stop()
    } catch {
      /* ignore */
    }
  },

  onVoiceTouchCancel() {
    this.onVoiceTouchEnd()
  },

  /**
   * GET /chat/history —— 需登录；sessionId 来自缓存或会话列表。
   * 若此前仅在 chat 首页而未写入 sessionId，会先 listSessions 再拉历史。
   */
  async loadChatHistoryForGenie() {
    console.log('开始拉取历史记录')
    const loadStartedAt = Date.now()
    const loadPromise = (async () => {
      try {
        // 1) 先渲染本地缓存（若有）：首屏秒开，随后后台并行刷新
        const cached = readGenieMessagesCache()
        if (cached?.messages?.length) {
          this.setData({
            messages: cached.messages,
            historyLoading: false,
            scrollToId: `msg-${cached.messages.length - 1}`,
          })
        } else {
          this.setData({ historyLoading: true })
        }

        let sessionId = ''
        try {
          const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
          if (typeof s === 'string' && s) sessionId = s
        } catch {
          /* ignore */
        }

        if (!sessionId) {
          const listRes = await ChatApi.listSessions(
            { pageNo: 1, pageSize: 10, type: 0 },
            { showLoading: false, showError: false, auth: true },
          )
          if (listRes.code === 0 && listRes.data?.list?.length) {
            const first = listRes.data.list.find((x) => x.sessionId)
            sessionId = first?.sessionId || ''
            if (sessionId) {
              try {
                wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sessionId)
              } catch {
                /* ignore */
              }
            }
          }
        }

        if (!sessionId) {
          console.warn('[chat-detail] 无可用 sessionId，展示空会话')
          this.setData({ historyLoading: false })
          this._tryConsumeSkincareRecognizePendingImage()
          return
        }

        this._historySessionId = sessionId

        // 2) 小程序端聊天历史 + 硬件对话历史并行拉取，一次合并渲染
        const [histRes, hwRes] = await Promise.all([
          ChatApi.getHistory(
            { sessionId, pageNo: 1, pageSize: 40 },
            { showLoading: false, showError: false, auth: true },
          ),
          this._fetchHardwareDialogueHistory(),
        ])

        if (this._isUnloading) return

        // 若在本次拉取后开始了 App/Hardware 流式，旧历史不得覆盖实时气泡。
        if (
          this._genieLastSendAt > loadStartedAt ||
          this._hardwareLastChunkAt > loadStartedAt ||
          this._hardwareAwaitingPersistence
        ) {
          console.warn(
            '[chat-detail] 跳过本次 getHistory 的 setData（避免覆盖流式结果）；落库通知后会再拉一次',
          )
          this.setData({ historyLoading: false })
          return
        }

        const list = histRes.code === 0 ? histRes.data?.list : undefined
        const total = histRes.data?.total ?? 0
        const appMessages: ChatMessage[] = []
        if (list?.length) {
          // 后端按 sendTime 倒序分页，前端按聊天时间正序展示（上旧下新）
          const chronological = [...list].reverse()
          appMessages.push(
            ...applyFirstAiWelcomeNickname(mapHistoryVosToMessages(chronological)),
          )
        }
        const newest = list?.[0]
        if (newest?.messageId) {
          setGenieLastReadMessageId(newest.messageId)
        }

        // 硬件历史请求失败时保留已渲染的本地缓存，不把「失败」当成「空历史」。
        if (!hwRes.ok && cached?.messages?.length) {
          this.setData({ historyLoading: false })
          return
        }

        // 硬件会话合并：只保留最近 MAX_HARDWARE_MESSAGES_MERGED 条，避免整段硬件历史淹没 App 对话
        const hardwareMessages =
          hwRes.ok && hwRes.sessionFound
            ? hwRes.messages.slice(-MAX_HARDWARE_MESSAGES_MERGED)
            : []
        this._hardwareSessionId = hwRes.ok && hwRes.sessionFound ? hwRes.sessionId : ''
        const hwMsgKeys = new Set<string>()
        for (const m of hardwareMessages) {
          if (m.msgKey) hwMsgKeys.add(m.msgKey)
        }
        this._hardwareMsgKeys = hwMsgKeys

        // 3) App + 硬件按真实时间线交错排序（旧在上、新在下），只渲染时间上最近的 50 条
        const merged = sortConversationByTime([...appMessages, ...hardwareMessages]).slice(-50)
        const messages = withTimeDividers(
          enrichAiBubbleFlags(merged, { genieSending: false }),
        )

        this.setData({
          messages,
          historyLoading: false,
          historyPageNo: 1,
          hasMoreHistory: 1 * 40 < total,
          scrollToId: messages.length ? `msg-${messages.length - 1}` : '',
        })
        writeGenieMessagesCache(messages)
        this._tryConsumeSkincareRecognizePendingImage()
      } catch (e) {
        console.error('[chat-detail] loadChatHistoryForGenie 异常', e)
        this.setData({ historyLoading: false })
        this._tryConsumeSkincareRecognizePendingImage()
      }
    })()
    this._historyLoadInFlight = loadPromise
    try {
      await loadPromise
    } finally {
      if (this._historyLoadInFlight === loadPromise) {
        this._historyLoadInFlight = null
        // 首次加载期间到达的实时消息（闸门处于 blocked）：加载完成后补一次增量同步
        this._flushRealtimeMessageSync()
        // 加载期间硬件流式结束被跳过的刷新：补刷一次，拉取最新硬件消息
        if (this._hardwareRefreshQueued) {
          this._hardwareRefreshQueued = false
          void this.refreshHardwareMessagesInGenie(true)
        }
      }
    }
  },

  /** 上滑到顶部时加载更早的历史消息 */
  async onScrollToUpper() {
    if (this.data.type !== 'genie') return
    if (!this.data.hasMoreHistory) return
    if (this._loadingMoreLock) return
    const sessionId = this._historySessionId
    if (!sessionId) return

    this._loadingMoreLock = true
    const nextPage = this.data.historyPageNo + 1
    this.setData({ loadingMoreHistory: true })

    try {
      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: nextPage, pageSize: 40 },
        { showLoading: false, showError: false, auth: true },
      )

      if (histRes.code !== 0 || !histRes.data?.list?.length) {
        this.setData({ hasMoreHistory: false, loadingMoreHistory: false })
        this._loadingMoreLock = false
        return
      }

      const list = histRes.data.list
      const total = histRes.data?.total ?? 0
      const chronological = [...list].reverse()
      const rawMessages = applyFirstAiWelcomeNickname(mapHistoryVosToMessages(chronological))
      const olderMessages = withTimeDividers(enrichAiBubbleFlags(rawMessages, { genieSending: false }))

      const currentMessages = this.data.messages as ChatMessage[]
      // 合并：旧消息在前，当前消息在后
      const merged = [...olderMessages, ...currentMessages]

      const hasMore = nextPage * 40 < total
      this.setData({
        messages: merged,
        historyPageNo: nextPage,
        hasMoreHistory: hasMore,
        loadingMoreHistory: false,
        scrollToId: currentMessages.length ? `msg-${olderMessages.length}` : '',
      })
    } catch (e) {
      console.error('[chat-detail] onScrollToUpper 异常', e)
      this.setData({ loadingMoreHistory: false })
    } finally {
      this._loadingMoreLock = false
    }
  },

  /**
   * 护肤柜「拍照识别」redirectTo 前写入的本地图片路径：历史加载结束后自动以图片发给魔镜精灵。
   */
  _tryConsumeSkincareRecognizePendingImage() {
    if (this.data.type !== 'genie' || this.data.genieChatNeedLogin) return
    if (this.data.genieSending) return
    let path = ''
    try {
      const raw = wx.getStorageSync(SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY)
      path = typeof raw === 'string' ? raw : ''
      if (!path) return
      wx.removeStorageSync(SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY)
    } catch {
      return
    }
    void this.applySkinAnalysisFromImage(path, '', undefined)
  },

  onShow() {
    const alreadyVisible = this._pageVisible
    this._pageVisible = true
    this._isUnloading = false
    this._generationProgressNavigating = false
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
    }
    this._onShowSetupTimer = setTimeout(() => {
      this._onShowSetupTimer = 0
      if (!this._pageVisible || this._isUnloading) return
      this._runOnShowSetup(alreadyVisible)
    }, 250) as unknown as number
  },

  _runOnShowSetup(alreadyVisible: boolean) {
    if (this.data.type === 'genie') {
      const loggedIn = Boolean(getAccessToken())
      if (!loggedIn) {
        this.stopGenerationProgressSubscription()
        this.setData({
          genieChatNeedLogin: true,
          historyLoading: false,
          messages: [],
          genieSending: false,
          genieAwaitingFirstVisibleToken: false,
          inputValue: '',
          inputCanSend: false,
          showAttach: false,
          pendingPhotoPath: '',
          pendingImages: [],
          generationProgressCards: [],
          ...this._msgListHeightsDataForInputStrip(false, false),
        })
      } else {
        const wasNeedLogin = this.data.genieChatNeedLogin
        const hasGenerationProgress = (this.data.generationProgressCards || []).length > 0
        this.setData({
          genieChatNeedLogin: false,
          ...this._msgListHeightsDataForInputStrip(this.data.pendingImages.length > 0, hasGenerationProgress),
        })
        this.startGenerationProgressSubscription()
        if (wasNeedLogin) {
          this.setData({ historyLoading: true })
          void this.loadChatHistoryForGenie()
        } else if (this.data.messages.length && !this.data.historyLoading) {
          // 从「编辑昵称」等返回时本地 userInfo 已更新，重跑首条 Bot 占位符替换
          const next = applyFirstAiWelcomeNickname(
            this.data.messages.map((m) => ({ ...m })),
          )
          const firstAiIdx = next.findIndex((m) => m.role === 'ai')
          const prevFirstAiIdx = this.data.messages.findIndex((m) => m.role === 'ai')
          if (
            firstAiIdx >= 0 &&
            prevFirstAiIdx >= 0 &&
            next[firstAiIdx].content !== this.data.messages[prevFirstAiIdx].content
          ) {
            this.setData({ messages: next })
          }
          // 后台切回/从其他页返回时增量刷新新消息（不在 SSE 活跃期）
          if (!alreadyVisible && !this.data.genieSending && !this._activeSseTask && !this._activeAiStream) {
            void this.refreshMessagesIncremental()
          }
        } else if (!this.data.historyLoading) {
          // 空消息且未在加载中：增量刷新（可能首次进入后有新消息）
          if (!alreadyVisible && !this.data.genieSending && !this._activeSseTask && !this._activeAiStream) {
            void this.refreshMessagesIncremental()
          }
        }
      }
    }
    const now = Date.now()
    if (now - this._lastDeviceSheetRefreshAt > 10000) {
      this._lastDeviceSheetRefreshAt = now
      void this.refreshDeviceSheetList()
    }

    // 实时监听键盘高度变化，在键盘动画过程中同步上移 input-bar，消除 bindfocus 的弹出延迟。
    // onKeyboardHeightChange 会在整个动画期间持续回调（高度从 0 → 最终值），
    // 使输入框与键盘保持同步；键盘收起时 height=0，自动归位。
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
      this._keyboardHeightHandler = null
    }
    this._keyboardHeightHandler = (res) => {
      if (!this._pageVisible) return
      const height = res.height
      const updates: Record<string, number> = {
        keyboardBottom: height,
        msgListTailGapPx: computeMsgListTailGapPx(height),
      }
      if (height === 0) {
        updates.msgListHeightPx = this.data.msgListBaseHeightPx
      }
      this.setData(updates)
    }
    wx.onKeyboardHeightChange(this._keyboardHeightHandler)

    // 连接 WebSocket，监听新消息推送
    console.log('[chat-detail onShow] type=', this.data.type, 'token存在=', !!getAccessToken())
    if (getAccessToken() && this.data.type === 'genie') {
      if (!this._unsubscribeWs) {
        if (!wsManager.isActive()) {
          console.log('[chat-detail onShow] 开始连接 WebSocket')
        }
        this._unsubscribeWs = wsManager.onNewMessage((event) => {
          const scope =
            this._hardwareSessionId &&
            event &&
            String(event.sessionId || '') === String(this._hardwareSessionId)
              ? 'hardware'
              : 'app'
          this._requestRealtimeMessageSync(scope)
        })
        if (!this._unsubscribeChunk) {
          this._unsubscribeChunk = wsManager.onMessageChunk((chunk: MessageChunkEvent) => {
            this._handleHardwareChunk(chunk)
          })
        }
      }
      wsManager.connect()
      this._flushRealtimeMessageSync()
      // 页面显示/重新显示时强制刷新硬件历史（隐藏期间可能错过硬件消息）；
      // 已由 loadChatHistoryForGenie 合并过时也只会替换为同样的最近 20 条，无副作用。
      void this.refreshHardwareMessagesInGenie(true)
    }
  },

  _ensureMessageSyncGate(): DeferredMessageSync {
    if (!this._messageSyncGate) {
      this._messageSyncGate = createDeferredMessageSync({
        isBlocked: () => Boolean(
          this.data.genieSending ||
          this._activeSseTask ||
          this._activeAiStream ||
          this._historyLoadInFlight,
        ),
        sync: async () => {
          if (this._isUnloading) return
          if (this.data.type === 'genie') {
            // 按事件来源分流：App 消息变化只刷新 App 历史，
            // 硬件消息变化才刷新硬件历史，避免把整段硬件历史塞进 App 对话。
            const doApp = this._syncAppPending
            const doHardware = this._syncHardwarePending
            this._syncAppPending = false
            this._syncHardwarePending = false
            if (doApp) await this.refreshMessagesIncremental()
            if (doHardware) await this.refreshHardwareMessagesInGenie(true)
          }
        },
      })
    }
    return this._messageSyncGate
  },

  _requestRealtimeMessageSync(scope: 'app' | 'hardware' = 'app') {
    if (scope === 'hardware') {
      this._syncHardwarePending = true
    } else {
      this._syncAppPending = true
    }
    void this._ensureMessageSyncGate().request().catch((error: unknown) => {
      console.warn('[chat-detail] deferred message sync failed', error)
    })
  },

  _flushRealtimeMessageSync() {
    if (!this._messageSyncGate) return
    void this._messageSyncGate.flush().catch((error: unknown) => {
      console.warn('[chat-detail] deferred message sync failed', error)
    })
  },

  /** 硬件对话流式 chunk → 在魔镜精灵页底部追加/更新 AI 气泡 */
  _handleHardwareChunk(chunk: MessageChunkEvent) {
    if (this._isUnloading || this.data.type !== 'genie') return
    const sessionId = chunk.sessionId
    if (!sessionId) return
    if (this._hardwareSessionId && sessionId !== this._hardwareSessionId) return
    if (!this._hardwareSessionId) this._hardwareSessionId = sessionId

    this._hardwareAwaitingPersistence = true
    this._hardwareLastChunkAt = Date.now()
    this._hardwareStreamText += chunk.text || ''
    if (chunk.userText && !this._hardwareUserText) {
      this._hardwareUserText = chunk.userText
    }
    let pendingTurn = this._hardwarePendingTurn
    if (!pendingTurn) {
      pendingTurn = {
        sessionId,
        messageId: String(chunk.messageId || ''),
        ingressId: String(chunk.ingressId || ''),
        userText: String(chunk.userText || ''),
        assistantText: '',
        startedAt: this._hardwareLastChunkAt,
        retryIndex: 0,
      }
      this._hardwarePendingTurn = pendingTurn
    }
    pendingTurn.assistantText = this._hardwareStreamText
    if (chunk.userText) pendingTurn.userText = chunk.userText

    // 与 App 端 SSE 流式一致：按换行实时切分成多个气泡
    const parts = splitChatHistoryAiToBubbleTexts(this._hardwareStreamText)
    const streamKey = this._streamingHardwareKey || `hw-stream-${Date.now()}`
    this._streamingHardwareKey = streamKey

    const base = (this.data.messages as ChatMessage[]).filter((m) => {
      if (!m.msgKey) return true
      return (
        !m.msgKey.startsWith('hw-stream-') &&
        !m.msgKey.startsWith('hw-bubble-') &&
        !m.msgKey.startsWith('hw-user-')
      )
    })
    const merged: ChatMessage[] = [...base]
    this._hardwareMsgKeys.clear()
    // 每片 chunk 都会先移除上一帧的 hw-* 气泡，因此用户气泡也必须每次放回。
    if (this._hardwareUserText) {
      const userKey = `hw-user-${sessionId.slice(0, 8)}`
      this._hardwareMsgKeys.add(userKey)
      merged.push({
        role: 'user' as const,
        msgType: 'text' as const,
        msgKey: userKey,
        content: this._hardwareUserText,
        sentAtMs: Date.now(),
      })
    }
    if (parts.length === 0) {
      // 还没有可见文本：先放一个空流式气泡占位
      this._hardwareMsgKeys.add(streamKey)
      merged.push({
        role: 'ai' as const,
        msgType: 'text' as const,
        msgKey: streamKey,
        content: '',
        sentAtMs: Date.now(),
        showThinking: false,
        thinkingOpen: false,
      })
    } else {
      parts.forEach((part, i) => {
        const isLast = i === parts.length - 1
        const key = isLast ? streamKey : `hw-bubble-${i}-${sessionId.slice(0, 8)}`
        this._hardwareMsgKeys.add(key)
        merged.push({
          role: 'ai' as const,
          msgType: 'text' as const,
          msgKey: key,
          content: part,
          sentAtMs: Date.now(),
          showThinking: false,
          thinkingOpen: false,
        })
      })
    }
    // 按真实时间线排序：硬件临时气泡 sentAtMs=now，自然排在最底部
    const sorted = sortConversationByTime(merged)
    const messages = withTimeDividers(
      enrichAiBubbleFlags(sorted, { genieSending: false }),
    )
    this.setData({
      messages,
      scrollToId: `msg-${messages.length - 1}`,
    })
    if (chunk.final) {
      this._hardwareStreamText = ''
      this._streamingHardwareKey = ''
      this._hardwareUserText = ''
      // persisted=false 表示 Agent 已确认本轮没有可靠落库；保留临时气泡。
      // persisted=true/未知时通过权威历史逐次确认，匹配本轮后才替换。
      if (chunk.persisted !== false) this._scheduleHardwareHistoryFallback()
    }
  },

  _clearHardwareRefreshFallback() {
    if (!this._hardwareRefreshFallbackTimer) return
    clearTimeout(this._hardwareRefreshFallbackTimer)
    this._hardwareRefreshFallbackTimer = 0
  },

  _scheduleHardwareHistoryFallback() {
    this._clearHardwareRefreshFallback()
    const pending = this._hardwarePendingTurn
    if (!pending) return
    const delay = HARDWARE_HISTORY_RETRY_DELAYS_MS[
      Math.min(pending.retryIndex, HARDWARE_HISTORY_RETRY_DELAYS_MS.length - 1)
    ]
    this._hardwareRefreshFallbackTimer = setTimeout(() => {
      this._hardwareRefreshFallbackTimer = 0
      if (this._isUnloading || this.data.type !== 'genie') return
      void this.refreshHardwareMessagesInGenie(true)
    }, delay)
  },

  /**
   * 拉取最新硬件会话历史（type=1），返回正序消息与 msgKey 集合。
   * 供首次全量加载（与 App 历史并行）与停留期间的增量替换共用。
   */
  async _fetchHardwareDialogueHistory(): Promise<HardwareHistoryFetchResult> {
    const empty = (ok: boolean, sessionFound = false): HardwareHistoryFetchResult => ({
      ok,
      sessionFound,
      sessionId: '',
      messages: [] as ChatMessage[],
      msgKeys: new Set<string>(),
    })
    if (!getAccessToken()) return empty(false)
    try {
      const listRes = await ChatApi.listSessions(
        { pageNo: 1, pageSize: 5, type: 1 },
        { showLoading: false, showError: false, auth: true },
      )
      const sessions = (listRes.data?.list || []).filter(
        (s: { sessionId?: string }) => s.sessionId,
      )
      const target = sessions[0]
      if (!target) return empty(true)
      const sessionId = String(target.sessionId)
      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: 1, pageSize: 100 },
        { showLoading: false, showError: false, auth: true },
      )
      const chronological = (histRes.data?.list || []).slice().reverse()
      const hwMessages = mapHistoryVosToMessages(chronological)
      const msgKeys = new Set<string>()
      for (const m of hwMessages) {
        if (m.msgKey) msgKeys.add(m.msgKey)
      }
      return { ok: true, sessionFound: true, sessionId, messages: hwMessages, msgKeys }
    } catch (error) {
      console.error('[chat-detail] _fetchHardwareDialogueHistory', error)
      return empty(false)
    }
  },

  /** 拉取最新硬件会话消息，整体替换魔镜精灵页底部的硬件消息区 */
  async refreshHardwareMessagesInGenie(force = false) {
    if (this._isUnloading || this.data.type !== 'genie' || !getAccessToken()) return
    // App 流式进行中不追加硬件历史，避免把刚发出的临时气泡顶出可视区
    if (this.data.genieSending || this._activeSseTask || this._activeAiStream) return
    // 只有存在硬件活动（流式/待确认轮次/硬件事件强制刷新）时才追加硬件历史；
    // 否则 App 消息同步会把整段硬件历史塞进 App 对话，导致临时气泡被顶出屏幕「消失」。
    const hasHardwareActivity =
      force ||
      Boolean(this._hardwarePendingTurn) ||
      this._hardwareAwaitingPersistence ||
      this._hardwareLastChunkAt > 0 ||
      Array.from(this._hardwareMsgKeys).some((key) => key.startsWith('hw-'))
    if (!hasHardwareActivity) return
    // 首次全量加载进行中时跳过：loadChatHistoryForGenie 已并行拉取并整体渲染；
    // 若此时有流式刚结束（chunk.final），标记加载结束后补刷，避免覆盖掉刚流式出来的消息
    if (this._historyLoadInFlight) {
      this._hardwareRefreshQueued = true
      return
    }
    const requestId = this._hardwareRefreshGuard.begin()
    try {
      const res = await this._fetchHardwareDialogueHistory()
      if (this._isUnloading || !this._hardwareRefreshGuard.isLatest(requestId)) return
      const hasTemporaryMessages = Array.from(this._hardwareMsgKeys).some((key) => key.startsWith('hw-'))
      const pendingTurnMatched = historyContainsPendingTurn(res.messages, this._hardwarePendingTurn)
      if (!shouldApplyHardwareHistory({
        ok: res.ok,
        sessionFound: res.sessionFound,
        awaitingPersistence: this._hardwareAwaitingPersistence && !pendingTurnMatched,
        hasTemporaryMessages,
        messageCount: res.messages.length,
        pendingTurnMatched,
      })) {
        if (this._hardwarePendingTurn) {
          this._hardwarePendingTurn.retryIndex += 1
          if (this._hardwarePendingTurn.retryIndex < HARDWARE_HISTORY_RETRY_DELAYS_MS.length) {
            this._scheduleHardwareHistoryFallback()
          } else {
            console.warn('[chat-detail] 硬件消息仍在同步，保留本轮临时气泡')
          }
        }
        return
      }
      this._hardwareSessionId = res.sessionId
      const oldKeys = new Set(this._hardwareMsgKeys)
      const base = (this.data.messages as ChatMessage[]).filter(
        (m) => !m.msgKey || !oldKeys.has(m.msgKey),
      )
      // 只展示最近 N 条硬件消息，避免整段硬件历史淹没 App 对话
      const displayMessages = res.messages.slice(-MAX_HARDWARE_MESSAGES_MERGED)
      const displayKeys = new Set<string>()
      for (const m of displayMessages) {
        if (m.msgKey) displayKeys.add(m.msgKey)
      }
      this._hardwareMsgKeys = displayKeys
      this._hardwareAwaitingPersistence = false
      this._hardwarePendingTurn = null
      this._clearHardwareRefreshFallback()
      // 替换硬件消息后按真实时间线重新排序（App 新对话自然在底部；不截断，避免丢掉上滑加载的历史）
      const merged = sortConversationByTime([...base, ...displayMessages])
      const messages = withTimeDividers(
        enrichAiBubbleFlags(merged, { genieSending: false }),
      )
      this.setData({
        messages,
        scrollToId: messages.length ? `msg-${messages.length - 1}` : '',
      })
    } catch (error) {
      console.error('[chat-detail] refreshHardwareMessagesInGenie', error)
    }
  },

  /** 与设备管理页同源：拉取用户设备列表供底部设备条使用 */
  async refreshDeviceSheetList() {
    try {
      const res = await DeviceApi.getDeviceList({ showLoading: false, showError: false })
      if (res.code === 0 && res.data?.length) {
        this.setData({ deviceList: mapDeviceListToSheetItems(res.data) })
      } else if (res.code === 0) {
        this.setData({ deviceList: [] })
      }
    } catch {
      /* 忽略，保留上次 deviceList */
    }
  },

  /**
   * 离开会话页时把「已读到最新」同步到本地，避免首页未读角标不消；
   * （进入时已在 loadChatHistoryForGenie 写入；此处覆盖用户停留期间产生的新消息。）
   */
  _teardownRealtimeListeners() {
    if (this._unsubscribeWs) {
      this._unsubscribeWs()
      this._unsubscribeWs = null
    }
    if (this._unsubscribeChunk) {
      this._unsubscribeChunk()
      this._unsubscribeChunk = null
    }
    this._hardwareRefreshGuard.invalidate()
  },

  onHide() {
    const leavingForGenerationProgress = this._generationProgressNavigating
    this._pageVisible = false
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
      this._onShowSetupTimer = 0
    }
    this.stopGenerationProgressSubscription()
    // 页面隐藏时注销键盘监听，防止在其他页面误触发
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
      this._keyboardHeightHandler = null
    }
    this._teardownRealtimeListeners()
    this._clearHardwareRefreshFallback()
    this._hardwareAwaitingPersistence = false
    this._hardwarePendingTurn = null
    // 离开页面时缓存当前消息，再次进入可先渲染缓存再后台刷新
    if (this.data.type === 'genie') {
      writeGenieMessagesCache(this.data.messages as ChatMessage[])
    }
    if (!leavingForGenerationProgress && this.data.type === 'genie' && getAccessToken()) {
      void this.syncGenieLastReadFromServer()
    }
  },

  /** 跳转新版底部登录弹层入口，登录成功后返回本页 */
  goLoginForChat() {
    this.setData({ showLoginSheet: true })
  },

  onLoginSheetMaskTap() {
    this.setData({ showLoginSheet: false })
  },

  onLoginSheetSuccess() {
    const generationProgressCards = buildGenerationProgressCards(null)
    this.setData({
      showLoginSheet: false,
      genieChatNeedLogin: false,
      historyLoading: true,
      generationProgressCards,
      ...this._msgListHeightsDataForInputStrip(false, generationProgressCards.length > 0),
    })
    this.startGenerationProgressSubscription()
    void this.loadChatHistoryForGenie()
  },

  goPhoneLoginFromSheet() {
    this.setData({ showLoginSheet: false })
    wx.navigateTo({ url: '/pages/phone-login/index?from=chat' })
  },

  goLoginAgreement() {
    wx.navigateTo({ url: '/pages/legal/index?type=agreement' })
  },

  goLoginPrivacy() {
    wx.navigateTo({ url: '/pages/legal/index?type=privacy' })
  },

  async syncGenieLastReadFromServer() {
    try {
      if (!getAccessToken()) return
      let sessionId = ''
      try {
        const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
        if (typeof s === 'string' && s) sessionId = s
      } catch {
        return
      }
      if (!sessionId) return
      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: 1, pageSize: 1 },
        { showLoading: false, showError: false, auth: true },
      )
      const id = histRes.data?.list?.[0]?.messageId
      if (id) setGenieLastReadMessageId(id)
    } catch {
      /* ignore */
    }
  },

  /**
   * onShow 时的增量刷新：只追加不存在的新消息，不覆盖现有消息状态，不强制滚动。
   */
  async refreshMessagesIncremental() {
    if (this.data.genieSending || this._activeSseTask || this._activeAiStream) return
    // 首次全量加载进行中时跳过：loadChatHistoryForGenie 已并行拉取并整体渲染
    if (this._historyLoadInFlight) return
    if (!getAccessToken()) return

    try {
      let sessionId = ''
      try {
        const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
        if (typeof s === 'string' && s) sessionId = s
      } catch {
        /* ignore */
      }

      if (!sessionId) {
        const listRes = await ChatApi.listSessions(
          { pageNo: 1, pageSize: 10, type: 0 },
          { showLoading: false, showError: false, auth: true },
        )
        if (listRes.code === 0 && listRes.data?.list?.length) {
          const first = listRes.data.list.find((x) => x.sessionId)
          sessionId = first?.sessionId || ''
          if (sessionId) {
            try {
              wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sessionId)
            } catch {
              /* ignore */
            }
          }
        }
      }

      if (!sessionId) return

      const histRes = await ChatApi.getHistory(
        { sessionId, pageNo: 1, pageSize: 100 },
        { showLoading: false, showError: false, auth: true },
      )

      if (histRes.code !== 0 || !histRes.data?.list?.length) return

      const currentMessages = this.data.messages as ChatMessage[]

      // 已有的 messageId / msgKey 集合。
      // 关键：历史 AI 消息被 [BREAK] 拆分时 msgKey 为 msgId~0、msgId~1，
      // 必须同时记录基础 msgId，否则 refreshMessagesIncremental 会误判整段历史为新消息，
      // 导致「内容在下方复制粘贴一份」。
      const existingKeys = new Set<string>()
      // 本地临时用户消息（msgKey = txt-${timestamp}）：用内容 + 时间与服务端消息对齐。
      const tempUserMessages: Array<{ content: string; sentAtMs: number }> = []
      // SSE 临时 AI 消息（msgKey = ai-* / ai-proto-*）：用拆分后的气泡内容与历史结构化消息对齐。
      const sseAiTempContents = new Set<string>()

      currentMessages.forEach((m) => {
        if (m.role === 'time') return
        const key = m.msgKey || ''
        existingKeys.add(key)
        if (key.includes('~')) {
          existingKeys.add(key.split('~')[0])
        }
        if (m.role === 'user' && isTempUserMessageKey(key)) {
          const content = normalizeMessageTextForDedupe(m.content)
          if (content) {
            tempUserMessages.push({ content, sentAtMs: m.sentAtMs || 0 })
          }
        }
        if (m.role === 'ai' && isTempAiMessageKey(key)) {
          const c = normalizeMessageTextForDedupe(m.content)
          if (c) sseAiTempContents.add(c)
        }
      })

      // 后端返回倒序 [0] 最新；从最新开始遍历，遇到已存在的就停止，只追加真正的新消息
      const newVos: ChatMessageVO[] = []
      for (const vo of histRes.data.list) {
        const msgId = vo.messageId
        if (!msgId) continue
        if (existingKeys.has(msgId)) {
          break
        }
        // 用户消息：本地已乐观展示，历史刷新回来时不要再追加一条相同内容。
        if (vo.senderType === 'user') {
          const c = normalizeMessageTextForDedupe(vo.content || vo.voiceText || '')
          const sendMs = parseSendTimeMs(vo.sendTime)
          const matchedTempUser = Boolean(c) && tempUserMessages.some((item) =>
            item.content === c &&
            (!item.sentAtMs || !sendMs || Math.abs(item.sentAtMs - sendMs) <= 2 * 60 * 1000),
          )
          if (matchedTempUser) {
            break
          }
        }
        // AI 消息：检查是否是 SSE 临时消息（content 匹配）
        if (vo.senderType !== 'user') {
          const parts = splitChatHistoryAiToBubbleTexts(vo.content || '', vo.messageType)
          const matchedTempAi = parts.length > 0 && parts.every((part) => {
            const c = normalizeMessageTextForDedupe(part)
            return Boolean(c && sseAiTempContents.has(c))
          })
          if (matchedTempAi) {
            break
          }
        }
        newVos.push(vo)
      }
      if (!newVos.length) return

      const newVosChronological = [...newVos].reverse()
      const newMessages = applyFirstAiWelcomeNickname(
        mapHistoryVosToMessages(newVosChronological),
      )

      const currentRaw = currentMessages.filter((m) => m.role !== 'time')
      const merged = sortConversationByTime([...currentRaw, ...newMessages])
      const withTime = withTimeDividers(
        enrichAiBubbleFlags(merged, { genieSending: false }),
      )

      const newest = histRes.data.list[0]
      if (newest?.messageId) setGenieLastReadMessageId(newest.messageId)

      const lastIdx = withTime.length - 1
      this.setData({
        messages: withTime,
        scrollToId: lastIdx >= 0 ? `msg-${lastIdx}` : '',
      })
    } catch (e) {
      console.error('[chat-detail] refreshMessagesIncremental', e)
    }
  },

  /**
   * 键盘弹起：keyboardBottom 已由 wx.onKeyboardHeightChange 实时更新，此处仅压缩消息列
   * 高度（一次性），并滚动至最新消息，确保最新内容在键盘上方可见。
   */
  onInputFocus(e: WechatMiniprogram.TextareaFocus) {
    const keyboardHeight = (e.detail as { height?: number }).height || 0
    if (keyboardHeight <= 0) return
    const newHeight = Math.max(100, this.data.msgListBaseHeightPx - keyboardHeight)
    this.setData({
      msgListHeightPx: newHeight,
      msgListTailGapPx: computeMsgListTailGapPx(keyboardHeight),
    })
    const msgs = this.data.messages as { role: string }[]
    if (msgs.length) {
      setTimeout(() => {
        this.setData({ scrollToId: 'msg-list-tail-anchor' })
      }, 80)
    }
  },

  /**
   * 键盘收起：恢复消息列高度；keyboardBottom 由 onKeyboardHeightChange(height=0) 自动归零。
   * 此处作为安全兜底同步重置。
   */
  onInputBlur() {
    this.setData({
      keyboardBottom: 0,
      msgListHeightPx: this.data.msgListBaseHeightPx,
      msgListTailGapPx: computeMsgListTailGapPx(0),
    })
  },

  goBack() {
    wx.navigateBack({
      fail: () => {
        wx.switchTab({ url: '/pages/chat/index' })
      },
    })
  },

  hideCompletedProgressCardAfterView(card?: GenerationProgressCard) {
    const viewKeys = completedGenerationProgressViewKeys(card)
    markCompletedProgressViewed(viewKeys)
    const currentCards = this.data.generationProgressCards || []
    const cards = card?.kind === 'skincare-cabinet'
      ? currentCards.filter((item) => (
        item.kind !== 'skincare-cabinet' ||
        (Boolean(card.taskId) && item.taskId !== card.taskId)
      ))
      : filterViewedCompletedProgressCards(currentCards)
    this.clearCabinetCompletedProgressTimer()
    this.setData({
      generationProgressCards: cards,
      ...this._msgListHeightsDataForInputStrip(this.data.pendingImages.length > 0, cards.length > 0),
    })
  },

  clearCabinetCompletedProgressTimer() {
    if (!this._cabinetCompletedProgressTimer) return
    clearTimeout(this._cabinetCompletedProgressTimer)
    this._cabinetCompletedProgressTimer = 0
  },

  scheduleCabinetCompletedProgressDismiss() {
    this.clearCabinetCompletedProgressTimer()
    const card = (this.data.generationProgressCards || [])
      .find((item) => item.kind === 'skincare-cabinet' && item.status === 'completed')
    if (!card) return
    const remainingMs = skincareCabinetCompletedPromptRemainingMs(card.updatedAt)
    if (remainingMs <= 0) {
      this.hideCompletedProgressCardAfterView(card)
      return
    }
    const taskId = card.taskId
    this._cabinetCompletedProgressTimer = setTimeout(() => {
      this._cabinetCompletedProgressTimer = 0
      const currentCard = (this.data.generationProgressCards || [])
        .find((item) => item.kind === 'skincare-cabinet' && item.status === 'completed')
      if (!currentCard || currentCard.taskId !== taskId) return
      this.hideCompletedProgressCardAfterView(currentCard)
    }, remainingMs) as unknown as number
  },

  async openCompletedSkinDiary(card?: GenerationProgressCard) {
    const resetNavigationLock = () => {
      this._generationProgressNavigating = false
    }
    wx.showLoading({ title: '打开中', mask: false })
    try {
      unlockSkinDiaryTabBar()
      if (!card?.taskId) {
        throw new Error('SKIN_DIARY_TASK_ID_MISSING')
      }
      const taskResultResp = await TaskApi.getResult(card.taskId, {
        showLoading: false,
        showError: false,
      })
      const taskResult = taskResultResp.code === 0 ? taskResultResp.data : null
      if (!taskResult) {
        throw new Error('SKIN_DIARY_TASK_RESULT_UNAVAILABLE')
      }
      const detailIds = resolveSkinDiaryDetailIds(
        taskResult?.renderViewId,
        taskResult?.contentId,
      )
      if (detailIds.length === 0) {
        throw new Error('SKIN_DIARY_DETAIL_ID_MISSING')
      }
      let detailId = ''
      for (const candidateId of detailIds) {
        const detailRes = await SkinDiaryApi.getDetail(candidateId, {
          showLoading: false,
          showError: false,
        })
        if (detailRes.code === 0 && detailRes.data) {
          detailId = candidateId
          break
        }
      }
      if (!detailId) {
        throw new Error('SKIN_DIARY_DETAIL_UNAVAILABLE')
      }
      setNextPageTrigger('chat_detail.result_card_click', 'page.skin_diary_history_detail')
      wx.navigateTo({
        url: `/pages/skin-diary-history-detail/index?historyRecordId=${encodeURIComponent(detailId)}`,
        success: () => {
          wx.hideLoading()
          this.hideCompletedProgressCardAfterView(card)
        },
        fail: (err) => {
          wx.hideLoading()
          resetNavigationLock()
          console.error('[chat-detail][generation-progress] open skin diary detail failed', err)
          wx.showToast({ title: '暂时无法打开肌肤日记', icon: 'none' })
        },
      })
    } catch (err) {
      wx.hideLoading()
      resetNavigationLock()
      console.error('[chat-detail][generation-progress] open completed skin diary failed', err)
      wx.showToast({ title: '暂时无法打开肌肤日记', icon: 'none' })
    }
  },

  async openCompletedDeepReport(card?: GenerationProgressCard) {
    const resetNavigationLock = () => {
      this._generationProgressNavigating = false
    }
    wx.showLoading({ title: '打开中', mask: false })
    try {
      if (!card?.taskId) throw new Error('DEEP_REPORT_TASK_ID_MISSING')
      const taskResultResp = await TaskApi.getResult(card.taskId, {
        showLoading: false,
        showError: false,
      })
      const taskResult = taskResultResp.code === 0 ? taskResultResp.data : null
      if (!taskResult) throw new Error('DEEP_REPORT_TASK_RESULT_UNAVAILABLE')
      const detailId = resolveDeepReportDetailId(
        taskResult.renderViewId,
        taskResult.taskId || card.taskId,
      )
      if (!detailId) throw new Error('DEEP_REPORT_DETAIL_ID_MISSING')
      const detailResp = await DeepReportApi.getReport(detailId, {
        showLoading: false,
        showError: false,
      })
      if (detailResp.code !== 0 || !detailResp.data) {
        throw new Error('DEEP_REPORT_DETAIL_UNAVAILABLE')
      }
      setNextPageTrigger('chat_detail.result_card_click', 'page.deep_report')
      wx.navigateTo({
        url: `/pages/deep-report/index?reportId=${encodeURIComponent(detailId)}`,
        success: () => {
          wx.hideLoading()
          this.hideCompletedProgressCardAfterView(card)
        },
        fail: () => {
          wx.hideLoading()
          resetNavigationLock()
          wx.showToast({ title: '暂时无法打开报告', icon: 'none' })
        },
      })
    } catch (err) {
      wx.hideLoading()
      resetNavigationLock()
      console.error('[chat-detail][generation-progress] open completed deep report failed', err)
      wx.showToast({ title: '暂时无法打开报告', icon: 'none' })
    }
  },

  onGenerationProgressTap(e: WechatMiniprogram.TouchEvent) {
    const kind = String(e.currentTarget.dataset.kind || '') as GenerationProgressKind
    if (kind !== 'deep-report' && kind !== 'skin-diary' && kind !== 'skincare-cabinet') return
    const card = (this.data.generationProgressCards || []).find((item) => item.kind === kind)
    if (!card?.interactive) return
    if (this._generationProgressNavigating) return
    trackAction('chat_detail.result_card_click', {
      value: kind === 'deep-report' ? 'deep_report' : kind === 'skin-diary' ? 'skin_diary' : 'skincare_cabinet',
    })
    this._generationProgressNavigating = true
    const resetNavigationLock = () => {
      this._generationProgressNavigating = false
    }
    this.setData({ showAttach: false })
    if (kind === 'skincare-cabinet') {
      if (card?.status === 'completed') {
        this.hideCompletedProgressCardAfterView(card)
        setNextPageTrigger('chat_detail.result_card_click', 'page.cabinet_home')
        wx.switchTab({
          url: '/pages/skincare-cabinet/index',
          fail: () => {
            resetNavigationLock()
            wx.showToast({ title: '暂时无法打开护肤柜', icon: 'none' })
          },
        })
      } else if (card?.status === 'failed' || card?.status === 'cancelled') {
        setNextPageTrigger('chat_detail.result_card_click', 'page.cabinet_recognize')
        wx.navigateTo({
          url: '/pages/skincare-cabinet/recognize/index',
          fail: resetNavigationLock,
        })
      } else {
        resetNavigationLock()
        wx.showToast({ title: card?.label || '正在识别护肤品', icon: 'none' })
      }
      return
    }
    if (kind === 'deep-report' && card?.status === 'completed') {
      void this.openCompletedDeepReport(card)
      return
    }
    if (kind === 'skin-diary' && card?.status === 'completed') {
      void this.openCompletedSkinDiary(card)
      return
    }
    const reportIdQuery = kind === 'deep-report' && card?.reportId
      ? `&reportId=${encodeURIComponent(card.reportId)}`
      : ''
    setNextPageTrigger(
      'chat_detail.result_card_click',
      kind === 'deep-report'
        ? 'page.generation_progress.deep_report'
        : 'page.generation_progress.skin_diary',
    )
    wx.navigateTo({
      url: `/pages/generation-progress/index?kind=${kind}${reportIdQuery}`,
      fail: () => {
        resetNavigationLock()
        wx.showToast({ title: '暂时无法打开进度页', icon: 'none' })
      },
    })
  },

  toggleThinking(e: WechatMiniprogram.TouchEvent) {
    const idx = e.currentTarget.dataset.idx as number
    const key = `messages[${idx}].thinkingOpen`
    this.setData({ [key]: !this.data.messages[idx].thinkingOpen })
  },

  /**
   * 是否可发送（有字或有待发图）。
   * 与 pendingImages / pendingPhotoPath 同次 setData 时 `this.data` 仍是旧值，需传入 snapshot。
   */
  computeInputCanSend(
    nextValue?: string,
    pendingImagesSnapshot?: string[],
    pendingPhotoPathSnapshot?: string | null,
  ): boolean {
    if (this.data.type === 'genie' && this.data.genieSending) return false
    const text = (nextValue != null ? nextValue : this.data.inputValue || '').trim()
    const imgs = pendingImagesSnapshot !== undefined ? pendingImagesSnapshot : this.data.pendingImages
    const photoPath =
      pendingPhotoPathSnapshot !== undefined
        ? pendingPhotoPathSnapshot || ''
        : this.data.pendingPhotoPath || ''
    const hasPendingPhoto = Boolean(photoPath) || imgs.length > 0
    if (!text && !hasPendingPhoto) return false
    if (this.data.type === 'genie' && this.data.genieChatNeedLogin) return false
    return true
  },

  onInput(e: WechatMiniprogram.TextareaInput) {
    const next = e.detail.value || ''
    this.setData({
      inputValue: next,
      inputCanSend: this.computeInputCanSend(next),
    })
  },

  onStopThinking() {
    if (this.data.type !== 'genie' || !this.data.genieSending) return
    this._manualStopSending = true
    try {
      this._activeSseTask?.abort()
    } catch {
      /* ignore */
    }
    this._activeSseTask = null
    this._activeAiStream?.destroy()
    this._activeAiStream = null
    const msgs = (this.data.messages as ChatMessage[]).map((m) =>
      m.role === 'ai' && m.thinkingActive ? { ...m, thinkingActive: false } : m,
    )
    const lastAiIdx = [...msgs]
      .reverse()
      .findIndex((m) => m.role === 'ai')
    if (lastAiIdx >= 0) {
      const idx = msgs.length - 1 - lastAiIdx
      const target = msgs[idx]
      msgs[idx] = {
        ...target,
        content: String(target.content || '').trim() || '已停止思考',
        thinkingActive: false,
        showImageSseLoading: false,
      }
    }
    this.setData({
      messages: enrichAiBubbleFlags(msgs, { genieSending: false }),
      genieSending: false,
      geniePreparingRequest: false,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: this.computeInputCanSend(this.data.inputValue),
    }, () => {
      this._flushRealtimeMessageSync()
    })
  },

  onSend() {
    const text = this.data.inputValue.trim()

    if (this.data.type === 'genie') {
      if (this.data.genieChatNeedLogin) {
        wx.showToast({ title: '请先登录后再发送', icon: 'none' })
        return
      }
      if (this.data.genieSending) return
      // 有待发图片时优先发图（取第一张，其余丢弃）
      if (this.data.pendingImages.length > 0) {
        const imagePath = this.data.pendingImages[0]
        this.setData({
          pendingImages: [],
          inputCanSend: this.computeInputCanSend(this.data.inputValue, []),
          ...this._msgListHeightsDataForInputStrip(false),
        })
        void this.applySkinAnalysisFromImage(imagePath)
        return
      }
      if (!text) return
      void this.sendGenieTextMessage(text)
      return
    }

    if (!text) return

    if (this.data.type === 'report') {
      if (this.data.reportSending) return
      void this.sendReportTextMessage(text)
      return
    }

    const rawExisting = (this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
    const messages = [
      ...rawExisting,
      {
        role: 'user' as const,
        msgType: 'text' as const,
        msgKey: `txt-${Date.now()}`,
        content: text,
        sentAtMs: Date.now(),
      },
    ]
    this.setData({
      messages: withTimeDividers(messages),
      inputValue: '',
      inputCanSend: false,
      scrollToId: `msg-${messages.length - 1}`,
    })
    const t = this.data.type
    if (t === 'report' || t === 'device') {
      bumpChatListActivityForConversationType(t)
    }
  },

  onSendAction() {
    if (this.data.type === 'genie' && this.data.genieSending) {
      this.onStopThinking()
      return
    }
    this.onSend()
  },

  /**
   * 用户失败条「点击重试」→ 再发 /chat/message/send（Figma 1613:3324 红 ! + 点击重试，无「发送中」条）
   */
  onRetryUserMessage(e: WechatMiniprogram.Touch) {
    const ds = (e.currentTarget as { dataset?: { msgKey?: string } })?.dataset
    const k = ds?.msgKey
    if (!k || this.data.type !== 'genie') return
    if (this.data.genieSending || this._activeSseTask || this._activeAiStream) return
    const raw = (this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
    const m = raw.find((x) => x.msgKey === k && x.role === 'user')
    if (!m || m.sendStatus !== 'failed') return
    if (m.msgType === 'image') {
      if (!m.imageUrl) return
      void this.applySkinAnalysisFromImage(m.imageUrl, m.content, { retryUserMsgKey: k })
      return
    }
    void this.sendGenieTextMessage(String(m.content || ''), { retryUserMsgKey: k })
  },

  /**
   * 魔镜精灵：POST /chat/message/send（SSE），终端/Network 可看到 wx.request
   */
  async sendGenieTextMessage(
    text: string,
    opt?: { retryUserMsgKey?: string },
  ) {
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再发送', icon: 'none' })
      this.setData({
        genieChatNeedLogin: true,
        generationProgressCards: [],
        messages: [],
        ...this._msgListHeightsDataForInputStrip(false, false),
      })
      return
    }
    const stripped = String(text || '').trim()
    if (!stripped) {
      this.setData({
        genieSending: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: this.computeInputCanSend(this.data.inputValue),
      })
      return
    }
    console.log('[chat-detail] 发送消息，调用 /chat/message/send', stripped)
    const shouldBoostSkinDiaryProgress = isSkinDiaryGenerationIntent(stripped)
    sseDiag.markSend()
    this._genieLastSendAt = Date.now()
    this._manualStopSending = false
    this.setData({
      genieSending: true,
      geniePreparingRequest: true,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: false,
    })

    let userMsg: ChatMessage
    let withAiPlaceholder: ChatMessage[]
    let aiMsgKey = ''

    if (opt?.retryUserMsgKey) {
      const raw = (this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
      const uidx = raw.findIndex((m) => m.msgKey === opt.retryUserMsgKey && m.role === 'user')
      if (uidx < 0) {
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
        })
        return
      }
      const u = raw[uidx]
      if (u.sendStatus !== 'failed' || u.msgType !== 'text') {
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
        })
        return
      }
      const { sendStatus: _rs, ...uRest } = u
      userMsg = { ...uRest, content: stripped }
      const base = raw.map((m, i) => (i === uidx ? userMsg : m))
      const ensured = ensureAiMessageAfterUser(
        base,
        userMsg.msgKey,
        (existing) => resetAiReplyPlaceholder(existing, '…', {
          thinkingActive: false,
          showThinkingBubble: true,
        }),
      )
      withAiPlaceholder = ensured.messages
      aiMsgKey = ensured.aiMsgKey
      this.setData({
        messages: withTimeDividers(enrichAiBubbleFlags(withAiPlaceholder, {
          genieSending: true,
          awaitingFirstVisibleToken: true,
        })),
      })
    } else {
      userMsg = {
        role: 'user',
        msgType: 'text',
        msgKey: `txt-${Date.now()}`,
        content: stripped,
        sentAtMs: Date.now(),
      }
      const baseMessages = [
        ...(this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time'),
        userMsg,
      ]
      const aiMsgKeyN = nextLocalAiMsgKey()
      aiMsgKey = aiMsgKeyN
      withAiPlaceholder = [
        ...baseMessages,
        {
          role: 'ai',
          msgKey: aiMsgKeyN,
          content: '…',
          showThinking: false,
          thinkingOpen: false,
          sentAtMs: Date.now(),
          showThinkingBubble: true,
        },
      ]
      const withAiDisplay0 = withTimeDividers(
        enrichAiBubbleFlags(withAiPlaceholder, {
          genieSending: true,
          awaitingFirstVisibleToken: true,
        }),
      )
      const lastIdx0 = withAiDisplay0.length - 1
      this.setData({
        messages: withAiDisplay0,
        inputValue: '',
        inputCanSend: false,
        scrollToId: lastIdx0 >= 0 ? `msg-${lastIdx0}` : '',
      })
    }

    if (!aiMsgKey || !withAiPlaceholder.some((m) => m.role === 'ai' && m.msgKey === aiMsgKey)) {
      const ensured = ensureAiMessageAfterUser(
        withAiPlaceholder,
        userMsg.msgKey,
        (existing) => resetAiReplyPlaceholder(existing, '…', {
          thinkingActive: false,
          showThinkingBubble: true,
        }),
      )
      withAiPlaceholder = ensured.messages
      aiMsgKey = ensured.aiMsgKey
    }

    const userMsgKey = userMsg.msgKey as string
    /** 首包到达：去掉用户失败态（发送已成功） */
    const clearUserFailedAfterFirstChunk = () => {
      this.setData({
        messages: mapPatchUserByKey(
          this.data.messages as ChatMessage[],
          userMsgKey,
          (m) => {
            const o: ChatMessage = { ...m }
            delete o.sendStatus
            return o
          },
          { genieSending: this.data.genieSending },
        ),
      })
    }
    const markUserFailed = () => {
      this.setData({
        genieAwaitingFirstVisibleToken: false,
        messages: mapPatchUserByKey(
          this.data.messages as ChatMessage[],
          userMsgKey,
          (m) => ({ ...m, sendStatus: 'failed' as const }),
          { genieSending: false },
        ),
      })
    }

    let hasVisibleStreamOutput = false
    const stream = createAiProtocolStream({
      initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
      firstAiMsgKey: aiMsgKey,
      onChange: (next) => {
        const nextHasVisibleOutput =
          hasVisibleStreamOutput ||
          next.some((m) => m.role === 'ai' && isVisibleAiStreamContent(m.content))
        hasVisibleStreamOutput = nextHasVisibleOutput
        const display = next.map((m) => {
          if (m.role === 'ai' && !String(m.content || '').trim()) {
            return { ...m, content: '…', showThinkingBubble: !nextHasVisibleOutput }
          }
          return { ...m, showThinkingBubble: false }
        }).filter((m) =>
          !(m.role === 'ai' && nextHasVisibleOutput && !isVisibleAiStreamContent(m.content)),
        ) as ChatMessage[]
        const displayWithTime = withTimeDividers(
          enrichAiBubbleFlags(display, {
            genieSending: this.data.genieSending,
            awaitingFirstVisibleToken: !nextHasVisibleOutput,
          }),
        )
        const lastIdx = displayWithTime.length - 1
        this.setData({
          messages: displayWithTime,
          genieAwaitingFirstVisibleToken: !nextHasVisibleOutput,
          scrollToId: lastIdx >= 0 ? `msg-${lastIdx}` : '',
        })
      },
    })
    this._activeAiStream = stream
    let gotFirstData = false
    let streamConnected = false
    const markStreamConnected = () => {
      if (streamConnected || this._isUnloading || this._manualStopSending) return
      streamConnected = true
      this.setData({
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: true,
        messages: enrichAiBubbleFlags(this.data.messages as ChatMessage[], {
          genieSending: true,
          awaitingFirstVisibleToken: true,
        }),
      })
    }

    try {
      const sessionId = await this.ensureGenieSessionId()
      if (this._manualStopSending) return
      if (!sessionId) {
        wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
        stream.destroy()
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
          messages: mapPatchUserByKey(
            this.data.messages as ChatMessage[],
            userMsgKey,
            (m) => ({ ...m, sendStatus: 'failed' as const }),
            { genieSending: false },
          ),
        })
        this._activeAiStream = null
        return
      }

      this.setData({
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: true,
        messages: enrichAiBubbleFlags(this.data.messages as ChatMessage[], {
          genieSending: true,
          awaitingFirstVisibleToken: true,
        }),
      })
      sseDiag.markRequestStart()
      await ChatApi.sendMessageStream(
        {
          sessionId,
          messageType: 'text',
          content: stripped,
        },
        {
          onFirstChunk: () => {
            markStreamConnected()
          },
          onData: (chunk: string) => {
            markStreamConnected()
            if (!gotFirstData) {
              gotFirstData = true
              sseDiag.markFirstSseEvent()
              clearUserFailedAfterFirstChunk()
            }
            sseDiag.recordSseEvent('data')
            if (!sseDiag.hasFirstContentShown()) {
              const visible = chunk.replace(/^\[(CHAT|TOOL|BREAK|NEED_TOOL)\]\d*/g, '').trim()
              if (visible) sseDiag.markFirstContentShown()
            }
            stream.feed(chunk)
          },
          onTask: (task) => {
            this._activeSseTask = task
          },
          onDone: () => {
            sseDiag.markDone()
            stream.flush()
            if (!gotFirstData && !this._isUnloading) markUserFailed()
            console.log('[chat-detail] SSE 结束')
          },
          onError: (err) => {
            if (this._isUnloading) return
            if (this._manualStopSending) return
            console.error('[chat-detail] SSE onError', err)
            markUserFailed()
            wx.showToast({ title: '回复失败，请重试', icon: 'none' })
          },
        },
      )
    } catch (e) {
      if (this._isUnloading) return
      if (this._manualStopSending) return
      console.error('[chat-detail] sendGenieTextMessage 异常', e)
      stream.destroy()  // 异常时立即停止打字机，避免显示残留内容
      markUserFailed()
      wx.showToast({ title: '网络异常', icon: 'none' })
    } finally {
      sseDiag.printReport()
      this._activeSseTask = null
      this._activeAiStream = null
      this._manualStopSending = false
      if (!this._isUnloading) {
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
          messages: enrichAiBubbleFlags(this.data.messages as ChatMessage[], { genieSending: false }),
        }, () => {
          this._flushRealtimeMessageSync()
        })
      }
      // 不要在 SSE 刚结束立刻拉历史：后端此时可能尚未把本轮 AI 回复落库，getHistory 仍是旧数据，
      // 会把界面覆盖成「最后一条还是旧乱码」。退出再进由 onLoad 拉取即可；若需对齐 msgId 可改延迟刷新。
      if (shouldBoostSkinDiaryProgress) this._requestGenerationProgressSync()
      this._flushGenerationProgressSync()
    }
  },

  // ── 深度报告对话 ──────────────────────────────────────────────────────────

  /** 加载深度报告历史消息（/deep-report/chat/init） */
  async loadDeepReportHistory() {
    try {
      const res = await DeepReportChatApi.init({ reportId: this.data.reportId })
      const { recentMessages } = res
      if (!recentMessages || recentMessages.length === 0) {
        this.setData({ historyLoading: false })
        return
      }
      const messages = mapDeepReportChatHistory(recentMessages).map((m, i) => ({
        role: m.role,
        msgType: 'text' as const,
        msgKey: `hist-${i}`,
        content: m.content,
      }))
      this.setData({ messages, historyLoading: false, scrollToId: `msg-${messages.length - 1}` })
    } catch (e) {
      console.error('[chat-detail][report] init 失败', e)
      this.setData({ historyLoading: false })
    }
  },

  /** 发送深度报告消息并流式展示 AI 回复 */
  async sendReportTextMessage(text: string) {
    const userMsg = {
      role: 'user' as const,
      msgType: 'text' as const,
      msgKey: `txt-${Date.now()}`,
      content: text,
    }
    const aiMsgKey = `ai-${Date.now()}`
    const withPlaceholder = [
      ...this.data.messages,
      userMsg,
      { role: 'ai' as const, msgType: 'text' as const, msgKey: aiMsgKey, content: '' },
    ]
    this.setData({
      messages: withPlaceholder,
      inputValue: '',
      scrollToId: `msg-${withPlaceholder.length - 1}`,
      reportSending: true,
    })

    this._activeAiStream?.destroy()
    const protocolStream = createAiProtocolStream({
      initialMessages: withPlaceholder as AiProtocolStreamMessage[],
      firstAiMsgKey: aiMsgKey,
      onChange: (next) => {
        const messages = next as ChatMessage[]
        this.setData({
          messages,
          scrollToId: `msg-${messages.length - 1}`,
        })
      },
    })
    this._activeAiStream = protocolStream

    const showReportStreamError = (message: string) => {
      const currentReplyStartIndex = withPlaceholder.length - 1
      const hasVisibleAiContent = (this.data.messages as ChatMessage[])
        .slice(currentReplyStartIndex)
        .some((item) => item.role === 'ai' && String(item.content || '').trim())
      if (hasVisibleAiContent) return
      const messages = (this.data.messages as ChatMessage[]).map((item) =>
        item.msgKey === aiMsgKey ? { ...item, content: message } : item,
      )
      this.setData({ messages })
    }

    try {
      await DeepReportChatApi.sendMessageStream(text, { reportId: this.data.reportId }, {
        onData: (chunk) => {
          // 过滤 nanobot 工具调用明文（如 fetch_deep_report("get_latest")）
          if (/^[a-z_]+\(/.test(chunk.trim())) return
          protocolStream.feed(chunk)
        },
        onDone: () => {
          protocolStream.flush()
          this._activeAiStream = null
          this.setData({ reportSending: false })
        },
        onError: (err) => {
          console.error('[chat-detail][report] SSE error', err)
          protocolStream.destroy()
          this._activeAiStream = null
          showReportStreamError('回复出错，请重试')
          this.setData({ reportSending: false })
        },
      })
    } catch (e) {
      console.error('[chat-detail][report] sendReportTextMessage 异常', e)
      protocolStream.destroy()
      this._activeAiStream = null
      showReportStreamError('网络异常，请重试')
      this.setData({ reportSending: false })
    }
  },

  // ── end 深度报告对话 ───────────────────────────────────────────────────────

  /**
   * 优先：本地缓存 → 已有会话列表（避免无谓 create，减少失败与等待）
   * 最后才 createSession（api/chat 已把超时拉到 60s，避免默认 8s 被 ngrok 拖死）
   */
  async ensureGenieSessionId(): Promise<string | null> {
    try {
      const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
      if (typeof s === 'string' && s) {
        console.log('[chat-detail] 使用缓存 sessionId')
        return s
      }
    } catch {
      /* ignore */
    }

    console.log('[chat-detail] 拉取会话列表以复用 sessionId…')
    const listRes = await ChatApi.listSessions(
      { pageNo: 1, pageSize: 10, type: 0 },
      { showLoading: false, showError: true, auth: true },
    )
    if (listRes.code === 0 && listRes.data?.list?.length) {
      const hit = listRes.data.list.find((x) => x.sessionId)
      if (hit?.sessionId) {
        try {
          wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), hit.sessionId)
        } catch {
          /* ignore */
        }
        console.log('[chat-detail] 复用已有会话', hit.sessionId)
        return hit.sessionId
      }
    }

    console.log('[chat-detail] 无可用会话，创建新会话…')
    const createRes = await ChatApi.createSession(
      { type: 0, title: '魔镜精灵' },
      { showLoading: false, showError: true, auth: true },
    )
    if (createRes.code !== 0 || !createRes.data?.sessionId) {
      console.warn('[chat-detail] createSession 失败', createRes)
      return null
    }
    const sid = createRes.data.sessionId
    try {
      wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sid)
    } catch {
      /* ignore */
    }
    console.log('[chat-detail] 已创建会话', sid)
    return sid
  },

  toggleAttach() {
    if (this.data.type === 'genie' && this.data.genieSending) {
      wx.showToast({ title: '魔镜正在思考，请稍候', icon: 'none' })
      return
    }
    if (this.data.type === 'genie' && this.data.genieChatNeedLogin) {
      wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
      return
    }
    this.setData({ showAttach: !this.data.showAttach })
  },

  closeAttach() {
    if (!this.data.showAttach) return
    this.setData({ showAttach: false })
  },

  onAttachPanelTap() {},

  setPendingPhoto(tempImagePath: string) {
    if (!tempImagePath || this.data.type !== 'genie') return
    const pendingImages = [...this.data.pendingImages, tempImagePath]
    this.setData({
      pendingImages,
      pendingPhotoPath: '',
      showAttach: false,
      inputCanSend: this.computeInputCanSend(this.data.inputValue, pendingImages, ''),
      ...this._msgListHeightsDataForInputStrip(pendingImages.length > 0),
    })
  },

  onRemovePendingPhoto() {
    if (this.data.pendingImages.length > 0) {
      this.setData({
        pendingImages: [],
        inputCanSend: this.computeInputCanSend(this.data.inputValue, []),
        ...this._msgListHeightsDataForInputStrip(false),
      })
      return
    }
    if (!this.data.pendingPhotoPath) return
    this.setData({
      pendingPhotoPath: '',
      inputCanSend: this.computeInputCanSend(this.data.inputValue, [], ''),
      ...this._msgListHeightsDataForInputStrip(false),
    })
  },

  /** 相机入口：走微信 `getSetting` / `authorize` / 系统授权，无自定义「唤醒」弹窗 */
  onCamera() {
    this.setData({ showAttach: false })
    wx.getSetting({
      success: (res) => {
        const auth = res.authSetting['scope.camera']
        if (auth === true) {
          this.navigateToCamera()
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
            success: () => this.navigateToCamera(),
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
          success: () => this.navigateToCamera(),
          fail: () => wx.showToast({ title: '需要相机权限', icon: 'none' }),
        })
      },
    })
  },

  /** 相册入口：直接调起系统选图（权限由系统处理） */
  onAlbum() {
    this.setData({ showAttach: false })
    this.pickFromAlbum()
  },

  /** 跳转相机拍摄页，监听拍照结果回调 */
  navigateToCamera() {
    wx.navigateTo({
      url: '/pages/camera/index',
      events: {
        cameraCapture: (data: { tempImagePath: string }) => {
          if (data?.tempImagePath) {
            this.setPendingPhoto(data.tempImagePath)
          }
        },
      },
    })
  },

  /** 调起系统相册选图 */
  pickFromAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album'],
      /** 仅 compressed，禁止 original，避免原图过大拖慢 upload */
      sizeType: ['compressed'],
      success: (res) => {
        const path = res.tempFiles[0]?.tempFilePath
        if (path) this.setPendingPhoto(path)
      },
      fail: (err) => {
        const msg = String(err?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        console.warn('[chat-detail] chooseMedia fail', err)
        wx.showToast({ title: '无法选择图片，请检查相册权限', icon: 'none' })
      },
    })
  },

  /**
   * 收到拍照/选图临时路径：与 mojing-uniapp chat 一致 —— 先展示本地图 + AI 占位，再上传 OSS，
   * 再以 messageType=image 走 /chat/message/send SSE，把真实图片 URL 交给 Agent。
   * `retryUserMsgKey`：对失败的用户图片条点「点击重试」时，原地进入发送中（Figma 1613:3324）。
   */
  async applySkinAnalysisFromImage(
    tempImagePath: string,
    queryTextOverride?: string,
    opt?: { retryUserMsgKey?: string },
  ) {
    if (this.data.type !== 'genie') return
    if (this.data.genieSending) {
      wx.showToast({ title: '请等待上一条发送完成', icon: 'none' })
      return
    }
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录后再发送图片', icon: 'none' })
      return
    }

    this._genieLastSendAt = Date.now()
    this._manualStopSending = false
    this.setData({
      genieSending: true,
      geniePreparingRequest: true,
      genieAwaitingFirstVisibleToken: false,
      inputCanSend: false,
    })

    const queryText = queryTextOverride != null ? String(queryTextOverride).trim() : this.data.inputValue.trim()
    /** 压缩 + upload 完成前 */
    const IMAGE_PRE_UPLOAD = '正在上传照片，请稍候...'
    /** upload 成功且已发起 send，等待 SSE 首包 */
    const IMAGE_SSE_BRIDGE = '收到你的照片啦！魔镜正在为你深度检测肤况...'
    const MAX_IMAGE_SSE_ATTEMPTS = 2

    let fileToUpload: string
    let userMsg: ChatMessage
    let withAiPlaceholder: ChatMessage[]
    let aiMsgKey = ''

    if (opt?.retryUserMsgKey) {
      const raw0 = (this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time')
      const uix = raw0.findIndex(
        (m) => m.msgKey === opt.retryUserMsgKey && m.role === 'user',
      )
      if (uix < 0) {
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
        })
        return
      }
      const u0 = raw0[uix]
      if (u0.sendStatus !== 'failed' || u0.msgType !== 'image' || !u0.imageUrl) {
        this.setData({
          genieSending: false,
          geniePreparingRequest: false,
          genieAwaitingFirstVisibleToken: false,
          inputCanSend: this.computeInputCanSend(this.data.inputValue),
        })
        return
      }
      fileToUpload = u0.imageUrl
      try {
        fileToUpload = await compressImageForChatUpload(u0.imageUrl)
      } catch (e) {
        console.warn('[chat-detail] 重试 compress 失败，用原图路径', e)
      }
      if (this._manualStopSending) return
      const { sendStatus: _s1, ...u0Rest } = u0
      userMsg = { ...u0Rest, imageUrl: fileToUpload, content: queryText || u0.content }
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
      this.setData({
        messages: withTimeDividers(enrichAiBubbleFlags(withAiPlaceholder, { genieSending: true })),
      })
    } else {
      fileToUpload = tempImagePath
      try {
        fileToUpload = await compressImageForChatUpload(tempImagePath)
      } catch (e) {
        console.warn('[chat-detail] compressImage 链失败，使用原临时路径', e)
      }
      if (this._manualStopSending) return

      userMsg = {
        role: 'user',
        msgType: 'image',
        msgKey: `img-${Date.now()}`,
        imageUrl: fileToUpload,
        content: queryText || '',
        sentAtMs: Date.now(),
      }
      const baseMessages = [
        ...(this.data.messages as ChatMessage[]).filter((m) => m.role !== 'time'),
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
      const withAiDisplayN = withTimeDividers(
        enrichAiBubbleFlags(withAiPlaceholder, { genieSending: true }),
      )
      const aiIdxN = withAiDisplayN.length - 1
      this.setData({
        messages: withAiDisplayN,
        scrollToId: `msg-${aiIdxN}`,
        ...(queryText ? { inputValue: '', inputCanSend: false } : {}),
      })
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
    const markUserImageFailed = () => {
      this.setData({
        messages: mapPatchUserByKey(
          this.data.messages as ChatMessage[],
          userKey,
          (m) => ({ ...m, sendStatus: 'failed' as const }),
          { genieSending: false },
        ),
      })
    }
    const clearUserImageAfterSse = () => {
      this.setData({
        messages: mapPatchUserByKey(
          this.data.messages as ChatMessage[],
          userKey,
          (m) => {
            const o: ChatMessage = { ...m }
            delete o.sendStatus
            return o
          },
          { genieSending: this.data.genieSending },
        ),
      })
    }

    const stream = createAiProtocolStream({
      initialMessages: withAiPlaceholder as AiProtocolStreamMessage[],
      firstAiMsgKey: aiMsgKey,
      onChange: (next) => {
        const display = next.map((m) => {
          if (m.role === 'ai' && !String(m.content || '').trim()) {
            return {
              ...m,
              content: '…',
              showImageSseLoading: false,
            }
          }
          return m
        }) as ChatMessage[]
        const displayWithTime = withTimeDividers(
          enrichAiBubbleFlags(display, { genieSending: this.data.genieSending }),
        )
        const lastIdx = displayWithTime.length - 1
        this.setData({
          messages: displayWithTime,
          scrollToId: lastIdx >= 0 ? `msg-${lastIdx}` : '',
        })
      },
    })
    this._activeAiStream = stream

    const GENERIC_BUBBLE = '发送失败，请重试'
    const UPLOAD_FAIL_TOAST = '图片上传失败，请稍后再试'

    const setAiBubble = (text: string) => {
      this.setData({
        messages: enrichAiBubbleFlags(
          this.data.messages.map((m) =>
            m.msgKey === aiMsgKey
              ? { ...m, content: text, showImageSseLoading: false }
              : m,
          ) as ChatMessage[],
          { genieSending: this.data.genieSending },
        ),
      })
    }

    const patchAiImageUi = (patch: Partial<ChatMessage>) => {
      this.setData({
        messages: enrichAiBubbleFlags(
          this.data.messages.map((m) =>
            m.msgKey === aiMsgKey ? { ...m, ...patch } : m,
          ) as ChatMessage[],
          { genieSending: this.data.genieSending },
        ),
      })
    }

    try {
      const sessionId = await this.ensureGenieSessionId()
      if (this._manualStopSending) return
      if (!sessionId) {
        wx.showToast({ title: '无法创建或获取会话', icon: 'none' })
        markUserImageFailed()
        setAiBubble(GENERIC_BUBBLE)
        return
      }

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
        setAiBubble(GENERIC_BUBBLE)
        return
      }

      const remoteImageUrl = pickUploadedImageUrl(uploadRes.data)
      if (this._manualStopSending) return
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

      const sendPayload: ChatAgentMessageSendReqVO = {
        sessionId,
        messageType: 'image',
        content: queryText,
        mediaAssetId: uploadRes.data?.fileId,
        imageUrl: remoteImageUrl,
      }
      assertSafeImageSendPayload(sendPayload, fileToUpload)
      logSendMessageStreamPayload(sendPayload, '图片多模态')

      patchAiImageUi({
        content: IMAGE_SSE_BRIDGE,
        showImageSseLoading: true,
      })
      this.setData({
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: true,
      })

      const delay = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

      for (let attempt = 1; attempt <= MAX_IMAGE_SSE_ATTEMPTS; attempt++) {
        let receivedChunk = false
        let sseFirstData = true
        try {
          await ChatApi.sendMessageStream(sendPayload, {
            onFirstChunk: () => {
              this.setData({
                geniePreparingRequest: false,
                genieAwaitingFirstVisibleToken: true,
              })
            },
            onData: (chunk: string) => {
              receivedChunk = true
              if (sseFirstData) {
                sseFirstData = false
                this.setData({
                  geniePreparingRequest: false,
                  genieAwaitingFirstVisibleToken: false,
                })
                clearUserImageAfterSse()
                patchAiImageUi({ showImageSseLoading: false })
              }
              stream.feed(chunk)
            },
            onTask: (task) => {
              this._activeSseTask = task
            },
            onDone: () => {
              stream.flush()
              clearUserImageAfterSse()
            },
            onError: (err) => {
              if (this._manualStopSending) return
              console.error('[chat-detail] 图片消息 SSE onError', err)
              markUserImageFailed()
            },
          })
          break
        } catch (sendErr) {
          console.error('[chat-detail] sendMessageStream 异常', sendErr, 'attempt', attempt)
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
      if (this._manualStopSending) return
      console.error('[chat-detail] applySkinAnalysisFromImage', e)
      markUserImageFailed()
      stream.destroy()  // 异常时立即停止打字机
      wx.showToast({ title: '发送失败，请稍后重试', icon: 'none' })
      setAiBubble(GENERIC_BUBBLE)
    } finally {
      this._activeSseTask = null
      this._activeAiStream = null
      this._manualStopSending = false
      this.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
        inputCanSend: this.computeInputCanSend(this.data.inputValue),
        messages: enrichAiBubbleFlags(this.data.messages as ChatMessage[], { genieSending: false }),
      }, () => {
        this._flushRealtimeMessageSync()
      })
    }
  },

  onMore() {
    if (this.data.type === 'report') {
      this.setData({ showMenu: !this.data.showMenu })
    } else if (this.data.type === 'device') {
      this.setData({ showDeviceList: !this.data.showDeviceList })
    }
  },

  /** 分享（占位，图标 Figma 360:3303） */
  onShare() {},

  closeMenu() {
    this.setData({ showMenu: false })
  },

  goHistory() {
    this.setData({ showMenu: false })
    wx.navigateTo({ url: '/pages/report-history/index' })
  },

  handleOpenHistory() {
    wx.navigateTo({ url: '/pages/deep-report-history/index' })
  },

  goFullReport() {
    wx.navigateTo({ url: '/pages/deep-report/index' })
  },

  handleAddImage() {
    if (this.data.type === 'genie' && this.data.genieSending) {
      wx.showToast({ title: '魔镜正在思考，请稍候', icon: 'none' })
      return
    }
    if (this.data.genieSending || this.data.genieChatNeedLogin) return
    wx.chooseMedia({
      count: 9,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['compressed'],
      success: (res) => {
        const paths = res.tempFiles.map((f) => f.tempFilePath).filter(Boolean)
        if (paths.length) {
          const pendingImages = [...this.data.pendingImages, ...paths]
          this.setData({
            pendingImages,
            inputCanSend: this.computeInputCanSend(this.data.inputValue, pendingImages),
            ...this._msgListHeightsDataForInputStrip(pendingImages.length > 0),
          })
        }
      },
      fail: (err) => {
        const msg = String((err as { errMsg?: string })?.errMsg || '')
        if (/cancel|取消/i.test(msg)) return
        wx.showToast({ title: '无法选择图片', icon: 'none' })
      },
    })
  },

  handleRemoveImage(e: WechatMiniprogram.TouchEvent) {
    const idx = e.currentTarget.dataset.index as number
    const pendingImages = this.data.pendingImages.filter((_, i) => i !== idx)
    this.setData({
      pendingImages,
      inputCanSend: this.computeInputCanSend(this.data.inputValue, pendingImages),
      ...this._msgListHeightsDataForInputStrip(pendingImages.length > 0),
    })
  },

  onStopSend() {
    this.setData({ genieSending: false, genieAwaitingFirstVisibleToken: false })
  },

  closeDeviceList() {
    this.setData({ showDeviceList: false })
  },

  noopDeviceSheet() {},

  onDeviceConnect(e: WechatMiniprogram.TouchEvent) {
    const id = e.currentTarget.dataset.id as string
    wx.showToast({ title: id === 'newmirror' ? '连接新魔镜…' : '连接', icon: 'none' })
  },

  /** 与 pages/device-manage 一致：进入魔镜详情（name + deviceId） */
  goDeviceDetail(e: WechatMiniprogram.TouchEvent) {
    const name = e.currentTarget.dataset.name as string | undefined
    const deviceId = Number(e.currentTarget.dataset.deviceId)
    if (!name || Number.isNaN(deviceId)) {
      wx.showToast({ title: '缺少设备信息', icon: 'none' })
      return
    }
    this.setData({ showDeviceList: false })
    wx.navigateTo({
      url: `/pages/device-detail/index?name=${name}&deviceId=${deviceId}`,
    })
  },

  goReport() {
    trackAction('chat_detail.analysis_card_click', { value: 'deep_report' })
    setNextPageTrigger('chat_detail.analysis_card_click', 'page.chat_detail.report')
    wx.navigateTo({ url: '/pages/chat-detail/index?type=report' })
  },

  previewImage(e: WechatMiniprogram.TouchEvent) {
    const src = e.currentTarget.dataset.src as string | undefined
    if (!src) return
    this._previewOpenToken = src
    wx.getImageInfo({
      src,
      success: (info) => {
        if (this._previewOpenToken !== src) return
        const w = typeof info.width === 'number' ? info.width : 0
        const h = typeof info.height === 'number' ? info.height : 0
        const layout = this.buildPreviewLayoutStyles(w, h)
        if (!layout) {
          this.setData({
            showImagePreview: true,
            previewImageSrc: src,
            previewFrameStyle: '',
            previewImgStyle: '',
          })
          return
        }
        this.setData({
          showImagePreview: true,
          previewImageSrc: src,
          previewImgStyle: layout.previewImgStyle,
          previewFrameStyle: layout.previewFrameStyle,
        })
      },
      fail: () => {
        if (this._previewOpenToken !== src) return
        this.setData({
          showImagePreview: true,
          previewImageSrc: src,
          previewFrameStyle: '',
          previewImgStyle: '',
        })
      },
    })
  },

  closeImagePreview() {
    this._previewOpenToken = ''
    this.setData({
      showImagePreview: false,
      previewImageSrc: '',
      previewFrameStyle: '',
      previewImgStyle: '',
    })
  },

  onPreviewImageLoad(e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) {
    if (!this.data.showImagePreview) return
    if (this.data.previewImgStyle) return
    const d = e.detail
    const nw = typeof d.width === 'number' ? d.width : 0
    const nh = typeof d.height === 'number' ? d.height : 0
    const layout = this.buildPreviewLayoutStyles(nw, nh)
    if (!layout) return
    this.setData(layout)
  },

  /**
   * 按图片原始宽高在可视区内等比缩放（不放大），相框紧贴内容（含 2px 内边距 + 2px 描边）。
   */
  buildPreviewLayoutStyles(
    naturalW: number,
    naturalH: number,
  ): { previewImgStyle: string; previewFrameStyle: string } | null {
    if (!naturalW || !naturalH) return null
    const win = wx.getSystemInfoSync()
    const sw = typeof win.windowWidth === 'number' && win.windowWidth > 0 ? win.windowWidth : 375
    const sh = typeof win.windowHeight === 'number' && win.windowHeight > 0 ? win.windowHeight : 667
    const maxW = Math.max(80, sw - 48)
    const closeGapPx = (28 * sw) / 750
    const closeBtn = 44
    const verticalSlack = 56
    const maxH = Math.max(80, sh - closeGapPx - closeBtn - verticalSlack)

    let rw = naturalW
    let rh = naturalH
    const scale = Math.min(maxW / rw, maxH / rh, 1)
    rw = Math.max(1, Math.floor(rw * scale))
    rh = Math.max(1, Math.floor(rh * scale))

    const FRAME_INSET = 8
    const ow = rw + FRAME_INSET
    const oh = rh + FRAME_INSET

    return {
      previewImgStyle: `width:${rw}px;height:${rh}px`,
      previewFrameStyle: `width:${ow}px;height:${oh}px`,
    }
  },

  /** 点击图片区域不穿透关闭（遮罩单独关闭） */
  onPreviewContentCatch() {},
})
