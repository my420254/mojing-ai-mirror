import { SKIN_DIARY_ICON_DIARY, TAB_BAR_PROFILE_ICON, SKINCARE_CABINET_ICON } from '../constants/ui-assets'
import { getAccessToken } from '../utils/request'
import { setNextPageTrigger } from '../utils/behavior-tracker'
import {
  ensureSkinDiaryTabBarUnlockedByHistory,
  isSkinDiaryTabBarUnlocked,
  rememberSkinDiaryReturnTabRoute,
  tabBarMeta,
} from '../utils/skin-diary-tab'

let refreshTimer = 0
const TAB_BAR_STORAGE_REFRESH_DELAY_MS = 250

Component({
  data: {
    hidden: false,
    selected: 0,
    skinDiaryTabUnlocked: false,
    /** 与 syncCustomTabBarForPage / getAccessToken 一致；未登录时不展示护肤柜 Tab */
    loggedIn: false,
    profileTabIndex: 1,
    cabinetTabIndex: 1,
    tabBarClassExtra: 'tab-bar--narrow',
    diaryIcon: SKIN_DIARY_ICON_DIARY,
    cabinetIcon: SKINCARE_CABINET_ICON,
    userIcon: TAB_BAR_PROFILE_ICON,
  },
  lifetimes: {
    attached() {
      this.scheduleRefreshFromStorage()
    },
    detached() {
      if (refreshTimer) {
        clearTimeout(refreshTimer)
        refreshTimer = 0
      }
    },
  },
  pageLifetimes: {
    show() {
      this.scheduleRefreshFromStorage()
    },
  },
  methods: {
    scheduleRefreshFromStorage() {
      if (refreshTimer) {
        clearTimeout(refreshTimer)
      }
      refreshTimer = setTimeout(() => {
        refreshTimer = 0
        if (typeof wx.nextTick === 'function') {
          wx.nextTick(() => this.refreshFromStorage())
          return
        }
        this.refreshFromStorage()
      }, TAB_BAR_STORAGE_REFRESH_DELAY_MS) as unknown as number
    },
    refreshFromStorage() {
      const unlocked = isSkinDiaryTabBarUnlocked()
      const loggedIn = Boolean(getAccessToken())
      const { profileTabIndex, cabinetTabIndex, tabBarClassExtra, maxIdx } = tabBarMeta(unlocked, loggedIn)
      let sel = Number(this.data.selected)
      if (sel > maxIdx) sel = maxIdx
      if (sel < 0) sel = 0
      const next = {
        skinDiaryTabUnlocked: unlocked,
        loggedIn,
        profileTabIndex,
        cabinetTabIndex,
        tabBarClassExtra,
        selected: sel,
      }
      if (
        this.data.skinDiaryTabUnlocked === next.skinDiaryTabUnlocked &&
        this.data.loggedIn === next.loggedIn &&
        this.data.profileTabIndex === next.profileTabIndex &&
        this.data.cabinetTabIndex === next.cabinetTabIndex &&
        this.data.tabBarClassExtra === next.tabBarClassExtra &&
        this.data.selected === next.selected
      ) {
        return
      }
      this.setData(next)
    },
    async refreshUnlockStateByHistory() {
      const unlocked = await ensureSkinDiaryTabBarUnlockedByHistory()
      if (!unlocked) return
      this.refreshFromStorage()
    },
    switchTab(e: any) {
      const data = e.currentTarget.dataset
      const index = Number(data.index)
      const path = String(data.path || '')
      if (!path) return

      // 肌肤日记（需解锁后才可见）
      if (path === '/pages/skin-diary/index') {
        const pages = getCurrentPages()
        const currentPage = pages[pages.length - 1]
        rememberSkinDiaryReturnTabRoute(currentPage?.route || '')
        setNextPageTrigger('tab_bar.skin_diary', 'page.skin_diary_home')
        wx.switchTab({
          url: path,
          success: () => {
            this.setData({ selected: 1 })
          },
        })
        return
      }

      // 护肤柜（仅登录后展示；native tab 仍存在，需拦截）
      if (path === '/pages/skincare-cabinet/index') {
        if (!getAccessToken()) {
          wx.showToast({ title: '登录后可使用护肤柜', icon: 'none' })
          return
        }
        setNextPageTrigger('tab_bar.cabinet', 'page.cabinet_home')
        wx.switchTab({
          url: path,
          success: () => {
            this.setData({ selected: index })
          },
        })
        return
      }

      // 对话
      if (path === '/pages/chat/index') {
        const loggedIn = Boolean(getAccessToken())
        if (!loggedIn) {
          setNextPageTrigger('tab_bar.chat_login_gate', 'page.onboard')
          wx.reLaunch({
            url: '/pages/onboard/index',
            success: () => {
              this.setData({ selected: 0 })
            },
          })
          return
        }
        setNextPageTrigger('tab_bar.chat', 'page.chat_home')
        wx.switchTab({
          url: path,
          success: () => {
            this.setData({ selected: index })
          },
        })
        return
      }

      // 精灵服务
      setNextPageTrigger('tab_bar.profile', 'page.profile')
      wx.switchTab({
        url: path,
        success: () => {
          this.setData({ selected: index })
        },
      })
    },
  },
})
