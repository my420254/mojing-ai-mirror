Component({
  options: {
    addGlobalClass: true,
    pureDataPattern: /^_/,
  },

  properties: {
    introText:      { type: String, value: '' },
    locationText:   { type: String, value: '' },
    morningSteps:   { type: Array,  value: [] },
    eveningSteps:   { type: Array,  value: [] },
    internalSteps:  { type: Array,  value: [] },
    focusTags:      { type: Array,  value: [] },
  },

  observers: {
    'morningSteps, eveningSteps, internalSteps': function(morning, evening, internal) {
      // 为每个步骤补充 isExpanded 交互状态
      const enrich = (steps) => (steps || []).map((s) => ({
        isExpanded: false,
        ...s,
      }))
      this.setData({
        viewMorningSteps:  enrich(morning),
        viewEveningSteps:  enrich(evening),
        viewInternalSteps: enrich(internal),
      })
    },
    'focusTags': function(tags) {
      this.setData({ viewFocusTags: tags || [] })
    },
  },

  data: {
    activeSecretTab: 'morning',
    secretTabs: [
      { key: 'morning',  label: '晨间秘典', icon: '☀' },
      { key: 'evening',  label: '晚间秘典', icon: '☽' },
      { key: 'internal', label: '内调配方', icon: '✿' },
      { key: 'weekly',   label: '周护理',   icon: '◻' },
    ],

    viewMorningSteps: [],
    viewEveningSteps: [],
    viewInternalSteps: [],
    viewFocusTags: [],

    moreFocusTags: ['+ 痘痘', '+ 敏感', '+ 干燥', '+ 细纹', '+ 泛红', '+ 出油', '+ 黑眼圈', '+ 肤色不均', '+ 闭口'],

    noteText: '',
  },

  computed: {},

  methods: {
    handleSecretTabTap(e) {
      const { key } = e.currentTarget.dataset
      this.setData({ activeSecretTab: key })
    },

    handleStepToggle(e) {
      const { tab, stepIndex } = e.currentTarget.dataset
      const listKey = tab === 'morning' ? 'viewMorningSteps' : tab === 'evening' ? 'viewEveningSteps' : 'viewInternalSteps'
      const key = `${listKey}[${stepIndex}].isExpanded`
      const current = this.data[listKey][stepIndex].isExpanded
      this.setData({ [key]: !current })
    },

    handleFocusTagRemove(e) {
      const { tagIndex } = e.currentTarget.dataset
      const tags = [...this.data.viewFocusTags]
      tags.splice(tagIndex, 1)
      this.setData({ viewFocusTags: tags })
    },

    handleMoreTagAdd(e) {
      const { tag } = e.currentTarget.dataset
      const label = tag.replace(/^\+ /, '')
      const exists = this.data.viewFocusTags.some(t => t.label === label)
      if (!exists) {
        const newMoreTags = this.data.moreFocusTags.filter(t => t !== tag)
        this.setData({
          viewFocusTags: [...this.data.viewFocusTags, { label }],
          moreFocusTags: newMoreTags,
        })
      }
    },

    handleNoteInput(e) {
      this.setData({ noteText: e.detail.value })
    },

    handleConfirmInput() {
      const text = (this.data.noteText || '').trim()
      if (!text) return
      const exists = this.data.viewFocusTags.some(t => t.label === text)
      if (!exists) {
        this.setData({
          viewFocusTags: [...this.data.viewFocusTags, { label: text }],
          noteText: '',
        })
      } else {
        this.setData({ noteText: '' })
      }
    },

    handleRegenerate() {
      const focusTags = this.data.viewFocusTags.map(function(t) { return t.label })
      this.triggerEvent('regenerate', { focusTags: focusTags })
    },
  },
})
