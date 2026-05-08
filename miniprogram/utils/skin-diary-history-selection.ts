import type { HistoryListItem } from '../api/skin-diary'

let pendingRecord: HistoryListItem | null = null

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
