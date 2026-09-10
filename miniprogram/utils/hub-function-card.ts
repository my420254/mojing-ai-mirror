export type HubFunctionCardKind = 'info' | 'decision' | 'task' | 'result'

export type HubFunctionPrimaryAction = 'open' | 'retry' | 'progress'
export type HubFunctionSecondaryAction = 'dismiss' | 'cancel'

export interface HubDecisionOptionView {
  optionId: string
  label: string
  sendText: string
}

export interface HubFunctionCardSource {
  kind: 'deep-report' | 'skin-diary' | 'skincare-cabinet'
  /** Optional server-projected card type. Progress cards fall back to task/result. */
  cardKind?: HubFunctionCardKind
  /** Stable id for a card that is not backed by an external task. */
  cardId?: string
  title?: string
  label?: string
  body?: string
  options?: Array<string | HubDecisionOptionView>
  primaryLabel?: string
  primaryAction?: HubFunctionPrimaryAction
  secondaryLabel?: string
  secondaryAction?: HubFunctionSecondaryAction | ''
  progress?: number
  status?: string
  taskId?: string
  reportId?: string
  resultId?: string
}

export interface HubFunctionCardView {
  revision?: number
  variant?: 'default' | 'summary_collapsed' | 'result_collapsed'
  cardKind: HubFunctionCardKind
  sourceKind: HubFunctionCardSource['kind']
  cardId: string
  title: string
  body: string
  progress: number
  showProgress: boolean
  primaryLabel: string
  primaryAction: HubFunctionPrimaryAction
  secondaryLabel: string
  secondaryAction: HubFunctionSecondaryAction | ''
  failed: boolean
  options: HubDecisionOptionView[]
  selectedOptionId: string
  decisionStatus: '' | 'pending' | 'done'
  /** 用户已触发重试/取消，等待服务端确认时只展示忙碌态。 */
  actionPending?: boolean
  actionPendingLabel?: string
  fromServer: boolean
  taskId: string
  reportId: string
  resultId: string
}

function sourceKindFromServer(value: unknown): HubFunctionCardSource['kind'] {
  const raw = String(value || '').trim()
  if (raw === 'deep_report' || raw === 'deep-report') return 'deep-report'
  if (raw === 'skincare_cabinet' || raw === 'skincare-cabinet') return 'skincare-cabinet'
  return 'skin-diary'
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
}

function textField(value: Record<string, unknown>, ...keys: string[]): string {
  for (const key of keys) {
    const raw = value[key]
    if (raw !== undefined && raw !== null && String(raw).trim()) return String(raw).trim()
  }
  return ''
}

export function normalizeDecisionOptions(raw: unknown): HubDecisionOptionView[] {
  if (!Array.isArray(raw)) return []
  const out: HubDecisionOptionView[] = []
  raw.forEach((item) => {
    if (typeof item === 'string') {
      const label = item.trim()
      if (label) out.push({ optionId: '', label, sendText: label })
      return
    }
    const option = record(item)
    const label = textField(option, 'label', 'option_id', 'optionId')
    if (!label) return
    const optionId = textField(option, 'option_id', 'optionId')
    const sendText = textField(option, 'send_text', 'sendText') || label
    out.push({ optionId, label, sendText })
  })
  return out
}

export function decisionConfirmIdempotencyKey(cardId: string, optionId: string): string {
  return `decision:${String(cardId || '').trim()}:${String(optionId || '').trim()}`
}

function isFailedStatus(status?: string): boolean {
  return status === 'failed' || status === 'cancelled'
}

function defaultBody(kind: HubFunctionCardSource['kind'], cardKind: HubFunctionCardKind): string {
  if (cardKind === 'result') {
    if (kind === 'deep-report') return '深度报告已生成，可查看完整内容。'
    if (kind === 'skin-diary') return '今日肌肤日记已生成，可查看肤况总结和护肤安排。'
    return '资料整理完成，请确认是否加入护肤柜。'
  }
  if (kind === 'deep-report') return '正在生成深度报告，完成后可在这里查看。'
  if (kind === 'skin-diary') return '正在生成肌肤日记，完成后可在这里查看。'
  return '正在识别护肤品。'
}

