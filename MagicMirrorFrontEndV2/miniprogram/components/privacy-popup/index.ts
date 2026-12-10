import {
  openWechatPrivacyContract,
  registerPrivacyPopupListener,
  resolvePendingPrivacyAuthorizations,
} from '../../utils/privacy-auth'

Component({
  data: {
    visible: false,
    contractName: '《小程序隐私保护指引》',
  },

  lifetimes: {
    attached() {
      ;(this as unknown as { _unregister?: () => void })._unregister = registerPrivacyPopupListener(
        (contractName) => {
          this.setData({ visible: true, contractName })
        },
      )
    },
    detached() {
      const self = this as unknown as { _unregister?: () => void }
      if (typeof self._unregister === 'function') {
        self._unregister()
        self._unregister = undefined
      }
    },
  },

  pageLifetimes: {
    show() {
      const self = this as unknown as { _unregister?: () => void }
      if (typeof self._unregister === 'function') {
        self._unregister()
      }
      self._unregister = registerPrivacyPopupListener((contractName) => {
        this.setData({ visible: true, contractName })
      })
    },
  },

  methods: {
    onOpenContract() {
      openWechatPrivacyContract()
    },

    onDisagree() {
      this.setData({ visible: false })
      resolvePendingPrivacyAuthorizations('disagree')
    },

    onAgree() {
      this.setData({ visible: false })
      resolvePendingPrivacyAuthorizations('agree', 'privacy-agree-btn')
    },
  },
})
