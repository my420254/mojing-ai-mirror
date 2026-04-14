import { SkinDiaryApi, type SkinDiaryRespVO, type StepVO } from '../../api/skin-diary'
import {
  SKIN_DIARY_ICON_CONCERN,
  SKIN_DIARY_ICON_FLUCTUATING,
  SKIN_DIARY_ICON_STABLE,
  SKIN_DIARY_CHAR_IMPROVING,
  SKIN_DIARY_CHAR_EXCELLENT,
} from '../../constants/ui-assets'

// ---------------------------------------------------------------------------
// 状态配置（Figma 节点 104-266 / 104-267 / 1-290 / 1-2 / 104-268 / 104-269 /
// 104-270 / 104-271 / 107-1134 / 107-1135 精确 token）
// ---------------------------------------------------------------------------
const STATE_CONFIG = {
  concern: {
    label: '今日有情况！',
    pillBg: '#f5d9d5',
    cardBg: '#fff6f4',
    innerCardBg: 'linear-gradient(177.97deg, rgb(255,214,214) 22.7%, rgb(255,237,237) 50.6%, #fff 70%)',
    pageBg: '#fff0f0',
    stateIconUrl: SKIN_DIARY_ICON_CONCERN,
    characterImageUrl: '',
  },
  fluctuating: {
    label: '今日出现波动～',
    pillBg: '#ffecc0',
    cardBg: '#fffbf0',
    innerCardBg: 'linear-gradient(178deg, rgb(255,236,192) 11.9%, #fff 71.3%)',
    pageBg: '#fffbf0',
    stateIconUrl: SKIN_DIARY_ICON_FLUCTUATING,
    characterImageUrl: '',
  },
  stable: {
    label: '今日状态稳定！',
    pillBg: '#d2f3e5',
    cardBg: '#edfff5',
    innerCardBg: 'linear-gradient(178deg, rgb(211,243,229) 11.9%, #fff 71.3%)',
    pageBg: '#f0fff4',
    stateIconUrl: SKIN_DIARY_ICON_STABLE,
    characterImageUrl: '',
  },
  improving: {
    label: '解锁好皮肤！',
    pillBg: 'linear-gradient(135deg, #e8d5f5, #d5c0f0)',
    cardBg: 'rgba(246,244,255,0.86)',
    innerCardBg: 'linear-gradient(178deg, rgba(230,220,255,0.8) 11.9%, rgba(246,244,255,0.5) 71.3%)',
    pageBg: 'rgba(246,244,255,0.86)',
    stateIconUrl: '',
    characterImageUrl: SKIN_DIARY_CHAR_IMPROVING,
  },
  excellent: {
    label: '皮肤状态太棒啦！',
    pillBg: '#ddd0f5',
    cardBg: '#eee6f9',
    innerCardBg: 'linear-gradient(178deg, rgb(221,208,245) 11.9%, #fff 71.3%)',
    pageBg: '#eee6f9',
    stateIconUrl: '',
    characterImageUrl: SKIN_DIARY_CHAR_EXCELLENT,
  },
} as const

type StateKey = keyof typeof STATE_CONFIG
type TabKey = 'morning' | 'evening'

interface PageData {
  diary: SkinDiaryRespVO | null
  loading: boolean
  error: string
  previewImages: string[]
  previewCurrent: number
  showImagePreview: boolean
  cardBg: string
  innerCardBg: string
  pillBg: string
  pageBg: string
  stateIconUrl: string
  characterImageUrl: string
  thumbUrl: string
  statusBarHeight: number
  headerOffset: number
  truncatedSummary: string
  timestampLabel: string
  activeTab: TabKey
  activeSteps: StepVO[]
  hasSteps: boolean
}

