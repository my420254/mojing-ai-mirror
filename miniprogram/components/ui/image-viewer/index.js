Component({
  options: { addGlobalClass: true },
  properties: {
    visible:      { type: Boolean, value: false },
    images:       { type: Array,   value: [] },
    currentIndex: { type: Number,  value: 0 },
    description:  { type: String,  value: '' },
    locationTabs: { type: Array,   value: [] },
  },
  data: {
    activeLocation: 0,
  },
  methods: {
    handleClose() {
      this.triggerEvent('close')
    },
    _stopPropagation() {},
    handleSwiperChange(e) {
      this.triggerEvent('indexchange', { index: e.detail.current })
    },
    handleLocationTap(e) {
      const idx = e.currentTarget.dataset.index
      this.setData({ activeLocation: idx })
      this.triggerEvent('indexchange', { index: idx })
    },
  },
})
