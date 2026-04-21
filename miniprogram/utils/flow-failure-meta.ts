/**
 * 流程失败弹窗（扫码 / 配网 / 上传 / 分析 / 设备连接）— 与 Figma 1613:4002 系列一致。
 *
 * 编号与按钮（主按钮 / 联系客服 / 第三按钮）：
 * - 01 scan：重新扫码；联系客服
 * - 02 provisioning：重新配网；联系客服；稍后再试
 * - 03 upload：重新上传；联系客服；稍后再试 — 跳转：`/pages/flow-failure/index?scene=upload&desc=...`
 * - 04 analysis：重新分析；联系客服；稍后再试 — `scene=analysis`
 * - 05 device_connect：我再试一次；联系客服；返回扫码 — 见 bind-result 内嵌 panel
 */

export type FlowFailureScenario =
  | 'scan'
  | 'provisioning'
  | 'upload'
  | 'analysis'
  | 'device_connect'

export type FlowFailureMeta = {
  title: string
  primary: string
  showTertiary: boolean
  tertiaryLabel: string
  defaultDesc: string
}

export const FLOW_FAILURE_META: Record<FlowFailureScenario, FlowFailureMeta> = {
  scan: {
    title: '扫码未成功',
    primary: '重新扫码',
    showTertiary: false,
    tertiaryLabel: '',
    defaultDesc: '请扫描魔镜设备上的配网二维码，确保光线充足、二维码清晰完整。',
  },
  provisioning: {
    title: 'WiFi 配网未成功',
    primary: '重新配网',
    showTertiary: true,
    tertiaryLabel: '稍后再试',
    defaultDesc:
      '请前往手机【设置】→ WiFi，确认已连接魔镜热点后返回本页，再点击「重新配网」重试。',
  },
  upload: {
    title: '上传未成功',
    primary: '重新上传',
    showTertiary: true,
    tertiaryLabel: '稍后再试',
    defaultDesc: '网络不稳定或文件异常，请检查网络后重试上传。',
  },
  analysis: {
    title: '分析未成功',
    primary: '重新分析',
    showTertiary: true,
    tertiaryLabel: '稍后再试',
    defaultDesc: '分析服务暂不可用，请稍后重试。',
  },
  device_connect: {
    title: '尚未与魔镜建立连接',
    primary: '我再试一次',
    showTertiary: true,
    tertiaryLabel: '返回扫码',
    defaultDesc:
      '请前往手机【设置】→ WiFi，连接魔镜热点后返回此页，点击「我再试一次」继续。',
  },
}

export function normalizeFlowFailureScenario(v: string): FlowFailureScenario {
  if (v === 'scan' || v === 'provisioning' || v === 'upload' || v === 'analysis' || v === 'device_connect') {
    return v
  }
  return 'scan'
}
