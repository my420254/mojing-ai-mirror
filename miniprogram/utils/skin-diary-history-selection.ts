import type { HistoryListItem } from '../api/skin-diary'

let pendingRecord: HistoryListItem | null = null
let pendingCalendarSelection: SkinDiaryCalendarSelection | null = null

export interface SkinDiaryCalendarSelection {
  diaryDate: string
  records: HistoryListItem[]
}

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

export function setPendingSkinDiaryCalendarSelection(
  selection: SkinDiaryCalendarSelection | null,
): void {
  pendingCalendarSelection = selection
}

export function takePendingSkinDiaryCalendarSelection(): SkinDiaryCalendarSelection | null {
  const selection = pendingCalendarSelection
  pendingCalendarSelection = null
  return selection
}