export function mapProgressCardToHubFunctionCard(
  card: HubFunctionCardSource,
): HubFunctionCardView | null {
  if (!card || !card.kind) return null
  const title = String(card.title || '').trim() || String(card.label || '').trim()
  if (!title) return null
  const failed = isFailedStatus(card.status)
  const completed = card.status === 'completed'
  const progress = Math.max(0, Math.min(100, Math.round(Number(card.progress) || 0)))

  if (completed) {
    return {
      cardKind: 'result',
      sourceKind: card.kind,
      cardId: String(card.cardId || '').trim(),
      title,
      body: String(card.body || '').trim() || defaultBody(card.kind, 'result'),
      progress: 100,
      showProgress: false,
      primaryLabel: '查看',
      primaryAction: 'open',
      secondaryLabel: '',
      secondaryAction: '',
      failed: false,
      options: normalizeDecisionOptions(card.options),
      selectedOptionId: '',
      decisionStatus: '',
      fromServer: false,
      taskId: String(card.taskId || '').trim(),
      reportId: String(card.reportId || '').trim(),
      resultId: String(card.resultId || '').trim(),
    }
  }

  if (failed) {
    return {
      cardKind: 'task',
      sourceKind: card.kind,
      cardId: String(card.cardId || '').trim(),
      title,
      body: '这次没有生成成功。可以重试，或先关掉这张卡。',
      progress: 0,
      showProgress: false,
      primaryLabel: '重试',
      primaryAction: 'retry',
      secondaryLabel: '关掉',
      secondaryAction: 'dismiss',
      failed: true,
      options: [],
      selectedOptionId: '',
      decisionStatus: '',
      fromServer: false,
      taskId: String(card.taskId || '').trim(),
      reportId: String(card.reportId || '').trim(),
      resultId: String(card.resultId || '').trim(),
    }
  }

  const cardKind = card.cardKind || 'task'
  return {
    cardKind,
    sourceKind: card.kind,
    cardId: String(card.cardId || '').trim(),
    title,
    body: String(card.body || '').trim() || defaultBody(card.kind, cardKind),
    progress: Math.min(progress, 99),
    showProgress: cardKind === 'task',
    primaryLabel: String(card.primaryLabel || '').trim() || (cardKind === 'info' ? '知道了' : '查看进度'),
    primaryAction: card.primaryAction || (cardKind === 'info' ? 'open' : 'progress'),
    secondaryLabel: String(card.secondaryLabel || '').trim() || (cardKind === 'task' && card.taskId ? '取消' : ''),
    secondaryAction: card.secondaryAction || (cardKind === 'task' && card.taskId ? 'cancel' : ''),
    failed: false,
    options: normalizeDecisionOptions(card.options),
    selectedOptionId: '',
    decisionStatus: '',
    fromServer: false,
    taskId: String(card.taskId || '').trim(),
    reportId: String(card.reportId || '').trim(),
    resultId: String(card.resultId || '').trim(),
  }
}

/** 仅在已有 ≥2 个选项时产出决策卡。选项需 HotGo/Agent 投影后由页面传入，本函数不发明契约。 */
export function mapDecisionCard(input: {
  cardId?: string
  title?: string
  body?: string
  options?: Array<string | HubDecisionOptionView>
  sourceKind?: HubFunctionCardSource['kind']
}): HubFunctionCardView | null {
  const options = normalizeDecisionOptions(input.options)
  if (options.length < 2) return null
  const title = String(input.title || '').trim() || '请选择'
  const body = String(input.body || '').trim() || '选一项后继续。'
  return {
    cardKind: 'decision',
    sourceKind: input.sourceKind || 'skin-diary',
    cardId: String(input.cardId || '').trim(),
    title,
    body,
    progress: 0,
    showProgress: false,
    primaryLabel: '',
    primaryAction: 'open',
    secondaryLabel: '',
    secondaryAction: '',
    failed: false,
    options,
    selectedOptionId: '',
    decisionStatus: 'pending',
    fromServer: false,
    taskId: '',
    reportId: '',
    resultId: '',
  }
}

