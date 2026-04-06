Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    skinStage:     { type: String, value: '' },
    skinOilType:   { type: String, value: '' },
    skinOilDesc:   { type: String, value: '' },
    introText:     { type: String, value: '' },
  },

  data: {
    isExpanded: true,
    oilTypes: [
      {
        name: '中性肌',
        active: false,
        desc: '水油平衡、理想健康肌；肤质细腻、毛孔不明显、换季稳定、不易出问题',
      },
      {
        name: '干性肌',
        active: false,
        desc: '水分不足、皮脂分泌少；皮肤紧绷粗糙、秋冬易起皮肤干纹、毛孔细腻但易长细纹',
      },
      {
        name: '油性肌',
        active: false,
        desc: '皮脂分泌旺盛、水分相对充足；面部泛油光（T尤甚）、毛孔粗大、易长黑头痘痘',
      },
      {
        name: '混合肌',
        active: true,
        desc: 'T区偏油、其余区域偏干；额头鼻下颏出油多，两颊眼眶偏干，约占人群60-70%',
      },
    ],
    ageTypes: [
      {
        name: '年轻肌（<25岁）',
        active: false,
        desc: '代谢快、修复力强；重点：清洁、防晒、控油',
      },
      {
        name: '轻熟龄肌（25-35岁）',
        active: true,
        desc: '修复力尚佳，需提前布局抗初老；重点：抗初老、维稳、精华',
      },
      {
        name: '熟龄肌（>35岁）',
        active: false,
        desc: '胶原蛋白流失、皱纹、松弛明显；重点：抗老、紧致、修复',
      },
    ],
  },

  methods: {
    handleToggle() {
      this.setData({ isExpanded: !this.data.isExpanded })
    },

    handleViewDetail() {
      this.triggerEvent('viewdetail')
    },
  },
})
