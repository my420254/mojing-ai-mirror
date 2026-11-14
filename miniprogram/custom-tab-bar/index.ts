import { switchHubTab, hubTabSelectedForRoute } from '../utils/hub-tab-nav'

Component({
  data: {
    hidden: false,
    selected: 0,
  },
  attached() {
    const pages = getCurrentPages()
    const cur = pages[pages.length - 1]
    if (cur?.route) {
      const idx = hubTabSelectedForRoute(cur.route)
      if (idx >= 0 && idx !== this.data.selected) {
        this.setData({ selected: idx })
      }
    }
  },
  methods: {
    switchTab(e: WechatMiniprogram.TouchEvent) {
      const path = String(e.currentTarget.dataset.path || '')
      const index = Number(e.currentTarget.dataset.index)
      if (!path) return
      // 即时触控反馈，0延迟点亮目标Tab
      if (Number.isFinite(index) && index >= 0) {
        this.setData({ selected: index })
      }
      switchHubTab(path)
    },
  },
})
