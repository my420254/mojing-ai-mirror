Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    images: { type: Array, value: [] },
    current: { type: Number, value: 0 },
  },

  methods: {
    onClose() {
      this.triggerEvent('close')
    },

    onSwiperChange(e: WechatMiniprogram.CustomEvent<{ current: number }>) {
      this.triggerEvent('change', { current: e.detail.current })
    },

    onMaskTap() {
      this.triggerEvent('close')
    },

    stopPropagation() {
      // catchtap handler: stops event bubbling through the card area
    },
  },
})