function mapServerAction(
  raw: unknown,
  fallbackType: HubFunctionPrimaryAction,
  fallbackLabel: string,
): { action: HubFunctionPrimaryAction; label: string } {
  const action = record(raw)
  const type = textField(action, 'action_type', 'actionType')
  const label = textField(action, 'label') || fallbackLabel
  if (type === 'retry') return { action: 'retry', label }
  if (type === 'view_progress') return { action: 'progress', label }
  if (type === 'view_result' || type === 'acknowledge' || type === 'select') {
    return { action: 'open', label }
  }
  return { action: fallbackType, label }
}

/** 把 HotGo/Agent 的 snake_case card envelope 归一成中枢卡视图。 */
export function mapServerFunctionCard(raw: unknown): HubFunctionCardView | null {
  const card = record(raw)
  const cardKind = textField(card, 'card_kind', 'cardKind') as HubFunctionCardKind
  if (cardKind !== 'info' && cardKind !== 'decision' && cardKind !== 'task' && cardKind !== 'result') {
    return null
  }
  const title = textField(card, 'title')
  if (!title) return null
  const sourceKind = sourceKindFromServer(textField(card, 'source_kind', 'sourceKind'))
  const task = record(card.task)
  const result = record(card.result)
  const taskStatus = textField(task, 'status')
  const failed = cardKind === 'task' && (taskStatus === 'failed' || taskStatus === 'cancelled')
  const progress = Math.max(0, Math.min(100, Math.round(Number(task.progress_percent ?? task.progressPercent) || 0)))
  const options = normalizeDecisionOptions(card.options)
  if (cardKind === 'decision' && options.length < 2) return null
  const fallbackPrimary = cardKind === 'result'
    ? { action: 'open' as const, label: '查看' }
    : cardKind === 'task'
      ? (failed
        ? { action: 'retry' as const, label: '重试' }
        : { action: 'progress' as const, label: '查看进度' })
      : { action: 'open' as const, label: '知道了' }
  const primary = mapServerAction(card.primary_action || card.primaryAction, fallbackPrimary.action, fallbackPrimary.label)
  const secondaryRaw = card.secondary_action ?? card.secondaryAction
  const secondary = secondaryRaw
    ? {
      label: textField(record(secondaryRaw), 'label') || (failed ? '关掉' : ''),
      action: (['dismiss', 'cancel'].includes(textField(record(secondaryRaw), 'action_type', 'actionType')) ? textField(record(secondaryRaw), 'action_type', 'actionType') : '') as HubFunctionSecondaryAction | '',
    }
    : ('secondary_action' in card || 'secondaryAction' in card)
      ? { label: '', action: '' as const }
      : { label: failed ? '关掉' : cardKind === 'task' ? '取消' : '', action: failed ? 'dismiss' as const : cardKind === 'task' ? 'cancel' as const : '' as const }
  const decisionStatusRaw = textField(card, 'decision_status', 'decisionStatus')
  const decisionStatus = decisionStatusRaw === 'done' || decisionStatusRaw === 'pending'
    ? decisionStatusRaw
    : (cardKind === 'decision' ? 'pending' : '')
  return {
    revision: Number(card.revision) || 0,
    cardKind,
    sourceKind,
    variant: card.variant === 'summary_collapsed' || card.variant === 'result_collapsed' ? card.variant : 'default',
    cardId: textField(card, 'card_id', 'cardId'),
    title,
    body: textField(card, 'body') || (failed ? '这次没有生成成功。可以重试，或先关掉这张卡。' : defaultBody(sourceKind, cardKind)),
    progress: cardKind === 'result' ? 100 : Math.min(progress, 99),
    showProgress: cardKind === 'task' && !failed && taskStatus !== 'completed',
    primaryLabel: card.primary_action === null || cardKind === 'decision' || (failed && task.retryable === false) ? '' : primary.label,
    primaryAction: primary.action,
    secondaryLabel: cardKind === 'decision' ? '' : secondary.label,
    secondaryAction: cardKind === 'decision' ? '' : secondary.action,
    failed,
    options,
    selectedOptionId: textField(card, 'selected_option_id', 'selectedOptionId'),
    decisionStatus,
    fromServer: true,
    taskId: textField(task, 'task_id', 'taskId') || textField(card, 'task_id', 'taskId'),
    reportId: textField(result, 'result_id', 'resultId', 'content_id', 'contentId'),
    resultId: textField(result, 'result_id', 'resultId', 'content_id', 'contentId'),
  }
}

