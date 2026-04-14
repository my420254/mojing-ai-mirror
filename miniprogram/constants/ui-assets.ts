/**
 * 包内静态 UI 资源（对话 / Tab / 会话顶栏等）
 *
 * 勿使用 `https://www.figma.com/api/mcp/asset/...`：该地址为 Figma MCP 临时资源，易过期，
 * 且微信真机预览常无法加载，导致 `<image>` 空白。
 */

/** 自定义 Tab：对话（Figma 870:15415 气泡线框） */
export const TAB_BAR_CHAT_ICON = '/assets/images/tab_bar_chat_87015415.svg'
/** 自定义 Tab：秘典（文档感，与「深度报告」行图标同源） */
export const TAB_BAR_WIKI_ICON = '/assets/images/profile_menu_report.svg'
/** 自定义 Tab：精灵服务 / 我的（设置入口同 profile） */
export const TAB_BAR_PROFILE_ICON = '/assets/images/profile_menu_settings.svg'

/** 对话列表：深度报告 / 设备管理 方形头像 */
export const CHAT_LIST_REPORT_IMAGE = '/assets/images/profile_menu_report.svg'
export const CHAT_LIST_DEVICE_IMAGE = '/assets/images/profile_menu_device.svg'
export const CHAT_LIST_CHEVRON = '/assets/images/profile_menu_chevron.svg'
/** 左滑置顶 */
export const CHAT_LIST_PIN_ICON = '/assets/images/device_detail_stat_magic.svg'
/** 左滑删除 */
export const CHAT_LIST_DELETE_ICON = '/assets/icons/camera-close.svg'

/** 对话页顶栏标题两侧星芒（Figma 新手期 UI 870:9824） */
export const CHAT_NAV_SPARKLE_LEFT_8709824 = '/assets/images/chat_nav_sparkle_left_8709824.svg'
export const CHAT_NAV_SPARKLE_RIGHT_8709824 = '/assets/images/chat_nav_sparkle_right_8709824.svg'

/** chat-detail 顶栏与设备弹层（与列表一致） */
export const CHAT_DETAIL_REPORT_IMAGE = CHAT_LIST_REPORT_IMAGE
export const CHAT_DETAIL_DEVICE_IMAGE = CHAT_LIST_DEVICE_IMAGE
export const CHAT_DETAIL_DEVICE_SHEET_SPARK_ICON = '/assets/images/device_detail_stat_magic.svg'
export const CHAT_DETAIL_DEVICE_SHEET_GEAR_ICON = '/assets/images/profile_menu_settings.svg'

/** 设备详情页中部主图（原 Figma MCP，改为包内魔镜图） */
export const DEVICE_DETAIL_MIRROR_HERO = '/assets/images/device_manage_mirror.svg'

// ─── Skin Diary 静态资源（TOS: tos-cn-guangzhou.volces.com / bucket: mojing-photo-cat / prefix: skin-diary/）───
// TODO: 上传图标到 TOS 后替换下列占位 URL
export const SKIN_DIARY_ICON_CONCERN = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/icon_concern.svg'
export const SKIN_DIARY_ICON_FLUCTUATING = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/icon_fluctuating.svg'
export const SKIN_DIARY_ICON_STABLE = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/icon_stable.svg'
export const SKIN_DIARY_CHAR_IMPROVING = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/char_improving.png'
export const SKIN_DIARY_CHAR_EXCELLENT = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/char_excellent.png'
export const SKIN_DIARY_ICON_DIARY = '/assets/images/skin_diary_icon_diary.svg'

// Story 2.2：蜿蜒路径背景图（S 形曲线 + 驿站圆圈 + 皇冠，Figma 节点 104-266 导出）
// TODO：从 Figma 导出完整 S 形路径背景图 → 上传 TOS 后替换占位 URL
export const SKIN_DIARY_WINDING_PATH = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/winding_path.png'
// Story 2.2：步骤节点左侧 15×15 图标（Figma 节点 104-266 / step-node 左侧 icon）
// TODO：从 Figma 导出步骤图标 → 上传 TOS 后替换占位 URL
export const SKIN_DIARY_STEP_ICON = 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/skin-diary/step_icon.svg'
