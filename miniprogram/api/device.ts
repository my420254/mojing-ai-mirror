/**
 * 设备 API —— 对齐 AppDeviceController（@RequestMapping("/device")）
 * 完整路径：HTTP_BASE_URL + HTTP_API_PATH + /device/...
 * 使用 miniprogram/utils/request.ts
 */

import request, { type ApiResponse, type RequestCustom } from '../utils/request'

// ---------------------------------------------------------------------------
// Request VO（与后端 Java 字段名一致）
// ---------------------------------------------------------------------------

export interface DeviceControlReq {
  deviceId: number
  command: string
  params?: Record<string, unknown>
}

export interface VolumeControlReq {
  deviceId: number
  /** 音量百分比 0–100（/volume/set） */
  percentage?: number
  /** 调整步长 1–100（/volume/up、/volume/down），默认由调用方传，旧前端默认 10 */
  step?: number
}

export interface CapturePhotoReq {
  deviceId: number
  uploadUrl: string
  quality?: string
}

export interface LightControlReq {
  deviceId: number
  /** /light/color-temp */
  colorTempMode?: string
  /** /light/preset */
  presetMode?: string
  /** /light/brightness/set */
  brightness?: number
  /** /light/brightness/up|down */
  step?: number
}

export interface TestDeviceControlReq {
  deviceCode: string
  command: string
  params?: Record<string, unknown>
}

// ---------------------------------------------------------------------------
// Response（节选常用字段，与 VO 对齐）
// ---------------------------------------------------------------------------

export interface DeviceListItem {
  deviceId: number
  deviceName?: string
  deviceCode?: string
  status?: number
  batteryLevel?: number
  signalStrength?: number
  firmwareVersion?: string
  lastConnectTime?: string
  mqttStatus?: number
  lastMqttMessageTime?: string
  bindAt?: string
}

export interface DeviceStatusData {
  deviceId: number
  deviceName?: string
  status?: number
  batteryLevel?: number
  signalStrength?: number
  firmwareVersion?: string
  lastConnectTime?: string
  mqttStatus?: number
  lastMqttMessageTime?: string
}

export interface DeviceCommandSubmitData {
  accepted: boolean
  commandId: string
  status: 'sent'
}

export interface DeviceCommandStatusData {
  commandId: string
  deviceId: number
  command: string
  status: 'sent' | 'ack_success' | 'ack_failed' | 'timeout' | 'unknown'
  errorMsg?: string
  /** 兼容后端未来扩展：命令参数快照（可能是对象或 JSON 字符串） */
  paramsJson?: Record<string, unknown> | string
  /** 兼容部分网关字段命名 */
  params?: Record<string, unknown> | string
  /** 兼容其他返回命名 */
  payload?: Record<string, unknown> | string
  sentAt?: string
  ackedAt?: string
}

const defaultDeviceCustom: Partial<RequestCustom> = {
  showLoading: true,
  loadingMsg: '加载中',
}