export function markDecisionOptionSelected(
  card: HubFunctionCardView,
  optionId: string,
): HubFunctionCardView {
  return {
    ...card,
    selectedOptionId: optionId,
    decisionStatus: 'done',
  }
}

export function splitHubFunctionCards(views: HubFunctionCardView[] | undefined): {
  processCards: HubFunctionCardView[]
  resultCards: HubFunctionCardView[]
} {
  const processCards: HubFunctionCardView[] = []
  const resultCards: HubFunctionCardView[] = []
  for (const view of views || []) {
    if (view.cardKind === 'result') resultCards.push(view)
    else processCards.push(view)
  }
  return { processCards, resultCards }
}

export function hubResultMessageKey(card: HubFunctionCardView): string {
  const id = card.cardId || card.taskId || card.reportId || card.resultId || 'latest'
  return `hub-result-${card.sourceKind}-${id}`
}

export function hubProcessTaskId(card: HubFunctionCardView): string {
  const direct = String(card.taskId || '').trim()
  if (direct) return direct
  const cardId = String(card.cardId || '').trim()
  const match = cardId.match(/(?:^|:)task:(.+)$/)
  return match ? String(match[1] || '').trim() : ''
}

export function hubProcessIdentity(card: HubFunctionCardView): string {
  if (card.cardKind === 'decision' || card.cardKind === 'info') {
    return `key:${hubProcessMessageKey(card)}`
  }
  const taskId = hubProcessTaskId(card)
  if (card.cardKind === 'task' && taskId) {
    return `task:${card.sourceKind}:${taskId}`
  }
  if (card.cardKind === 'task') {
    return `task-kind:${card.sourceKind}`
  }
  return `key:${hubProcessMessageKey(card)}`
}

export function hubProcessMessageKey(card: HubFunctionCardView): string {
  // 任务卡同时可能来自 SSE card 和 task progress 查询；task_id 是两条
  // 投影的共同业务身份，优先使用它避免同一任务在消息流中出现两次。
  const taskId = hubProcessTaskId(card)
  const id = card.cardKind === 'task'
    ? (taskId || card.cardId || card.reportId || card.resultId || 'latest')
    : (card.cardId || card.taskId || card.reportId || card.resultId || 'latest')
  return `hub-card-${card.sourceKind}-${id}`
}

function preferHubProcessCard(current: HubFunctionCardView, incoming: HubFunctionCardView): HubFunctionCardView {
  if ((current.revision || 0) || (incoming.revision || 0)) {
    return (incoming.revision || 0) > (current.revision || 0) ? incoming : current
  }
  const failedWinner = current.failed !== incoming.failed
    ? (current.failed ? incoming : current)
    : null
  const currentProgress = Number(current.progress) || 0
  const incomingProgress = Number(incoming.progress) || 0
  const progressWinner = incomingProgress !== currentProgress
    ? (incomingProgress > currentProgress ? incoming : current)
    : null
  const sourceWinner = current.fromServer !== incoming.fromServer
    ? (current.fromServer ? incoming : current)
    : null
  const idWinner = Boolean(hubProcessTaskId(current)) !== Boolean(hubProcessTaskId(incoming))
    ? (hubProcessTaskId(current) ? current : incoming)
    : null
  const winner = failedWinner || progressWinner || sourceWinner || idWinner || incoming
  const other = winner === current ? incoming : current
  const winnerBody = String(winner.body || '').trim()
  const otherBody = String(other.body || '').trim()
  const looksLikePercentLabel = /·\s*\d+%$/.test(winnerBody)
  return {
    ...winner,
    progress: Math.max(currentProgress, incomingProgress),
    taskId: hubProcessTaskId(winner) || hubProcessTaskId(other) || winner.taskId,
    cardId: winner.cardId || other.cardId,
    reportId: winner.reportId || other.reportId,
    resultId: winner.resultId || other.resultId,
    body: looksLikePercentLabel && otherBody ? otherBody : (winnerBody || otherBody),
  }
}