Page({
  data: {
    diary: null,
    loading: false,
    error: '',
    previewImages: [],
    previewCurrent: 0,
    showImagePreview: false,
    cardBg: STATE_CONFIG.concern.cardBg,
    innerCardBg: STATE_CONFIG.concern.innerCardBg,
    pillBg: STATE_CONFIG.concern.pillBg,
    pageBg: STATE_CONFIG.concern.pageBg,
    stateIconUrl: STATE_CONFIG.concern.stateIconUrl,
    characterImageUrl: '',
    thumbUrl: '',
    statusBarHeight: 0,
    headerOffset: 0,
    truncatedSummary: '',
    timestampLabel: '',
    activeTab: 'morning',
    activeSteps: [],
    hasSteps: false,
  } as PageData,

  onLoad() {
    console.log('[skin-diary/index] onLoad fired')
    const sys = wx.getSystemInfoSync()
    const statusBarHeight = sys.statusBarHeight
    // 88rpx 导航栏转 px（rpx = windowWidth / 750 px）
    const navBarHeight = Math.round(88 * sys.windowWidth / 750)
    const headerOffset = statusBarHeight + navBarHeight
    this.setData({ statusBarHeight, headerOffset, loading: true })
    this._loadDiary()
  },

  async _loadDiary() {
    try {
      const res = await SkinDiaryApi.getLatest({ showLoading: false })
      const diary = res.data ?? null
      if (!diary) {
        this.setData({ loading: false, diary: null })
        return
      }

      const stateKey = (
        typeof diary.state === 'string' && diary.state in STATE_CONFIG
          ? diary.state
          : 'concern'
      ) as StateKey
      const cfg = STATE_CONFIG[stateKey]

      // 截断 summary 超 22 个字符（emoji 安全）
      const summary = diary.summary || ''
      const graphemes = Array.from(summary)
      const truncatedSummary =
        graphemes.length > 22 ? graphemes.slice(0, 22).join('') + '...' : summary

      // isYesterday 时间戳格式化（iOS 兼容：space→T）
      let timestampLabel = ''
      let analyzedHour = new Date().getHours()
      if (diary.analyzedAt != null) {
        const analyzedAtStr = String(diary.analyzedAt)
        const normalized = analyzedAtStr.replace(' ', 'T')
        const d = new Date(normalized)
        if (!isNaN(d.getTime())) {
          analyzedHour = d.getHours()
          if (diary.isYesterday) {
            const Y = d.getFullYear()
            const M = d.getMonth() + 1
            const D = d.getDate()
            const h = String(d.getHours()).padStart(2, '0')
            const m = String(d.getMinutes()).padStart(2, '0')
            timestampLabel = `${Y}.${M}.${D} ${h}:${m}`
          }
        } else if (diary.isYesterday) {
          timestampLabel = analyzedAtStr
        }
      }

      // 晨/晚默认：analyzedAt < 12 → morning，≥ 12 → evening；若首选侧无数据则回退到有数据的一侧
      const morningSteps = Array.isArray(diary.morningSteps) ? diary.morningSteps : []
      const eveningSteps = Array.isArray(diary.eveningSteps) ? diary.eveningSteps : []
      const hasSteps = morningSteps.length > 0 || eveningSteps.length > 0
      let activeTab: TabKey = analyzedHour < 12 ? 'morning' : 'evening'
      if (activeTab === 'morning' && morningSteps.length === 0 && eveningSteps.length > 0) {
        activeTab = 'evening'
      } else if (activeTab === 'evening' && eveningSteps.length === 0 && morningSteps.length > 0) {
        activeTab = 'morning'
      }
      const activeSteps = activeTab === 'morning' ? morningSteps : eveningSteps

      // 取第一张带 image_url 的 chip 作为缩略图
      const chips = Array.isArray(diary.chips) ? diary.chips : []
      const thumbChip = chips.find((c) => c.image_url) ?? null
      const thumbUrl = thumbChip?.image_url ?? ''

      this.setData({
        diary,
        loading: false,
        error: '',
        cardBg: cfg.cardBg,
        innerCardBg: cfg.innerCardBg,
        pillBg: cfg.pillBg,
        pageBg: cfg.pageBg,
        stateIconUrl: cfg.stateIconUrl,
        characterImageUrl: cfg.characterImageUrl,
        thumbUrl,
        truncatedSummary,
        timestampLabel,
        activeTab,
        activeSteps,
        hasSteps,
      })
    } catch (e) {
      console.error('[skin-diary] 加载失败', e)
      this.setData({
        loading: false,
        error: '加载失败，请重试',
      })
    }
  },

  onRetry() {
    if (this.data.loading) return
    this.setData({ loading: true, error: '' })
    this._loadDiary()
  },

  onWonderTap() {
    console.log('[skin-diary/index] onWonderTap fired')
    wx.navigateTo({
      url: '/pages/skin-diary/chat/index?source=wonder',
      fail: (err) => {
        console.error('[skin-diary/index] navigateTo wonder fail:', err)
        wx.showToast({ title: `跳转失败: ${err?.errMsg || 'unknown'}`, icon: 'none' })
      },
    })
  },

  /** Chip tap → navigateTo chat（不发 AI 消息，chat 页按 label 直接渲染本地卡片） */
  onChipTap(e: WechatMiniprogram.CustomEvent<{ label: string }>) {
    const label = e?.detail?.label
    if (!label) return
    console.log('[skin-diary/index] onChipTap fired, label=', label)
    wx.navigateTo({
      url: `/pages/skin-diary/chat/index?source=chip&label=${encodeURIComponent(label)}`,
      fail: (err) => {
        console.error('[skin-diary/index] navigateTo chip fail:', err)
        wx.showToast({ title: `跳转失败: ${err?.errMsg || 'unknown'}`, icon: 'none' })
      },
    })
  },

  /** step-node 点击 → navigateTo chat（source=step&tab=morning|evening） */
  onStepTap(e: WechatMiniprogram.CustomEvent<{ activeTab: TabKey }>) {
    const tab = e?.detail?.activeTab ?? this.data.activeTab
    console.log('[skin-diary/index] onStepTap fired, tab=', tab)
    wx.navigateTo({
      url: `/pages/skin-diary/chat/index?source=step&tab=${tab}`,
      fail: (err) => {
        console.error('[skin-diary/index] navigateTo step fail:', err)
        wx.showToast({ title: `跳转失败: ${err?.errMsg || 'unknown'}`, icon: 'none' })
      },
    })
  },

  /** 晨/晚切换（winding-path 左右箭头；direction: 'left' → morning，'right' → evening） */
  onTabSwitch(e: WechatMiniprogram.CustomEvent<{ direction: 'left' | 'right' }>) {
    if (!this.data.diary) return
    const direction = e?.detail?.direction
    const next: TabKey =
      direction === 'left' ? 'morning'
      : direction === 'right' ? 'evening'
      : this.data.activeTab === 'morning' ? 'evening' : 'morning'
    const morningSteps = Array.isArray(this.data.diary.morningSteps) ? this.data.diary.morningSteps : []
    const eveningSteps = Array.isArray(this.data.diary.eveningSteps) ? this.data.diary.eveningSteps : []
    const activeSteps = next === 'morning' ? morningSteps : eveningSteps
    this.setData({ activeTab: next, activeSteps })
  },

  onImageTap(e: WechatMiniprogram.TouchEvent) {
    const { images, index } = e.currentTarget.dataset as { images: string[]; index: number }
    this.setData({
      previewImages: images,
      previewCurrent: index,
      showImagePreview: true,
    })
  },

  onPreviewClose() {
    this.setData({ showImagePreview: false, previewImages: [], previewCurrent: 0 })
  },

  onPreviewChange(e: WechatMiniprogram.CustomEvent<{ current: number }>) {
    this.setData({ previewCurrent: e.detail.current })
  },

  onBack() {
    wx.navigateBack()
  },
})