/** 与 mojing-uniapp/sheep/api/mojing/device.js 一致 */
export const DeviceApi = {
  /** GET /device/list */
  getDeviceList(custom?: Partial<RequestCustom>) {
    return request<DeviceListItem[]>({
      url: '/device/list',
      method: 'GET',
      custom: { ...defaultDeviceCustom, ...custom },
    })
  },

  /** DELETE /device/unbind?deviceId= — 直接 DB 解绑，不经硬件确认 */
  unbindDevice(deviceId: number, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: '/device/unbind',
      method: 'DELETE',
      params: { deviceId },
      custom: {
        showLoading: true,
        loadingMsg: '解绑中',
        showSuccess: true,
        successMsg: '解绑成功',
        ...custom,
      },
    })
  },

  /** POST /device/unbind/hardware — 先 MQTT 通知硬件，硬件回 success 后才解绑 DB */
  unbindDeviceWithMqtt(deviceCode: string, waitTimeoutMs?: number, custom?: Partial<RequestCustom>) {
    const timeout = waitTimeoutMs ?? 20000
    return request<boolean>({
      url: '/device/unbind/hardware',
      method: 'POST',
      data: {
        deviceCode,
        ...(waitTimeoutMs !== undefined ? { waitTimeoutMs } : {}),
      },
      timeout: Math.max(timeout + 10000, 30000),
      custom: {
        showLoading: true,
        loadingMsg: '正在通知设备断开…',
        showSuccess: true,
        successMsg: '解绑成功',
        ...custom,
      },
    })
  },

  /** GET /device/status?deviceId= */
  getDeviceStatus(deviceId: number, custom?: Partial<RequestCustom>) {
    return request<DeviceStatusData>({
      url: '/device/status',
      method: 'GET',
      params: { deviceId },
      custom: {
        showLoading: false,
        ...custom,
      },
    })
  },

  /** POST /device/control */
  controlDevice(data: DeviceControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/control',
      method: 'POST',
      data: { ...data },
      custom: {
        showLoading: true,
        loadingMsg: '发送指令中',
        showSuccess: true,
        successMsg: '指令发送成功',
        ...custom,
      },
    })
  },

  /** POST /device/volume/up */
  volumeUp(data: VolumeControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/volume/up',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        step: data.step ?? 10,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/volume/down */
  volumeDown(data: VolumeControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/volume/down',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        step: data.step ?? 10,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/volume/set */
  volumeSet(data: VolumeControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/volume/set',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        percentage: data.percentage,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/photo/capture */
  capturePhoto(data: CapturePhotoReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/photo/capture',
      method: 'POST',
      data: { ...data },
      custom: { showLoading: true, loadingMsg: '发送指令中', ...custom },
    })
  },

  /** POST /device/light/color-temp */
  lightColorTemp(data: LightControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/light/color-temp',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        colorTempMode: data.colorTempMode,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/light/brightness/up */
  lightBrightnessUp(data: LightControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/light/brightness/up',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        step: data.step ?? 10,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/light/brightness/down */
  lightBrightnessDown(data: LightControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/light/brightness/down',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        step: data.step ?? 10,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/light/brightness/set */
  lightBrightnessSet(data: LightControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/light/brightness/set',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        brightness: data.brightness,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/light/preset */
  lightPresetMode(data: LightControlReq, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandSubmitData>({
      url: '/device/light/preset',
      method: 'POST',
      data: {
        deviceId: data.deviceId,
        presetMode: data.presetMode,
      },
      custom: { showLoading: false, showSuccess: false, ...custom },
    })
  },

  /** POST /device/test/control — @PermitAll，按 deviceCode */
  testControlDevice(data: TestDeviceControlReq, custom?: Partial<RequestCustom>) {
    return request<boolean>({
      url: '/device/test/control',
      method: 'POST',
      data: { ...data },
      custom: { showLoading: false, showError: true, ...custom },
    })
  },

  /** GET /device/test/status?deviceId= — @PermitAll */
  testGetDeviceStatus(deviceId: number, custom?: Partial<RequestCustom>) {
    return request<DeviceStatusData | null>({
      url: '/device/test/status',
      method: 'GET',
      params: { deviceId },
      custom: { showLoading: false, ...custom },
    })
  },

  /** GET /device/command/status?commandId= */
  getCommandStatus(commandId: string, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandStatusData>({
      url: '/device/command/status',
      method: 'GET',
      params: { commandId },
      custom: { showLoading: false, showError: false, ...custom },
    })
  },

  /** GET /device/command/latest?deviceId=&limit= */
  getLatestCommandStatus(deviceId: number, limit = 20, custom?: Partial<RequestCustom>) {
    return request<DeviceCommandStatusData[]>({
      url: '/device/command/latest',
      method: 'GET',
      params: { deviceId, limit },
      custom: { showLoading: false, showError: false, ...custom },
    })
  },
}

export default DeviceApi

export type { ApiResponse }
