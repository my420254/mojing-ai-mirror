# 文档索引（`MagicMirrorFrontEndV2`）

本目录维护微信小程序端的长期工程文档（以当前源码结构为准）。

## 已有文档

| 文件 | 适用场景 | 核心内容 |
| :--- | :--- | :--- |
| [`weapp-tailwind.md`](./weapp-tailwind.md) | 改样式、增删页面、排查构建不生效 | `miniprogram/` 源码、`dist/` 构建链路、`weapp-tw.config.js`、Tailwind 类名转义 |
| [`miniprogram-logic/README.md`](./miniprogram-logic/README.md) | 配网、TCP 握手、设备绑定与激活 | 实际配网流程状态机、Android BSSID 绑定、`tcp-client.ts` 与后端 Pairing 会话映射 |
| [`../README.md`](../README.md) | 日常开发、类型检查与测试运行 | `npm run typecheck`、`npm run test:realtime`、`npm run build` |
| [`../.agents/rules/miniprogram.md`](../.agents/rules/miniprogram.md) | AI/工程师改动前自查边界 | SSE 边界安全、Centrifugo 重连止损、`cardId+optionId` 配对、`local-private-mock.ts` 保护 |

## 日常开发检查清单

1. **只修改 `miniprogram/` 下源码**，禁止直接手改 `dist/` 产物目录。
2. **改完交互或样式后**：执行 `npm run typecheck && npm run test:realtime`，需要微信开发者工具预览前执行 `npm run build` 更新 `dist/`。
3. **页面/组件生命周期**：注册的所有 `setTimeout`/`setInterval` 与全局监听器（`wx.onKeyboardHeightChange`、`wx.onAppHide`、SSE/流式状态机）必须在 `onUnload` / `detached` 中清理，避免退页后继续调用 `this.setData()`。
4. **日志与安全**：局域网配网等链路严禁向控制台打印明文 `psk`、`password`、`token`、`pairing_token`。
