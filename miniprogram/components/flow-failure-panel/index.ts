import {
  CUSTOMER_SERVICE_PHONE_DIAL,
  CUSTOMER_SERVICE_PHONE_DISPLAY,
  digitsForPhoneCall,
} from '../../utils/customer-service'
import { FLOW_FAILURE_META, normalizeFlowFailureScenario } from '../../utils/flow-failure-meta'

Component({
  properties: {
    /** 为 false 时不展示（不占位） */
    show: { type: Boolean, value: true },
    scenario: { type: String, value: 'provisioning' },
    /** 非空时覆盖默认说明文案 */
    desc: { type: String, value: '' },
  },
  data: {
    titleText: '',
    primaryLabel: '',
    showTertiary: false,
    tertiaryLabel: '',
    displayDesc: '',
    showContactModal: false,
    contactPhoneDisplay: '',
    contactPhoneDial: '',
  },
  observers: {
    'show, scenario, desc': function () {
      this.syncCopy()
    },
  },
  lifetimes: {
    attached() {
      this.syncCopy()
    },
  },
  methods: {
    syncCopy() {
      const scenario = normalizeFlowFailureScenario(String(this.properties.scenario || 'provisioning'))
      const meta = FLOW_FAILURE_META[scenario]
      const raw = (this.properties.desc || '').trim()
      const displayDesc = raw || meta.defaultDesc
      this.setData({
        titleText: meta.title,
        primaryLabel: meta.primary,
        showTertiary: meta.showTertiary,
        tertiaryLabel: meta.tertiaryLabel,
        displayDesc,
      })
    },

    onPrimaryTap() {
      this.triggerEvent('primary', { scenario: normalizeFlowFailureScenario(String(this.properties.scenario)) })
    },

    onTertiaryTap() {
      this.triggerEvent('tertiary', { scenario: normalizeFlowFailureScenario(String(this.properties.scenario)) })
    },

    goContactService() {
      const display = (CUSTOMER_SERVICE_PHONE_DISPLAY || '').trim()
      if (!display) {
        wx.showToast({ title: '客服号码未配置', icon: 'none' })
        return
      }
      const num = digitsForPhoneCall(display, CUSTOMER_SERVICE_PHONE_DIAL)
      if (!num) {
        wx.showToast({ title: '客服号码格式无效', icon: 'none' })
        return
      }
      this.setData({
        showContactModal: true,
        contactPhoneDisplay: display,
        contactPhoneDial: num,
      })
    },

    preventContactModalScroll() {},

    onContactModalMaskTap() {
      this.setData({ showContactModal: false })
    },

    onContactModalCancel() {
      this.setData({ showContactModal: false })
    },

    onContactModalCall() {
      const num = (this.data.contactPhoneDial || '').replace(/\D/g, '')
      if (!num) {
        this.setData({ showContactModal: false })
        return
      }
      wx.makePhoneCall({
        phoneNumber: num,
        complete: () => {
          this.setData({ showContactModal: false })
        },
        fail: () => {
          wx.showToast({ title: '无法拨打电话', icon: 'none' })
        },
      })
    },
  },
})
