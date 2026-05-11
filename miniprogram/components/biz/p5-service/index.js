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
        icon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_doctor_mayin.svg',
      },
      {
        name: '陈浩',
        title: '进阶魔法师',
        specialty: '皮脂腺研究 · 控油',
        theme: 'blue',
        icon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_doctor_chenhao.svg',
      },
      {
        name: '林晓薇',
        title: '进阶魔法师',
        specialty: '色素病 · 美白淡斑',
        theme: 'purple',
        icon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_doctor_linxiaowei.svg',
      },
      {
        name: '王俊杰',
        title: '守护魔法师',
        specialty: '中西医结合 · 内调',
        theme: 'gold',
        icon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_doctor_wangjunjie.svg',
      },
    ],

    wizardSectionIcon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_wizard_header.svg',
    journalSectionIcon: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_skin_diary.svg',
    journalBtnIcon1: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_btn_spark1.svg',
    journalBtnIcon2: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_btn_spark2.svg',

    starIconFilled: 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_star_filled.svg',
    starIconEmpty:  'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/p5-service-icons/icon_star.svg',

    journalBullets: ['记录肌肤状态', '解锁成长轨迹', '优化专属方案'],

    stars: [1, 2, 3, 4, 5],
    starRating: 0,
    ratingFeedback: '',
    showRatingCard: true,
  },

  methods: {
    handleJournalCta() {
      try {
        const mod = require('../../../utils/skin-diary-tab')
        if (mod && typeof mod.unlockSkinDiaryTabBar === 'function') {
          mod.unlockSkinDiaryTabBar()
        }
      } catch (_) {
        try {
          wx.setStorageSync('skin_diary_tab_unlocked', true)
        } catch (e) {
          /* ignore */
        }
      }

      // 触发 Agent 阶段升级（novice → explore）。幂等且非阻塞:
      // 失败不影响页面跳转,下次再次点击 Agent 会再次尝试。
      try {
        const { AgentJourneyApi } = require('../../../api/agent-journey')
        AgentJourneyApi.recordEvent('skin_diary_entered')
          .then((resp) => {
            console.log('[p5-service] journey event ok', resp)
          })
          .catch((err) => {
            console.warn('[p5-service] journey event failed', err)
          })
      } catch (e) {
        console.warn('[p5-service] journey event dispatch error', e)
      }

      wx.navigateTo({ url: '/pages/skin-diary/chat/index' })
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
