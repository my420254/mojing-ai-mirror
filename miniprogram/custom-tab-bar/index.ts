import { TAB_BAR_PROFILE_ICON, TAB_BAR_WIKI_ICON } from '../constants/ui-assets'
import { getBindStatusForEntry } from '../utils/device-binding'
import { getAccessToken } from '../utils/request'
import { isSkinDiaryTabBarUnlocked } from '../utils/skin-diary-tab'

Component({
  data: {
    /** 由 Tab 页通过 getTabBar().setData 控制显隐与选中态；勿用 wx.showTabBar 以免叠出原生栏 */
    hidden: false,
    selected: 0,
    /** 深度报告内「唤醒肌肤日记」后才为 true，底部栏才显示第二项 */
    skinDiaryTabUnlocked: false,
    /** 对话 Tab：用 tab-icon--chat 矢量背景，避免 <image>+本地 SVG 在真机不渲染 */
    bookIcon: TAB_BAR_WIKI_ICON,
    userIcon: TAB_BAR_PROFILE_ICON,
  },
  lifetimes: {
    attached() {
      this.refreshFromStorage()
    },
  },
  pageLifetimes: {
    show() {
      this.refreshFromStorage()
    },
  },
  methods: {
    refreshFromStorage() {
      const unlocked = isSkinDiaryTabBarUnlocked()
      const sel = this.data.selected as number
      const patch: Record<string, unknown> = { skinDiaryTabUnlocked: unlocked }
      if (!unlocked && sel === 2) {
        patch.selected = 1
      }
      this.setData(patch)
    },
    async routeChatEntryByBindStatus() {
      const bindStatus = await getBindStatusForEntry()
      wx.reLaunch({
        url: bindStatus === 'unbound' ? '/pages/provisioning-choice/index' : '/pages/chat/index',
        success: () => {
          this.setData({ selected: 0 })
        },
      })
    },
    switchTab(e: any) {
      const data = e.currentTarget.dataset
      const index = Number(data.index)
      const path = String(data.path || '')
      if (!path) return
      if (path === '/pages/skin-diary/index') {
        wx.navigateTo({
          url: path,
          success: () => {
            this.setData({ selected: 1 })
          },
        })
        return
      }
      /**
       * 「对话」Tab：不走默认 chat 列表
       * - 未登录 → 开启肌肤之旅（onboard）
       * - 已登录 → 已绑定进对话；未绑定进绑定引导
       */
      if (path === '/pages/chat/index') {
        const loggedIn = Boolean(getAccessToken())
        if (!loggedIn) {
          wx.reLaunch({
            url: '/pages/onboard/index',
            success: () => {
              this.setData({ selected: 0 })
            },
          })
          return
        }
        void this.routeChatEntryByBindStatus()
        return
      }
      wx.switchTab({
        url: path,
        success: () => {
          this.setData({ selected: index })
        },
      })
    },
  },
})
