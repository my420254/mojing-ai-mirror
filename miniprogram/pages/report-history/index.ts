Page({
  data: {
    statusBarHeight: 0,
    reports: [
      {
        date: '2026年3月15日周日',
        title: '3月深度肌肤分析报告',
        summary: 'T区油脂分泌偏旺，脸颊轻微干燥缺水，建议增加补水频次',
        highlight: '毛孔较上次改善明显，收缩效果显著',
        advice: '建议使用含神经酰胺的面霜加强屏障修复',
        tags: ['水油失衡', '换季敏感'],
      },
      {
        date: '2026年2月15日周日',
        title: '2月深度肌肤分析报告',
        summary: '整体肤色较均匀，眼周细纹有加深趋势，需注意眼部护理',
        highlight: '黑眼圈较上月减轻，肤色提亮可见',
        advice: '每晚使用含维A醇眼霜，配合穴位按摩',
        tags: ['眼周细纹', '肤色均匀'],
      },
      {
        date: '2026年1月15日周四',
        title: '1月深度肌肤分析报告',
        summary: '冬季肌肤屏障薄弱，需要加强保湿和修复',
        highlight: '肌肤含水量较上月提升5%',
        advice: '建议增加面膜使用频次，每周2-3次',
        tags: ['屏障薄弱', '冬季保湿'],
      },
    ],
  },
  onLoad() {
    this.setData({ statusBarHeight: wx.getSystemInfoSync().statusBarHeight })
  },
  goBack() {
    wx.navigateBack()
  },
})
