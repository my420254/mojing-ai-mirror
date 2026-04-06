Component({
  options: {
    addGlobalClass: true,
    pureDataPattern: /^_/,
  },

  data: {
    wizards: [
      {
        name: '马英',
        title: '首席魔法师',
        specialty: '难治性痤疮 · 屏障修复',
        theme: 'coral',
        icon: 'https://www.figma.com/api/mcp/asset/133748af-f958-435e-ba8c-bf4813a9a229',
      },
      {
        name: '陈浩',
        title: '进阶魔法师',
        specialty: '皮脂腺研究 · 控油',
        theme: 'blue',
        icon: 'https://www.figma.com/api/mcp/asset/3016004d-98f6-4a0a-8cdf-16516233fdfa',
      },
      {
        name: '林晓薇',
        title: '进阶魔法师',
        specialty: '色素病 · 美白淡斑',
        theme: 'purple',
        icon: 'https://www.figma.com/api/mcp/asset/712d2af3-c2df-465e-a6bd-760bf99a5465',
      },
      {
        name: '王俊杰',
        title: '守护魔法师',
        specialty: '中西医结合 · 内调',
        theme: 'gold',
        icon: 'https://www.figma.com/api/mcp/asset/5e8e9747-47e7-4227-8394-7b64f5069d96',
      },
    ],

    wizardSectionIcon: 'https://www.figma.com/api/mcp/asset/dc38691c-542f-4d40-b637-cb37caddf4a3',
    journalSectionIcon: 'https://www.figma.com/api/mcp/asset/c3b55768-762f-4023-bf3f-75ca796454ba',
    journalBtnIcon1: 'https://www.figma.com/api/mcp/asset/0c7e3097-8b04-40ee-8ebc-60023e894664',
    journalBtnIcon2: 'https://www.figma.com/api/mcp/asset/ea19c53a-ae6a-44e6-8d66-1e152df4dfd9',

    starIconFilled: 'https://www.figma.com/api/mcp/asset/6eb32351-34d8-4435-8606-e00fb698c79c',
    starIconEmpty: 'https://www.figma.com/api/mcp/asset/5797af43-1476-49d6-b12b-f6d5d8b8713d',

    journalBullets: ['记录肌肤状态', '解锁成长轨迹', '优化专属方案'],

    stars: [1, 2, 3, 4, 5],
    starRating: 0,
    ratingFeedback: '',
    showRatingCard: true,
  },

  methods: {
    handleJournalCta() {
      wx.showToast({ title: '功能开发中', icon: 'none' })
    },

    handleStarTap(e) {
      const { star } = e.currentTarget.dataset
      let feedback = ''
      if (star >= 4) {
        feedback = '谢谢你的认可，魔镜魔法又变强了'
      } else if (star >= 2) {
        feedback = '感谢反馈，魔镜会不断进化'
      } else {
        feedback = '抱歉没有达到期望，魔镜会努力改进'
      }
      this.setData({ starRating: star, ratingFeedback: feedback })
    },

    handleDismiss() {
      this.setData({ showRatingCard: false })
      this.triggerEvent('dismiss')
    },
  },
})
