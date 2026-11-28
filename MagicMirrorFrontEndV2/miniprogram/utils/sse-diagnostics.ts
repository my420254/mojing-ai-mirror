/**
 * SSE 首 Token 延迟诊断工具
 *
 * 三层埋点，精确定位延迟来源：
 *   TCP 层 (onChunkReceived)  → 首字节到达时间（可能只是 Java heartbeat）
 *   SSE 层 (parseAndEmitSse)   → 首个 data 事件解析完成时间
 *   内容层 (onChange/onData)   → 首条可见文字时间
 *
 * 诊断输出示例：
 *   [SSE-Diag] ⏱ send             → requestStart        |   320ms  (ensureSessionId)
 *   [SSE-Diag] ⏱ requestStart     → firstRawChunk       |  2100ms  (TCP 首字节：网络+后端)
 *   [SSE-Diag] ⏱ firstRawChunk    → firstSseEvent       |     3ms  (TCP→SSE 解析，应接近 0)
 *   [SSE-Diag] ⏱ firstSseEvent    → firstContentShown   |    35ms  (首条可见文字)
 *   [SSE-Diag] ⏱ === 总耗时: send → firstContentShown === |  2458ms
 *
 *   [SSE-Diag] 📦 首 TCP chunk: 512 bytes | SSE events: 1 total
 *   [SSE-Diag] ⚠️ requestStart→firstRawChunk > 2s — 请求建连/后端响应慢，非前端渲染问题
 *   [SSE-Diag] ⚠️ firstRawChunk→firstSseEvent > 100ms — 若首 chunk 很小，通常是后端 heartbeat 到 agent 首 token 的时间
 */

interface TimingMark {
  label: string
  ts: number
}

interface SseDiagStats {
  rawChunkCount: number
  rawTotalBytes: number
  firstRawChunkBytes: number
  sseEventCount: number
  dataEventCount: number
  thinkEnterCount: number
  thinkExitCount: number
}

let _enabled = false
let _marks: TimingMark[] = []
let _stats: SseDiagStats = resetStats()
let _firstContentShown = false
let _firstRawChunkMarked = false
let _lastTraceId = ''

function resetStats(): SseDiagStats {
  return {
    rawChunkCount: 0,
    rawTotalBytes: 0,
    firstRawChunkBytes: 0,
    sseEventCount: 0,
    dataEventCount: 0,
    thinkEnterCount: 0,
    thinkExitCount: 0,
  }
}

function mark(label: string) {
  if (!_enabled) return
  _marks.push({ label, ts: Date.now() })
}

function log(msg: string) {
  if (!_enabled) return
  console.log(`[SSE-Diag] ${msg}`)
}

function warn(msg: string) {
  if (!_enabled) return
  console.warn(`[SSE-Diag] ${msg}`)
}

