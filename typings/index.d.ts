/// <reference path="./types/index.d.ts" />
/// <reference path="./tcp-socket.d.ts" />

interface IDeviceInfo {
  deviceCode: string
  ip: string
  port: number
}

interface IAppOption {
  globalData: {
    userInfo?: WechatMiniprogram.UserInfo
    deviceInfo?: IDeviceInfo
  }
  userInfoReadyCallback?: WechatMiniprogram.GetUserInfoSuccessCallback
}