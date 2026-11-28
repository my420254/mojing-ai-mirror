# 小程序业务逻辑文档（配网 / TCP 通信 / 设备绑定）

本目录记录微信小程序与魔镜硬件、`mojing-backend` 之间的核心配网与绑定实现映射。

## 配网与绑定核心源码索引

| 阶段 | 源码位置 | 职责 |
| :--- | :--- | :--- |
| 1. 创建配网会话 & 连魔镜热点 | `miniprogram/pages/bind-mirror/index.ts` | 调用 `PairingApi.createSession()` 获取 `sessionId` + `pairingToken`，连接设备热点 `MoJing_*`（TCP `192.168.10.1:9999`） |
| 2. 局域网 Wi-Fi 下发 | `miniprogram/pages/wifi-setup/index.ts` + `miniprogram/utils/tcp-client.ts` | Android 端强制先调用 `tcp.bindWifi({ BSSID })` 再建连；下发 `set_wifi`（携带 `ssid`、`psk`、`pairing_session_id`、`pairing_token`），日志严格递归脱敏；断连时立即 reject 挂起指令；成功后调用 `PairingApi.confirmWifiSent()` |
| 3. 激活轮询与账号绑定 | `miniprogram/pages/bind-result/index.ts` | 通过 `PairingApi.get(sessionId)` 轮询激活态；确认 `session.activatedAt` 就绪后调用 `PairingApi.bindDevice(session.deviceId)`，仅在完整 `session.status === 'success'` 且具备 `wifiSentAt` 时判成功 |
| 4. Pairing HTTP API | `miniprogram/api/pairing.ts` | 封装 `/mojing/device-pairing/sessions`、`/wifi-sent`、`/cancel` 及 `/mojing/devices/{deviceId}/bind` |

相关配置与构建约束见 [`../weapp-tailwind.md`](../weapp-tailwind.md) 与 [`../README.md`](../README.md)。
