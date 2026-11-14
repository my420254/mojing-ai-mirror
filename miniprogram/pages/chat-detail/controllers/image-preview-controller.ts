import { getSafeWindowInfo } from '../../../utils/window-metrics'

export interface ChatPhotoItem {
  msgKey?: string
  imageUrl?: string
  photoCompact?: boolean
}

export interface ImagePreviewHost {
  data: {
    fromHub?: boolean
    showImagePreview: boolean
    previewImageSrc: string
    previewFrameStyle: string
    previewImgStyle: string
    photoSizes: Record<string, { width: number; height: number }>
    messages: ChatPhotoItem[]
  }
  _previewOpenToken: string
  _photoCompactOverrides: Record<string, boolean>
  setData: (patch: Record<string, unknown>) => void
  _hubWorkingMessages: () => ChatPhotoItem[]
  _publishHubMessages: (messages: never[], opts?: { scrollToId?: string }) => void
}

/**
 * 按图片原始宽高在可视区内等比缩放（不放大），相框紧贴内容（含 2px 内边距 + 2px 描边）。
 */
export function buildPreviewLayoutStyles(
  naturalW: number,
  naturalH: number,
): { previewImgStyle: string; previewFrameStyle: string } | null {
  if (!naturalW || !naturalH) return null
  const win = getSafeWindowInfo()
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
}

export function handleChatPhotoLoad(
  host: ImagePreviewHost,
  e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>,
): void {
  const src = String(e.currentTarget.dataset.src || '')
  const { width, height } = e.detail
  if (!src || !(width > 0 && height > 0) || host.data.photoSizes[src]) return
  const scale = Math.min(216 / width, 240 / height, 1)
  host.setData({
    photoSizes: {
      ...host.data.photoSizes,
      [src]: {
        width: Math.max(1, Math.round(width * scale)),
        height: Math.max(1, Math.round(height * scale)),
      },
    },
  })
}

export function toggleChatPhoto(
  host: ImagePreviewHost,
  e: WechatMiniprogram.TouchEvent,
): void {
  const key = String(e.currentTarget.dataset.msgKey || '')
  const message = host.data.messages.find((item) => item.msgKey === key)
  if (!key || !message?.imageUrl) return
  host._photoCompactOverrides[key] = !message.photoCompact
  host._publishHubMessages(host._hubWorkingMessages() as never[], { scrollToId: '' })
}

export function openImagePreview(
  host: ImagePreviewHost,
  e: WechatMiniprogram.TouchEvent,
): void {
  const src = e.currentTarget.dataset.src as string | undefined
  if (!src) return
  if (host.data.fromHub) {
    wx.previewImage({ current: src, urls: [src] })
    return
  }
  host._previewOpenToken = src
  wx.getImageInfo({
    src,
    success: (info) => {
      if (host._previewOpenToken !== src) return
      const w = typeof info.width === 'number' ? info.width : 0
      const h = typeof info.height === 'number' ? info.height : 0
      const layout = buildPreviewLayoutStyles(w, h)
      if (!layout) {
        host.setData({
          showImagePreview: true,
          previewImageSrc: src,
          previewFrameStyle: '',
          previewImgStyle: '',
        })
        return
      }
      host.setData({
        showImagePreview: true,
        previewImageSrc: src,
        previewImgStyle: layout.previewImgStyle,
        previewFrameStyle: layout.previewFrameStyle,
      })
    },
    fail: () => {
      if (host._previewOpenToken !== src) return
      host.setData({
        showImagePreview: true,
        previewImageSrc: src,
        previewFrameStyle: '',
        previewImgStyle: '',
      })
    },
  })
}

export function closeImagePreview(host: ImagePreviewHost): void {
  host._previewOpenToken = ''
  host.setData({
    showImagePreview: false,
    previewImageSrc: '',
    previewFrameStyle: '',
    previewImgStyle: '',
  })
}

export function handlePreviewImageLoad(
  host: ImagePreviewHost,
  e: WechatMiniprogram.CustomEvent<{ width: number; height: number }>,
): void {
  if (!host.data.showImagePreview) return
  if (host.data.previewImgStyle) return
  const d = e.detail
  const nw = typeof d.width === 'number' ? d.width : 0
  const nh = typeof d.height === 'number' ? d.height : 0
  const layout = buildPreviewLayoutStyles(nw, nh)
  if (!layout) return
  host.setData(layout)
}
