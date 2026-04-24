import { getAccessToken } from '../../utils/request'
import { fetchAndPromptAccountCancellationIfNeeded } from '../../utils/account-cancel-guard'
import { syncCustomTabBarForPage } from '../../utils/skin-diary-tab'

Page({
  onShow() {
    syncCustomTabBarForPage(this, 'wiki')
    if (getAccessToken()) {
      void fetchAndPromptAccountCancellationIfNeeded()
    }
  },
})
