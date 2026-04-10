import { getAccessToken } from '../../utils/request'
import { fetchAndPromptAccountCancellationIfNeeded } from '../../utils/account-cancel-guard'

Page({
  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 1 })
    }
    if (getAccessToken()) {
      void fetchAndPromptAccountCancellationIfNeeded()
    }
  },
})
