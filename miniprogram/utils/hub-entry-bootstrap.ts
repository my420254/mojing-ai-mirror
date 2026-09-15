import { ChatApi } from '../api/chat'
import DeviceApi from '../api/device'
import TaskApi from '../api/task'
import { splitChatHistoryAiToBubbleTexts } from './ai-protocol-stream'
import { parseSendTimeToMs } from './chat-list-time'
import {
  buildHardwareDialogueHandoff,
  type HardwareDialogueHandoff,
} from './hardware-dialogue-handoff'
import {
  HUB_DAILY_GREETING,
  hubDeviceStatusFromList,
  isFreshMirrorHandoff,
  readHubViewedTaskIds,
  mirrorHandoffViewKey,
  resolveHubEntry,
  type HubDeviceStatus,
  type HubEntryResolveResult,
} from './hub-entry-state'

/** 与会话列表硬件预览一致：内部控制标记不进入承接摘要 */
const FIRST_TOKEN_PREFIX = '【已发送给用户的第一气泡，可以延续这条消息继续输出】'

export interface HubBootstrapPayload extends HubEntryResolveResult {
  deviceStatus: HubDeviceStatus
  hardwareHandoff: HardwareDialogueHandoff | null
}

export async function fetchHardwareDialoguePreview(): Promise<{
  preview: string
  activityMs: number
  handoff: HardwareDialogueHandoff | null
} | null> {
  try {
    const result = await ChatApi.listSessions(
      { pageNo: 1, pageSize: 1, type: 1 },
      { showLoading: false, showError: false, auth: true },
    )
    const latest = result.code === 0 ? result.data?.list?.[0] : undefined
    if (!latest) return { preview: '', activityMs: 0, handoff: null }
    const last = latest.lastMessage
    let rawContent = String(last?.content || '').trim()
    if (rawContent.startsWith(FIRST_TOKEN_PREFIX)) {
      rawContent = rawContent.slice(FIRST_TOKEN_PREFIX.length).trimStart()
    }
    let preview = ''
    if (rawContent) {
      const bubbles = splitChatHistoryAiToBubbleTexts(rawContent, last?.messageType)
      const lastBubble = bubbles[bubbles.length - 1] || ''
      preview = lastBubble.trim() || rawContent
    }
    if (!preview && last?.messageType === 'image') preview = '[图片]'
    const activityRaw = last?.sendTime || latest.updateTime || latest.createTime
    const activityMs = parseSendTimeToMs(activityRaw) ?? 0
    const sessionId = String(latest.sessionId || '').trim()
    let handoff: HardwareDialogueHandoff | null = null
    if (sessionId && preview) {
      // 轮数统计是增强信息；详情请求偶发失败时仍保留已有的轻量承接提示。
      try {
        const history = await ChatApi.getHistory(
          { sessionId, pageNo: 1, pageSize: 200 },
          { showLoading: false, showError: false, auth: true },
        )
        if (history.code === 0) {
          const chronological = (history.data?.list || []).slice().reverse()
          handoff = buildHardwareDialogueHandoff({
            sessionId,
            preview,
            activityMs,
            messages: chronological,
          })
        }
      } catch {
        // 由 resolveHubEntry 使用 preview 继续走原有 mirror_handoff 降级路径。
      }
    }
    return { preview: preview || '', activityMs, handoff }
  } catch {
    return null
  }
}

export async function loadHubBootstrap(): Promise<HubBootstrapPayload> {
  const viewedTaskIds = readHubViewedTaskIds()
  const [taskOutcome, mirrorOutcome, deviceOutcome] = await Promise.all([
    TaskApi.list({ showLoading: false, showError: false })
      .then((res) => ({
        ok: res.code === 0,
        tasks: res.code === 0 && Array.isArray(res.data) ? res.data : [],
      }))
      .catch(() => ({ ok: false, tasks: [] })),
    fetchHardwareDialoguePreview()
      .then((preview) =>
        preview
          ? {
              ok: true,
              preview: preview.preview,
              activityMs: preview.activityMs,
              handoff: preview.handoff,
            }
          : { ok: false, preview: '', activityMs: 0, handoff: null },
      )
      .catch(() => ({ ok: false, preview: '', activityMs: 0, handoff: null })),
    DeviceApi.getDeviceList({ showLoading: false, showError: false })
      .then((res) => ({
        failed: res.code !== 0,
        devices: res.code === 0 ? res.data || [] : [],
      }))
      .catch(() => ({ failed: true, devices: [] as Array<{ status?: number }> })),
  ])

  const mirrorViewed = readHubViewedTaskIds().includes(mirrorHandoffViewKey(
    mirrorOutcome.handoff?.sessionId || '', mirrorOutcome.activityMs,
  ))
  const resolved = resolveHubEntry({
    tasksOk: taskOutcome.ok,
    tasks: taskOutcome.tasks || [],
    viewedTaskIds: [...viewedTaskIds, ...readHubViewedTaskIds()],
    mirrorOk: mirrorOutcome.ok,
    mirrorPreview: mirrorViewed ? '' : mirrorOutcome.preview,
    mirrorActivityMs: mirrorOutcome.activityMs,
    nowMs: Date.now(),
    dailyGreeting: HUB_DAILY_GREETING,
  })

  return {
    ...resolved,
    deviceStatus: hubDeviceStatusFromList(deviceOutcome.devices, deviceOutcome.failed),
    // 与原有 mirror_handoff 使用同一时效窗口；旧会话不应每次进 Agent 页都占首屏。
    // 三种进页互斥：只有当前就是镜端承接时，才把摘要挂到顶栏。
    hardwareHandoff: resolved.entryState === 'mirror_handoff' && !mirrorViewed && isFreshMirrorHandoff(
      mirrorOutcome.preview,
      mirrorOutcome.activityMs,
      Date.now(),
    ) ? mirrorOutcome.handoff : null,
  }
}
