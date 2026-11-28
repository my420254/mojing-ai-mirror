const test = require('node:test')
const assert = require('node:assert/strict')
const { loadTsModule } = require('./_ts-module-loader.cjs')

const helpers = loadTsModule('miniprogram/pages/chat-detail/session-helpers.ts', {
  mocks: {
    'miniprogram/utils/user-info.ts': {
      getStoredUserId: () => 'u-1',
      getStoredUserInfo: () => null,
      getStoredUserDisplayName: () => '',
    },
    'miniprogram/utils/request.ts': { getAccessToken: () => 'tok' },
  },
})

const decisionController = loadTsModule(
  'miniprogram/pages/chat-detail/controllers/hub-decision-controller.ts',
)

test('quickJumpForGenieReply attaches cabinet-entry or camera quick jump for matching intents and suppresses already-added replies', () => {
  const addJump = helpers.quickJumpForGenieReply('帮我添加一瓶护肤品', '还没检测到待入柜记录')
  assert.equal(addJump?.action, 'navigate')
  assert.equal(addJump?.url, '/pages/skincare-cabinet/product-entry/index?from=agent')

  // Already added -> should not suggest adding again.
  assert.equal(
    helpers.quickJumpForGenieReply('帮我添加护肤品', '已经成功加入护肤柜啦'),
    undefined,
  )

  const cameraJump = helpers.quickJumpForGenieReply('测一下皮肤', '先拍一张素颜正面自拍吧')
  assert.equal(cameraJump?.action, 'camera')

  assert.equal(helpers.quickJumpForGenieReply('今天天气不错', '晴天注意防晒'), undefined)
})

test('withQuickJumpOnAiMessage attaches quickJump only to the targeted AI message', () => {
  const messages = [
    { role: 'user', msgKey: 'u-1', content: '帮我测肤' },
    { role: 'ai', msgKey: 'ai-1', content: '先拍一张素颜自拍吧' },
    { role: 'ai', msgKey: 'ai-2', content: '普通回复' },
  ]
  const next = helpers.withQuickJumpOnAiMessage(messages, 'ai-1', '帮我测肤')
  assert.ok(next)
  assert.equal(next[1].quickJump?.action, 'camera')
  assert.equal(next[2].quickJump, undefined)
})

test('mapHistoryVosToMessages populates quickJump on AI reply following a matching user turn', () => {
  const mapped = helpers.mapHistoryVosToMessages([
    {
      messageId: 'u-1',
      senderType: 'user',
      messageType: 'text',
      content: '我想新增护肤品到护肤柜',
      sendTime: '2026-11-18T10:00:00.000Z',
    },
    {
      messageId: 'm-1',
      senderType: 'ai',
      messageType: 'text',
      content: '目前没有待入柜产品，可以去录入哦',
      sendTime: '2026-11-18T10:00:05.000Z',
    },
  ])
  const aiMsg = mapped.find((m) => m.role === 'ai')
  assert.ok(aiMsg)
  assert.equal(aiMsg.quickJump?.action, 'navigate')
  assert.equal(aiMsg.quickJump?.url, '/pages/skincare-cabinet/product-entry/index?from=agent')
})

test('handleGuideTryPrompt dismisses guide, clears composer input, and sends non-empty prompt', () => {
  let dismissed = false
  const sent = []
  const patched = []
  const host = {
    dismissFeatureGuide() { dismissed = true },
    setData(patch) { patched.push(patch) },
    async sendGenieTextMessage(prompt) { sent.push(prompt) },
  }

  decisionController.handleGuideTryPrompt(host, {
    currentTarget: { dataset: { prompt: '  帮我看看今天的肤质状态  ' } },
  })
  assert.equal(dismissed, true)
  assert.deepEqual(patched, [{ inputValue: '', inputCanSend: false }])
  assert.deepEqual(sent, ['帮我看看今天的肤质状态'])

  dismissed = false
  decisionController.handleGuideTryPrompt(host, {
    currentTarget: { dataset: { prompt: '   ' } },
  })
  assert.equal(dismissed, true)
  assert.equal(sent.length, 1)
})

test('mapHistoryVosToMessages suppresses duplicate AI bubble when content matches server card body', () => {
  const mapped = helpers.mapHistoryVosToMessages([
    {
      messageId: 'card-msg-1',
      senderType: 'ai',
      messageType: 'text',
      content: '正在生成深度报告，完成后可在这里查看。',
      sendTime: '2026-11-26T12:56:11.000Z',
      card: {
        card_id: 'deep_report:task:t1',
        card_kind: 'task',
        source_kind: 'deep_report',
        title: '深度报告',
        body: '正在生成深度报告，完成后可在这里查看。',
        task_id: 't1',
        task_status: 'active',
        progress_percent: 0,
      },
    },
  ])
  assert.equal(mapped.length, 1)
  assert.equal(mapped[0].role, 'hub_card')
  assert.equal(mapped.filter((m) => m.role === 'ai').length, 0)
})
