/**
 * 本地用户信息（与登录接口 / 个人资料对齐，供会话欢迎语等展示昵称）
 * 示例：wx.getStorageSync(USER_INFO_STORAGE_KEY) → { nickname: '...' }
 */
export const USER_INFO_STORAGE_KEY = 'userInfo'

export function getStoredUserDisplayName(): string {
  try {
    const raw = wx.getStorageSync(USER_INFO_STORAGE_KEY)
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return ''
    const o = raw as Record<string, unknown>
    const s = (v: unknown) => (typeof v === 'string' ? v.trim() : '')
    return (
      s(o.nickname) ||
      s(o.nickName) ||
      s(o.userName) ||
      s(o.username) ||
      s(o.name) ||
      ''
    )
  } catch {
    return ''
  }
}

/** 登录成功响应 data 中常见昵称字段写入 Storage，供魔镜精灵欢迎语等使用 */
export function persistUserInfoFromAuthData(d: Record<string, unknown>): void {
  const s = (v: unknown) => (typeof v === 'string' ? v.trim() : '')
  const nick = s(d.nickname) || s(d.name) || s(d.username) || s(d.userName)
  const avatar = s(d.avatar)
  if (!nick && !avatar) return
  try {
    const prev = wx.getStorageSync(USER_INFO_STORAGE_KEY)
    const base =
      typeof prev === 'object' && prev && !Array.isArray(prev)
        ? { ...(prev as Record<string, unknown>) }
        : {}
    if (nick) base.nickname = nick
    if (avatar) base.avatar = avatar
    wx.setStorageSync(USER_INFO_STORAGE_KEY, base)
  } catch {
    /* ignore */
  }
}

/** 个人档案等页本地合并昵称 / 头像，供「我的」Tab 与聊天占位符读取 */
export function mergeStoredUserProfile(fields: { nickname?: string; avatar?: string }): void {
  const nick = typeof fields.nickname === 'string' ? fields.nickname.trim() : ''
  const avatar = typeof fields.avatar === 'string' ? fields.avatar.trim() : ''
  if (!nick && !avatar) return
  try {
    const prev = wx.getStorageSync(USER_INFO_STORAGE_KEY)
    const base =
      typeof prev === 'object' && prev && !Array.isArray(prev)
        ? { ...(prev as Record<string, unknown>) }
        : {}
    if (nick) base.nickname = nick
    if (avatar) base.avatar = avatar
    wx.setStorageSync(USER_INFO_STORAGE_KEY, base)
  } catch {
    /* ignore */
  }
}

/** 读取本地缓存的头像 URL（须为 http(s)），否则返回空串 */
export function getStoredUserAvatarUrl(): string {
  try {
    const raw = wx.getStorageSync(USER_INFO_STORAGE_KEY)
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return ''
    const av = (raw as Record<string, unknown>).avatar
    const s = typeof av === 'string' ? av.trim() : ''
    return /^https?:\/\//i.test(s) ? s : ''
  } catch {
    return ''
  }
}

/**
 * 将后端欢迎模板中的占位符替换为展示名（无本地昵称时用「你」）
 */
export function substituteUserPlaceholders(text: string, displayName: string): string {
  if (!text) return text
  const name = (displayName || '').trim() || '你'
  return text
    .replace(/\{\{?\s*username\s*\}?\}/gi, name)
    .replace(/\{\{?\s*userName\s*\}?\}/gi, name)
    .replace(/\{\{?\s*nickname\s*\}?\}/gi, name)
    .replace(/\{\{?\s*nickName\s*\}?\}/gi, name)
    .replace(/\{\{?\s*name\s*\}?\}/gi, name)
    .replace(/\$\{username\}/gi, name)
    .replace(/\$\{nickname\}/gi, name)
}
