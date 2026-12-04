/**
 * Pure local private-mode mock fixtures (`USE_LOCAL_PRIVATE_MODE`), kept isolated from
 * production HTTP transport in `utils/request.ts`.
 */
import dayjs = require('dayjs')
import type { ApiResponse, RequestOptions } from '../utils/request'

const LOCAL_SKINCARE_STORAGE_KEY = 'local_skincare_cabinet_v1'
const LOCAL_TOKEN_KEY = 'token'
const LOCAL_REFRESH_TOKEN_KEY = 'refresh-token'

const INITIAL_MENS_SKINCARE_PRODUCTS: any[] = [
  {
    id: '1',
    brand: '欧莱雅男士',
    productName: '水能保湿氨基酸洁面乳',
    spec: '100ml',
    category: '洁面',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-01 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 1,
    version: 1,
    updatedAt: '2026-10-01 10:00:00',
    efficacyTags: ['温和净油', '深层补水', '不紧绷'],
    coreIngredients: ['氨基酸表活', '法国高山泉水', '透明质酸钠'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-01',
    openedExpiry: '2027-04-01',
    expirationDate: '2028-10-01',
    daysUntilExpiry: 180,
    createTime: '2026-10-01 10:00:00',
  },
  {
    id: '2',
    brand: '碧欧泉男士',
    productName: '水动力保湿爽肤水',
    spec: '200ml',
    category: '爽肤水',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-05 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 0,
    version: 1,
    updatedAt: '2026-10-05 10:00:00',
    efficacyTags: ['清爽不黏', '收敛毛孔', '二次清洁'],
    coreIngredients: ['Life Plankton活源精粹', '泛醇B5', '微量矿物元素'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-05',
    openedExpiry: '2027-04-05',
    expirationDate: '2028-09-01',
    daysUntilExpiry: 184,
    createTime: '2026-10-05 10:00:00',
  },
  {
    id: '3',
    brand: '资生堂男士',
    productName: '焕能紧致凝霜',
    spec: '50ml',
    category: '面霜',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-10 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 1,
    version: 1,
    updatedAt: '2026-10-10 10:00:00',
    efficacyTags: ['紧致淡纹', '水油平衡', '抗初老'],
    coreIngredients: ['红花提取物', '烟酰胺', '地黄根精萃'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-10',
    openedExpiry: '2027-04-10',
    expirationDate: '2028-08-01',
    daysUntilExpiry: 189,
    createTime: '2026-10-10 10:00:00',
  },
  {
    id: '4',
    brand: '朗仕 LAB SERIES',
    productName: '男士多功能清爽控油精华',
    spec: '50ml',
    category: '精华',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-12 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 0,
    version: 1,
    updatedAt: '2026-10-12 10:00:00',
    efficacyTags: ['水油双调', '细致毛孔', '改善粗糙'],
    coreIngredients: ['乙酰壳糖胺', '咖啡因', '金缕梅提取物'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-12',
    openedExpiry: '2027-04-12',
    expirationDate: '2028-06-01',
    daysUntilExpiry: 191,
    createTime: '2026-10-12 10:00:00',
  },
  {
    id: '5',
    brand: '理肤泉',
    productName: 'B5多效舒缓修复霜',
    spec: '40ml',
    category: '面霜',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-15 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 2,
    version: 1,
    updatedAt: '2026-10-15 10:00:00',
    efficacyTags: ['屏障修护', '舒缓泛红', '剃须后修护'],
    coreIngredients: ['维生素原B5 (泛醇)', '积雪草苷', '微生态复合元'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-15',
    openedExpiry: '2027-04-15',
    expirationDate: '2028-05-01',
    daysUntilExpiry: 194,
    createTime: '2026-10-15 10:00:00',
  },
  {
    id: '6',
    brand: '安热沙',
    productName: '男士控油防汗防晒乳 SPF50+ PA++++',
    spec: '60ml',
    category: '防晒',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-18 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 1,
    version: 1,
    updatedAt: '2026-10-18 10:00:00',
    efficacyTags: ['高倍广谱防晒', '防水抗汗', '哑光控油'],
    coreIngredients: ['Thermo Booster热能技术', '黄花提取物', '透明质酸'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-18',
    openedExpiry: '2027-04-18',
    expirationDate: '2028-04-01',
    daysUntilExpiry: 197,
    createTime: '2026-10-18 10:00:00',
  },
  {
    id: '7',
    brand: '科颜氏',
    productName: '男士清爽净致磨砂洁面啫喱',
    spec: '200ml',
    category: '洁面',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-20 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 0,
    version: 1,
    updatedAt: '2026-10-20 10:00:00',
    efficacyTags: ['温和去角质', '控油净澈', '清爽醒肤'],
    coreIngredients: ['天然杏籽微粒', '薄荷脑', '高纯咖啡因'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-20',
    openedExpiry: '2027-04-20',
    expirationDate: '2028-03-01',
    daysUntilExpiry: 199,
    createTime: '2026-10-20 10:00:00',
  },
  {
    id: '8',
    brand: '倩碧男士',
    productName: '卓越清爽润肤乳 (黄油)',
    spec: '100ml',
    category: '乳液',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-22 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 1,
    version: 1,
    updatedAt: '2026-10-22 10:00:00',
    efficacyTags: ['长效保湿', '哑光无油', '修护皮脂膜'],
    coreIngredients: ['向日葵籽饼', '大麦提取物', '黄瓜果提取物'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-22',
    openedExpiry: '2027-04-22',
    expirationDate: '2028-02-01',
    daysUntilExpiry: 201,
    createTime: '2026-10-22 10:00:00',
  },
  {
    id: '9',
    brand: '悦木之源',
    productName: '咖啡因醒神抗疲劳眼霜',
    spec: '15ml',
    category: '眼霜',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-25 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 0,
    version: 1,
    updatedAt: '2026-10-25 10:00:00',
    efficacyTags: ['淡黑眼圈', '消退浮肿', '眼周提亮'],
    coreIngredients: ['埃塞俄比亚咖啡因', '长白山人参精萃', '烟酰胺'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-25',
    openedExpiry: '2027-04-25',
    expirationDate: '2028-01-01',
    daysUntilExpiry: 204,
    createTime: '2026-10-25 10:00:00',
  },
  {
    id: '10',
    brand: '修丽可',
    productName: 'CE抗氧化复合精华液',
    spec: '30ml',
    category: '精华',
    usageStatus: 'using',
    usageStatusSource: 'user_confirmed',
    usageConfirmedAt: '2026-10-28 10:00:00',
    identityStatus: 'confirmed',
    inCabinet: true,
    backupQuantity: 1,
    version: 1,
    updatedAt: '2026-10-28 10:00:00',
    efficacyTags: ['高阶抗光老', '提亮暗沉', '紧致抵御自由基'],
    coreIngredients: ['15%左旋维C', '1%维生素E', '0.5%阿魏酸'],
    riskIngredients: [],
    commercialImg: '',
    userPhoto: '',
    openedDate: '2026-10-28',
    openedExpiry: '2027-04-28',
    expirationDate: '2027-12-01',
    daysUntilExpiry: 207,
    createTime: '2026-10-28 10:00:00',
  },
]

function saveStoredSkincareProducts(list: any[]): void {
  try {
    wx.setStorageSync(LOCAL_SKINCARE_STORAGE_KEY, list)
  } catch (err) { console.debug('[local-private-mock]', err) }
}

function loadStoredSkincareProducts(): any[] {
  try {
    const raw = wx.getStorageSync(LOCAL_SKINCARE_STORAGE_KEY)
    if (Array.isArray(raw) && raw.length > 0) {
      let changed = false
      const sanitized = raw.map((item) => {
        if (!item || typeof item !== 'object') return item
        if (typeof item.commercialImg === 'string' && item.commercialImg.includes('unsplash.com')) {
          item.commercialImg = ''
          changed = true
        }
        if (typeof item.userPhoto === 'string' && item.userPhoto.includes('unsplash.com')) {
          item.userPhoto = ''
          changed = true
        }
        return item
      })
      if (changed) saveStoredSkincareProducts(sanitized)
      return sanitized
    }
  } catch (err) { console.debug('[local-private-mock]', err) }
  saveStoredSkincareProducts(INITIAL_MENS_SKINCARE_PRODUCTS)
  return INITIAL_MENS_SKINCARE_PRODUCTS
}

function getLocalSkincareProductsList(category?: string): any[] {
  const all = loadStoredSkincareProducts()
  if (!category || category === '全部') return all
  return all.filter((item) => item.category === category)
}

function getLocalSkincareProductById(id: string): any | null {
  return loadStoredSkincareProducts().find((item) => String(item.id) === String(id)) || null
}

function updateLocalSkincareProductRecord(id: string, patch: Record<string, any>): any {
  const all = loadStoredSkincareProducts()
  const idx = all.findIndex((item) => String(item.id) === String(id))
  if (idx < 0) {
    const newProduct = {
      ...INITIAL_MENS_SKINCARE_PRODUCTS[0],
      ...patch,
      id: String(id || Date.now()),
      version: 1,
      updatedAt: new Date().toISOString(),
    }
    all.push(newProduct)
    saveStoredSkincareProducts(all)
    return newProduct
  }
  const current = all[idx]
  const updated = {
    ...current,
    ...patch,
    version: (current.version || 1) + 1,
    updatedAt: new Date().toISOString(),
  }
  all[idx] = updated
  saveStoredSkincareProducts(all)
  return updated
}

function deleteLocalSkincareProductRecord(id: string): boolean {
  const filtered = loadStoredSkincareProducts().filter((item) => String(item.id) !== String(id))
  saveStoredSkincareProducts(filtered)
  return true
}

function getLocalSkincareCategoriesList(): Array<{ category: string; count: number }> {
  const counts: Record<string, number> = {}
  for (const item of loadStoredSkincareProducts()) {
    counts[item.category] = (counts[item.category] || 0) + 1
  }
  return Object.entries(counts).map(([category, count]) => ({ category, count }))
}

function getLocalSkincareTodayRoutine() {
  const products = loadStoredSkincareProducts()
  const pick = (id: string, fallbackIdx: number) =>
    products.find((p) => p.id === id) || products[fallbackIdx]
  return {
    businessDate: dayjs().format('YYYY-MM-DD'),
    timezone: 'Asia/Shanghai',
    planStatus: 'ready',
    diaryStateLabel: '已生成',
    hasPlacement: true,
    requiresReview: false,
    morning: [
      {
        stepId: 'step_m_1',
        stepOrder: 1,
        stepTitle: '清爽洁面',
        usage: '取黄豆粒大小，加水打出泡沫，打圈按摩全脸 1 分钟后洗净',
        effect: '温和带走夜间油脂，唤醒肌肤',
        product: pick('1', 0),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_m_2',
        stepOrder: 2,
        stepTitle: '补水调理',
        usage: '轻拍于面部至完全吸收',
        effect: '调节水油，快速舒缓',
        product: pick('2', 1),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_m_3',
        stepOrder: 3,
        stepTitle: '抗氧提亮',
        usage: '滴 3-4 滴均匀涂抹面部与颈部',
        effect: '高阶抗氧化，抵御日间自由基损伤',
        product: pick('10', 2),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_m_4',
        stepOrder: 4,
        stepTitle: '防晒防护',
        usage: '出门前 15 分钟足量涂抹全脸',
        effect: '防止光老化与晒黑晒伤',
        product: pick('6', 3),
        availability: 'available',
        changeStatus: 'unchanged',
      },
    ],
    evening: [
      {
        stepId: 'step_e_1',
        stepOrder: 1,
        stepTitle: '净澈洁面',
        usage: '轻揉起泡清洁T区与面部，温水洗净',
        effect: '深层清洁日间灰尘污垢与防晒残留',
        product: pick('7', 4),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_e_2',
        stepOrder: 2,
        stepTitle: '舒缓保湿',
        usage: '拍打全脸促进吸收',
        effect: '深层锁水保湿',
        product: pick('2', 1),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_e_3',
        stepOrder: 3,
        stepTitle: '眼周护理',
        usage: '绿豆大小点涂眼周，指腹由内向外轻点按摩',
        effect: '淡化黑眼圈，缓解用眼疲劳',
        product: pick('9', 5),
        availability: 'available',
        changeStatus: 'unchanged',
      },
      {
        stepId: 'step_e_4',
        stepOrder: 4,
        stepTitle: '屏障修护',
        usage: '取适量乳化后厚涂或薄涂于易干燥泛红处',
        effect: '夜间密集修护肌肤屏障',
        product: pick('5', 6),
        availability: 'available',
        changeStatus: 'unchanged',
      },
    ],
  }
}

export function handleLocalPrivateMockRequest<T = unknown>(
  options: RequestOptions,
): Promise<ApiResponse<T>> {
  const u = String(options.url || '')
  let mockData: any = {}

  if (u.includes('/verification-codes') || u.includes('/send')) {
    const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
    mockData = {
      eventId: 'local_evt_1',
      event_id: 'local_evt_1',
      scene: payload.scene || 'login',
      target: String(payload.target || payload.mobile || payload.phone || '15524247111'),
      expiresAt: '2099-01-01',
      expires_at: '2099-01-01',
    }
  } else if (
    u.includes('/phone-code-login')
    || u.includes('/sms-login')
    || u.includes('/wechat-miniprogram-login')
    || u.includes('/weixin-mini-app-login')
    || u.includes('/member/auth/login')
    || u.includes('/auth/login')
    || u.includes('/social-login')
  ) {
    const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
    const mobile = String(payload.phone || payload.mobile || '15524247111')
    const token = 'local_private_token'
    const refreshToken = 'local_private_refresh_token'
    const userObj = {
      user_id: 1,
      id: 1,
      profile: { nickname: '魔镜探索者', avatar_url: '' },
      identity_summary: { mobile_masked: mobile },
    }
    mockData = {
      accessToken: token,
      access_token: token,
      refreshToken,
      refresh_token: refreshToken,
      expiresTime: '2099-01-01',
      access_expires_at: '2099-01-01',
      userId: 1,
      id: 1,
      nickname: '魔镜探索者',
      avatar: '',
      mobile,
      user: userObj,
      result: { accessToken: token, access_token: token, refreshToken, refresh_token: refreshToken, user: userObj },
    }
    try {
      wx.setStorageSync(LOCAL_TOKEN_KEY, token)
      wx.setStorageSync(LOCAL_REFRESH_TOKEN_KEY, refreshToken)
      wx.setStorageSync('userInfo', { userId: 1, id: 1, nickname: '魔镜探索者', mobile, avatar: '' })
      wx.removeStorageSync('local_logged_out')
    } catch (err) { console.debug('[local-private-mock]', err) }
  } else if (u.includes('/rebind-mobile')) {
    const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
    const mobile = String(payload.phone || payload.mobile || '15524247111')
    try {
      const prev = wx.getStorageSync('userInfo') || {}
      wx.setStorageSync('userInfo', { ...prev, mobile })
    } catch (err) { console.debug('[local-private-mock]', err) }
    mockData = { success: true }
  } else if (u.includes('/member/user/update')) {
    const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
    try {
      const prev = wx.getStorageSync('userInfo') || {}
      wx.setStorageSync('userInfo', { ...prev, ...payload })
    } catch (err) { console.debug('[local-private-mock]', err) }
    mockData = { success: true }
  } else if (u.includes('/chat/session/list') || (u.includes('/sessions') && !u.includes('/messages'))) {
    mockData = {
      total: 1,
      list: [
        {
          sessionId: 'local_main_session',
          session_id: 'local_main_session',
          title: '魔镜精灵',
          type: 0,
          status: 0,
          created_at: new Date().toISOString(),
        },
      ],
    }
  } else if (u.includes('/chat/session/create')) {
    mockData = { sessionId: 'local_main_session', session_id: 'local_main_session', title: '魔镜精灵' }
  } else if (u.includes('/messages') || u.includes('/chat/history')) {
    return new Promise<ApiResponse<T>>((resolve) => {
      const fallbackStorage = () => {
        try {
          const raw =
            wx.getStorageSync('mojing-genie-messages-cache:1')
            || wx.getStorageSync('mojing-genie-messages-cache:anonymous')
          if (raw && typeof raw === 'object' && Array.isArray((raw as any).messages) && (raw as any).messages.length > 0) {
            const list = (raw as any).messages.map((m: any, idx: number) => ({
              messageId: m.msgKey || `local-${idx}`,
              senderType: m.role === 'user' ? 'user' : 'assistant',
              messageType: m.msgType || (m.imageUrl ? 'image' : 'text'),
              content: m.content || '',
              imageUrl: m.imageUrl || '',
              sendTime: m.sentAtMs ? new Date(m.sentAtMs).toISOString() : new Date().toISOString(),
            }))
            resolve({ code: 0, msg: 'ok', message: 'ok', data: { total: list.length, list } as unknown as T })
            return
          }
        } catch (err) { console.debug('[local-private-mock]', err) }
        resolve({ code: 0, msg: 'ok', message: 'ok', data: { total: 0, list: [] } as unknown as T })
      }

      if (typeof wx !== 'undefined' && typeof wx.request === 'function') {
        wx.request({
          url: 'http://127.0.0.1:8003/agent/history?session_id=local_main_session',
          method: 'GET',
          timeout: 3000,
          success: (res) => {
            if (res.statusCode === 200 && res.data && typeof res.data === 'object') {
              const resp = res.data as any
              if (resp.data && Array.isArray(resp.data.list) && resp.data.list.length > 0) {
                resolve({ code: 0, msg: 'ok', message: 'ok', data: resp.data as T })
                return
              }
            }
            fallbackStorage()
          },
          fail: () => fallbackStorage(),
        })
      } else {
        fallbackStorage()
      }
    })
  } else if (u.includes('/quick-question')) {
    mockData = { questions: ['今天适合用什么护肤品？', '帮我分析一下护肤步骤'] }
  } else if (u.includes('/hardware-segments')) {
    mockData = { segments: [], currentTurn: [], serverNow: '', hasMore: false, nextCursor: '' }
  } else if (u.includes('/user/') || u.includes('/profile') || u.includes('/member/')) {
    let storedUser: any = {}
    try {
      storedUser = wx.getStorageSync('userInfo') || {}
    } catch (err) { console.debug('[local-private-mock]', err) }
    mockData = {
      id: 1,
      userId: 1,
      nickname: storedUser.nickname || '魔镜探索者',
      mobile: storedUser.mobile || '15524247111',
      avatar: storedUser.avatar || '',
      birthday: 0,
      subscribeMessageNotify: false,
      status: 0,
    }
  } else if (u.includes('/device/list') || u.includes('/devices')) {
    mockData = {
      devices: [
        {
          device_id: 'local_virtual_mirror_1',
          deviceId: 'local_virtual_mirror_1',
          device_code: 'VM-LOCAL-001',
          deviceCode: 'VM-LOCAL-001',
          display_name: '本地虚拟魔镜',
          deviceName: '本地虚拟魔镜',
          online_state: 'online',
          mqtt_state: 'connected',
          battery_percent: 100,
          signal_percent: 99,
          firmware: 'v2.0.0-local',
          last_connected_at: new Date().toISOString(),
          is_primary: true,
          bound_at: '2026-01-01 00:00:00',
        },
      ],
      list: [],
    }
  } else if (u.includes('/device/')) {
    mockData = { accepted: true, commandId: 'local_cmd_1', status: 'sent' }
  } else if (u.includes('/notify')) {
    mockData = { success: true }
  } else if (u.includes('/skincare-cabinet/products/count')) {
    mockData = { count: loadStoredSkincareProducts().length }
  } else if (u.includes('/skincare-cabinet/categories')) {
    mockData = { list: getLocalSkincareCategoriesList() }
  } else if (u.includes('/skincare-cabinet/today')) {
    mockData = getLocalSkincareTodayRoutine()
  } else if (/\/mojing\/skincare-cabinet\/products\/[A-Za-z0-9_-]+/.test(u)) {
    const match = u.match(/\/mojing\/skincare-cabinet\/products\/([A-Za-z0-9_-]+)/)
    const productId = match ? match[1] : '1'
    if (options.method === 'DELETE') {
      deleteLocalSkincareProductRecord(productId)
      mockData = { deleted: true }
    } else if (u.includes('/confirm')) {
      const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
      mockData = updateLocalSkincareProductRecord(productId, {
        usageStatus: String(payload.usageStatus || 'using'),
        usageStatusSource: 'user_confirmed',
        version: Number(payload.expectedVersion || 0) + 1,
      })
    } else if ((options.method as string) === 'PATCH' || options.method === 'POST') {
      const payload = options.data && typeof options.data === 'object' ? (options.data as Record<string, unknown>) : {}
      mockData = updateLocalSkincareProductRecord(productId, payload)
    } else {
      mockData = getLocalSkincareProductById(productId) || getLocalSkincareProductsList()[0]
    }
  } else if (u.includes('/skincare-cabinet/products')) {
    const list = getLocalSkincareProductsList((options.params as any)?.category)
    mockData = { list, total: list.length }
  } else if (u.includes('/skincare-cabinet/research') || u.includes('/skincare-cabinet/recognize')) {
    mockData = loadStoredSkincareProducts()[0]
  } else if (u.includes('/infra/file/upload') || u.includes('/file/upload')) {
    mockData = '/assets/images/fairy_genie_avatar.png'
  } else if (u.includes('/cancellation/status')) {
    mockData = { status: 0 }
  } else if (u.includes('/skin-diaries/latest') || u.includes('/skin-diaries/')) {
    const today = dayjs().format('YYYY-MM-DD')
    const diaryDetail = {
      id: '1',
      contentId: 'local_diary_1',
      historyRecordId: '1',
      state: 'stable',
      stateLabel: '状态平稳',
      summary: '今日男士肌肤水油状态良好，T区控油效果显现，两颊角质屏障稳定。建议坚持使用水能氨基酸洁面与防晒霜。',
      isYesterday: false,
      analyzedAt: `${today} 18:00:00`,
      diaryDate: today,
      generatedAt: `${today} 18:00:00`,
      generatedTimeLabel: '18:00',
      skinStatus: 'stable',
      chips: [
        { label: '水油平衡', isNew: false, severity: 'normal', analysis: '皮脂分泌处于健康平衡区间', suggestion: '继续保持温和水乳习惯' },
        { label: 'T区微油', isNew: true, severity: 'mild', analysis: '鼻周轻微油光', suggestion: '早晚选用男士专用氨基酸控油洁面' },
      ],
      morningSteps: [
        { order: 1, title: '洁面', usage: '取适量洁面乳打泡温水清洗', effect: '温和洗去夜间油脂，唤醒肌肤' },
        { order: 2, title: '爽肤水', usage: '轻拍上脸至完全吸收', effect: '即刻补水并调理肌肤角质' },
        { order: 3, title: '防晒', usage: '出门前15分钟均匀涂抹全脸', effect: '抵御紫外线，防止光老化' },
      ],
      eveningSteps: [
        { order: 1, title: '洁面', usage: '打出丰富泡沫轻柔打圈清洗', effect: '深层清洁毛孔污垢与油脂' },
        { order: 2, title: '精华', usage: '滴2-3滴在面部按压吸收', effect: '夜间深层修护抗氧' },
        { order: 3, title: '面霜', usage: '取适量均匀涂抹面部', effect: '持久锁水屏障修护' },
      ],
      sourceImageUrls: [],
    }
    mockData = u.includes('/skin-diaries/history') ? { total: 1, list: [diaryDetail] } : diaryDetail
  } else if (u.includes('/deep-reports')) {
    const today = dayjs().format('YYYY-MM-DD')
    const reportDetail = {
      reportId: 'local_report_1',
      reportDate: today,
      reportType: '男士全维深度检测报告',
      score: 86,
      skinAge: 24,
      summary: '整体肤质健康强韧，屏障功能极佳，抗老与控油维度表现优异。建议持续做好基础防晒与夜间修护。',
      hasOverview: true,
      radarDimensions: [
        { name: '匀净度', score: 85, level: '良好' },
        { name: '水油平衡', score: 80, level: '正常' },
        { name: '纹理细腻度', score: 88, level: '优秀' },
        { name: '紧致抗老度', score: 92, level: '健康' },
        { name: '屏障健康度', score: 84, level: '良好' },
      ],
    }
    if (u.includes('/growth-chart')) {
      mockData = { dates: [today], scores: [86] }
    } else if (options.params && (options.params as any).limit) {
      mockData = { total: 1, list: [reportDetail] }
    } else {
      mockData = reportDetail
    }
  } else if (u.includes('/tasks')) {
    mockData = { total: 0, list: [] }
  }

  return Promise.resolve({
    code: 0,
    msg: 'ok',
    message: 'ok',
    data: mockData as T,
  })
}
