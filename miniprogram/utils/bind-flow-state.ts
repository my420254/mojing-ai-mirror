/**
 * 添加设备流程（扫码 → 绑定引导 → WiFi 配网 → 结果）中的临时状态。
 * 用户中途返回/取消时必须清理，避免残留 deviceCode、半截表单或误触发后续 bind。
 */

/** 预留：手动输入设备码 / 名称等草稿（与业务扩展对齐） */
export const BIND_FLOW_STORAGE_KEYS = ['mojing_bind_draft_device_code', 'mojing_bind_draft_device_name'] as const

/**
 * 清空 globalData.deviceInfo、本地草稿 Storage。
 * 在流程未完成、用户取消或页面卸载时调用；不要在已成功提交 bind 且需保留上下文时误清。
 */
export function clearBindFlowDraftState(): void {
  try {
    const app = getApp<IAppOption>()
    delete app.globalData.deviceInfo
    delete app.globalData.bindFlowBaseDevices
  } catch {
    /* ignore */
  }
  for (const k of BIND_FLOW_STORAGE_KEYS) {
    try {
      wx.removeStorageSync(k)
    } catch {
      /* ignore */
    }
  }
}
