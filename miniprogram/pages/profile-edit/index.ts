import { FIGMA_FAIRY_AVATAR } from '../../constants/figma-assets'

const BIRTHDAY_STORAGE_KEY = 'profileBirthday'
/** 与 profile 一致（Figma 368:5161 MCP 图，不入包） */
const PROFILE_EDIT_FAIRY_SRC = FIGMA_FAIRY_AVATAR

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

Page({
  data: {
    statusBarHeight: 0,
    birthday: '1990-01-08',
    showBirthdayModal: false,
    birthdayPickerValue: '1990-01-08',
    birthdayPickerEnd: todayIso(),
    birthdaySlashDisplay: '1990/01/08',
    fairyAvatarSrc: PROFILE_EDIT_FAIRY_SRC,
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
    this.setData({
      statusBarHeight: win.statusBarHeight,
      birthday,
      birthdayPickerValue: birthday,
      birthdayPickerEnd: todayIso(),
      birthdaySlashDisplay: isoToSlash(birthday),
    })
  },

  noop() {},

  goBack() {
    wx.navigateBack()
  },

  changeAvatar() {
    wx.showActionSheet({
      itemList: ['拍照上传', '相册上传'],
      success(res) {
        if (res.tapIndex === 0) {
          wx.chooseMedia({ count: 1, mediaType: ['image'], sourceType: ['camera'] })
        } else {
          wx.chooseMedia({ count: 1, mediaType: ['image'], sourceType: ['album'] })
        }
      },
    })
  },

  editNickname() {
    wx.navigateTo({ url: '/pages/nickname-edit/index' })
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

  confirmBirthday() {
    const v = this.data.birthdayPickerValue
    this.setData({
      birthday: v,
      showBirthdayModal: false,
    })
    try {
      wx.setStorageSync(BIRTHDAY_STORAGE_KEY, v)
    } catch {
      /* ignore */
    }
    wx.showToast({ title: '已更新', icon: 'none' })
  },
})