export const sseDiag = {
  enable() {
    _enabled = true
    _marks = []
    _stats = resetStats()
    _firstContentShown = false
    _firstRawChunkMarked = false
    console.log('[SSE-Diag] ✅ 诊断已开启 — 发送一条消息后查看时间线')
  },

  disable() {
    _enabled = false
  },

  isEnabled() {
    return _enabled
  },

  // ── 时间点标记 ─────────────────────────────────────────────────────

  /** 用户点击发送 */
  markSend() {
    _marks = []
    _stats = resetStats()
    _firstContentShown = false
    _firstRawChunkMarked = false
    mark('send')
    log('📤 用户发送消息')
  },

  /** wx.request 发起前 */
  markRequestStart() {
    mark('requestStart')
  },

  /** onChunkReceived 首次触发（TCP 层首字节到达） */
  markFirstRawChunk() {
    if (_firstRawChunkMarked) return
    _firstRawChunkMarked = true
    mark('firstRawChunk')
  },

  /** 首个 SSE 事件解析完成（parseAndEmitSse 首次 emit onData） */
  markFirstSseEvent() {
    if (_marks.some((m) => m.label === 'firstSseEvent')) return
    mark('firstSseEvent')
  },

  /** 首条包含可见文字的内容到达 */
  markFirstContentShown() {
    if (_firstContentShown) return
    _firstContentShown = true
    mark('firstContentShown')
  },

  hasFirstContentShown() {
    return _firstContentShown
  },

  /** SSE 流结束 */
  markDone() {
    mark('done')
  },

  /** 记录当前 SSE 请求的 X-Trace-Id，便于端到端排障追踪 */
  recordTraceId(traceId: string) {
    const clean = String(traceId || '').trim()
    if (!clean) return
    _lastTraceId = clean
    log(`🔗 X-Trace-Id: ${clean}`)
  },

  getLastTraceId() {
    return _lastTraceId
  },

  // ── 统计记录 ───────────────────────────────────────────────────────

  /** TCP 层：onChunkReceived 每次触发时调用（chat.ts） */
  recordRawChunk(bytes: number) {
    if (!_enabled) return
    _stats.rawChunkCount++
    _stats.rawTotalBytes += bytes
    if (_stats.rawChunkCount === 1) {
      _stats.firstRawChunkBytes = bytes
    }
  },

  /** SSE 层：onData 每次触发时调用（chat-detail） */
  recordSseEvent(eventType: string) {
    if (!_enabled) return
    _stats.sseEventCount++
    if (eventType === 'data' || eventType === '') _stats.dataEventCount++
  },

  recordThinkEnter() {
    if (!_enabled) return
    _stats.thinkEnterCount++
  },

  recordThinkExit() {
    if (!_enabled) return
    _stats.thinkExitCount++
  },

  // ── 输出报告 ───────────────────────────────────────────────────────

  printReport() {
    if (!_enabled) return
    const labelMap: Record<string, TimingMark> = {}
    for (const m of _marks) labelMap[m.label] = m

    log('══════════════════════════════════════════════')
    log('📋 SSE 首 Token 延迟诊断报告')
    if (_lastTraceId) {
      log(`🔗 X-Trace-Id: ${_lastTraceId}`)
    }
    log('══════════════════════════════════════════════')

    // 首 chunk ≤32 bytes 视为 Go 网关心跳（如 ": connected\n\n"）；此时
    // firstRawChunk→firstSseEvent 衡量的是 Agent/LLM 首 token 等待，而非前端解析。
    const firstChunkLooksLikeHeartbeat = _stats.firstRawChunkBytes > 0 && _stats.firstRawChunkBytes <= 32

    // 时间段分析：每段独立阈值 [黄, 红]（ms）
    const pairs: Array<{ from: string; to: string; desc: string; warnMs?: [number, number] }> = [
      { from: 'send', to: 'requestStart', desc: 'ensureSessionId + Stream 初始化', warnMs: [300, 1000] },
      { from: 'requestStart', to: 'firstRawChunk', desc: 'TCP 首字节：网络 + 网关建连（通常是心跳）', warnMs: [500, 2000] },
      firstChunkLooksLikeHeartbeat
        ? { from: 'firstRawChunk', to: 'firstSseEvent', desc: '心跳→首个 data 事件 = Agent 路由+LLM 首 token 等待', warnMs: [3000, 6000] }
        : { from: 'firstRawChunk', to: 'firstSseEvent', desc: '首字节→首个 data 事件（非心跳，应接近 0）', warnMs: [100, 500] },
      { from: 'firstSseEvent', to: 'firstContentShown', desc: 'SSE→可见文字（含 think 剥离 + 打字机）', warnMs: [300, 1000] },
      { from: 'send', to: 'firstContentShown', desc: '⭐ 总计：用户发送 → 首字显示', warnMs: [4000, 8000] },
    ]

    for (const { from, to, desc, warnMs } of pairs) {
      const a = labelMap[from]
      const b = labelMap[to]
      if (a && b) {
        const delta = b.ts - a.ts
        const icon = !warnMs ? '⚪' : delta > warnMs[1] ? '🔴' : delta > warnMs[0] ? '🟡' : '🟢'
        log(`${icon} ${from.padEnd(16)} → ${to.padEnd(20)} | ${String(delta).padStart(5)}ms  (${desc})`)
      } else {
        log(`⚠️  缺少标记: ${from} 或 ${to}`)
      }
    }

    // TCP 层诊断
    log('──────────────────────────────────────────────')
    log('📦 TCP 层 (onChunkReceived):')
    log(`   首 chunk 大小: ${_stats.firstRawChunkBytes} bytes`)
    log(`   总 chunk 数: ${_stats.rawChunkCount}`)
    log(`   总接收字节: ${_stats.rawTotalBytes} bytes`)

    // SSE 层诊断
    log('📊 SSE 层 (parseAndEmitSse):')
    log(`   SSE event 总数: ${_stats.sseEventCount} (data: ${_stats.dataEventCount})`)
    log(`   Think 块切换次数: enter=${_stats.thinkEnterCount} exit=${_stats.thinkExitCount}`)

    // 诊断建议
    log('──────────────────────────────────────────────')
    log('🩺 诊断建议:')

    const reqToRaw = labelMap['firstRawChunk'] && labelMap['requestStart']
      ? labelMap['firstRawChunk'].ts - labelMap['requestStart'].ts
      : -1

    const rawToSse = labelMap['firstSseEvent'] && labelMap['firstRawChunk']
      ? labelMap['firstSseEvent'].ts - labelMap['firstRawChunk'].ts
      : -1

    if (reqToRaw > 2000) {
      warn(`   🔴 TCP 首字节耗时 ${reqToRaw}ms (>2s)`)
      warn('      后端/Agent 响应太慢，或网络延迟过高。')
      warn('      请在后端 Java Controller、n8n workflow、LLM 调用处加时间戳定位。')
    } else if (reqToRaw > 500) {
      warn(`   🟡 TCP 首字节耗时 ${reqToRaw}ms (500ms-2s)`)
      warn('      后端响应偏慢，建议检查 n8n 冷启动或 LLM 排队时间。')
    } else {
      log(`   🟢 TCP 首字节耗时 ${reqToRaw}ms — 后端响应正常`)
    }

    if (firstChunkLooksLikeHeartbeat && rawToSse >= 0) {
      const level = rawToSse > 6000 ? '🔴' : rawToSse > 3000 ? '🟡' : '🟢'
      const say = level === '🟢' ? log : warn
      say(`   ${level} Agent 首 token 等待 ${rawToSse}ms（首 chunk ${_stats.firstRawChunkBytes} bytes 为网关心跳）`)
      if (level !== '🟢') {
        say('      前端解析无延迟；耗时在 Agent 路由/检索/LLM 首 token。')
        say('      请对照后端 [SSE 心跳已发送] → [agent text raw] 的时间差定位。')
      }
    } else if (rawToSse > 500) {
      warn(`   🔴 首字节 → 首个 data 事件间隔 ${rawToSse}ms (>500ms)`)
      warn('      数据已到达前端，但迟迟没有完整的 SSE data 事件。')
      warn('      后端/网关可能在攒数据不 flush：')
      warn('        - Go: 检查每次 write 后是否调用 Flush()')
      warn('        - Nginx: 检查 proxy_buffering 是否开启，应设为 off 或添加 X-Accel-Buffering: no')
      warn(`        - 首个 TCP chunk 大小 ${_stats.firstRawChunkBytes} bytes — 如果远超 1KB，说明后端在攒包`)
    } else if (rawToSse > 100) {
      warn(`   🟡 TCP→SSE 间隔 ${rawToSse}ms — 轻微积压`)
    } else if (rawToSse >= 0) {
      log(`   🟢 TCP→SSE 间隔 ${rawToSse}ms — 流式正常`)
    }

    if (_stats.thinkEnterCount > 0) {
      log(`   ℹ️ 检测到 ${_stats.thinkEnterCount} 个 <think> 块 — 模型先输出 CoT 推理再出正文，正常现象`)
    }

    if (_stats.rawChunkCount <= 2 && _stats.rawTotalBytes > 1024) {
      warn('   ⚠️ TCP chunk 数极少但数据量大 — 后端可能未启用真正的流式传输，')
      warn('      整段回复被当作一次性的 chunk 发出。请检查：')
      warn('        - n8n Webhook Response 节点是否配置为 "Streaming"')
      warn('        - Java 后端是否在收到 n8n 流式响应的每个片段后立刻 write + flush')
    }

    log('══════════════════════════════════════════════')
  },
}
