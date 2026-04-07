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
      this.setData({ selected: index })
      wx.switchTab({ url: data.path })
    },
  },
})
