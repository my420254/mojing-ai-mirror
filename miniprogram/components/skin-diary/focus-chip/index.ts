Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    label: { type: String, value: '' },
    severity: { type: String, value: 'low' },
    isNew: { type: Boolean, value: false },
  },

  methods: {
    onTap() {
      this.triggerEvent('tap', { label: this.properties.label })
    },
  },
})
