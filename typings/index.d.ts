/// <reference path="./types/index.d.ts" />
/// <reference path="./tcp-socket.d.ts" />
/// <reference path="./miniprogram-augment.d.ts" />

interface IDeviceInfo {
  deviceCode: string
  ip: string
  port: number
}

interface IBindFlowBaselineDevice {
  deviceId: number
  status?: number
  mqttStatus?: number
  bindAt?: string
}

interface IAppOption {
  globalData: {
    userInfo?: WechatMiniprogram.UserInfo
    deviceInfo?: IDeviceInfo
    bindFlowBaseDevices?: IBindFlowBaselineDevice[]
  }
  userInfoReadyCallback?: WechatMiniprogram.GetUserInfoSuccessCallback
}