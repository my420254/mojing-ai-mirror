/**
 * 代替已弃用的 wx.getSystemInfoSync 中与窗口/设备/应用相关的字段；基础库较旧时回落到 getSystemInfoSync。
 */
export function getSafeWindowInfo(): WechatMiniprogram.SystemInfo {
  type WxWithWindow = WechatMiniprogram.Wx & {
    getWindowInfo?: () => {
      statusBarHeight?: number
      windowWidth?: number
      screenWidth?: number
      screenHeight?: number
      safeArea?: WechatMiniprogram.SafeArea
      windowHeight?: number
      pixelRatio?: number
    }
  }
  const wxw = wx as WxWithWindow
  if (typeof wxw.getWindowInfo === 'function') {
    const w = wxw.getWindowInfo()
    return {
      statusBarHeight: w.statusBarHeight || 0,
      windowWidth: w.windowWidth || 375,
      screenWidth: w.screenWidth || w.windowWidth || 375,
      screenHeight: w.screenHeight || 667,
      safeArea: w.safeArea,
      windowHeight: w.windowHeight || 667,
      pixelRatio: w.pixelRatio || 1,
    } as WechatMiniprogram.SystemInfo
  }
  return wx.getSystemInfoSync()
}

export function getSafeDeviceInfo(): { platform: string; version: string; SDKVersion: string } {
  type WxWithInfo = WechatMiniprogram.Wx & {
    getDeviceInfo?: () => { platform?: string }
    getAppBaseInfo?: () => { version?: string; SDKVersion?: string; platform?: string }
  }
  const wxInfo = wx as WxWithInfo
  const hasNewApis =
    typeof wxInfo.getDeviceInfo === 'function' || typeof wxInfo.getAppBaseInfo === 'function'
  if (hasNewApis) {
    const dev = typeof wxInfo.getDeviceInfo === 'function' ? wxInfo.getDeviceInfo() : undefined
    const appBase = typeof wxInfo.getAppBaseInfo === 'function' ? wxInfo.getAppBaseInfo() : undefined
    return {
      platform: String(dev?.platform || appBase?.platform || ''),
      version: String(appBase?.version || ''),
      SDKVersion: String(appBase?.SDKVersion || ''),
    }
  }
  const sys = wx.getSystemInfoSync()
  return {
    platform: String(sys?.platform || ''),
    version: String(sys?.version || ''),
    SDKVersion: String(sys?.SDKVersion || ''),
  }
}

export function getWindowLayoutMetrics(): { statusBarHeight: number; windowWidth: number } {
  const w = getSafeWindowInfo()
  return { statusBarHeight: w.statusBarHeight, windowWidth: w.windowWidth }
}

const rpxToPx = (rpx: number, windowWidth: number) => Math.ceil((rpx * windowWidth) / 750)

/**
 * 初值：`headerOffset ≈` 固定顶栏实际高度，避免用 Figma「设计稿 px」缩放出的值过大，在顶栏与滚动内容之间留出白带。
 * 精确值：在页面 `onReady` 中调用 {@link syncPageHeaderOffsetPx}。
 */
export function provisionalHeaderOffsetPx(
  statusBarHeight: number,
  windowWidth: number,
  /** 与自定义导航 `.nav-bar` 内 `min-height` + `padding-bottom` 等相关的 rpx 总和（不含状态栏） */
  navBodyRpx: number
): number {
  return statusBarHeight + rpxToPx(navBodyRpx, windowWidth)
}

/**
 * 测量固定顶栏高度并写入页面 data（默认 `headerOffset`），与 `padding-top` / `scroll-view` 高度一致，消除顶栏下误判留白。
 */
export function syncPageHeaderOffsetPx(
  page: WechatMiniprogram.Page.Instance<WechatMiniprogram.IAnyObject, WechatMiniprogram.IAnyObject>,
  selector: string,
  dataKey: string = 'headerOffset'
): void {
  wx.nextTick(() => {
    wx.createSelectorQuery()
      .select(selector)
      .boundingClientRect()
      .exec((res) => {
        const rect = res?.[0] as WechatMiniprogram.BoundingClientRectCallbackResult | undefined
        if (!rect?.height || rect.height <= 0) return
        page.setData({ [dataKey]: Math.ceil(rect.height) } as WechatMiniprogram.IAnyObject)
      })
  })
}
