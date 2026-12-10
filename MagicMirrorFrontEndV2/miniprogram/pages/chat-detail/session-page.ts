import { dismissTaskCard } from '../../utils/hub-task-dismissal'
import { applyHubResultCacheTimes, readHubResultCache } from '../../utils/hub-result-cache'
import { setNextPageTrigger, trackAction } from '../../utils/behavior-tracker'
import {
  ChatApi,
  resetUnauthorizedLocationCache,
  type ChatMessageVO,
  type HardwareDialogueSegment,
} from '../../api/chat'
import {
  SKINCARE_RECOGNIZE_PENDING_IMAGE_KEY,
} from '../../api/skincare-cabinet'
import {
  type AiProtocolStreamHandle,
} from '../../utils/ai-protocol-stream'
import DeviceApi from '../../api/device'
import SkinDiaryApi from '../../api/skin-diary'
import TaskApi from '../../api/task'
import { mapDeviceListToSheetItems } from '../../utils/device-display-names'
import { getStoredUserId } from '../../utils/user-info'
import { getAccessToken, isLikelyNetworkFailure, toastNetworkUnavailable, isDeviceOfflineNetworkType } from '../../utils/request'
import { USE_LOCAL_PRIVATE_MODE } from '../../config/api'
import { getSafeWindowInfo } from '../../utils/window-metrics'
import { loadHubBootstrap } from '../../utils/hub-entry-bootstrap'
import {
  hardwareDialogueHandoffMsgKey,
  isHardwareDialogueHandoffMsgKey,
  type HardwareDialogueHandoff,
} from '../../utils/hardware-dialogue-handoff'
import { isHardwarePresentationMessage } from '../../utils/hardware-dialogue-segments'
import {
  adoptHardwareSegments,
  beginHardwarePageConversation,
  collapseHardwareForAppHide,
  composeHardwareMessages,
  fetchHardwareDialogueHistory,
  fetchHardwareSegmentsPage,
  handleHardwareMessageChunk,
  hardwareHistoryDayMessages,
  hardwareHistoryViewForHost,
  loadHardwareSegment,
  loadMoreHardwareSegments,
  loadMoreInHardwareSegment,
  markHardwareIngressSettled,
  refreshHardwareMessagesInGenie,
  resetHardwarePeriods,
  retainHardwareLiveTurn,
  toggleHardwareSegment,
  type HardwareHistoryFetchResult,
  type MessageChunkEvent,
  type PendingHardwareTurn,
} from './controllers/hardware-dialogue-controller'
import {
  collapseHubPreparation,
  handleHubPreparationPrimary,
  navigateToPreparationProduct,
  refreshHubPreparation,
  toggleHubPreparation,
} from './controllers/hub-preparation-controller'
import {
  buildPreviewLayoutStyles,
  closeImagePreview,
  handleChatPhotoLoad,
  handlePreviewImageLoad,
  openImagePreview,
  toggleChatPhoto,
} from './controllers/image-preview-controller'
import {
  beginVoiceTouch,
  endVoiceTouch,
  handleRecorderStop,
} from './controllers/voice-recorder-controller'
import {
  applyComposerKeyboardHeight,
  clearComposerKeyboardGeometry,
  handleComposerInputFocus,
  isComposerKeyboardSettling,
  MSG_LIST_TAIL_GAP_BASE_PX,
  resetComposerKeyboardInset,
  restoreComposerRestViewport,
  snapshotComposerRestViewport,
} from './controllers/composer-keyboard-controller'
import {
  confirmHubDecisionAfterResponse,
  derivePendingDecisionBanner,
  dismissPendingDecisionBanner,
  handleGuideTryPrompt,
  handleHubDecisionOptionTap,
  locatePendingDecisionCard,
  type PendingDecisionBanner,
} from './controllers/hub-decision-controller'
import {
  applyServerFunctionCard,
  buildHubProgressUi,
  handleHubFunctionCardSecondary,
  isCardDismissedForHost,
  publishHubMessages,
  rememberServerHubCard,
  withServerHubCards,
} from './controllers/hub-card-controller'
import {
  fetchHubHistoryPage,
  handleScrollToUpper,
  revealHubHistoryDay,
} from './controllers/hub-history-controller'
import {
  runIncrementalRefresh,
} from './controllers/incremental-refresh-controller'
import {
  applySkinAnalysisFromImage,
  closeAttachPanel,
  handleAlbumEntry,
  handleCameraEntry,
  navigateToSkinCamera,
  pickSkinPhotoFromAlbum,
  removePendingPhotoOnHost,
  setPendingPhotoOnHost,
  toggleAttachPanel,
} from './controllers/skin-capture-controller'
import {
  computeComposerCanSend,
  ensureGenieSessionId,
  finishCurrentGenieTurn,
  handleChatSend,
  handleComposerInput,
  handleRetryUserMessage,
  handleSendAction,
  loadDeepReportHistory,
  sendGenieTextMessage,
  sendReportTextMessage,
  stopGenieThinking,
  toggleMessageThinking,
} from './controllers/chat-controller'
import {
  clearCabinetCompletedProgressTimer,
  collectGenerationTaskIds,
  ensureTaskSyncGate,
  flushGenerationProgressSync,
  handleGenerationProgressTap,
  hideCompletedProgressCardAfterView,
  markHubResultOpened,
  openCompletedCabinetProduct,
  openCompletedDeepReport,
  openCompletedSkinAnalysis,
  openCompletedSkinDiary,
  pollActiveGenerationTasks,
  refreshGenerationProgressCards,
  refreshGenerationProgressTask,
  requestGenerationProgressSync,
  resolveCompletedSkinDiaryRecordId,
  restoreGenerationTaskCards,
  scheduleCabinetCompletedProgressDismiss,
  scheduleGenerationProgressRefreshRetry,
  shouldRefreshGenerationProgress,
  startGenerationProgressAnimation,
  startGenerationProgressSubscription,
  stopGenerationProgressAnimation,
  stopGenerationProgressSubscription,
  updateHubResultCard,
} from './controllers/generation-progress-controller'
import {
  HUB_DAILY_GREETING,
  HUB_DAILY_GREETING_MSG_KEY,
  HUB_RELATION_COPY,
  hubDeviceStatusFromList,
  hubDeviceStatusLabel,
  hubResultSourceKind,
  hubTaskSourceKind,
  isHubDailyGreetingMsgKey,
  markHubInfoDismissed,
  markHubTaskViewed,
  readHubDismissedInfoKeys,
  historyRecordIdFromPageUrl,
  mirrorHandoffViewKey,
  pagePathWithoutQuery,
  resolveHubResultOpenTarget,
  type HubDeviceStatus,
  type HubPreamble,
} from '../../utils/hub-entry-state'
import {
  setPendingSkinDiaryOpenRecordId,
  takePendingSkinDiaryOpenRecordId,
} from '../../utils/skin-diary-history-selection'
import {
  mapGenerationProgressToHubFunctionCards,
  overlayHubClientMessages,
  splitHubFunctionCards,
  upsertHubProcessMessages,
  upsertHubResultMessages,
  resultMatchesUnreadTask,
  hubResultCardsMatch,
  dedupeHubResultCards,
  isDismissedHubInfoMessage,
  dedupeHubProcessCards,
  filterProcessCardsCoveredByResults,
  hubProcessMessageKey,
  mapProgressCardToHubFunctionCard,
  type HubFunctionCardView,
} from '../../utils/hub-function-card'
import {
  consumeHubTempReturn,
  rememberHubTempReturn,
} from '../../utils/hub-temp-return'
import {
  hubPlaceholderForPhase,
  hubSuggestionsForPhase,
  hubTurnDisplayLabel,
  isTopicShiftSend,
  mergeHubConversation,
  overlayPersistedHubTurns,
  persistHubTurnsFromMessages,
  readPersistedHubTurns,
  resolveClosedTurnAnchor,
  resultTitlesFromCompletedProgress,
  stripTimeMessages,
  type HubRoundPhase,
} from '../../utils/hub-turn-state'
import { syncCustomTabBarForPage } from '../../utils/skin-diary-tab'
import { sseDiag } from '../../utils/sse-diagnostics'
import { wsManager } from '../../utils/ws-manager'
import {
  createDeferredMessageSync,
  type DeferredMessageSync,
} from '../../utils/deferred-message-sync'
import {
  createLatestRequestGuard,
} from '../../utils/hardware-dialogue-refresh'
import {
  type DeferredTaskSync,
} from '../../utils/deferred-task-sync'
import {
  type TaskChangedEvent,
} from '../../utils/task-realtime-manager'

/** Agent first-token 内部控制标记：历史遗留数据可能带此前缀，展示前必须剥离 */
const FIRST_TOKEN_CONTEXT_PREFIX = '【已发送给用户的第一气泡，可以延续这条消息继续输出】'

/** 与 pages/chat/index 一致，用于 /chat/history */
const MOJING_CHAT_SESSION_STORAGE_KEY = 'mojing-chat-active-session-id'

import {
  accountStorageKey,
  HUB_TAB_BAR_VISUAL_PX,
  HUB_SKELETON_ROW_PX,
  computeHubChromePx,
  hubBottomInsetForPage,
  hubInputBottomPadPx,
  computeMsgListHeights,
  applyFirstAiWelcomeNickname,
  mapHistoryVosToMessages,
  readGenieMessagesCache,
  writeGenieMessagesCache,
  isSkinAnalysisResultCard,
  filterViewedCompletedProgressCards,
  buildGenerationProgressCards,
  FAIRY_AVATAR_SRC,
  REPORT_IMAGE_SRC,
  DEVICE_IMAGE_SRC,
  DEVICE_SHEET_SPARK_ICON,
  DEVICE_SHEET_GEAR_ICON,
  parseSendTimeMs,
  enrichAiBubbleFlags,
  withTimeDividers,
  sortConversationByTime,
  isRtcHardwareDialogueSessionId,
  type ChatMessage,
  type GenerationProgressKind,
  type GenerationProgressCard,
  type GenerationProgressDisplayTarget,
  type DeviceSheetItem,
  type ChatConfig,
} from './session-helpers'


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

export type ChatDetailPageKind = 'hub-tab' | 'stack'

function defineChatDetailPage<T extends WechatMiniprogram.IAnyObject>(
  options: T & ThisType<T & WechatMiniprogram.Page.TrivialInstance>,
): T {
  return options
}

