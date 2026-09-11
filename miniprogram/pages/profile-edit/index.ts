import {
  getMemberUserInfo,
  memberBirthdayFromApiToIso,
  memberBirthdayIsoToApiMillis,
  updateMemberUserPreservingFields,
  uploadInfraFile,
} from '../../api/member-user'
import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'
import { getAccessToken } from '../../utils/request'
import { getStoredUserDisplayName, mergeStoredUserProfile, USER_INFO_STORAGE_KEY } from '../../utils/user-info'

const BIRTHDAY_STORAGE_KEY = 'profileBirthday'
/** 与 profile 一致（无远端头像时的包内默认图） */
const PROFILE_EDIT_DEFAULT_AVATAR = FIGMA_FAIRY_AVATAR

const MAX_AVATAR_UPLOAD_BYTES = 500 * 1024
const AVATAR_COMPRESS_QUALITIES: readonly number[] = [80, 65, 50, 35]

function isoToSlash(iso: string): string {
  return iso.replace(/-/g, '/')
}

function todayIso(): string {
  const d = new Date()
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function getLocalFileSizeBytes(filePath: string): Promise<number> {
  return new Promise((resolve) => {
    try {
      wx.getFileSystemManager().getFileInfo({
        filePath,
        success: (r) => resolve(typeof r.size === 'number' ? r.size : 0),
        fail: () => resolve(0),
      })
    } catch {
      resolve(0)
    }
  })
}

function compressImageOnce(src: string, quality: number): Promise<string> {
  return new Promise((resolve) => {
    wx.compressImage({
      src,
      quality,
      success: (res) => resolve(res.tempFilePath || src),
      fail: () => resolve(src),
    })
  })
}

async function compressAvatarForUpload(src: string): Promise<string> {
  let path = src
  for (let i = 0; i < AVATAR_COMPRESS_QUALITIES.length; i++) {
    const q = AVATAR_COMPRESS_QUALITIES[i]
    path = await compressImageOnce(path, q)
    const bytes = await getLocalFileSizeBytes(path)
    if (bytes === 0 || bytes <= MAX_AVATAR_UPLOAD_BYTES) {
      break
    }
  }
  return path
}

function resolveAvatarDisplayUrl(remote: string | undefined, fallback: string): string {
  const s = (remote || '').trim()
  return /^https?:\/\//i.test(s) ? s : fallback
}

Page({
  data: {
    statusBarHeight: 0,
    birthday: '1990-01-08',
    showBirthdayModal: false,
    birthdayPickerValue: '1990-01-08',
    birthdayPickerEnd: todayIso(),
    birthdaySlashDisplay: '1990/01/08',
    fairyAvatarSrc: PROFILE_EDIT_DEFAULT_AVATAR,
    displayNickname: '未设置昵称',
    avatarUploadBusy: false,
  },

  onLoad() {
    const win = wx.getSystemInfoSync()
    let birthday = '1990-01-08'
    try {
      const saved = wx.getStorageSync(BIRTHDAY_STORAGE_KEY) as string | undefined
      if (saved && /^\d{4}-\d{2}-\d{2}$/.test(saved)) birthday = saved
    } catch {
      /* ignore */
    }
    const nick = getStoredUserDisplayName() || '未设置昵称'
    const localAvatar = resolveAvatarDisplayUrl(
      (() => {
        try {
          const raw = wx.getStorageSync(USER_INFO_STORAGE_KEY)
          if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
            const a = (raw as Record<string, unknown>).avatar
            return typeof a === 'string' ? a : undefined
          }
        } catch {
          /* ignore */
        }
        return undefined
      })(),
      PROFILE_EDIT_DEFAULT_AVATAR,
    )
    this.setData({
      statusBarHeight: win.statusBarHeight,
      birthday,
      birthdayPickerValue: birthday,
      birthdayPickerEnd: todayIso(),
      birthdaySlashDisplay: isoToSlash(birthday),
      displayNickname: nick,
      fairyAvatarSrc: localAvatar,
    })
    void this.refreshUserFromServer()
  },

  onShow() {
    const nick = getStoredUserDisplayName()
    if (nick) {
      this.setData({ displayNickname: nick })
    }
  },

  async refreshUserFromServer() {
    if (!getAccessToken()) return
    try {
      const res = await getMemberUserInfo()
      if (res.code !== 0 || !res.data) return
      const d = res.data
      const nick = (d.nickname || '').trim() || this.data.displayNickname
      const avatarSrc = resolveAvatarDisplayUrl(d.avatar, PROFILE_EDIT_DEFAULT_AVATAR)
      const b = memberBirthdayFromApiToIso(d.birthday, this.data.birthday)
      this.setData({
        displayNickname: nick || '未设置昵称',
        fairyAvatarSrc: avatarSrc,
        birthday: b,
        birthdayPickerValue: b,
        birthdaySlashDisplay: isoToSlash(b),
        birthdayPickerEnd: todayIso(),
      })
      if (d.birthday != null && d.birthday !== '') {
        try {
          wx.setStorageSync(BIRTHDAY_STORAGE_KEY, b)
        } catch {
          /* ignore */
        }
      }
      mergeStoredUserProfile({
        nickname: nick || undefined,
        avatar: /^https?:\/\//i.test((d.avatar || '').trim()) ? (d.avatar || '').trim() : undefined,
      })
    } catch {
      /* ignore */
    }
  },

  noop() {},

  goBack() {
    wx.navigateBack()
  },

  onAvatarTap() {
    wx.showActionSheet({
      itemList: ['查看大图', '修改头像'],
      success: (res) => {
        if (res.tapIndex === 0) {
          const url = this.data.fairyAvatarSrc
          if (!url) {
            wx.showToast({ title: '暂无头像', icon: 'none' })
            return
          }
          wx.previewImage({ current: url, urls: [url] })
        } else if (res.tapIndex === 1) {
          this.openAvatarSourcePicker()
        }
      },
    })
  },

  openAvatarSourcePicker() {
    if (this.data.avatarUploadBusy) return
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录', icon: 'none' })
      return
    }
    wx.showActionSheet({
      itemList: ['拍照上传', '相册上传'],
      success: (sheet) => {
        const sourceType = sheet.tapIndex === 0 ? (['camera'] as const) : (['album'] as const)
        wx.chooseMedia({
          count: 1,
          mediaType: ['image'],
          sourceType: [...sourceType],
          sizeType: ['compressed'],
          success: (r) => {
            const path = r.tempFiles[0]?.tempFilePath
            if (path) void this.handleAvatarPicked(path)
          },
          fail: (err: WechatMiniprogram.GeneralCallbackResult) => {
            const msg = String(err?.errMsg || '')
            if (/cancel|取消/i.test(msg)) return
            wx.showToast({ title: '无法选择图片，请检查权限', icon: 'none' })
          },
        })
      },
    })
  },

  async handleAvatarPicked(tempPath: string) {
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录', icon: 'none' })
      return
    }
    this.setData({ avatarUploadBusy: true })
    wx.showLoading({ title: '上传中', mask: true })
    try {
      let filePath = tempPath
      try {
        filePath = await compressAvatarForUpload(tempPath)
      } catch {
        /* 使用临时路径 */
      }

      const up = await uploadInfraFile({ filePath, directory: 'member_avatar' })
      if (up.code !== 0 || up.data == null || up.data === '') {
        wx.showToast({ title: (up.msg || '').trim() || '上传失败', icon: 'none' })
        return
      }
      const avatarUrl = String(up.data).trim()
      if (!/^https?:\/\//i.test(avatarUrl)) {
        wx.showToast({ title: '头像地址无效', icon: 'none' })
        return
      }

      const upd = await updateMemberUserPreservingFields({ avatar: avatarUrl })
      if (upd.code !== 0) {
        wx.showToast({ title: (upd.msg || '').trim() || '保存失败', icon: 'none' })
        return
      }

      this.setData({ fairyAvatarSrc: avatarUrl })
      mergeStoredUserProfile({ avatar: avatarUrl })
      wx.showToast({ title: '头像已更新', icon: 'success' })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '操作失败'
      wx.showToast({ title: msg, icon: 'none' })
    } finally {
      wx.hideLoading()
      this.setData({ avatarUploadBusy: false })
    }
  },

  editNickname() {
    wx.navigateTo({ url: '/package-profile/pages/nickname-edit/index' })
  },

  openBirthdayPicker() {
    const { birthday } = this.data
    this.setData({
      showBirthdayModal: true,
      birthdayPickerValue: birthday,
      birthdaySlashDisplay: isoToSlash(birthday),
      birthdayPickerEnd: todayIso(),
    })
  },

  closeBirthdayModal() {
    this.setData({ showBirthdayModal: false })
  },

  onBirthdayPickerChange(e: WechatMiniprogram.PickerChange) {
    const v = e.detail.value as string
    this.setData({
      birthdayPickerValue: v,
      birthdaySlashDisplay: isoToSlash(v),
    })
  },

  async confirmBirthday() {
    const v = this.data.birthdayPickerValue
    if (!/^\d{4}-\d{2}-\d{2}$/.test(v)) {
      wx.showToast({ title: '日期无效', icon: 'none' })
      return
    }
    if (!getAccessToken()) {
      wx.showToast({ title: '请先登录', icon: 'none' })
      return
    }
    wx.showLoading({ title: '保存中', mask: true })
    try {
      const ms = memberBirthdayIsoToApiMillis(v)
      const upd = await updateMemberUserPreservingFields({ birthday: ms })
      if (upd.code !== 0) {
        wx.showToast({ title: (upd.msg || '').trim() || '保存失败', icon: 'none' })
        return
      }
      this.setData({
        birthday: v,
        showBirthdayModal: false,
      })
      try {
        wx.setStorageSync(BIRTHDAY_STORAGE_KEY, v)
      } catch {
        /* ignore */
      }
      wx.showToast({ title: '已更新', icon: 'success' })
    } catch (e) {
      const msg = e instanceof Error ? e.message : '保存失败'
      wx.showToast({ title: msg, icon: 'none' })
    } finally {
      wx.hideLoading()
    }
  },
})
