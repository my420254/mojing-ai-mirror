Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    signalCount: { type: Number, value: 0 },
    signalTags: { type: Array, value: [] },
    signalText: { type: String, value: '' },
    signalFooter: { type: String, value: '' },
    signalImageUrl: { type: String, value: '' },
  },

  methods: {
    handleViewSignals() {
      this.triggerEvent('viewsignals')
    },
  },
})
