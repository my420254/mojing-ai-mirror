import type { HistoryListItem } from '../../api/skin-diary'
import { takePendingSkinDiaryHistoryRecord } from '../../utils/skin-diary-history-selection'

interface PageData {
  statusBarHeight: number
  historyRecordId: string
  record: HistoryListItem | null
}

Page({
  data: {
    statusBarHeight: 0,
    historyRecordId: '',
    record: null,
  } as PageData,

  onLoad(options) {
    const historyRecordId = String(options?.historyRecordId ?? '')
    const pendingRecord = takePendingSkinDiaryHistoryRecord(historyRecordId)
    this.setData({
      statusBarHeight: wx.getSystemInfoSync().statusBarHeight,
      historyRecordId,
      record: pendingRecord,
    })

    const eventChannel = this.getOpenerEventChannel?.()
    eventChannel?.on?.('history-record:selected', ({ record }: { record?: HistoryListItem }) => {
      if (record) {
        this.setData({ record })
      }
    })
  },

  goBack() {
    wx.navigateBack({
      fail: () => {
        wx.navigateTo({ url: '/pages/report-history/index' })
      },
    })
  },
})