/** SSE 任务卡和进度查询卡可能 task_id / card_id 不同；同一业务只留一张。 */
export function dedupeHubProcessCards(cards: HubFunctionCardView[] | undefined): HubFunctionCardView[] {
  const byIdentity = new Map<string, HubFunctionCardView>()
  for (const card of cards || []) {
    const identity = hubProcessIdentity(card)
    const existing = byIdentity.get(identity)
    byIdentity.set(identity, existing ? preferHubProcessCard(existing, card) : card)
  }
  const identityDeduped = [...byIdentity.values()]
  const activeByKind = new Map<string, HubFunctionCardView>()
  const rest: HubFunctionCardView[] = []
  for (const card of identityDeduped) {
    if (card.cardKind === 'task' && !card.failed) {
      const identity = hubProcessIdentity(card)
      const existing = activeByKind.get(identity)
      activeByKind.set(identity, existing ? preferHubProcessCard(existing, card) : card)
      continue
    }
    rest.push(card)
  }
  return [...rest, ...activeByKind.values()]
}

/** 消息流里同一种进行中任务只保留一张，进度高的覆盖占位卡。 */
export function collapseInProgressHubProcessMessages<T extends {
  role?: string
  msgKey?: string
  content?: string
  hubFunctionCard?: HubFunctionCardView
}>(messages: T[] | undefined): T[] {
  const list = [...(messages || [])]
  const bestByKind = new Map<string, { index: number; card: HubFunctionCardView }>()
  list.forEach((item, index) => {
    const card = item.role === 'hub_card' ? item.hubFunctionCard : undefined
    if (!card || card.cardKind !== 'task' || card.failed) return
    const identity = hubProcessIdentity(card)
    const prev = bestByKind.get(identity)
    if (!prev) {
      bestByKind.set(identity, { index, card })
      return
    }
    bestByKind.set(identity, {
      index: prev.index,
      card: preferHubProcessCard(prev.card, card),
    })
  })
  return list.flatMap((item, index) => {
    const card = item.role === 'hub_card' ? item.hubFunctionCard : undefined
    if (!card || card.cardKind !== 'task' || card.failed) return [item]
    const best = bestByKind.get(hubProcessIdentity(card))
    if (!best || index !== best.index) return []
    if (best.card === card) return [item]
    return [{
      ...item,
      msgKey: hubProcessMessageKey(best.card),
      content: best.card.body,
      hubFunctionCard: best.card,
    }]
  })
}

export interface HubProcessMessagePatch {
  role: 'hub_card'
  msgKey: string
  sentAtMs: number
  content: string
  hubFunctionCard: HubFunctionCardView
}

/**
 * 将尚未完成的功能卡固定在消息流中的原位置。
 *
 * 进度刷新时不能简单 push 到列表尾部，否则用户继续聊天后，任务卡会
 * 被重新挪到新一轮消息下面，看起来像输入栏的浮层。没有过程卡时会清理
 * 客户端临时卡，但不会触碰服务端历史消息。
 */
