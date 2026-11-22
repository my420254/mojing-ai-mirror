import { SkincareCabinetApi } from '../../../api/skincare-cabinet'
import TaskApi from '../../../api/task'
import {
  isEstablishedHubUser,
  resolvePreparation,
  type PreparationState,
} from '../../../utils/hub-preparation'
import { getAccessToken } from '../../../utils/request'
import { getStoredUserId } from '../../../utils/user-info'

function preparationStorageKey(): string {
  const userId = getStoredUserId()
  return userId ? `hub-preparation-v1:${userId}` : 'hub-preparation-v1:anonymous'
}

export interface HubPreparationHost {
  data: {
    fromHub?: boolean
    preparation: PreparationState | null
  }
  _isUnloading: boolean
  _preparationRequest: number
  _preparationAccount: string
  _preparationInFlightPromise: Promise<void> | null
  _preparationInFlightAccount: string
  setData: (patch: { preparation: PreparationState | null }) => void
  _hubWorkingMessages: () => Array<{ role?: string }>
  _readGenieCachedMessages: () => Array<{ role?: string }> | undefined
  applySkinAnalysisFromImage: (tempImagePath: string, promptText: string) => Promise<void>
}

async function runPreparationRefresh(
  host: HubPreparationHost,
  key: string,
  user: number | undefined,
): Promise<void> {
  if (host._preparationAccount !== key) {
    host._preparationAccount = key
    host.setData({ preparation: null })
  }
  const seq = ++host._preparationRequest
  const saved = wx.getStorageSync(key) || {}
  if (saved.finished) {
    host.setData({ preparation: null })
    return
  }

  const establishedUser =
    isEstablishedHubUser(host._hubWorkingMessages())
    || isEstablishedHubUser(host._readGenieCachedMessages())
  if (saved.skin && saved.product && establishedUser) {
    wx.setStorageSync(key, { ...saved, seen: true, skin: true, product: true, finished: true })
    host.setData({ preparation: null })
    return
  }

  const outcomes = await Promise.allSettled([
    TaskApi.hasCompletedSkinAnalysis(),
    SkincareCabinetApi.listProducts({ scope: 'in_cabinet', pageSize: 1 }),
  ])
  if (host._isUnloading || seq !== host._preparationRequest || user !== getStoredUserId()) {
    return
  }

  const skinResponse = outcomes[0]
  const productResponse = outcomes[1]
  if (
    skinResponse.status !== 'fulfilled'
    || productResponse.status !== 'fulfilled'
    || skinResponse.value.code !== 0
    || productResponse.value.code !== 0
  ) {
    return
  }

  const establishedNow =
    isEstablishedHubUser(host._hubWorkingMessages())
    || isEstablishedHubUser(host._readGenieCachedMessages())
  const preparation = resolvePreparation(
    saved,
    skinResponse.value.data,
    Boolean(productResponse.value.data?.list?.length),
    host.data.preparation?.expanded,
    establishedNow,
  )
  if (!preparation) {
    const skin = Boolean(saved.skin || skinResponse.value.data)
    const product = Boolean(saved.product || productResponse.value.data?.list?.length)
    if (skin && product && !saved.finished) {
      wx.setStorageSync(key, { ...saved, seen: true, skin: true, product: true, finished: true })
    }
    if (host.data.preparation) host.setData({ preparation: null })
    return
  }

  wx.setStorageSync(key, {
    ...saved,
    seen: true,
    skin: preparation.skin,
    product: preparation.product,
  })
  host.setData({ preparation })
}

/**
 * Refreshes hub preparation state with single-flight deduplication per account so concurrent
 * startup/onShow/history/progress triggers coalesce onto one backend check.
 */
export async function refreshHubPreparation(host: HubPreparationHost): Promise<void> {
  if (!host.data.fromHub) return
  if (!getAccessToken()) {
    ++host._preparationRequest
    host._preparationInFlightPromise = null
    host._preparationInFlightAccount = ''
    host.setData({ preparation: null })
    return
  }

  const user = getStoredUserId()
  const key = preparationStorageKey()
  if (host._preparationInFlightPromise && host._preparationInFlightAccount === key) {
    return host._preparationInFlightPromise
  }

  const task = runPreparationRefresh(host, key, user)
    .catch((error) => {
      console.warn('[hub-preparation] refresh failed', error)
    })
    .finally(() => {
      if (host._preparationInFlightPromise === task) {
        host._preparationInFlightPromise = null
        host._preparationInFlightAccount = ''
      }
    })

  host._preparationInFlightPromise = task
  host._preparationInFlightAccount = key
  return task
}

export function collapseHubPreparation(host: HubPreparationHost): void {
  const preparation = host.data.preparation
  if (preparation?.expanded) {
    host.setData({ preparation: { ...preparation, expanded: false } })
  }
}

export function toggleHubPreparation(host: HubPreparationHost): void {
  const preparation = host.data.preparation
  if (preparation) {
    host.setData({ preparation: { ...preparation, expanded: !preparation.expanded } })
  }
}

export function handleHubPreparationPrimary(host: HubPreparationHost): void {
  const preparation = host.data.preparation
  if (!preparation) return
  if (preparation.count === 2) {
    wx.setStorageSync(preparationStorageKey(), {
      skin: true,
      product: true,
      seen: true,
      finished: true,
    })
    host.setData({ preparation: null })
  } else if (!preparation.skin) {
    wx.navigateTo({
      url: '/pages/camera/index',
      events: {
        cameraCapture: (data: { tempImagePath: string }) => {
          if (data.tempImagePath) {
            void host.applySkinAnalysisFromImage(data.tempImagePath, '请帮我完成一次肌肤检测')
          }
        },
      },
    })
  } else {
    navigateToPreparationProduct()
  }
}

export function navigateToPreparationProduct(): void {
  wx.navigateTo({ url: '/pages/skincare-cabinet/recognize/index?from=agent' })
}
