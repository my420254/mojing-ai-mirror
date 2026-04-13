import { SkinDiaryApi, type SkinDiaryRespVO } from '../../api/skin-diary'
import {
  SKIN_DIARY_CHAR_IMPROVING,
  SKIN_DIARY_CHAR_EXCELLENT,
} from '../../constants/ui-assets'

// ---------------------------------------------------------------------------
// 状态配置（来自 Figma 核查精确值）
// ---------------------------------------------------------------------------
const STATE_CONFIG = {
  concern: {
    label: '今日有情况！',
    pillBg: '#f5d9d5',
    cardBg: '#fff6f4',
    innerCardBg: 'linear-gradient(177.97deg, rgb(255,214,214) 22.7%, rgb(255,237,237) 50.6%, #fff 70%)',
    pageBg: '#fff0f0',
    characterImageUrl: '',
  },
  fluctuating: {
    label: '今日出现波动～',
    pillBg: '#ffecc0',
    cardBg: '#fffbf0',
    innerCardBg: 'linear-gradient(178deg, rgb(255,236,192) 11.9%, #fff 71.3%)',
    pageBg: '#fffbf0',
    characterImageUrl: '',
  },
  stable: {
    label: '今日状态稳定！',
    pillBg: '#d2f3e5',
    cardBg: '#edfff5',
    innerCardBg: 'linear-gradient(178deg, rgb(211,243,229) 11.9%, #fff 71.3%)',
    pageBg: '#f0fff4',
    characterImageUrl: '',
  },
  improving: {
    label: '解锁好皮肤！',
    pillBg: 'linear-gradient(135deg, #e8d5f5, #d5c0f0)',
    cardBg: 'rgba(246,244,255,0.86)',
    innerCardBg: 'linear-gradient(178deg, rgba(230,220,255,0.8) 11.9%, rgba(246,244,255,0.5) 71.3%)',
    pageBg: 'rgba(246,244,255,0.86)',
    characterImageUrl: SKIN_DIARY_CHAR_IMPROVING,
  },
  excellent: {
    label: '皮肤状态太棒啦！',
    pillBg: '#ddd0f5',
    cardBg: '#eee6f9',
    innerCardBg: 'linear-gradient(178deg, rgb(221,208,245) 11.9%, #fff 71.3%)',
    pageBg: '#eee6f9',
    characterImageUrl: SKIN_DIARY_CHAR_EXCELLENT,
  },
} as const

type StateKey = keyof typeof STATE_CONFIG

interface PageData {
  diary: SkinDiaryRespVO | null
  loading: boolean
  error: string
  showAllConcerns: boolean
  previewImages: string[]
  previewCurrent: number
  showImagePreview: boolean
  cardBg: string
  innerCardBg: string
  pillBg: string
  pageBg: string
  characterImageUrl: string
  statusBarHeight: number
  truncatedSummary: string
  timestampLabel: string
}

Page({
  data: {
    diary: null,
    loading: false,
    error: '',
    showAllConcerns: false,
    previewImages: [],
    previewCurrent: 0,
    showImagePreview: false,
    cardBg: STATE_CONFIG.concern.cardBg,
    innerCardBg: STATE_CONFIG.concern.innerCardBg,
    pillBg: STATE_CONFIG.concern.pillBg,
    pageBg: STATE_CONFIG.concern.pageBg,
    characterImageUrl: '',
    statusBarHeight: 0,
    truncatedSummary: '',
    timestampLabel: '',
  } as PageData,

  onLoad() {
    const { statusBarHeight } = wx.getSystemInfoSync()
    this.setData({ statusBarHeight, loading: true })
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
      if (diary.isYesterday && diary.analyzedAt) {
        const normalized = diary.analyzedAt.replace(' ', 'T')
        const d = new Date(normalized)
        if (!isNaN(d.getTime())) {
          const Y = d.getFullYear()
          const M = d.getMonth() + 1
          const D = d.getDate()
          const h = String(d.getHours()).padStart(2, '0')
          const m = String(d.getMinutes()).padStart(2, '0')
          timestampLabel = `${Y}.${M}.${D} ${h}:${m}`
        } else {
          timestampLabel = diary.analyzedAt
        }
      }

      this.setData({
        diary,
        loading: false,
        error: '',
        cardBg: cfg.cardBg,
        innerCardBg: cfg.innerCardBg,
        pillBg: cfg.pillBg,
        pageBg: cfg.pageBg,
        characterImageUrl: cfg.characterImageUrl,
        truncatedSummary,
        timestampLabel,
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
    wx.navigateTo({ url: '/pages/skin-diary/chat?source=wonder' })
  },

  onChipTap() {
    this.setData({ showAllConcerns: true })
  },

  onAllConcernsClose() {
    this.setData({ showAllConcerns: false })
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