export function upsertHubProcessMessages<T extends {
  role?: string
  msgKey?: string
  sentAtMs?: number
  content?: string
  hubFunctionCard?: HubFunctionCardView
}>(
  messages: T[] | undefined,
  processCards: HubFunctionCardView[],
  now = Date.now(),
): T[] {
  const list = [...(messages || [])]
  const pending = new Map(
    dedupeHubProcessCards(processCards).map((card) => [hubProcessIdentity(card), card]),
  )
  const rows: T[] = []

  const takePendingFor = (existing?: HubFunctionCardView): HubFunctionCardView | undefined => {
    if (!existing) return undefined
    const identity = hubProcessIdentity(existing)
    const direct = pending.get(identity)
    if (direct) {
      pending.delete(identity)
      return (existing.revision || direct.revision) ? preferHubProcessCard(existing, direct) : direct
    }
    if (hubProcessTaskId(existing)) return undefined
    if (existing.cardKind !== 'task' || existing.failed) return undefined
    for (const [id, card] of pending) {
      if (card.cardKind === 'task' && !card.failed && !hubProcessTaskId(card) && card.sourceKind === existing.sourceKind) {
        pending.delete(id)
        return card
      }
    }
    return undefined
  }

  for (const item of list) {
    if (item.role !== 'hub_card') {
      rows.push(item)
      continue
    }
    const card = takePendingFor(item.hubFunctionCard)
    if (card) {
      rows.push({
        ...item,
        msgKey: hubProcessMessageKey(card),
        content: card.body,
        hubFunctionCard: card,
      })
    } else if (item.hubFunctionCard?.fromServer) {
      const existing = item.hubFunctionCard
      const colliding = existing.cardKind === 'task' && !existing.failed
        && [...pending.values()].some((card) => (
          card.cardKind === 'task' && !card.failed && card.sourceKind === existing.sourceKind
        ))
      if (!colliding) rows.push(item)
    }
  }
  // Each existing card keeps its own position. A new card belongs to the
  // current turn, never to the position of the first historical card.
  for (const card of pending.values()) {
    rows.push({
      role: 'hub_card',
      msgKey: hubProcessMessageKey(card),
      sentAtMs: now,
      content: card.body,
      hubFunctionCard: card,
    } as T)
  }
  return collapseInProgressHubProcessMessages(rows)
}

export interface HubResultMessagePatch {
  role: 'hub_result'
  msgKey: string
  sentAtMs: number
  content: string
  hubResultCard: HubFunctionCardView
}

export function collapseHubResultMessages<T extends {
  role?: string
  hubResultCollapsed?: boolean
}>(messages: T[] | undefined): T[] {
  const list = [...(messages || [])]
  let lastResultIndex = -1
  for (let i = list.length - 1; i >= 0; i -= 1) {
    if (list[i].role === 'hub_result') {
      lastResultIndex = i
      break
    }
  }
  if (lastResultIndex < 0) return list
  return list.map((item, index) => index === lastResultIndex
    ? { ...item, hubResultCollapsed: true }
    : item)
}

export function upsertHubResultMessages<T extends {
  role?: string
  msgKey?: string
  sentAtMs?: number
  content?: string
  hubResultCard?: HubFunctionCardView
  hubFunctionCard?: HubFunctionCardView
  hubResultCollapsed?: boolean
}>(
  messages: T[] | undefined,
  resultCards: HubFunctionCardView[],
  now = Date.now(),
): T[] {
  const list = [...(messages || [])]
  for (const card of resultCards) {
    const key = hubResultMessageKey(card)
    const idx = list.findIndex((item) => item.msgKey === key)
    const previous = idx >= 0 ? list[idx].hubResultCard : undefined
    if (previous?.revision && previous.revision >= (card.revision || 0)) continue
    const row = {
      ...(idx >= 0 ? list[idx] : {}),
      role: 'hub_result',
      msgKey: key,
      sentAtMs: idx >= 0 ? (list[idx].sentAtMs || now) : now,
      content: card.body,
      hubResultCard: card,
      hubResultCollapsed: idx >= 0 ? list[idx].hubResultCollapsed : Boolean(card.variant && card.variant !== 'default'),
    } as T
    if (idx >= 0) list[idx] = row
    else list.push(row)
  }
  return dropHubProcessMessagesCoveredByResults(list)
}

export function hubResultCoversProcess(
  result: HubFunctionCardView,
  process: HubFunctionCardView,
): boolean {
  if (result.cardKind !== 'result' || process.cardKind !== 'task' || process.failed) return false
  if (result.sourceKind !== process.sourceKind) return false
  const processId = hubProcessTaskId(process)
  const resultId = hubProcessTaskId(result)
  if (processId && resultId) return processId === resultId
  return !processId && !resultId
}

