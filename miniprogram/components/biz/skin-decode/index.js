Component({
  options: {
    addGlobalClass: true,
    pureDataPattern: /^_/,
  },

  properties: {
    // 顶部通知条文字，由 report/index.js 从 pageData.decode.bannerText 注入
    bannerText: { type: String, value: '' },
    // 信号列表，由 report/index.js 从 pageData.decode.signals 注入
    signals: { type: Array, value: [] },
  },

  observers: {
    'signals': function(rawSignals) {
      this._processSignals(rawSignals)
    },
  },

  lifetimes: {
    attached() {
      // Skyline/Glass Easel 中 observer 与首次渲染在同一帧批处理，
      // attached 在首次渲染前执行，可确保数据在初始渲染时已就绪
      this._processSignals(this.data.signals)
    },
  },

  data: {
    viewSignals: [],
    activeSignalTab: 'structural',
    activeSignalId: '',
    expandedTabDesc: '',
    hasVisibleSignals: true,
    signalTabs: [
      {
        key: 'structural',
        label: '结构与纹理性',
        desc: '与皮肤物理结构、纹理相关的问题，改善以规律清洁与保湿为主，改善周期相对较快。',
        examples: '常见：黑头、毛孔粗大、皮肤粗糙、细纹',
        citation: '参照《皮脂腺生理与调控机制研究》（中国皮肤性病学杂志2024）分类体系',
      },
      {
        key: 'inflammatory',
        label: '炎症与血管性',
        desc: '由皮肤炎症反应或血管扩张引起，需避免刺激、配合抗炎修护，改善周期因人而异。',
        examples: '常见：痤疮、红血丝、过敏性红肿',
        citation: '参照《中国痤疮治疗指南（2024版）》及《中医皮肤性病学（2023版）》分类体系',
      },
      {
        key: 'pigment',
        label: '色素性',
        desc: '因黑色素沉积或代谢异常引起，需温和代谢加上防晒配合，改善需要一定耐心。',
        examples: '常见：痘印、雀斑、晒斑、炎症后色沉',
        citation: '参照《中国皮肤性病学杂志》色素代谢与沉着专项研究体系',
      },
      {
        key: 'other',
        label: '其它',
        desc: '不归属于以上三类的皮肤问题，需结合具体状况综合评估。',
        examples: '常见：其他皮肤状况',
        citation: '',
      },
    ],


    _initialized: false,
    imageViewerVisible: false,
    imageViewerImages: [],
    imageViewerIndex: 0,
    imageViewerDesc: '',
    imageViewerLocationTabs: [],
  },

  methods: {
    _normalizeReferenceList(referenceList) {
      if (!Array.isArray(referenceList)) return []
      return referenceList
        .map(function(item) {
          if (!item) return null
          if (typeof item === 'string') {
            const title = item.trim()
            return title ? { title } : null
          }
          if (typeof item === 'object') {
            const title = (typeof item.title === 'string' && item.title.trim())
              || (typeof item.name === 'string' && item.name.trim())
              || (typeof item.url === 'string' && item.url.trim())
            return title ? Object.assign({}, item, { title }) : null
          }
          const title = String(item).trim()
          return title ? { title } : null
        })
        .filter(Boolean)
    },

    _normalizeReferences(references) {
      const source = references && typeof references === 'object' ? references : {}
      return {
        western: this._normalizeReferenceList(source.western),
        tcm: this._normalizeReferenceList(source.tcm),
      }
    },

    _processSignals(rawSignals) {
      console.log('[skin-decode] _processSignals, count:', rawSignals ? rawSignals.length : 0)
      if (!rawSignals || rawSignals.length === 0) {
        this.setData({ viewSignals: [], activeSignalId: '', hasVisibleSignals: false })
        return
      }
      console.log('[skin-decode] first signal type:', rawSignals[0].type, 'id:', rawSignals[0].signalCode)
      const enriched = rawSignals.map((s) => {
        const base = Object.assign({
          currentImageIndex: 0,
          isAiDetailExpanded: false,
          activeMedicineTab: 'western',
          isMedicineDetailExpanded: false,
          activeFormulaTab: 'western',
          isReferencesExpanded: false,
        }, s, {
          id: s.name || '',
          type: s.type || '',
          references: this._normalizeReferences(s.references),
        })
        // 后端 images 数组每项均带 label 字段，支持多部位图
        return base
      })
      const tabOrder = ['structural', 'inflammatory', 'pigment', 'other']
      let activeTab = this.data.activeSignalTab || 'structural'
      const hasVisibleInCurrent = enriched.some(function(s) { return s.type === activeTab })
      if (!hasVisibleInCurrent) {
        activeTab = tabOrder.find(function(t) { return enriched.some(function(s) { return s.type === t }) }) || activeTab
      }
      const hasVisible = enriched.some(function(s) { return s.type === activeTab })

      // 诊断：输出所有信号的 type 字段，确认与 tab key 是否匹配
      console.log('[skin-decode] signal types:', enriched.map(function(s) { return s.type + '/' + s.name }))
      console.log('[skin-decode] images labels:', JSON.stringify(enriched.map(function(s) { return (s.images || []).map(function(img) { return img.label }) })))

      // 为每个分类 tab 填充 signalTags（用于问号展开后的筛选 pills）
      const updatedSignalTabs = this.data.signalTabs.map(function(tab) {
        const tags = enriched
          .filter(function(s) { return s.type === tab.key })
          .map(function(s) { return { id: s.id, label: s.name || s.id } })
        return Object.assign({}, tab, { signalTags: tags })
      })
      console.log('[skin-decode] signalTabs tags:', updatedSignalTabs.map(function(t) { return t.key + ':' + (t.signalTags || []).map(function(g) { return g.label }).join(',') }))

      this.setData({
        viewSignals: enriched,
        activeSignalId: '',
        activeSignalTab: activeTab,
        hasVisibleSignals: hasVisible,
        signalTabs: updatedSignalTabs,
      })
    },

    handleSignalTabTap(e) {
      const key = e.currentTarget.dataset.key
      const hasVisible = this.data.viewSignals.some(s => s.type === key)
      // 切换分类时：清空信号筛选、关闭旧 tab 的描述展开
      this.setData({ activeSignalTab: key, activeSignalId: '', hasVisibleSignals: hasVisible, expandedTabDesc: '' })
    },

    handleTabDescToggle(e) {
      const key = e.currentTarget.dataset.key
      const current = this.data.expandedTabDesc
      this.setData({ expandedTabDesc: current === key ? '' : key })
    },

    handleSignalTagTap(e) {
      const { signalId, tabKey } = e.currentTarget.dataset
      const update = { activeSignalId: signalId }
      if (tabKey && tabKey !== this.data.activeSignalTab) {
        update.activeSignalTab = tabKey
        update.hasVisibleSignals = this.data.viewSignals.some(function(s) { return s.type === tabKey })
      }
      this.setData(update)
    },

    handleMedicinTabTap(e) {
      const { signalIndex, tab } = e.currentTarget.dataset
      this.setData({ [`viewSignals[${signalIndex}].activeMedicineTab`]: tab })
    },

    handleFormulaTabTap(e) {
      const { signalIndex, tab } = e.currentTarget.dataset
      this.setData({ [`viewSignals[${signalIndex}].activeFormulaTab`]: tab })
    },

    handleFormulaDetailToggle(e) {
      const { signalIndex, formulaType, stepIndex } = e.currentTarget.dataset
      const key = `viewSignals[${signalIndex}].formula.${formulaType}[${stepIndex}].isDetailExpanded`
      const current = this.data.viewSignals[signalIndex].formula[formulaType][stepIndex].isDetailExpanded
      this.setData({ [key]: !current })
    },

    handleAiDetailToggle(e) {
      const { signalIndex } = e.currentTarget.dataset
      const key = `viewSignals[${signalIndex}].isAiDetailExpanded`
      this.setData({ [key]: !this.data.viewSignals[signalIndex].isAiDetailExpanded })
    },

    handleMedicineDetailToggle(e) {
      const { signalIndex } = e.currentTarget.dataset
      const key = `viewSignals[${signalIndex}].isMedicineDetailExpanded`
      this.setData({ [key]: !this.data.viewSignals[signalIndex].isMedicineDetailExpanded })
    },

    handleReferencesToggle(e) {
      const { signalIndex } = e.currentTarget.dataset
      const key = `viewSignals[${signalIndex}].isReferencesExpanded`
      this.setData({ [key]: !this.data.viewSignals[signalIndex].isReferencesExpanded })
    },

    handleImageSwipe(e) {
      const { signalIndex } = e.currentTarget.dataset
      const index = e.detail.current
      this.setData({ [`viewSignals[${signalIndex}].currentImageIndex`]: index })
    },

    handleImageViewerOpen(e) {
      const { signalIndex } = e.currentTarget.dataset
      const signal = this.data.viewSignals[signalIndex]
      const currentImageIndex = Number.isFinite(Number(signal.currentImageIndex))
        ? Math.max(0, Math.floor(Number(signal.currentImageIndex)))
        : 0
      console.log('[skin-decode] viewer images:', JSON.stringify((signal.images || []).map(function(img) { return img.label })))
      this.setData({
        imageViewerVisible: true,
        imageViewerImages: signal.images,
        imageViewerIndex: currentImageIndex,
        imageViewerDesc: signal.imageDesc || '',
        // 用图片自身的 label 作为切换 tab，与实际图片数量和顺序对应
        imageViewerLocationTabs: (signal.images || []).map(function(img) { return img.label }),
      })
    },

    handleImageViewerClose() {
      this.setData({ imageViewerVisible: false })
    },

    handleImageViewerIndexChange(e) {
      this.setData({ imageViewerIndex: e.detail.index })
    },

    handleGoSecret() {
      this.triggerEvent('gosecret')
    },
  },
})
