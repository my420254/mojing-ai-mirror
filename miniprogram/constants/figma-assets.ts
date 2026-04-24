/**
 * 设计资源路径
 *
 * 魔镜精灵头像：已改为 **包内静态图**（由 Figma MCP 368:5161 导出后压缩为 256px PNG），
 * 避免使用 `https://www.figma.com/api/mcp/asset/...` 远程地址导致的白屏、自上而下渐进解码。
 *
 * 若需替换形象：直接覆盖 `assets/images/fairy_genie_avatar.png`（建议 512px 内正方形、体积小于 200KB）。
 *
 * 历史远程 URL（仅作溯源，代码不再引用）：
 * https://www.figma.com/api/mcp/asset/12b49913-6f9f-43df-9681-fa286a719b2f
 */
export const FIGMA_FAIRY_AVATAR = '/assets/images/fairy_genie_avatar.png'

/**
 * 新手引导欢迎页精灵大图（Figma 1422:4517「Image (魔镜精灵)」导出 PNG，见 `assets/images/onboard-genie.png`）。
 * 与列表/聊天小头像 `FIGMA_FAIRY_AVATAR` 区分，避免与欢迎页视觉稿不一致。
 */
export const FIGMA_ONBOARD_GENIE = '/assets/images/onboard-genie.png'

/**
 * 未登录未连接首页主视觉：魔镜精灵 + 环绕功能图标（单张透明底合成图，见 `assets/images/onboard-hero-composite.png`）。
 */
export const ONBOARD_HERO_COMPOSITE = '/assets/images/onboard-hero-composite.png'

/**
 * 流程失败弹窗中央「魔镜精灵」插画（Figma 1613:1961「FairyIllustration」）。
 * 扫码失败 / 配网失败 / 设备连接失败 / 退出登录确认弹窗 / 设备详情加载失败等共用；请保持包内静态文件，勿用 figma.com/api/mcp/asset 远程地址。
 */
export const FLOW_FAILURE_GENIE_ILLUSTRATION = '/assets/images/flow_failure_genie.png'

/** @deprecated 使用 `DEVICE_DETAIL_MIRROR_HERO`（见 `constants/ui-assets.ts`） */
export { DEVICE_DETAIL_MIRROR_HERO as FIGMA_DEVICE_MIRROR_HERO } from './ui-assets'