/** 同一任务已有结果卡时，去掉进行中的过程卡（含进度查询卡插在结果后面的情况）。 */
export function dropHubProcessMessagesCoveredByResults<T extends {
  role?: string
  hubFunctionCard?: HubFunctionCardView
  hubResultCard?: HubFunctionCardView
}>(messages: T[] | undefined): T[] {
  const list = [...(messages || [])]
  const lastResultIndexByKind = new Map<string, number>()
  const resultTaskIdsByKind = new Map<string, Set<string>>()
  list.forEach((item, index) => {
    const result = item.role === 'hub_result' ? item.hubResultCard : undefined
    if (!result || result.cardKind !== 'result') return
    lastResultIndexByKind.set(result.sourceKind, index)
    const taskId = hubProcessTaskId(result)
    if (!taskId) return
    const ids = resultTaskIdsByKind.get(result.sourceKind) || new Set<string>()
    ids.add(taskId)
    resultTaskIdsByKind.set(result.sourceKind, ids)
  })
  return list.filter((item, index) => {
    const process = item.role === 'hub_card' ? item.hubFunctionCard : undefined
    if (!process || process.cardKind !== 'task' || process.failed) return true
    const lastResultIndex = lastResultIndexByKind.get(process.sourceKind)
    if (lastResultIndex == null) return true
    const taskId = hubProcessTaskId(process)
    const completedIds = resultTaskIdsByKind.get(process.sourceKind)
    if (taskId && completedIds?.has(taskId)) return false
    if (index <= lastResultIndex) return false
    if (taskId && completedIds && !completedIds.has(taskId)) return true
    return false
  })
}

export function liveTaskCoveredByResults(
  sourceKind: HubFunctionCardView['sourceKind'],
  taskId: string | undefined,
  resultCards: HubFunctionCardView[] | undefined,
): boolean {
  const id = String(taskId || '').trim()
  const results = (resultCards || []).filter((result) => result.cardKind === 'result' && result.sourceKind === sourceKind)
  if (!results.length) return false
  const resultIds = results.map((result) => hubProcessTaskId(result)).filter(Boolean)
  if (id && resultIds.length > 0) return resultIds.includes(id)
  return true
}

export function filterProcessCardsCoveredByResults(
  processCards: HubFunctionCardView[] | undefined,
  resultCards: HubFunctionCardView[] | undefined,
): HubFunctionCardView[] {
  return (processCards || []).filter((card) => (
    card.cardKind !== 'task'
    || card.failed
    || !liveTaskCoveredByResults(card.sourceKind, hubProcessTaskId(card), resultCards)
  ))
}

export function isEphemeralHubProcessMessage<T extends {
  role?: string
  hubFunctionCard?: HubFunctionCardView
}>(item: T | undefined): boolean {
  const card = item?.role === 'hub_card' ? item.hubFunctionCard : undefined
  return Boolean(card && card.cardKind === 'task' && !card.failed)
}

/** 长期历史去掉已结束的过程卡；进行中的过程卡仍留在当前轮。 */
export function filterDurableHubHistoryMessages<T extends {
  role?: string
  hubFunctionCard?: HubFunctionCardView
  hubResultCard?: HubFunctionCardView
}>(messages: T[] | undefined, keepLiveProcess = true): T[] {
  const list = dropHubProcessMessagesCoveredByResults(messages)
  if (keepLiveProcess) return list
  return list.filter((item) => !isEphemeralHubProcessMessage(item))
}

/**
 * 历史接口不含客户端结果卡/换题条。
 * 结果卡和换题摘要都要能回访，全量刷新时从本地时间轴补回。
 */
export function overlayHubClientMessages<T extends { role?: string; msgKey?: string }>(
  nextMessages: T[] | undefined,
  previousMessages: T[] | undefined,
): T[] {
  const next = (nextMessages || []).filter((item) => item.role !== 'time')
  const keys = new Set(next.map((item) => item.msgKey).filter(Boolean) as string[])
  const extra = (previousMessages || []).filter((item) => {
    if (
      item.role !== 'hub_result'
      && item.role !== 'hub_turn'
      && !String(item.msgKey || '').startsWith('hub-hardware-handoff:')
    ) return false
    return Boolean(item.msgKey) && !keys.has(String(item.msgKey))
  })
  return [...next, ...extra]
}

export function mapGenerationProgressToHubFunctionCards(
  cards: HubFunctionCardSource[] | undefined,
): HubFunctionCardView[] {
  return (cards || [])
    .map((card) => mapProgressCardToHubFunctionCard(card))
    .filter((item): item is HubFunctionCardView => Boolean(item))
}
