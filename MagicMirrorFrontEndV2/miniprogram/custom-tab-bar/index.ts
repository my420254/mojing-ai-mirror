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
      const switched = switchHubTab(path)
      if (switched && Number.isFinite(index) && index >= 0 && index !== this.data.selected) {
        this.setData({ selected: index })
      }
    },
  },
})
