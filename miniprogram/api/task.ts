import request, { type RequestCustom } from '../utils/request'
import {
  latestTaskForType,
  normalizeTask,
  normalizeTaskResult,
  type MojingTask,
  type MojingTaskResult,
} from '../utils/task-model'

const silentRequest: Partial<RequestCustom> = {
  showLoading: false,
  showSuccess: false,
  showError: false,
}

export const TaskApi = {
  get(taskId: string, custom?: Partial<RequestCustom>) {
    return request<unknown>({
      url: `/mojing/tasks/${encodeURIComponent(taskId)}`,
      method: 'GET',
      custom: { ...silentRequest, ...(custom || {}) },
    }).then((resp) => {
      const envelope = resp.data as { task?: unknown } | undefined
      return { ...resp, data: normalizeTask(envelope?.task || resp.data) }
    })
  },

  getResult(taskId: string, custom?: Partial<RequestCustom>) {
    return request<unknown>({
      url: `/mojing/tasks/${encodeURIComponent(taskId)}/result`,
      method: 'GET',
      custom: { ...silentRequest, ...(custom || {}) },
    }).then((resp) => {
      const envelope = resp.data as { result?: unknown } | undefined
      return { ...resp, data: normalizeTaskResult(envelope?.result || resp.data) }
    })
  },

  getLatestForType(taskType: string, custom?: Partial<RequestCustom>) {
    return request<unknown>({
      url: '/mojing/tasks',
      method: 'GET',
      params: { limit: 20 },
      custom: { ...silentRequest, ...(custom || {}) },
    }).then((resp) => ({ ...resp, data: latestTaskForType(resp.data, taskType) }))
  },
}

export type { MojingTask, MojingTaskResult }
export default TaskApi
