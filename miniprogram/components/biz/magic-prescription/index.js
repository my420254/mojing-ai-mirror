// 护理方案 Tab：晨间 / 晚间 / 内调 三组步骤全部来自外部 DeepResearch 服务的 secret_json，
// 前端不再写死季节文案，也不再提供"关注重点"与"重新生成"入口。
Component({
  options: {
    addGlobalClass: true,
    pureDataPattern: /^_/,
  },

  properties: {
    introText: { type: String, value: '' },
    locationText: { type: String, value: '' },
    morningTitle: { type: String, value: '' },
    eveningTitle: { type: String, value: '' },
    internalTitle: { type: String, value: '' },
    morningSteps: { type: Array, value: [] },
    eveningSteps: { type: Array, value: [] },
    internalSteps: { type: Array, value: [] },
  },

  observers: {
    'morningSteps, eveningSteps, internalSteps': function(morning, evening, internal) {
      const enrich = function(steps) {
        return (steps || []).map(function(s) {
          return Object.assign({ isExpanded: false }, s)
        })
      }
      const viewMorningSteps = enrich(morning)
      const viewEveningSteps = enrich(evening)
      const viewInternalSteps = enrich(internal)
      // 只展示外部服务实际返回了步骤的子 Tab
      const secretTabs = [
        { key: 'morning', label: '晨间方案', count: viewMorningSteps.length },
        { key: 'evening', label: '晚间方案', count: viewEveningSteps.length },
        { key: 'internal', label: '内调配方', count: viewInternalSteps.length },
      ].filter(function(t) { return t.count > 0 })
      const keys = secretTabs.map(function(t) { return t.key })
      const current = this.data.activeSecretTab
      this.setData({
        viewMorningSteps,
        viewEveningSteps,
        viewInternalSteps,
        secretTabs,
        activeSecretTab: keys.indexOf(current) >= 0 ? current : (keys[0] || ''),
      })
    },
  },

  data: {
    activeSecretTab: 'morning',
    secretTabs: [],
    viewMorningSteps: [],
    viewEveningSteps: [],
    viewInternalSteps: [],
  },

  methods: {
    handleSecretTabTap(e) {
      this.setData({ activeSecretTab: e.currentTarget.dataset.key })
    },

    handleStepToggle(e) {
      const { tab, stepIndex } = e.currentTarget.dataset
      const listKey = tab === 'morning'
        ? 'viewMorningSteps'
        : tab === 'evening'
          ? 'viewEveningSteps'
          : 'viewInternalSteps'
      const key = listKey + '[' + stepIndex + '].isExpanded'
      const current = this.data[listKey][stepIndex].isExpanded
      this.setData({ [key]: !current })
    },
  },
})