export function createChatDetailPage(kind: ChatDetailPageKind = 'stack') {
  const asHubTab = kind === 'hub-tab'
  return defineChatDetailPage({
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
  _serverHubCards: [] as HubFunctionCardView[],
  _chatAccountId: '',
  _chatAccountVersion: 0,
  _liveDecisionCardTimes: {} as Record<string, number>,
  _dismissedPendingDecisionCardIds: null as unknown as Set<string>,
  _manualStopSending: false,
  _isUnloading: false,
  /** 键盘高度监听回调引用，用于 onHide 时精确注销 */
  _keyboardHeightHandler: null as ((res: WechatMiniprogram.OnKeyboardHeightChangeCallbackResult) => void) | null,
  /** 输入框是否处于焦点；收起后迟到的 height>0 不能再把占位撑回来 */
  _composerFocused: false,
  /** 键盘收起后禁止把压缩视口写进列表基准高度 */
  _composerKeyboardFrozenUntil: 0,
  /** 弹起键盘前的列表静息高度，收起后用来还原，避免空白条 */
  _preKeyboardMsgListViewportPx: 0,
  /** WebSocket 新消息监听卸载函数 */
  _unsubscribeWs: null as (() => void) | null,
  /** SSE 期间合并 messages.changed，结束后只补一次增量同步 */
  _messageSyncGate: null as DeferredMessageSync | null,
  /** SSE 期间合并 task.changed，结束后只补一次权威任务快照 */
  _taskSyncGate: null as DeferredTaskSync | null,
  /** Event Hub SSE 监听卸载函数 */
  /** 页面可见态；开发者工具/快速返回时 onShow 可能连发，用它避免重复注册监听 */
  _pageVisible: false,
  /** 正在调起相册/文件选择器，防止 DevTools/真机触发 onAppHide/onShow 重置当前聊天 */
  _choosingMedia: false,
  /** 中枢已经完成过一次进页引导。从其他页面返回时保留当前轮次，不再重开前置卡。 */
  _hubKeepRoundOnReturn: false,
  _onShowSetupTimer: 0,
  _lastDeviceSheetRefreshAt: 0,
  /** 当前会话 ID，用于分页加载历史 */
  _historySessionId: '',
  /** 魔镜精灵页合并展示的硬件会话 ID */
  _hardwareSegments: [] as HardwareDialogueSegment[],
  _hardwareSegmentExpanded: null as unknown as Set<string>,
  _hardwareSegmentMessages: {} as Record<string, ChatMessageVO[]>,
  _hardwareSegmentCursors: {} as Record<string, string>,
  _hardwareSegmentLoading: null as unknown as Set<string>,
  _hardwareSegmentsCursor: '',
  _hardwareSegmentsMore: false,
  _hardwareSegmentsLoadMore: false,
  _hardwareLiveTurnId: '',
  _hardwareLiveMessages: [] as ChatMessage[],
  /** 本次页面停留期间已完成的硬件轮次，离开后恢复为时段卡。 */
  _hardwareRetainedMessages: [] as ChatMessage[],
  _hardwarePageBaseline: null as Map<string, HardwareDialogueSegment> | null,
  _hardwareLiveSegmentIds: null as unknown as Set<string>,
  _hardwareAppHideHandler: null as (() => void) | null,
  _hardwareShowLatestOnRefresh: false,
  _hardwareCollapseOnConfirm: false,
  _hardwareAccountId: '',
  _hardwareSessionId: '',
  /** 当前展示的硬件消息 msgKey 集合（刷新时整体替换） */
  _hardwareMsgKeys: null as unknown as Set<string>,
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
  /** 已用权威历史换号的 ingress，重放 chunk 直接丢弃 */
  _hardwareSettledIngressIds: null as unknown as Set<string>,
  /** 同一 ingress 已处理的最大 seq，用于丢掉重放包 */
  _hardwareLastSeqByIngress: {} as Record<string, number>,
  /** 只允许最新的历史请求写回页面 */
  _hardwareRefreshGuard: null as unknown as ReturnType<typeof createLatestRequestGuard>,
  /** 首次全量加载期间硬件流式结束触发的刷新被跳过时，标记加载结束后补刷一次 */
  _hardwareRefreshQueued: false,
  /** WebSocket chunk 监听卸载函数 */
  _unsubscribeChunk: null as (() => void) | null,
  /** 待执行的实时同步范围（按事件来源分流，避免 App 消息同步误触发硬件历史整体合并） */
  _syncAppPending: false,
  _syncHardwarePending: false,
  /** 上滑加载锁，防止并发 */
  _loadingMoreLock: false,
  _allowHistoryPullMore: false,
  /** 首次全量历史加载进行中（缓存秒开后后台并行刷新），期间跳过增量刷新避免重复请求 */
  _historyLoadInFlight: null as Promise<void> | null,
  _unsubscribeTaskRealtime: null as (() => void) | null,
  _generationProgressAnimateTimer: 0,
  _generationProgressRefreshRetryTimer: 0,
  _generationProgressPollTimer: 0,
  _generationProgressPollBusy: false,
  _cabinetCompletedProgressTimer: 0,
  _generationProgressRequestSeq: 0,
  _generationRestoreTaskIds: null as unknown as Set<string>,
  _generationProgressDisplayTargets: {} as Record<string, GenerationProgressDisplayTarget>,
  _hubNeedsRebootstrap: false,
  _preparationRequest: 0,
  _preparationAccount: '',
  _preparationInFlightPromise: null as Promise<void> | null,
  _preparationInFlightAccount: '',
  /** 本次停留已开聊或点过查看后，不再把前置提示卡拉回来 */
  _hubPreambleDismissed: false,
  /** 中枢完整时间轴；data.messages 只渲染当前轮窗口或展开后的历史 */
  _hubFullTimeline: [] as ChatMessage[],
  _photoCompactOverrides: {} as Record<string, boolean>,
  _hubWindowStartKey: '',
  _hubViewingHistory: true,
  _hubHistoryStartMs: 0,
  _hubHistoryEndMs: Infinity,
  _hubAppHistoryOldestMs: Infinity,
  _hubEntryBoundaryMs: 0,
  _hubDismissedInfoKeys: null as unknown as Set<string>,
  _hubHistoryGestureReady: false,
  _hubHistoryTouching: false,
  _hubHistoryRequestId: 0,
  _hubMirrorHistory: null as { sessionId: string; page: number; more: boolean; oldest: number } | null,
  /** 用户先离开过列表顶部，才把到顶当成「继续上拉加载历史」 */
  _hubHasLeftListTop: false,
  /** 新轮/进页后的程序化滚动期间，禁止误把 scrolltoupper 当成用户上拉历史。 */
  _hubHistoryRevealBlockedUntil: 0,
  /** 中枢首屏收起的更早消息，上拉时先放出 */
  _hubDeferredHistory: [] as ChatMessage[],
  _hubHistoryTotal: 0,
  /** custom-tab-bar 渲染完成后的真实高度测量定时器 */
  _hubTabBarMeasureTimer: 0,
  /** 输入栏/消息列表真实坐标同步定时器，避免动态建议词遮住消息 */
  _messageListMeasureTimer: 0,
  /** 最近一次渲染后测得的消息列表可用高度；后续状态刷新不得退回估算值 */
  _measuredMsgListViewportPx: 0,
  /** 这份实测高度对应的页头占位；页头显隐变化后必须作废重测 */
  _measuredHubChromePx: 0,

  data: {
    hubReadyResultVisible: false,
    pendingDecisionBanner: null as PendingDecisionBanner | null,
    photoSizes: {} as Record<string, { width: number; height: number }>,
    preparation: null as { skin: boolean; product: boolean; count: number; expanded: boolean } | null,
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
    /** 3.3：由对话 Tab 自动进入，返回时跳过一次自动打开 */
    fromHub: false,
    showFeatureGuide: false,
    guideHasTodayPhoto: false,
    isHubTab: false,
    hubRelationCopy: HUB_RELATION_COPY,
    hubDeviceStatus: 'unbound' as HubDeviceStatus,
    hubDeviceLabel: '未绑定',
    hubEntryState: 'daily' as string,
    hubPreamble: null as HubPreamble | null,
    hubPreviousRound: null as { summary: string; scrollTargetMsgKey: string } | null,
    hubPreambleExpanded: false,
    /** 镜端完成对话后首次进入时的摘要卡；不复述完整逐字稿。 */
    hubHardwareHandoff: null as HardwareDialogueHandoff | null,
    hubHardwareHandoffExpanded: false,
    hardwareSegmentsMore: false,
    hardwareSegmentsLoading: false,
    hubSuggestions: [] as string[],
    hubHistoryRefreshing: false,
    hubRoundPhase: 'open' as HubRoundPhase,
    hubViewingHistory: true,
    hubBootstrapLoading: false,
    hubBootstrapFailed: false,
    hubBottomInsetPx: 0,
    /** 非中枢页面仍使用输入框上方的生成进度条；中枢页面改由消息流承载 */
    generationProgressCards: [] as GenerationProgressCard[],
    /** 兼容旧模板的过程卡数据；中枢页面实际渲染到 messages */
    hubFunctionCards: [] as HubFunctionCardView[],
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
    if (asHubTab) {
      options = { ...options, type: 'genie', from: 'hub' }
    }
    this._isUnloading = false
    this._chatAccountId = getAccessToken() ? String(getStoredUserId() || '') : ''
    this._serverHubCards = []
    this._hardwareSegmentExpanded = new Set<string>()
    this._hardwareSegmentLoading = new Set<string>()
    this._hardwareLiveSegmentIds = new Set<string>()
    this._hardwareMsgKeys = new Set<string>()
    this._hardwareSettledIngressIds = new Set<string>()
    this._hardwareRefreshGuard = createLatestRequestGuard()
    this._generationRestoreTaskIds = new Set<string>()
    this._skinAnalysisOpeningTaskIds = new Set<string>()
    this._hubPreambleDismissed = false
    this._hubNeedsRebootstrap = false
    this._hubFullTimeline = []
    this._photoCompactOverrides = {}
    this._hubWindowStartKey = ''
    this._hubViewingHistory = true
    this._hubHistoryStartMs = 0
    this._hubHistoryEndMs = Infinity
    this._hubMirrorHistory = null
    this._hubAppHistoryOldestMs = Infinity
    this._hubHistoryGestureReady = false
    this._hubEntryBoundaryMs = Date.now()
    this._hubDismissedInfoKeys = new Set(readHubDismissedInfoKeys())
    this._hubHasLeftListTop = false
    this._hubHistoryRevealBlockedUntil = 0
    this._hubDeferredHistory = []
    this._hubHistoryTotal = 0
    this._resetHardwarePeriods()
    this._listenHardwareAppHide()
    this._hardwareRefreshQueued = false
    this._hardwareRefreshGuard.invalidate()
    this._hardwareAwaitingPersistence = false
    this._hardwarePendingTurn = null
    this._hardwareLastChunkAt = 0
    this._hardwareStreamText = ''
    this._hardwareUserText = ''
    this._streamingHardwareKey = ''
    this._hardwareSettledIngressIds = new Set()
    this._hardwareLastSeqByIngress = {}
    // 开发阶段开启 SSE 首 Token 延迟诊断（上线前可删除此行）
    sseDiag.enable()
    const type = (options.type || 'genie') as string
    const config = chatConfig[type] || chatConfig.genie
    const win = getSafeWindowInfo()
    const { statusBarHeight, safeArea, screenHeight, windowWidth: ww } = win
    const windowWidth = typeof ww === 'number' ? ww : 375
    const safeAreaBottom = safeArea ? screenHeight - safeArea.bottom : 24

    let navRightPadding = 104
    try {
      const menu = wx.getMenuButtonBoundingClientRect?.()
      if (
        menu &&
        typeof menu.left === 'number' &&
        Number.isFinite(menu.left) &&
        menu.left > 0 &&
        menu.left < windowWidth - 20
      ) {
        navRightPadding = Math.max(16, Math.round(windowWidth - menu.left + 8))
      }
    } catch (err) { console.debug('[session-page]', err) }

    const isGenie = type === 'genie'
    const genieLoggedIn = USE_LOCAL_PRIVATE_MODE ? true : Boolean(getAccessToken())
    const genieChatNeedLogin = USE_LOCAL_PRIVATE_MODE ? false : (isGenie && !genieLoggedIn)
    const fromHub = isGenie && String(options.from || '') === 'hub'
    const generationProgressCards = isGenie && genieLoggedIn
      ? buildGenerationProgressCards(null)
      : []
    const initialHubBottomInsetPx = hubBottomInsetForPage(fromHub, asHubTab)
    const { msgListHeightPx, msgListBaseHeightPx: initialMsgListBase } = computeMsgListHeights(
      win,
      hubInputBottomPadPx(fromHub, Math.max(safeAreaBottom, 8)),
      false,
      type,
      fromHub ? false : generationProgressCards.length > 0,
      fromHub ? initialHubBottomInsetPx + HUB_SKELETON_ROW_PX : 0,
      fromHub
        ? splitHubFunctionCards(mapGenerationProgressToHubFunctionCards(generationProgressCards)).processCards.length
        : 0,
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
      fromHub,
      ...(fromHub && isGenie
        ? {
          title: '魔镜',
          placeholder: hubPlaceholderForPhase('open'),
          hubSuggestions: hubSuggestionsForPhase('open'),
        }
        : {}),
      isHubTab: asHubTab,
      hubBootstrapLoading: fromHub && genieLoggedIn,
      hubBottomInsetPx: initialHubBottomInsetPx,
      historyLoading:
        (isGenie && genieLoggedIn) ||
        (type === 'report' && Boolean(getAccessToken())),
      generationProgressCards,
      hubFunctionCards: [],
      deviceList: [],
      inputCanSend: false,
      reportId,
    })

    // 魔镜精灵：已登录才拉历史；未登录仅展示登录引导
    if (isGenie && genieLoggedIn) {
      wx.nextTick(() => {
        if (this._isUnloading) return
        this.startGenerationProgressSubscription()
        void this.loadChatHistoryForGenie()
        if (fromHub) void this.refreshHubBootstrap()
      })
    }
    // 深度报告：加载历史对话
    if (type === 'report' && getAccessToken()) {
      wx.nextTick(() => {
        if (this._isUnloading) return
        void this.loadDeepReportHistory()
      })
    }

    const rm = wx.getRecorderManager()
    this._recorderManager = rm
    rm.onStart(() => {
      if (this._isUnloading || !this._pageVisible) return
      if (!this._voiceFingerDown) {
        try {
          rm.stop()
        } catch (err) { console.debug('[session-page]', err) }
        return
      }
      this._voiceRecordStarted = true
      this._voiceStartPending = false
      this.setData({ voiceRecording: true })
      wx.showToast({ title: '正在录音…', icon: 'none', duration: 60000 })
    })
    rm.onStop((res) => {
      if (this._isUnloading || !this._pageVisible) return
      this._onRecorderManagerStop(res)
    })
    rm.onError((err) => {
      if (this._isUnloading || !this._pageVisible) return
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

  onReady() {
    if (asHubTab && this.data.fromHub) {
      this._scheduleHubTabBarInsetSync(0)
    }
    this._scheduleMessageListViewportSync(0)
  },

  shouldShowGenerationProgressStrip(): boolean {
    return (
      this.data.type === 'genie' &&
      !this.data.fromHub &&
      !this.data.genieChatNeedLogin &&
      (this.data.generationProgressCards || []).length > 0
    )
  },

  _isDismissedTaskCard(card?: { cardKind?: string; taskId?: string; cardId?: string; failed?: boolean; status?: string }): boolean {
    return isCardDismissedForHost(this, card)
  },

  _visibleProgressCards(cards: GenerationProgressCard[]): GenerationProgressCard[] {
    cards = cards.filter((card) => !this._isDismissedTaskCard(card))
    if (!this.data.fromHub) return filterViewedCompletedProgressCards(cards)
    const existing = this._hubWorkingMessages()
    return cards.filter((card) => {
      if (card.status !== 'completed' && card.status !== 'failed') return true
      const view = mapProgressCardToHubFunctionCard(card)
      if (!view || view.cardKind !== 'result') return true
      return !existing.some((item) => (
        item.role === 'hub_result' && hubResultCardsMatch(item.hubResultCard, view)
      ))
    })
  },

  _rememberHubCardReturn(card?: GenerationProgressCard) {
    if (!this.data.fromHub || !card?.kind) return
    rememberHubTempReturn({
      sourceKind: card.kind,
      taskId: card.taskId,
      reportId: card.reportId,
    })
  },

  _forgetHubTempReturn() {
    consumeHubTempReturn()
  },

  _agentReturnQuery(): string {
    return this.data.fromHub ? '&from=agent' : ''
  },

  _progressUi(cards: GenerationProgressCard[], baseMessages?: ChatMessage[]) {
    return buildHubProgressUi(this, cards, baseMessages)
  },

  _rememberServerHubCard(view: HubFunctionCardView) {
    rememberServerHubCard(this, view)
  },

  _resetServerHubCardsFromMessages(messages: ChatMessage[]) {
    this._serverHubCards = []
    ;(messages || []).forEach((item) => {
      const occurredAtMs = Number(item.sentAtMs) || 0
      if (item.hubFunctionCard?.fromServer) {
        this._rememberServerHubCard(occurredAtMs > 0
          ? { ...item.hubFunctionCard, occurredAtMs: item.hubFunctionCard.occurredAtMs || occurredAtMs }
          : item.hubFunctionCard)
      }
      if (item.hubResultCard?.fromServer) {
        this._rememberServerHubCard(occurredAtMs > 0
          ? { ...item.hubResultCard, occurredAtMs: item.hubResultCard.occurredAtMs || occurredAtMs }
          : item.hubResultCard)
      }
    })
  },

  _withServerHubCards(messages: ChatMessage[]): ChatMessage[] {
    return withServerHubCards(this, messages)
  },

  _applyServerFunctionCard(raw: unknown, occurredAtMs = 0) {
    applyServerFunctionCard(this, raw, occurredAtMs)
  },

  _resolveProgressCardFromTap(e: WechatMiniprogram.TouchEvent): GenerationProgressCard | undefined {
    const kind = String(e.currentTarget.dataset.kind || '') as GenerationProgressKind
    if (kind !== 'deep-report' && kind !== 'skin-diary' && kind !== 'skincare-cabinet') return undefined
    const taskId = String(e.currentTarget.dataset.taskId || '').trim()
    const reportId = String(e.currentTarget.dataset.reportId || '').trim()
    const resultId = String(e.currentTarget.dataset.resultId || '').trim()
    const msgKey = String(e.currentTarget.dataset.msgKey || '').trim()
    const host = msgKey
      ? (this.data.messages || []).find((item) => item.msgKey === msgKey)
      : undefined
    const resultCard = host?.hubResultCard
    if (resultCard?.cardKind === 'result') {
      if (resultCard.sourceKind === 'skin-analysis') return undefined
      return {
        kind: resultCard.sourceKind,
        title: resultCard.title,
        label: resultCard.title,
        progress: 100,
        tone: resultCard.sourceKind === 'deep-report' ? 'deep' : resultCard.sourceKind === 'skin-diary' ? 'diary' : 'cabinet',
        status: 'completed',
        taskId: resultCard.taskId || taskId,
        reportId: resultCard.reportId || reportId,
        resultId: resultCard.resultId || resultId,
        interactive: true,
      }
    }
    const cards = this.data.generationProgressCards || []
    const byTask = taskId ? cards.find((item) => item.taskId === taskId) : undefined
    if (byTask) return byTask
    const hostTask = host?.hubFunctionCard
    if (hostTask?.cardKind === 'task' && hostTask.failed) return undefined
    const byKind = cards.find((item) => item.kind === kind)
    if (byKind && host?.role !== 'hub_result') return byKind
    if (!taskId && !reportId && !resultId && !resultCard) return undefined
    return {
      kind,
      title: kind === 'deep-report' ? '深度报告' : kind === 'skin-diary' ? '肌肤日记' : '护肤品识别',
      label: '',
      progress: 100,
      tone: kind === 'deep-report' ? 'deep' : kind === 'skin-diary' ? 'diary' : 'cabinet',
      status: 'completed',
      taskId,
      reportId,
      resultId,
      interactive: true,
    }
  },

  _withHubResultMessages(serverMessages: ChatMessage[]): ChatMessage[] {
    const previousPhotos = this._hubWorkingMessages().filter((message) => message.imageUrl)
    serverMessages = serverMessages.map((message) => {
      if (!message.imageUrl) return message
      const previous = previousPhotos.find((photo) => photo.msgKey === message.msgKey)
      return previous ? { ...message, photoTaskId: previous.photoTaskId, photoDecisionId: previous.photoDecisionId } : message
    })
    const cached = readHubResultCache(String(getStoredUserId() || ''), this._historySessionId || '')
    const overlaid = applyHubResultCacheTimes(
      overlayHubClientMessages(serverMessages, this._hubWorkingMessages()),
      cached,
    )
    const withTurns = overlayPersistedHubTurns(overlaid, readPersistedHubTurns(this._historySessionId || ''))
    this._resetServerHubCardsFromMessages(withTurns)
    const views = mapGenerationProgressToHubFunctionCards(this.data.generationProgressCards)
    const { processCards } = splitHubFunctionCards(views)
    const serverProcess = (this._serverHubCards || []).filter((item) => item.cardKind !== 'result' && !this._isDismissedTaskCard(item))
    const serverResults = (this._serverHubCards || []).filter((item) => item.cardKind === 'result')
    const allResults = dedupeHubResultCards(serverResults)
    const withProcessCards = upsertHubProcessMessages(
      withTurns.filter((item) => !isDismissedHubInfoMessage(item, this._hubDismissedInfoKeys)),
      filterProcessCardsCoveredByResults(dedupeHubProcessCards([...processCards, ...serverProcess]), allResults)
        .filter((card) => !isDismissedHubInfoMessage({
          role: 'hub_card',
          msgKey: hubProcessMessageKey(card),
          hubFunctionCard: card,
        }, this._hubDismissedInfoKeys)),
    )
    return withTimeDividers(
      enrichAiBubbleFlags(
        upsertHubResultMessages(sortConversationByTime(withProcessCards), allResults),
        { genieSending: false },
      ),
    )
  },

  _hubProcessCardCount(cards: GenerationProgressCard[]): number {
    // 中枢过程卡位于 scroll-view，不占用底部 input-bar 的高度。
    void cards
    return 0
  },

  _msgListHeightsDataForInputStrip(
    hasPendingPhoto: boolean,
    hasGenerationProgressOverride?: boolean,
    hubFunctionCardCountOverride?: number,
  ): { msgListHeightPx: number; msgListBaseHeightPx: number } {
    const hasGenerationProgress = this.data.fromHub
      ? false
      : hasGenerationProgressOverride !== undefined
        ? hasGenerationProgressOverride
        : this.shouldShowGenerationProgressStrip()
    const hubFunctionCardCount = this.data.fromHub
      ? (hubFunctionCardCountOverride !== undefined
        ? hubFunctionCardCountOverride
        : (this.data.hubFunctionCards || []).length)
      : 0
    const win = getSafeWindowInfo()
    const { msgListBaseHeightPx: baseH } = computeMsgListHeights(
      win,
      hubInputBottomPadPx(this.data.fromHub, this.data.safeAreaBottom),
      hasPendingPhoto,
      this.data.type,
      hasGenerationProgress,
      computeHubChromePx(this.data),
      hubFunctionCardCount,
    )
    const kb = this.data.keyboardBottom || 0
    const measuredBase = kb <= 0 && this._isComposerKeyboardSettling() && this._preKeyboardMsgListViewportPx > 0
      ? this._preKeyboardMsgListViewportPx
      : this._measuredMsgListViewportPx > 0
        ? this._measuredMsgListViewportPx
        : baseH
    return {
      msgListBaseHeightPx: measuredBase,
      msgListHeightPx: kb > 0 ? Math.max(100, measuredBase - kb) : measuredBase,
    }
  },

  _dismissHubPreamble(force = false) {
    if (!this.data.fromHub) return
    if (!force && this.data.hubPreamble?.kind === 'result_ready') return
    this._hubPreambleDismissed = true
    const hasChromeMessage = this._hubWorkingMessages().some((item) => (
      isHardwareDialogueHandoffMsgKey(item.msgKey) || isHubDailyGreetingMsgKey(item.msgKey)
    ))
    if (!this.data.hubPreamble && !this.data.hubPreambleExpanded && !this.data.hubHardwareHandoff && !hasChromeMessage) return
    this._measuredMsgListViewportPx = 0
    this._preKeyboardMsgListViewportPx = 0
    this._measuredHubChromePx = 0
    const hubPatch = {
      hubPreamble: null as HubPreamble | null,
      hubPreviousRound: null as { summary: string; scrollTargetMsgKey: string } | null,
      hubPreambleExpanded: false,
      hubHardwareHandoff: null as HardwareDialogueHandoff | null,
      hubHardwareHandoffExpanded: false,
    }
    const nextMessages = this._hubWorkingMessages().filter((item) => (
      !isHardwareDialogueHandoffMsgKey(item.msgKey) && !isHubDailyGreetingMsgKey(item.msgKey)
    ))
    if (
      isHardwareDialogueHandoffMsgKey(this._hubWindowStartKey)
      || isHubDailyGreetingMsgKey(this._hubWindowStartKey)
    ) {
      this._hubWindowStartKey = ''
    }
    this._setMessages(nextMessages, {
      ...hubPatch,
      ...this._hubLayoutFrom(hubPatch),
    }, () => {
      this._scheduleMessageListViewportSync(0)
    })
  },

  _activeHardwareHandoff(): HardwareDialogueHandoff | null {
    if (!this.data.fromHub || this._hubPreambleDismissed || this._hubViewingHistory) return null
    return null
  },

  /** 首屏只承接镜端最后一条有效回复，完整逐字稿仍留在镜端会话中。 */
  _ensureHubHardwareHandoffMessage(
    messages: ChatMessage[],
    handoff?: HardwareDialogueHandoff | null,
  ): ChatMessage[] {
    if (!this.data.fromHub || this._hubPreambleDismissed || !handoff) {
      return messages.filter((item) => !isHardwareDialogueHandoffMsgKey(item.msgKey))
    }
    const msgKey = hardwareDialogueHandoffMsgKey(handoff.sessionId)
    const timeline = messages.filter((item) => (
      !isHardwareDialogueHandoffMsgKey(item.msgKey) || item.msgKey === msgKey
    ))
    if (timeline.some((item) => item.msgKey === msgKey)) return timeline
    return [
      ...timeline,
      {
        role: 'ai',
        msgKey,
        content: handoff.preview,
        sentAtMs: handoff.activityMs,
      },
    ]
  },

  _injectHubHardwareHandoffMessage(handoff?: HardwareDialogueHandoff | null) {
    const active = handoff || this._activeHardwareHandoff()
    if (!active) return
    const msgKey = hardwareDialogueHandoffMsgKey(active.sessionId)
    this._hubWindowStartKey = msgKey
    this._setMessages(this._ensureHubHardwareHandoffMessage(this._hubWorkingMessages(), active), {
      scrollToId: '',
    })
  },

  _ensureHubDailyGreetingMessage(messages: ChatMessage[]): ChatMessage[] {
    const dailyChrome = this.data.fromHub
      && !this._hubPreambleDismissed
      && !this._hubViewingHistory
      && this.data.hubEntryState === 'daily'
      && !this._activeHardwareHandoff()
    if (!dailyChrome) {
      return messages.filter((item) => !isHubDailyGreetingMsgKey(item.msgKey))
    }
    if (messages.some((item) => isHubDailyGreetingMsgKey(item.msgKey))) return messages
    return [
      ...messages,
      {
        role: 'ai',
        msgKey: HUB_DAILY_GREETING_MSG_KEY,
        content: HUB_DAILY_GREETING,
        sentAtMs: Date.now(),
      },
    ]
  },

  _hubWorkingMessages(): ChatMessage[] {
    if (this._hubFullTimeline.length) return this._hubFullTimeline
    return stripTimeMessages(this.data.messages as ChatMessage[])
  },

  _hubPersistTurns() {
    persistHubTurnsFromMessages(this._historySessionId || '', this._hubWorkingMessages())
  },

  _publishHubMessages(
    full: ChatMessage[],
    extra?: Record<string, unknown>,
    callback?: () => void,
  ) {
    publishHubMessages(this, full, extra, callback)
  },

  _setMessages(
    messages: ChatMessage[],
    extra?: Record<string, unknown>,
    callback?: () => void,
  ) {
    if (!(this.data.fromHub && this.data.type === 'genie')) {
      const nextVisible = this.data.type === 'genie' ? withTimeDividers(this._composeHardwareMessages(stripTimeMessages(messages))) : messages
      const nextBanner = this.data.type === 'genie'
        ? derivePendingDecisionBanner(nextVisible, nextVisible, this._dismissedPendingDecisionCardIds)
        : null
      this.setData({ messages: nextVisible, pendingDecisionBanner: nextBanner, ...(extra || {}) }, callback)
      return
    }
    const previousWindow = stripTimeMessages(this.data.messages as ChatMessage[]).filter((item) => !isHardwarePresentationMessage(item))
    const merged = mergeHubConversation(this._hubWorkingMessages(), messages.filter((item) => !isHardwarePresentationMessage(item)), previousWindow)
    this._publishHubMessages(merged, extra, callback)
  },

  _applyProgressUi(
    cards: GenerationProgressCard[],
    baseMessages?: ChatMessage[],
    extra?: Record<string, unknown>,
    callback?: () => void,
  ) {
    const ui = this._progressUi(cards, baseMessages)
    if (!(this.data.fromHub && this.data.type === 'genie')) {
      this.setData({ ...ui, ...(extra || {}) }, callback)
      return
    }
    const { messages, ...rest } = ui
    this._setMessages(messages || this._hubWorkingMessages(), { ...rest, ...(extra || {}) }, callback)
  },

  _presentHubEntryMessages(messages: ChatMessage[], extra?: Record<string, unknown>) {
    const full = stripTimeMessages(messages)
    this._hubViewingHistory = true
    this._hubHasLeftListTop = false
    this._hubHistoryRevealBlockedUntil = 0
    this._hubFullTimeline = full
    this._hubEntryBoundaryMs = Date.now()
    this._hubDismissedInfoKeys = new Set(readHubDismissedInfoKeys())
    this._hubWindowStartKey = ''
    this._hubDeferredHistory = []
    this._publishHubMessages(full, extra, () => {
      this._scheduleMessageListViewportSync(0)
    })
  },

  _hubLayoutFrom(partial: Record<string, unknown>): {
    msgListHeightPx: number
    msgListBaseHeightPx: number
    hubBottomInsetPx: number
  } {
    const merged = { ...this.data, ...partial } as typeof this.data
    const hubBottomInsetPx = merged.fromHub
      ? Math.max(
        0,
        Number(merged.hubBottomInsetPx) || hubBottomInsetForPage(merged.fromHub, merged.isHubTab),
      )
      : 0
    const hasGenerationProgress =
      !merged.fromHub && (merged.generationProgressCards || []).length > 0
    const hubFunctionCardCount = merged.fromHub
      ? (merged.hubFunctionCards || []).length
      : 0
    const win = getSafeWindowInfo()
    const chromePx = computeHubChromePx({ ...merged, hubBottomInsetPx })
    if (
      this._measuredMsgListViewportPx > 0
      && Math.abs(chromePx - this._measuredHubChromePx) > 1
      && !this._isComposerKeyboardSettling()
    ) {
      this._measuredMsgListViewportPx = 0
      this._preKeyboardMsgListViewportPx = 0
    }
    const { msgListBaseHeightPx: baseH } = computeMsgListHeights(
      win,
      hubInputBottomPadPx(merged.fromHub, merged.safeAreaBottom),
      (merged.pendingImages || []).length > 0,
      merged.type,
      hasGenerationProgress,
      chromePx,
      hubFunctionCardCount,
    )
    const kb = merged.keyboardBottom || 0
    const measuredBase = kb <= 0 && this._isComposerKeyboardSettling() && this._preKeyboardMsgListViewportPx > 0
      ? this._preKeyboardMsgListViewportPx
      : this._measuredMsgListViewportPx > 0
        ? this._measuredMsgListViewportPx
        : baseH
    return {
      msgListBaseHeightPx: measuredBase,
      msgListHeightPx: kb > 0 ? Math.max(100, measuredBase - kb) : measuredBase,
      hubBottomInsetPx,
    }
  },

  _scheduleHubTabBarInsetSync(delayMs = 0) {
    if (!asHubTab || !this.data.fromHub) return
    if (this._hubTabBarMeasureTimer) {
      clearTimeout(this._hubTabBarMeasureTimer)
    }
    this._hubTabBarMeasureTimer = setTimeout(() => {
      this._hubTabBarMeasureTimer = 0
      this._syncHubTabBarInset()
    }, Math.max(0, delayMs)) as unknown as number
  },

  _syncHubTabBarInset() {
    if (!asHubTab || !this.data.fromHub || this._isUnloading) return
    const page = this as unknown as {
      getTabBar?: () => WechatMiniprogram.Component.TrivialInstance | undefined
    }
    const tabBar = typeof page.getTabBar === 'function' ? page.getTabBar() : undefined
    if (!tabBar) return
    wx.createSelectorQuery()
      .in(tabBar)
      .select('.hub-tabs--cover')
      .boundingClientRect((rect) => {
        if (!rect || this._isUnloading) return
        const measured = Math.ceil(Number(rect.height) || 0)
        if (measured <= 0) return
        const hubBottomInsetPx = Math.max(HUB_TAB_BAR_VISUAL_PX, measured)
        if (Math.abs(hubBottomInsetPx - this.data.hubBottomInsetPx) < 1) return
        this.setData(this._hubLayoutFrom({ hubBottomInsetPx }), () => {
          this._scheduleMessageListViewportSync(0)
        })
      })
      .exec()
  },

  /**
   * 用渲染后的真实坐标校正消息列表高度。
   *
   * 中枢页的建议词、输入框边框和安全区都可能受基础库/机型影响，
   * 只用 TS 常量估算时会把 scroll-view 算得过高，最后一条消息就会
   * 被 fixed input-bar 盖住。中枢页始终占满输入栏上方空间，消息仍从
   * 顶部正常排列；否则缩短 scroll-view 会裁掉消息并露出大块页面白底。
   */
  _scheduleMessageListViewportSync(delayMs = 0) {
    if (this._messageListMeasureTimer) {
      clearTimeout(this._messageListMeasureTimer)
    }
    this._messageListMeasureTimer = setTimeout(() => {
      this._messageListMeasureTimer = 0
      this._syncMessageListViewport()
    }, Math.max(0, delayMs)) as unknown as number
  },

  _syncMessageListViewport() {
    if (this._isUnloading || this.data.type === 'device' || this.data.genieChatNeedLogin) return
    wx.nextTick(() => {
      if (this._isUnloading || this.data.type === 'device' || this.data.genieChatNeedLogin) return
      wx.createSelectorQuery()
        .select('.msg-list')
        .fields({ rect: true, scrollOffset: true })
        .select('.msg-list-tail-gap')
        .boundingClientRect()
        .select('.input-bar')
        .boundingClientRect()
        .exec((rects) => {
          if (this._isUnloading) return
          const list = rects?.[0] as (WechatMiniprogram.BoundingClientRectCallbackResult & { scrollTop?: number }) | undefined
          const tail = rects?.[1] as WechatMiniprogram.BoundingClientRectCallbackResult | undefined
          const bar = rects?.[2] as WechatMiniprogram.BoundingClientRectCallbackResult | undefined
          if (!list || !bar || !Number.isFinite(list.top) || !Number.isFinite(bar.top)) return
          const availableHeight = Number(bar.top) - Number(list.top)
          // 节点短暂重排时可能拿到反向坐标；不要用兜底高度覆盖正常布局。
          if (!Number.isFinite(availableHeight) || availableHeight <= 0) return
          const scrollTop = Number(list.scrollTop) || 0
          const contentHeight = tail && Number.isFinite(tail.bottom)
            ? Number(tail.bottom) - Number(list.top) + scrollTop
            : availableHeight
          const measuredHeight = this.data.fromHub
            ? Math.max(1, Math.floor(availableHeight))
            : Math.max(
              1,
              Math.floor(Math.min(availableHeight, Math.max(1, contentHeight))),
            )
          const keyboardBottom = this.data.keyboardBottom || 0
          const keyboardSettling = this._isComposerKeyboardSettling()
          if (keyboardSettling) {
            // 键盘动画未结束时只跟着输入栏校正列表高度，绝不改静息基准。
            if (keyboardBottom > 0) {
              const nextHeight = Math.max(100, measuredHeight)
              if (Math.abs(nextHeight - this.data.msgListHeightPx) > 1) {
                this.setData({ msgListHeightPx: nextHeight })
              }
            }
            return
          }
          const restBaseline = this._preKeyboardMsgListViewportPx
          // 仅在键盘刚收起恢复期、视口仍偏矮时保留弹起前高度；
          // 正常静息态下底栏增高（如快捷芯片/待传图出现）或键盘打开态必须允许列表收缩，避免末尾消息被输入栏遮挡。
          if (keyboardBottom === 0 && restBaseline > 0 && measuredHeight + 32 < restBaseline) {
            return
          }
          if (keyboardBottom === 0) {
            this._measuredMsgListViewportPx = measuredHeight
            this._measuredHubChromePx = computeHubChromePx(this.data)
            if (this._preKeyboardMsgListViewportPx > 0) {
              this._preKeyboardMsgListViewportPx = measuredHeight
            }
          }
          const nextBase = keyboardBottom > 0
            ? this.data.msgListBaseHeightPx
            : this._measuredMsgListViewportPx
          const nextHeight = keyboardBottom > 0
            ? Math.max(100, measuredHeight)
            : measuredHeight
          const updates: Record<string, number> = {}
          if (Math.abs(nextHeight - this.data.msgListHeightPx) > 1) {
            updates.msgListHeightPx = nextHeight
          }
          if (keyboardBottom === 0 && Math.abs(nextBase - this.data.msgListBaseHeightPx) > 1) {
            updates.msgListBaseHeightPx = nextBase
          }
          if (Object.keys(updates).length) {
            this.setData(updates, () => {
              // 高度变小后 scroll-view 可能保留旧 scrollTop；重新触发尾部锚点，
              // 否则最后一张结果卡仍可能停在输入栏后面。
              if (
                keyboardBottom === 0 &&
                this.data.fromHub &&
                this.data.messages.length > 0 &&
                this.data.scrollToId === 'msg-list-tail-anchor'
              ) {
                this.setData({ scrollToId: '' }, () => {
                  this.setData({ scrollToId: 'msg-list-tail-anchor' })
                })
              }
            })
          }
        })
    })
  },

  startGenerationProgressSubscription() {
    startGenerationProgressSubscription(this)
  },

  shouldRefreshGenerationProgress(event: TaskChangedEvent | undefined) {
    return shouldRefreshGenerationProgress(event)
  },

  stopGenerationProgressSubscription() {
    stopGenerationProgressSubscription(this)
  },

  _ensureTaskSyncGate(): DeferredTaskSync {
    return ensureTaskSyncGate(this)
  },

  _requestGenerationProgressSync(taskId?: string) {
    requestGenerationProgressSync(this, taskId)
  },

  _flushGenerationProgressSync() {
    flushGenerationProgressSync(this)
  },

  _scheduleGenerationProgressRefreshRetry() {
    scheduleGenerationProgressRefreshRetry(this)
  },

  startGenerationProgressAnimation() {
    startGenerationProgressAnimation(this)
  },

  stopGenerationProgressAnimation() {
    stopGenerationProgressAnimation(this)
  },

  _collectGenerationTaskIds(messages?: ChatMessage[]): Set<string> {
    return collectGenerationTaskIds(this, messages)
  },

  async _restoreGenerationTaskCards(taskIds: Set<string>, snapshots: Array<{
    taskId?: string; card?: Record<string, unknown>; createdAt?: string; updatedAt?: string; status?: string
  }>) {
    return restoreGenerationTaskCards(this, taskIds, snapshots)
  },

  async _pollActiveGenerationTasks() {
    return pollActiveGenerationTasks(this)
  },

  async refreshGenerationProgressTask(taskId: string) {
    return refreshGenerationProgressTask(this, taskId)
  },

  async refreshGenerationProgressCards() {
    return refreshGenerationProgressCards(this)
  },

  onUnload() {
    this._isUnloading = true
    if (this.data.type === 'genie') {
      writeGenieMessagesCache(this.data.fromHub ? this._hubWorkingMessages() : (this.data.messages as ChatMessage[]))
    }
    if (this._hardwareAppHideHandler) {
      if (typeof wx.offAppHide === 'function') {
        wx.offAppHide(this._hardwareAppHideHandler)
      }
      this._hardwareAppHideHandler = null
    }
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
      this._onShowSetupTimer = 0
    }
    if (this._hubTabBarMeasureTimer) {
      clearTimeout(this._hubTabBarMeasureTimer)
      this._hubTabBarMeasureTimer = 0
    }
    if (this._messageListMeasureTimer) {
      clearTimeout(this._messageListMeasureTimer)
      this._messageListMeasureTimer = 0
    }
    this._activeAiStream?.destroy()
    this._activeAiStream = null
    try { this._activeSseTask?.abort() } catch (err) { console.debug('[session-page]', err) }
    this._activeSseTask = null
    this._hardwareRefreshGuard.invalidate()
    this.stopGenerationProgressSubscription()
    wx.hideToast()
    try {
      if (this._voiceRecordStarted && this._recorderManager) {
        this._recorderManager.stop()
      }
    } catch (err) { console.debug('[session-page]', err) }
    this._voiceRecordStarted = false
    this._voiceFingerDown = false
    this._voiceStartPending = false
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
      this._keyboardHeightHandler = null
    }
    this._resetComposerKeyboardInset()
    this._teardownRealtimeListeners()
  },

  _onRecorderManagerStop(res: { tempFilePath: string; duration: number; fileSize?: number }) {
    handleRecorderStop(this, res)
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
    beginVoiceTouch(this)
  },

  onVoiceTouchEnd() {
    endVoiceTouch(this)
  },

  onVoiceTouchCancel() {
    this.onVoiceTouchEnd()
  },

  /**
   * GET /chat/history —— 需登录；sessionId 来自缓存或会话列表。
   * 若此前仅在 chat 首页而未写入 sessionId，会先 listSessions 再拉历史。
   */
  async loadChatHistoryForGenie() {
    this._syncChatAccount()
    console.log('开始拉取历史记录')
    const loadStartedAt = Date.now()
    const loadAccountId = String(getStoredUserId() || '')
    const accountVersion = this._chatAccountVersion
    const loadPromise = (async () => {
      try {
        // 1) 先渲染本地缓存（若有）：首屏秒开，随后后台并行刷新
        const cached = readGenieMessagesCache()
        if (cached?.messages?.length) {
          // 旧缓存里可能已经保存了由 Date.now() 兜底生成的时间分隔；
          // 先去掉分隔并按修正后的消息时间重建，避免首屏继续显示错误的当前时间。
          const cachedBaseMessages = cached.messages.filter((item) => (
            item.role !== 'time' &&
            // Old versions cached lifecycle rows as a single space.  Never
            // flash that stale blank bubble before the server refresh arrives.
            (item.role !== 'ai' || Boolean(String(item.content || '').trim()))
          ))
          const cachedMessages = this.data.fromHub
            ? this._withHubResultMessages(cachedBaseMessages)
            : withTimeDividers(sortConversationByTime(cachedBaseMessages))
          if (this.data.fromHub) {
            this._presentHubEntryMessages(cachedMessages, { historyLoading: false })
            void this.refreshPreparation()
          } else {
            this.setData({
              messages: cachedMessages,
              pendingDecisionBanner: derivePendingDecisionBanner(
                cachedMessages,
                cachedMessages,
                this._dismissedPendingDecisionCardIds,
              ),
              historyLoading: false,
              scrollToId: `msg-${cachedMessages.length - 1}`,
            }, () => {
              this._scheduleMessageListViewportSync(0)
            })
          }
        } else {
          this.setData({ historyLoading: true })
        }

        let sessionId = ''
        try {
          const s = wx.getStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY))
          if (typeof s === 'string' && s) sessionId = s
        } catch (err) { console.debug('[session-page]', err) }

        if (!sessionId && USE_LOCAL_PRIVATE_MODE) {
          sessionId = 'local_main_session'
          try {
            wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sessionId)
          } catch (err) { console.debug('[session-page]', err) }
        }

        if (!sessionId) {
          const listRes = await ChatApi.listSessions(
            { pageNo: 1, pageSize: 10, type: 0 },
            { showLoading: false, showError: false, auth: true },
          )
          if (loadAccountId !== String(getStoredUserId() || '') || accountVersion !== this._chatAccountVersion) return
          if (listRes.code === 0 && listRes.data?.list?.length) {
            const first = listRes.data.list.find((x) => x.sessionId)
            sessionId = first?.sessionId || ''
            if (sessionId) {
              try {
                wx.setStorageSync(accountStorageKey(MOJING_CHAT_SESSION_STORAGE_KEY), sessionId)
              } catch (err) { console.debug('[session-page]', err) }
            }
          }
        }

        if (!sessionId) {
          if (USE_LOCAL_PRIVATE_MODE) {
            sessionId = 'local_main_session'
          } else {
            console.warn('[chat-detail] 无可用 sessionId，展示空会话')
            this.setData({ historyLoading: false }, () => {
              this._scheduleMessageListViewportSync(0)
            })
            this._tryConsumeSkincareRecognizePendingImage()
            return
          }
        }

        this._historySessionId = sessionId

        // 2) 小程序端聊天历史；中枢进页不灌入镜端逐字稿
        const [histRes, hwRes] = await Promise.all([
          ChatApi.getHistory(
            { sessionId, pageNo: 1, pageSize: 40 },
            { showLoading: false, showError: false, auth: true },
          ),
          this._fetchHardwareDialogueHistory(),
        ])

        if (this._isUnloading || loadAccountId !== String(getStoredUserId() || '') || accountVersion !== this._chatAccountVersion) return

        // 若在本次拉取后开始了 App/Hardware 流式，旧历史不得覆盖实时气泡。
        if (
          this._genieLastSendAt > loadStartedAt ||
          this._hardwareLastChunkAt > loadStartedAt ||
          this._hardwareAwaitingPersistence
        ) {
          console.warn(
            '[chat-detail] 跳过本次 getHistory 的 setData（避免覆盖流式结果）；落库通知后会再拉一次',
          )
          this.setData({ historyLoading: false }, () => {
            this._scheduleMessageListViewportSync(0)
          })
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

        // 硬件历史请求失败或本地私有模式下拉取为空时，保留已渲染的本地缓存，不把「空历史」冲掉缓存。
        if ((!hwRes.ok || (USE_LOCAL_PRIVATE_MODE && !appMessages.length)) && cached?.messages?.length) {
          this.setData({ historyLoading: false }, () => {
            this._scheduleMessageListViewportSync(0)
          })
          return
        }

        if (hwRes.ok) this._adoptHardwareSegments(hwRes)
        const hardwareMessages =
          hwRes.ok && hwRes.sessionFound ? hwRes.messages : []
        if (hwRes.ok && hwRes.sessionFound && hwRes.sessionId) this._hardwareSessionId = hwRes.sessionId
        const hwMsgKeys = new Set<string>()
        for (const m of hardwareMessages) {
          if (m.msgKey) hwMsgKeys.add(m.msgKey)
        }
        if (!this._hardwarePendingTurn) this._hardwareMsgKeys = hwMsgKeys
        this._hubHistoryTotal = total
        this._hubAppHistoryOldestMs = Math.min(...appMessages.map((item) => item.sentAtMs || Infinity))
        const merged = sortConversationByTime([...appMessages, ...hardwareMessages])
        this._generationRestoreTaskIds = this._collectGenerationTaskIds(merged)
        const messages = this.data.fromHub
          ? this._withHubResultMessages(merged)
          : withTimeDividers(
            enrichAiBubbleFlags(merged, { genieSending: false }),
          )

        writeGenieMessagesCache(messages)
        if (this.data.fromHub) {
          this._presentHubEntryMessages(messages, {
            historyLoading: false,
            historyPageNo: 1,
            hasMoreHistory: 1 * 40 < total,
            scrollToId: messages.length ? 'msg-list-tail-anchor' : '',
          })
          this._injectHubHardwareHandoffMessage(this.data.hubHardwareHandoff)
          void this.refreshPreparation()
        } else {
          const nextVisible = withTimeDividers(this._composeHardwareMessages(stripTimeMessages(messages)))
          this.setData({
            messages: nextVisible,
            pendingDecisionBanner: derivePendingDecisionBanner(
              nextVisible,
              nextVisible,
              this._dismissedPendingDecisionCardIds,
            ),
            historyLoading: false,
            historyPageNo: 1,
            hasMoreHistory: 1 * 40 < total,
            scrollToId: messages.length ? `msg-${messages.length - 1}` : '',
          }, () => {
            this._scheduleMessageListViewportSync(0)
          })
        }
        this._allowHistoryPullMore = false
        setTimeout(() => {
          this._allowHistoryPullMore = true
        }, 600)
        this._tryConsumeSkincareRecognizePendingImage()
      } catch (e) {
        if (loadAccountId !== String(getStoredUserId() || '') || accountVersion !== this._chatAccountVersion) return
        console.error('[chat-detail] loadChatHistoryForGenie 异常', e)
        this.setData({ historyLoading: false }, () => {
          this._scheduleMessageListViewportSync(0)
        })
        if (this.data.fromHub && isLikelyNetworkFailure(e)) toastNetworkUnavailable()
        this._tryConsumeSkincareRecognizePendingImage()
      }
    })()
    this._historyLoadInFlight = loadPromise
    try {
      await loadPromise
    } finally {
      if (this._historyLoadInFlight === loadPromise) {
        this._historyLoadInFlight = null
        // 首次历史消息加载完成后重置过期的缓存高度并重新测量视口，避免首屏滚动区被压成一小格
        this._measuredMsgListViewportPx = 0
        this._scheduleMessageListViewportSync(60)
        // 首次加载期间到达的实时消息（闸门处于 blocked）：加载完成后补一次增量同步
        this._flushRealtimeMessageSync()
        this._flushGenerationProgressSync()
        // 加载期间硬件流式结束被跳过的刷新：补刷一次，拉取最新硬件消息
        if (this._hardwareRefreshQueued) {
          this._hardwareRefreshQueued = false
          void this.refreshHardwareMessagesInGenie(true)
        }
      }
    }
  },

  onHubHistoryTouchStart() {
    this._hubHistoryTouching = true
    if (!this._composerFocused && this.data.keyboardBottom <= 0) return
    wx.hideKeyboard({ fail() {} })
    this._resetComposerKeyboardInset()
  },
  onHubHistoryTouchEnd() { this._hubHistoryTouching = false },

  onHubMsgScroll(e: { detail?: { scrollTop?: number } }) {
    if (!this.data.fromHub || this.data.type !== 'genie') return
    if (Date.now() < this._hubHistoryRevealBlockedUntil) return
    const top = e.detail ? Number(e.detail.scrollTop || 0) : 0
    if (top > 48 && this._hubHistoryTouching) {
      this._hubHasLeftListTop = true
      this._hubHistoryGestureReady = true
    }
  },

  async onHubHistoryRefresh() {
    if (!this.data.fromHub || this.data.type !== 'genie') {
      this.setData({ hubHistoryRefreshing: false })
      return
    }
    this._hubHasLeftListTop = true
    this._hubHistoryGestureReady = true
    this.setData({ hubHistoryRefreshing: true })
    try {
      await this.onScrollToUpper()
    } finally {
      this.setData({ hubHistoryRefreshing: false })
    }
  },

  async _fetchHubHistoryPage(mirror = false): Promise<boolean> {
    return fetchHubHistoryPage(this, mirror)
  },

  async _revealHubHistoryDay(target = '', requestedDay = 0) {
    return revealHubHistoryDay(this, target, requestedDay)
  },

  /** 上滑到顶部时加载更早的历史消息 */
  async onScrollToUpper() {
    return handleScrollToUpper(this)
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

  /** tab 页会跨登录复用；账号改变时先清空内存，再读取新账号历史。 */
  _syncChatAccount() {
    const accountId = getAccessToken() ? String(getStoredUserId() || '') : ''
    if (accountId === this._chatAccountId) return
    this._chatAccountId = accountId
    ++this._chatAccountVersion
    ++this._hubHistoryRequestId
    this.stopGenerationProgressSubscription()
    this._teardownRealtimeListeners()
    this._activeAiStream?.destroy()
    this._activeAiStream = null
    try { this._activeSseTask?.abort() } catch (err) { console.debug('[session-page]', err) }
    this._activeSseTask = null
    this._resetHardwarePeriods()
    this._historyLoadInFlight = null
    this._historySessionId = ''
    this._serverHubCards = []
    this._generationRestoreTaskIds = new Set<string>()
    this._liveDecisionCardTimes = {}
    this._generationProgressDisplayTargets = {}
    this._hubFullTimeline = []
    this._hubDeferredHistory = []
    this._hubWindowStartKey = ''
    this._hubViewingHistory = true
    this._hubHistoryStartMs = 0
    this._hubHistoryEndMs = Infinity
    this._hubHistoryTotal = 0
    this._hubMirrorHistory = null
    this._hubKeepRoundOnReturn = false
    this._hubNeedsRebootstrap = true
    this._hubPreambleDismissed = false
    this._hubDismissedInfoKeys = new Set(readHubDismissedInfoKeys())
    this._dismissedPendingDecisionCardIds = new Set<string>()
    this._hubEntryBoundaryMs = Date.now()
    this._photoCompactOverrides = {}
    this.setData({
      messages: [], generationProgressCards: [], hubFunctionCards: [],
      hubPreamble: null, hubPreviousRound: null, hubHardwareHandoff: null,
      hubReadyResultVisible: false, pendingDecisionBanner: null,
      hubViewingHistory: true, historyPageNo: 1, hasMoreHistory: false,
      loadingMoreHistory: false, genieChatNeedLogin: true, historyLoading: false,
      genieSending: false, genieAwaitingFirstVisibleToken: false,
      inputValue: '', inputCanSend: false, pendingImages: [], pendingPhotoPath: '',
    })
  },

  onShow() {
    resetUnauthorizedLocationCache()
    if (asHubTab) {
      syncCustomTabBarForPage(this, 'chat')
      this._scheduleHubTabBarInsetSync(0)
    }
    if (this.data.type === 'genie') this._syncChatAccount()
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
    }, 60) as unknown as number
  },

  _runOnShowSetup(alreadyVisible: boolean) {
    if (this.data.type === 'genie') this._syncChatAccount()
    if (!alreadyVisible && this.data.preparation?.count !== 2) this.collapsePreparation()
    void this.refreshPreparation()
    if (asHubTab) {
      syncCustomTabBarForPage(this, 'chat')
      // syncCustomTabBarForPage 内部延迟 120ms；稍后读取最终高度（含安全区）。
      this._scheduleHubTabBarInsetSync(180)
    }
    if (this.data.type === 'genie') {
      const loggedIn = USE_LOCAL_PRIVATE_MODE ? true : Boolean(getAccessToken())
      if (!loggedIn) {
        this._resetHardwarePeriods()
        this.stopGenerationProgressSubscription()
        this._hubFullTimeline = []
        this._hubWindowStartKey = ''
        this._applyProgressUi([], [], {
          genieChatNeedLogin: true,
          historyLoading: false,
          genieSending: false,
          genieAwaitingFirstVisibleToken: false,
          inputValue: '',
          inputCanSend: false,
          showAttach: false,
          pendingPhotoPath: '',
          pendingImages: [],
          ...this._msgListHeightsDataForInputStrip(false, false),
        })
        this._setMessages([])
      } else {
        const wasNeedLogin = this.data.genieChatNeedLogin
        const hasGenerationProgress = (this.data.generationProgressCards || []).length > 0
        this.setData({
          genieChatNeedLogin: false,
          ...this._msgListHeightsDataForInputStrip(this.data.pendingImages.length > 0, hasGenerationProgress),
        })
        this.startGenerationProgressSubscription()
        let preserveScrollOnHistoryRefresh = Boolean(this.data.fromHub && this._hubKeepRoundOnReturn)
        if (this._choosingMedia) {
          // 选图弹窗关闭返回的 onShow，只维持监听与高度，不触碰历史或 bootstrap 窗口
          preserveScrollOnHistoryRefresh = true
        } else if (this.data.fromHub) {
          const returned = consumeHubTempReturn()
          if (returned) {
            preserveScrollOnHistoryRefresh = true
            void this.refreshGenerationProgressCards()
          }
          // 首次进入仍走进页引导。从其他页面回来时保留当前已展示对话，不强制收起历史。
          if (
            !this._hubKeepRoundOnReturn
            && !alreadyVisible
            && !this.data.genieSending
            && !this._activeSseTask
            && !this._activeAiStream
          ) {
            this._hubHistoryStartMs = 0
            this._hubHistoryEndMs = Infinity
            void this.refreshHubBootstrap()
          }
          this._hubKeepRoundOnReturn = true
        }
        if (!this._choosingMedia && this.data.fromHub && (wasNeedLogin || this._hubNeedsRebootstrap)) {
          if (!this.data.genieSending && !this._activeSseTask && !this._activeAiStream) {
            this._hubHistoryStartMs = 0
            this._hubHistoryEndMs = Infinity
          }
          this._hubNeedsRebootstrap = false
          void this.refreshHubBootstrap()
        }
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
          if (!this._choosingMedia && !alreadyVisible && !this.data.genieSending && !this._activeSseTask && !this._activeAiStream) {
            void this.refreshMessagesIncremental({ preserveScroll: preserveScrollOnHistoryRefresh })
          }
        } else if (!this.data.historyLoading) {
          // 空消息且未在加载中：增量刷新（可能首次进入后有新消息）
          if (!this._choosingMedia && !alreadyVisible && !this.data.genieSending && !this._activeSseTask && !this._activeAiStream) {
            void this.refreshMessagesIncremental({ preserveScroll: preserveScrollOnHistoryRefresh })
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
      const height = res.height || 0
      if (height > 0 && !this._composerFocused) {
        this._resetComposerKeyboardInset()
        return
      }
      this._applyComposerKeyboardHeight(height)
    }
    wx.onKeyboardHeightChange(this._keyboardHeightHandler)
    this._scheduleMessageListViewportSync(0)

    // 连接 WebSocket，监听新消息推送
    console.log('[chat-detail onShow] type=', this.data.type, 'token存在=', !!getAccessToken())
    if (getAccessToken() && this.data.type === 'genie') {
      if (!this._unsubscribeWs) {
        if (!wsManager.isActive()) {
          console.log('[chat-detail onShow] 开始连接 WebSocket')
        }
        this._unsubscribeWs = wsManager.onNewMessage((event) => {
          const scope =
            (event && isRtcHardwareDialogueSessionId(event.sessionId)) ||
            (this._hardwareSessionId &&
            event &&
            String(event.sessionId || '') === String(this._hardwareSessionId))
              ? 'hardware'
              : 'app'
          if (scope === 'hardware' && event?.sessionId) this._hardwareSessionId = String(event.sessionId)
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
      // 中枢首屏只展示镜端承接摘要，不把整段逐字稿灌进来。
      // 非中枢页，或镜端仍在说话时，才补刷硬件历史。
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
      this._hardwareShowLatestOnRefresh = true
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

  _mapHistoryVosToMessages(rows: ChatMessageVO[]): ChatMessage[] {
    return mapHistoryVosToMessages(rows)
  },

  _sortConversationByTime(messages: ChatMessage[]): ChatMessage[] {
    return sortConversationByTime(messages)
  },

  _parseSendTimeMs(raw: unknown): number {
    return parseSendTimeMs(raw)
  },

  _stripFirstTokenContextPrefix(text: string): string {
    return text.startsWith(FIRST_TOKEN_CONTEXT_PREFIX)
      ? text.slice(FIRST_TOKEN_CONTEXT_PREFIX.length).trimStart()
      : text
  },

  _markHardwareIngressSettled(ingressId: string) {
    markHardwareIngressSettled(this, ingressId)
  },

  /** 硬件对话流式 chunk → 在魔镜精灵页底部追加/更新 AI 气泡 */
  _handleHardwareChunk(chunk: MessageChunkEvent) {
    handleHardwareMessageChunk(this, chunk)
  },

  /**
   * 硬件历史展示独立于 App 时间轴，退出重进恢复折叠状态。
   * 时段元数据、用户展开的原文和本次停留期间的实时轮次分别维护。
   */
  _resetHardwarePeriods() {
    resetHardwarePeriods(this)
  },

  _adoptHardwareSegments(res: HardwareHistoryFetchResult<ChatMessage>, append = false) {
    adoptHardwareSegments(this, res, append)
  },

  _beginHardwarePageConversation() {
    beginHardwarePageConversation(this)
  },

  _retainHardwareLiveTurn() {
    retainHardwareLiveTurn(this)
  },

  _hardwareHistoryView(segment: HardwareDialogueSegment) {
    return hardwareHistoryViewForHost(this, segment)
  },

  _hardwareHistoryDayMessages(): Array<{ sentAtMs: number }> {
    return hardwareHistoryDayMessages(this)
  },

  _composeHardwareMessages(appMessages: ChatMessage[]): ChatMessage[] {
    return composeHardwareMessages(this, appMessages)
  },

  async onHardwareSegmentToggle(e: { currentTarget: { dataset: { segmentId: string } } }) {
    await toggleHardwareSegment(this, e)
  },

  async onHardwareSegmentMore(e: { currentTarget: { dataset: { segmentId: string } } }) {
    await loadMoreInHardwareSegment(this, e)
  },

  async _loadHardwareSegment(id: string, refresh = false) {
    await loadHardwareSegment(this, id, refresh)
  },

  async _fetchHardwareSegmentsPage(): Promise<boolean> {
    return fetchHardwareSegmentsPage(this)
  },

  async onHardwareSegmentsMore() {
    await loadMoreHardwareSegments(this)
  },

  async _fetchHardwareDialogueHistory(): Promise<HardwareHistoryFetchResult<ChatMessage>> {
    return fetchHardwareDialogueHistory(this)
  },

  async refreshHardwareMessagesInGenie(force = false) {
    await refreshHardwareMessagesInGenie(this, force)
  },

  /** 与设备管理页同源：拉取用户设备列表供底部设备条使用 */
  async refreshDeviceSheetList() {
    try {
      const res = await DeviceApi.getDeviceList({ showLoading: false, showError: false })
      if (res.code === 0 && res.data?.length) {
        this.setData({ deviceList: mapDeviceListToSheetItems(res.data) })
        if (this.data.fromHub) {
          const status = hubDeviceStatusFromList(res.data, false)
          this.setData({
            hubDeviceStatus: status,
            hubDeviceLabel: hubDeviceStatusLabel(status),
          })
        }
      } else if (res.code === 0) {
        this.setData({ deviceList: [] })
        if (this.data.fromHub) {
          this.setData({
            hubDeviceStatus: 'unbound',
            hubDeviceLabel: hubDeviceStatusLabel('unbound'),
          })
        }
      } else if (this.data.fromHub) {
        const status = this.data.hubDeviceStatus === 'online' ? 'offline' : this.data.hubDeviceStatus
        this.setData({
          hubDeviceStatus: status,
          hubDeviceLabel: hubDeviceStatusLabel(status),
        })
      }
    } catch {
      if (this.data.fromHub) {
        const status = this.data.hubDeviceStatus === 'online' ? 'offline' : this.data.hubDeviceStatus
        this.setData({
          hubDeviceStatus: status,
          hubDeviceLabel: hubDeviceStatusLabel(status),
        })
      }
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

  _listenHardwareAppHide() {
    if (this._hardwareAppHideHandler && typeof wx.offAppHide === 'function') {
      wx.offAppHide(this._hardwareAppHideHandler)
    }
    this._hardwareAppHideHandler = () => this._collapseHardwareForAppHide()
    // 切到其他页面后仍监听，保证在其他页进入后台时也能折叠聊天页。
    if (typeof wx.onAppHide === 'function') {
      wx.onAppHide(this._hardwareAppHideHandler)
    }
  },

  _collapseHardwareForAppHide() {
    collapseHardwareForAppHide(this)
  },

  onHide() {
    this._pageVisible = false
    if (this.data.fromHub) {
      ++this._hubHistoryRequestId
      this._hubHistoryTouching = false
      // 隐藏页面不是开始新对话。保留当前轮、历史窗口和已关闭的前置提示。
      const handoff = this.data.hubHardwareHandoff
      if (handoff) markHubTaskViewed(mirrorHandoffViewKey(handoff.sessionId, handoff.activityMs))
    }
    if (this._onShowSetupTimer) {
      clearTimeout(this._onShowSetupTimer)
      this._onShowSetupTimer = 0
    }
    if (this._hubTabBarMeasureTimer) {
      clearTimeout(this._hubTabBarMeasureTimer)
      this._hubTabBarMeasureTimer = 0
    }
    if (this._messageListMeasureTimer) {
      clearTimeout(this._messageListMeasureTimer)
      this._messageListMeasureTimer = 0
    }
    if (this._activeSseTask || this._activeAiStream) {
      try {
        this._activeSseTask?.abort()
      } catch (err) { console.debug('[session-page] onHide abort sse', err) }
      this._activeSseTask = null
      this._activeAiStream?.destroy()
      this._activeAiStream = null
      this.setData({
        genieSending: false,
        geniePreparingRequest: false,
        genieAwaitingFirstVisibleToken: false,
      })
    }
    this.stopGenerationProgressSubscription()
    // 页面隐藏时注销键盘监听，防止在其他页面误触发
    if (this._keyboardHeightHandler) {
      wx.offKeyboardHeightChange(this._keyboardHeightHandler)
      this._keyboardHeightHandler = null
    }
    this._resetComposerKeyboardInset()
    this._teardownRealtimeListeners()
    // 页内导航保留硬件实时轮次与展开状态；进入后台由 App Hide 监听折叠。
    // 离开页面时缓存当前消息，再次进入可先渲染缓存再后台刷新
    if (this.data.type === 'genie' && (USE_LOCAL_PRIVATE_MODE || (this._chatAccountId === String(getStoredUserId() || '') && getAccessToken()))) {
      writeGenieMessagesCache(this.data.fromHub ? this._hubWorkingMessages() : this.data.messages as ChatMessage[])
    }
  },

  /** 跳转新版底部登录弹层入口，登录成功后返回本页 */
  goLoginForChat() {
    if (USE_LOCAL_PRIVATE_MODE) {
      this.setData({ showLoginSheet: false, genieChatNeedLogin: false })
      return
    }
    this.setData({ showLoginSheet: true })
  },

  onLoginSheetMaskTap() {
    this.setData({ showLoginSheet: false })
  },

  onLoginSheetSuccess() {
    this._syncChatAccount()
    const generationProgressCards = buildGenerationProgressCards(null)
    this._applyProgressUi(generationProgressCards, undefined, {
      showLoginSheet: false,
      genieChatNeedLogin: false,
      historyLoading: true,
      ...this._msgListHeightsDataForInputStrip(
        false,
        generationProgressCards.length > 0,
        this.data.fromHub ? this._hubProcessCardCount(generationProgressCards) : 0,
      ),
    })
    this.startGenerationProgressSubscription()
    void this.loadChatHistoryForGenie()
    if (this.data.fromHub) void this.refreshHubBootstrap()
  },

  goPhoneLoginFromSheet() {
    this.setData({ showLoginSheet: false })
    wx.navigateTo({ url: '/pages/phone-login/index?from=chat' })
  },

  goLoginAgreement() {
    wx.navigateTo({ url: '/package-profile/pages/legal/index?type=agreement' })
  },

  goLoginPrivacy() {
    wx.navigateTo({ url: '/package-profile/pages/legal/index?type=privacy' })
  },

  /**
   * onShow 时的增量刷新：只追加不存在的新消息，不覆盖现有消息状态。
   * 从中枢临时页返回时 preserveScroll，避免把列表拽到最新一句。
   */
  async refreshMessagesIncremental(opts?: { preserveScroll?: boolean }) {
    return runIncrementalRefresh(this, opts)
  },

  _isComposerKeyboardSettling(): boolean {
    return isComposerKeyboardSettling(this)
  },

  _snapshotComposerRestViewport() {
    snapshotComposerRestViewport(this)
  },

  _restoreComposerRestViewport(): number {
    return restoreComposerRestViewport(this)
  },

  _applyComposerKeyboardHeight(height: number) {
    applyComposerKeyboardHeight(this, height)
  },

  _clearComposerKeyboardGeometry() {
    clearComposerKeyboardGeometry(this)
  },

  _resetComposerKeyboardInset() {
    resetComposerKeyboardInset(this)
  },

  /**
   * 键盘弹起：同步上移输入栏并压缩消息列，最新消息保持在键盘上方。
   */
  onInputFocus(e: WechatMiniprogram.TextareaFocus) {
    handleComposerInputFocus(this, e)
  },

  /**
   * 键盘收起：立刻清掉 keyboardBottom / 列表压缩 / 尾部占位。
   * 真机上 height=0 经常晚到或不来，不能只等 onKeyboardHeightChange。
   */
  onInputBlur() {
    this._resetComposerKeyboardInset()
  },

  goBack() {
    if (this.data.fromHub) return
    wx.navigateBack({
      fail: () => {
        wx.switchTab({ url: '/pages/chat-detail/index' })
      },
    })
  },

  _ensureOnlineForHubAction(): Promise<boolean> {
    return new Promise((resolve) => {
      wx.getNetworkType({
        success: (res) => {
          if (isDeviceOfflineNetworkType(String(res.networkType || ''))) {
            toastNetworkUnavailable()
            resolve(false)
            return
          }
          resolve(true)
        },
        fail: () => resolve(true),
      })
    })
  },

  async refreshHubBootstrap(opt?: { userRetry?: boolean }) {
    void this.refreshPreparation()
    if (!this.data.fromHub || this.data.type !== 'genie') return
    if (this.data.genieChatNeedLogin) return
    const accountId = getStoredUserId()
    const accountVersion = this._chatAccountVersion
    if (opt?.userRetry) {
      const online = await this._ensureOnlineForHubAction()
      if (!online) return
    }
    const previousMessages = this.data.messages
    this.setData({ hubBootstrapLoading: true })
    try {
      const payload = await loadHubBootstrap()
      if (this._isUnloading || accountId !== getStoredUserId() || accountVersion !== this._chatAccountVersion) return
      const nextHandoff = this._hubPreambleDismissed || payload.entryState !== 'mirror_handoff'
        ? null
        : payload.hardwareHandoff
      const hubPatch = {
        hubBootstrapLoading: false,
        hubBootstrapFailed: payload.composeFailed,
        hubEntryState: payload.entryState,
        hubPreamble: this._hubPreambleDismissed || payload.entryState === 'mirror_handoff' ? null : payload.preamble,
        hubHardwareHandoff: nextHandoff,
        hubDeviceStatus: payload.deviceStatus,
        hubDeviceLabel: hubDeviceStatusLabel(payload.deviceStatus),
        hubPreambleExpanded: false,
        hubHardwareHandoffExpanded: Boolean(nextHandoff && this.data.hubHardwareHandoffExpanded),
      }
      if (nextHandoff) this.collapsePreparation()
      this.setData({
        ...hubPatch,
        ...this._hubLayoutFrom(hubPatch),
      }, () => {
        this._publishHubMessages(this._hubWorkingMessages())
        this._injectHubHardwareHandoffMessage(nextHandoff)
        void this.refreshPreparation()
      })
    } catch (e) {
      if (accountId !== getStoredUserId() || accountVersion !== this._chatAccountVersion) return
      console.error('[chat-detail] refreshHubBootstrap', e)
      if (opt?.userRetry || isLikelyNetworkFailure(e)) toastNetworkUnavailable()
      if (this._isUnloading) return
      const failedStatus: HubDeviceStatus =
        this.data.hubDeviceStatus === 'online' ? 'offline' : this.data.hubDeviceStatus
      const hubPatch = {
        hubBootstrapLoading: false,
        hubBootstrapFailed: true,
        hubPreamble: null as HubPreamble | null,
        hubPreviousRound: null as { summary: string; scrollTargetMsgKey: string } | null,
        hubHardwareHandoff: null as HardwareDialogueHandoff | null,
        hubDeviceStatus: failedStatus,
        hubDeviceLabel: hubDeviceStatusLabel(failedStatus),
      }
      this.setData({
        ...hubPatch,
        messages: previousMessages,
        ...this._hubLayoutFrom(hubPatch),
      }, () => {
        this._scheduleMessageListViewportSync(0)
      })
    }
  },

  onHubBootstrapRetry() {
    void this.refreshHubBootstrap({ userRetry: true })
  },

  _readGenieCachedMessages() {
    return readGenieMessagesCache()?.messages
  },

  async refreshPreparation() {
    return refreshHubPreparation(this)
  },

  collapsePreparation() {
    collapseHubPreparation(this)
    this._measuredMsgListViewportPx = 0
    this._scheduleMessageListViewportSync(60)
  },

  togglePreparation() {
    toggleHubPreparation(this)
    this._measuredMsgListViewportPx = 0
    this._scheduleMessageListViewportSync(60)
  },

  onPreparationPrimary() {
    handleHubPreparationPrimary(this)
  },

  onPreparationProduct() {
    navigateToPreparationProduct()
  },

  onPreparationSkin() {
    wx.navigateTo({
      url: '/pages/camera/index',
      events: {
        cameraCapture: (data: { tempImagePath: string }) => {
          if (data.tempImagePath) {
            void this.applySkinAnalysisFromImage(data.tempImagePath, '请帮我完成一次肌肤检测')
          }
        },
      },
    })
  },

  toggleFeatureGuide() {
    const nextShow = !this.data.showFeatureGuide
    this.setData({ showFeatureGuide: nextShow })
    if (nextShow) {
      void this._refreshGuideTodayPhotoStatus()
    }
  },

  async _refreshGuideTodayPhotoStatus() {
    try {
      const now = new Date()
      const todayPrefix = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
      const hasCardPhotoToday = (this.data.messages || []).some((m) => {
        return m.hubResultCard?.sourceKind === 'skin-analysis'
      })
      if (hasCardPhotoToday) {
        this.setData({ guideHasTodayPhoto: true })
        return
      }
      const [taskRes, latestDiaryRes] = await Promise.all([
        TaskApi.list({ showLoading: false, showError: false }),
        SkinDiaryApi.getLatest({ showLoading: false, showError: false }).catch((err: unknown) => {
          console.warn('[chat-detail] getLatest diary for guide check failed', err)
          return null
        }),
      ])
      const tasks = taskRes.code === 0 && Array.isArray(taskRes.data) ? taskRes.data : []
      const hasTodayTask = tasks.some(
        (task: { taskType?: string; status?: string; createdAt?: string }) =>
          (task?.taskType === 'image_analysis' ||
            task?.taskType === 'skin_diary' ||
            task?.taskType === 'skin_diary_generation' ||
            task?.taskType === 'deep_research' ||
            task?.taskType === 'deep_report') &&
          task?.status === 'completed' &&
          String(task?.createdAt || '').slice(0, 10) === todayPrefix,
      )
      const latestAnalyzed = String(latestDiaryRes?.data?.analyzedAt || '').trim()
      const hasTodayDiary = Boolean(latestAnalyzed && latestAnalyzed.slice(0, 10) === todayPrefix)
      this.setData({ guideHasTodayPhoto: hasTodayTask || hasTodayDiary })
    } catch (err) {
      console.warn('[chat-detail] refresh guide photo status failed', err)
    }
  },

  onGuideDiaryTap() {
    if (this.data.guideHasTodayPhoto) {
      this.onGuideTryPrompt({ currentTarget: { dataset: { prompt: '做今日的肌肤日记' } } })
      return
    }
    this.onGuideGoSkinCamera()
  },

  dismissFeatureGuide() {
    wx.setStorageSync('mojing_feature_guide_dismissed', '1')
    this.setData({ showFeatureGuide: false })
  },

  onGuideGoCabinetEntry() {
    this.setData({ showFeatureGuide: false })
    wx.navigateTo({ url: '/pages/skincare-cabinet/product-entry/index?from=agent' })
  },

  onGuideGoSkinCamera() {
    this.setData({ showFeatureGuide: false })
    this.onPreparationSkin()
  },

  onGuideGoDeepReport() {
    this.setData({ showFeatureGuide: false })
    wx.navigateTo({ url: '/package-report/pages/deep-report/index' })
  },

  onGuideTryPrompt(e: { currentTarget?: { dataset?: { prompt?: string } } }) {
    handleGuideTryPrompt(this, e)
  },

  onAiQuickJumpTap(e: { currentTarget?: { dataset?: { action?: string; url?: string } } }) {
    const action = String(e.currentTarget?.dataset?.action || '').trim()
    const url = String(e.currentTarget?.dataset?.url || '').trim()
    if (action === 'camera') {
      this.onPreparationSkin()
      return
    }
    if (action === 'switchTab' && url) {
      wx.switchTab({ url })
      return
    }
    if (url) {
      wx.navigateTo({ url })
    }
  },

  async toggleHubPreambleExpand() {
    if (this.data.hubPreamble?.kind !== 'mirror_handoff') return
    if (!this._hardwareSegments.length) await this.refreshHardwareMessagesInGenie(true)
    await this.toggleHubHardwareHandoffExpand()
  },

  async toggleHubHardwareHandoffExpand() {
    const segment = this._hardwareSegments[0]
    if (segment) await this.onHardwareSegmentToggle({ currentTarget: { dataset: { segmentId: segment.segmentId } } })
  },

  onHubPreambleTap() {
    const preamble = this.data.hubPreamble
    if (preamble?.kind === 'result_ready') {
      this.onHubPreamblePrimary()
      return
    }
    if (preamble?.kind === 'daily' && preamble.expandable && !this.data.hubPreambleExpanded) {
      void this.toggleHubPreambleExpand()
    }
  },

  _findHubResultForPreamble(preamble: HubPreamble): ChatMessage | undefined {
    const working = this._hubWorkingMessages()
    const ids = [preamble.taskId, preamble.contentId, preamble.renderViewId]
      .map((item) => String(item || '').trim())
      .filter(Boolean)
    const matched = working.find((item) => (
      item.role === 'hub_result'
      && ids.some((id) => resultMatchesUnreadTask(item.hubResultCard, id))
    ))
    if (matched) return matched
    const kind = hubResultSourceKind(preamble.taskType)
    for (let i = working.length - 1; i >= 0; i -= 1) {
      const item = working[i]
      if (item.role === 'hub_result' && item.hubResultCard?.sourceKind === kind) return item
    }
    return undefined
  },

  onHubPreamblePrimary() {
    const preamble = this.data.hubPreamble
    if (!preamble || preamble.kind !== 'result_ready') return
    const open = resolveHubResultOpenTarget({
      taskType: preamble.taskType,
      detailUrl: preamble.detailUrl,
      contentId: preamble.contentId,
      renderViewId: preamble.renderViewId,
      taskId: preamble.taskId,
    })
    const url = String(open?.url || preamble.detailUrl || '').trim()
    const action = open?.action || preamble.openAction
    this._rememberHubCardReturn({
      kind: hubTaskSourceKind(preamble.taskType),
      title: preamble.title || '结果',
      label: preamble.title || '结果',
      progress: 100,
      tone: hubTaskSourceKind(preamble.taskType) === 'deep-report'
        ? 'deep'
        : hubTaskSourceKind(preamble.taskType) === 'skincare-cabinet'
          ? 'cabinet'
          : 'diary',
      status: 'completed',
      taskId: preamble.taskId,
      reportId: preamble.renderViewId || preamble.contentId,
      interactive: true,
    })
    const markOpened = () => {
      markHubTaskViewed(preamble.taskId, preamble.contentId, preamble.renderViewId)
    }
    if (hubResultSourceKind(preamble.taskType) === 'skin-analysis') {
      this._forgetHubTempReturn()
      const target = this._findHubResultForPreamble(preamble)
      if (target?.msgKey && target.hubResultCard) {
        this._hubViewingHistory = false
        this._hubWindowStartKey = target.msgKey
        markOpened()
        this._dismissHubPreamble(true)
        void this.openCompletedSkinAnalysis(target.hubResultCard as HubFunctionCardView, target.msgKey || '')
        return
      }
      wx.showToast({ title: '可在历史对话中查看这次分析', icon: 'none' })
      return
    }
    if (action === 'switchTab' && url) {
      const path = pagePathWithoutQuery(url)
      const recordId = historyRecordIdFromPageUrl(url)
      if (recordId && path === '/pages/skin-diary/index') {
        setPendingSkinDiaryOpenRecordId(recordId)
      }
      wx.switchTab({
        url: path,
        success: markOpened,
        fail: () => {
          if (recordId) takePendingSkinDiaryOpenRecordId()
          this._forgetHubTempReturn()
          wx.showToast({ title: '暂时无法打开', icon: 'none' })
        },
      })
      return
    }
    if (url) {
      wx.navigateTo({
        url,
        success: markOpened,
        fail: () => {
          this._forgetHubTempReturn()
          wx.showToast({ title: '暂时无法打开', icon: 'none' })
        },
      })
      return
    }
    this._forgetHubTempReturn()
    wx.showToast({ title: '暂时无法打开', icon: 'none' })
  },

  _hubDecisionSubmitting: false,

  async onHubDecisionOptionTap(e: WechatMiniprogram.TouchEvent) {
    return handleHubDecisionOptionTap(this, e)
  },

  _confirmHubDecisionAfterResponse(cardId?: string, optionId?: string) {
    confirmHubDecisionAfterResponse(this, cardId, optionId)
  },

  async onPendingDecisionLocateTap() {
    return locatePendingDecisionCard(this)
  },

  onPendingDecisionDismissTap() {
    dismissPendingDecisionBanner(this)
  },

  onHubSuggestionTap(e: WechatMiniprogram.TouchEvent) {
    const text = String(e.currentTarget.dataset.text || '').trim()
    if (!text) return
    this.setData({
      inputValue: text,
      inputCanSend: this.computeInputCanSend(text, this.data.pendingImages),
    }, () => {
      this._scheduleMessageListViewportSync(0)
    })
  },

  _dismissHubInfoCard(host?: ChatMessage) {
    const card = host?.hubFunctionCard
    if (!host || card?.cardKind !== 'info') return
    const keys = [host.msgKey, card.cardId]
      .map((value) => String(value || '').trim())
      .filter(Boolean)
    if (!this._hubDismissedInfoKeys) this._hubDismissedInfoKeys = new Set<string>()
    keys.forEach((key) => this._hubDismissedInfoKeys.add(key))
    markHubInfoDismissed(...keys)
    this._serverHubCards = (this._serverHubCards || []).filter((item) => {
      if (item.cardKind !== 'info') return true
      return !keys.includes(item.cardId) && !keys.includes(hubProcessMessageKey(item))
    })
    const next = this._hubWorkingMessages().filter((item) => (
      item.msgKey !== host.msgKey && !isDismissedHubInfoMessage(item, this._hubDismissedInfoKeys)
    ))
    if (this.data.fromHub && this.data.type === 'genie') {
      this._publishHubMessages(next)
      return
    }
    this.setData({
      messages: ((this.data.messages || []) as ChatMessage[]).filter((item) => item.msgKey !== host.msgKey),
    })
  },

  onHubFunctionCardPrimary(e: WechatMiniprogram.TouchEvent) {
    const action = String(e.currentTarget.dataset.action || '')
    const msgKey = String(e.currentTarget.dataset.msgKey || '').trim()
    const host = (this.data.messages || []).find((item) => item.msgKey === msgKey)
    const hostCard = host?.hubFunctionCard
    const hostResultCard = host?.hubResultCard
    if (hostCard?.cardKind === 'info' && msgKey) {
      this._dismissHubInfoCard(host)
      return
    }
    if (isSkinAnalysisResultCard(hostResultCard)) {
      void this.openCompletedSkinAnalysis(hostResultCard, msgKey)
      return
    }
    if (action === 'retry') {
      void this._runHubTaskAction(e, 'retry')
      return
    }
    this.onGenerationProgressTap(e)
  },

  onHubFunctionCardSecondary(e: WechatMiniprogram.TouchEvent) {
    handleHubFunctionCardSecondary(this, e)
  },

  _hubTaskActionPending: false,
  _hubTaskActionPendingTaskId: '',
  _hubDismissTaskId: '',

  _persistDismissedTaskCard(taskId: string) {
    const id = String(taskId || '').trim()
    if (!id || this._hubDismissTaskId === id) return Promise.resolve()
    this._hubDismissTaskId = id
    return TaskApi.action(id, 'dismiss', `task:${id}:dismiss`).then((response) => {
      if (response.code !== 0 || !response.data?.task_id) throw new Error('TASK_DISMISS_FAILED')
    }).catch(() => {
      wx.showToast({ title: '关闭未同步，请稍后再试', icon: 'none' })
      this._requestGenerationProgressSync(id)
    }).finally(() => {
      if (this._hubDismissTaskId === id) this._hubDismissTaskId = ''
    })
  },

  _closeHubTaskCardAfterAction(taskId: string, action: 'retry' | 'cancel') {
    const id = String(taskId || '').trim()
    if (!id) return
    const host = this._hubWorkingMessages().find((message) => message.hubFunctionCard?.taskId === id)
    const card = host?.hubFunctionCard
    dismissTaskCard(String(getStoredUserId() || ''), this._historySessionId || '', card
      ? { ...card, failed: true, status: action === 'cancel' ? 'cancelled' : (card.status || 'failed') }
      : { cardKind: 'task', taskId: id, failed: true, status: action === 'cancel' ? 'cancelled' : 'failed' })
    this._serverHubCards = (this._serverHubCards || []).filter((item) => item.taskId !== id && !this._isDismissedTaskCard(item))
    this._generationRestoreTaskIds.delete(id)
  },

  _setHubTaskActionPending(taskId: string, action: 'retry' | 'cancel', pending: boolean) {
    const normalizedTaskId = String(taskId || '').trim()
    if (!normalizedTaskId) return
    const messages = this._hubWorkingMessages().map((message) => {
      const card = message.hubFunctionCard
      if (!card || card.taskId !== normalizedTaskId) return message
      return {
        ...message,
        hubFunctionCard: {
          ...card,
          actionPending: pending,
          actionPendingLabel: pending
            ? (action === 'cancel' ? '正在取消…' : '正在重新提交…')
            : '',
        },
      }
    })
    this._setMessages(messages)
  },

  async _runHubTaskAction(e: WechatMiniprogram.TouchEvent, action: 'retry' | 'cancel') {
    const taskId = String(e.currentTarget.dataset.taskId || '').trim()
    if (!taskId || this._hubTaskActionPending || this._hubTaskActionPendingTaskId === taskId) return
    this._hubTaskActionPending = true
    this._hubTaskActionPendingTaskId = taskId
    this._setHubTaskActionPending(taskId, action, true)
    wx.showToast({
      title: action === 'cancel' ? '正在取消任务…' : '正在重新提交…',
      icon: 'none',
      duration: 1200,
    })
    try {
      if (!await this._ensureOnlineForHubAction()) {
        this._setHubTaskActionPending(taskId, action, false)
        return
      }
      const response = await TaskApi.action(
        taskId,
        action,
        action === 'retry' ? `task:${taskId}:retry:${Date.now()}` : `task:${taskId}:${action}`,
      )
      if (response.code !== 0 || !response.data?.task_id) throw new Error('TASK_ACTION_FAILED')
      const nextTaskId = String(response.data.task_id || '').trim()
      this._closeHubTaskCardAfterAction(taskId, action)
      await this._persistDismissedTaskCard(taskId)
      const progressCards = (this.data.generationProgressCards || []).filter((card) => card.taskId !== taskId)
      if (action === 'cancel') {
        const remaining = this._hubWorkingMessages().filter((message) => message.hubFunctionCard?.taskId !== taskId)
        this._setMessages(remaining, { generationProgressCards: progressCards })
        await this.refreshGenerationProgressCards()
        wx.showToast({ title: '已取消任务', icon: 'none' })
        return
      }
      const updatedMessages = this._hubWorkingMessages().map((message) => {
        const card = message.hubFunctionCard
        if (message.role !== 'hub_card' || !card || card.taskId !== taskId) return message
        const nextCard = {
          ...card,
          taskId: nextTaskId,
          cardId: `task:${nextTaskId}`,
          failed: false,
          showProgress: true,
          progress: 2,
          actionPending: false,
        }
        return {
          ...message,
          hubFunctionCard: nextCard,
        }
      })
      const record: ChatMessage = {
        role: 'ai',
        msgKey: `hub-task-retry-${taskId}-${Date.now()}`,
        content: '已重新提交任务。',
        sentAtMs: Date.now(),
      }
      this._setMessages([...updatedMessages, record], { generationProgressCards: progressCards })
      if (nextTaskId && nextTaskId !== taskId) this._generationRestoreTaskIds.add(nextTaskId)
      await this.refreshGenerationProgressCards()
      if (nextTaskId) await this.refreshGenerationProgressTask(nextTaskId)
      wx.showToast({ title: '已重新提交任务', icon: 'none' })
    } catch {
      this._setHubTaskActionPending(taskId, action, false)
      this._requestGenerationProgressSync(taskId)
      wx.showToast({ title: action === 'retry' ? '重试未成功，请稍后再试' : '取消未成功，请稍后再试', icon: 'none' })
    } finally {
      this._hubTaskActionPending = false
      this._hubTaskActionPendingTaskId = ''
    }
  },

  onHubResultSummaryTap(e: WechatMiniprogram.TouchEvent) {
    const msgKey = String(e.currentTarget.dataset.msgKey || '').trim()
    if (!msgKey) return
    const messages = this._hubWorkingMessages()
    const idx = messages.findIndex((item) => item.msgKey === msgKey)
    if (idx < 0) return
    const expanded = messages.map((item) => item.msgKey === msgKey
      ? { ...item, hubResultCollapsed: false }
      : item)
    this._hubFullTimeline = expanded
    void this._revealHubHistoryDay(msgKey)
  },

  onHubTurnSummaryTap(e: WechatMiniprogram.TouchEvent) {
    const target = String(e.currentTarget.dataset.target || '').trim()
    if (target) void this._revealHubHistoryDay(target)
  },

  onHubPreviousRoundTap() {
    const target = String(this.data.hubPreviousRound?.scrollTargetMsgKey || '').trim()
    if (target) void this._revealHubHistoryDay(target)
  },

  _hubTopicShiftPrefix(raw: ChatMessage[], text: string, forceFollowUp = false): ChatMessage[] {
    if (!this.data.fromHub || this.data.type !== 'genie') return []
    const titles = resultTitlesFromCompletedProgress(this.data.generationProgressCards)
    const resultTitles = titles.length
      ? titles
      : stripTimeMessages(raw)
        .filter((item) => item.role === 'hub_result')
        .map((item) => String(item.hubResultCard?.title || item.content || '').trim())
        .filter(Boolean)
    const anchor = resolveClosedTurnAnchor(raw, resultTitles)
    if (!anchor || !isTopicShiftSend(text, anchor, { forceFollowUp })) return []
    const last = raw[raw.length - 1]
    if (last?.role === 'hub_turn') return []
    return [{
      role: 'hub_turn',
      msgKey: `hub-turn-${Date.now()}`,
      content: hubTurnDisplayLabel(anchor.summary),
      scrollTargetMsgKey: anchor.scrollTargetMsgKey,
      hubSummaryVariant: 'function-result',
      sentAtMs: Date.now(),
    }]
  },

  hideCompletedProgressCardAfterView(card?: GenerationProgressCard) {
    hideCompletedProgressCardAfterView(this, card)
  },

  clearCabinetCompletedProgressTimer() {
    clearCabinetCompletedProgressTimer(this)
  },

  scheduleCabinetCompletedProgressDismiss() {
    scheduleCabinetCompletedProgressDismiss(this)
  },

  async openCompletedCabinetProduct(card: GenerationProgressCard) {
    return openCompletedCabinetProduct(this, card)
  },

  async openCompletedSkinDiary(card?: GenerationProgressCard) {
    return openCompletedSkinDiary(this, card)
  },

  async _resolveCompletedSkinDiaryRecordId(
    card: GenerationProgressCard,
    taskResult: { renderViewId?: string; contentId?: string } | null,
  ): Promise<string> {
    return resolveCompletedSkinDiaryRecordId(card, taskResult)
  },

  _skinAnalysisOpeningTaskIds: null as unknown as Set<string>,

  _markHubResultOpened(card?: { taskId?: string; cardId?: string; reportId?: string; resultId?: string } | null) {
    markHubResultOpened(card)
  },

  _updateHubResultCard(
    msgKey: string,
    update: (card: HubFunctionCardView) => HubFunctionCardView,
  ) {
    updateHubResultCard(this, msgKey, update)
  },

  async openCompletedSkinAnalysis(card: HubFunctionCardView, msgKey: string) {
    return openCompletedSkinAnalysis(this, card, msgKey)
  },

  async openCompletedDeepReport(card?: GenerationProgressCard) {
    return openCompletedDeepReport(this, card)
  },

  onGenerationProgressTap(e: WechatMiniprogram.TouchEvent) {
    handleGenerationProgressTap(this, e)
  },

  toggleThinking(e: WechatMiniprogram.TouchEvent) {
    toggleMessageThinking(this, e)
  },

  computeInputCanSend(
    nextValue?: string,
    pendingImagesSnapshot?: string[],
    pendingPhotoPathSnapshot?: string | null,
  ): boolean {
    return computeComposerCanSend(this, nextValue, pendingImagesSnapshot, pendingPhotoPathSnapshot)
  },

  onInput(e: WechatMiniprogram.TextareaInput) {
    handleComposerInput(this, e)
  },

  onStopThinking() {
    stopGenieThinking(this)
  },

  async onFinishCurrentTurn() {
    return finishCurrentGenieTurn(this)
  },

  onSend() {
    handleChatSend(this)
  },

  onSendAction() {
    handleSendAction(this)
  },

  onRetryUserMessage(e: WechatMiniprogram.Touch) {
    handleRetryUserMessage(this, e)
  },

  async sendGenieTextMessage(
    text: string,
    opt?: {
      retryUserMsgKey?: string
      cardId?: string
      optionId?: string
      idempotencyKey?: string
    },
  ) {
    return sendGenieTextMessage(this, text, opt)
  },

  async loadDeepReportHistory() {
    return loadDeepReportHistory(this)
  },

  async sendReportTextMessage(text: string) {
    return sendReportTextMessage(this, text)
  },

  async ensureGenieSessionId(): Promise<string | null> {
    return ensureGenieSessionId()
  },

  toggleAttach() {
    toggleAttachPanel(this)
  },

  closeAttach() {
    closeAttachPanel(this)
  },

  onAttachPanelTap() {},

  setPendingPhoto(tempImagePath: string) {
    setPendingPhotoOnHost(this, tempImagePath)
  },

  onRemovePendingPhoto() {
    removePendingPhotoOnHost(this)
  },

  /** 相机入口：走微信 `getSetting` / `authorize` / 系统授权，无自定义「唤醒」弹窗 */
  onCamera() {
    handleCameraEntry(this)
  },

  /** 相册入口：直接调起系统选图（权限由系统处理） */
  onAlbum() {
    handleAlbumEntry(this)
  },

  /** 跳转相机拍摄页，监听拍照结果回调 */
  navigateToCamera() {
    navigateToSkinCamera(this)
  },

  /** 调起系统相册选图 */
  pickFromAlbum() {
    pickSkinPhotoFromAlbum(this)
  },

  async applySkinAnalysisFromImage(
    tempImagePath: string,
    queryTextOverride?: string,
    opt?: { retryUserMsgKey?: string },
  ) {
    return applySkinAnalysisFromImage(this, tempImagePath, queryTextOverride, opt)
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
    wx.navigateTo({ url: '/package-report/pages/report-history/index' })
  },

  handleOpenHistory() {
    wx.navigateTo({ url: '/package-report/pages/deep-report-history/index' })
  },

  goFullReport() {
    wx.navigateTo({ url: '/package-report/pages/deep-report/index' })
  },

  handleAddImage() {
    if (this.data.genieChatNeedLogin) return
    this._choosingMedia = true
    wx.chooseMedia({
      count: 1,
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
      complete: () => {
        setTimeout(() => {
          this._choosingMedia = false
        }, 400)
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
      url: `/package-device/pages/device-detail/index?name=${name}&deviceId=${deviceId}`,
    })
  },

  goReport() {
    trackAction('chat_detail.analysis_card_click', { value: 'deep_report' })
    setNextPageTrigger('chat_detail.analysis_card_click', 'page.chat_detail.report')
    wx.navigateTo({ url: '/pages/chat-session/index?type=report' })
  },

  onChatPhotoLoad(e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) {
    handleChatPhotoLoad(this, e)
  },

  toggleChatPhoto(e: WechatMiniprogram.TouchEvent) {
    toggleChatPhoto(this, e)
  },

  previewImage(e: WechatMiniprogram.TouchEvent) {
    openImagePreview(this, e)
  },

  closeImagePreview() {
    closeImagePreview(this)
  },

  onPreviewImageLoad(e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) {
    handlePreviewImageLoad(this, e)
  },

  buildPreviewLayoutStyles(
    naturalW: number,
    naturalH: number,
  ): { previewImgStyle: string; previewFrameStyle: string } | null {
    return buildPreviewLayoutStyles(naturalW, naturalH)
  },

  /** 点击图片区域不穿透关闭（遮罩单独关闭） */
  onPreviewContentCatch() {},
})
}
