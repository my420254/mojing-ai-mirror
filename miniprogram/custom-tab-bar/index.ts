import { TAB_BAR_PROFILE_ICON, TAB_BAR_WIKI_ICON } from '../constants/ui-assets'

Component({
  data: {
    /** 由 Tab 页通过 getTabBar().setData 控制显隐与选中态；勿用 wx.showTabBar 以免叠出原生栏 */
    hidden: false,
    selected: 0,
    /** 对话 Tab：用 tab-icon--chat 矢量背景，避免 <image>+本地 SVG 在真机不渲染 */
    bookIcon: TAB_BAR_WIKI_ICON,
    userIcon: TAB_BAR_PROFILE_ICON,
  },
  methods: {
    switchTab(e: any) {
      const data = e.currentTarget.dataset
      const index = Number(data.index)
      const path = String(data.path || '')
      if (!path) return
      // 肌肤日记不是 tabBar 页，用 navigateTo；其余用 switchTab
      if (path === '/pages/skin-diary/index') {
        wx.navigateTo({ url: path })
        return
      }
      // 先切页再由各 Tab 页 onShow 同步 selected，避免与 Skyline 首帧竞态导致「选中态与页面不一致」
      wx.switchTab({
        url: path,
        success: () => {
          this.setData({ selected: index })
        },
      })
    },
  },
})
