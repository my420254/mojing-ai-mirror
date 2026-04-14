import type { ChipVO } from '../../../api/skin-diary'

Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    label: { type: String, value: '' },
    isNew: { type: Boolean, value: false },
  },

  methods: {
    onTap() {
      this.triggerEvent('tap', { label: this.properties.label } as Pick<ChipVO, 'label'>)
    },
  },
})
