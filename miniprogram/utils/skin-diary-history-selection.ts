import type { HistoryListItem } from '../api/skin-diary'

let pendingRecord: HistoryListItem | null = null
let pendingChatRecord: HistoryListItem | null = null

export function setPendingSkinDiaryHistoryRecord(record: HistoryListItem | null): void {
  pendingRecord = record
}

export function takePendingSkinDiaryHistoryRecord(
  historyRecordId?: string | number | null,
): HistoryListItem | null {
  if (!pendingRecord) return null
  if (
    historyRecordId !== undefined &&
    historyRecordId !== null &&
    String(pendingRecord.historyRecordId) !== String(historyRecordId)
  ) {
    return null
  }

  const record = pendingRecord
  pendingRecord = null
  return record
}

export function setPendingSkinDiaryHistoryChatRecord(record: HistoryListItem | null): void {
  pendingChatRecord = record
}

export function takePendingSkinDiaryHistoryChatRecord(
  historyRecordId?: string | number | null,
): HistoryListItem | null {
  if (!pendingChatRecord) return null
  if (
    historyRecordId !== undefined &&
    historyRecordId !== null &&
    String(pendingChatRecord.historyRecordId) !== String(historyRecordId)
  ) {
    return null
  }

  const record = pendingChatRecord
  pendingChatRecord = null
  return record
}
