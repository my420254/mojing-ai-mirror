# MagicMirror MiniProgram (`MagicMirrorFrontEndV2`)

微信小程序端应用源码与构建产物仓库（原生小程序 + TypeScript + Tailwind CSS + Centrifugo 实时通信），源码位于 `miniprogram/`，构建产物输出至 `dist/`。

- 文档索引与开发说明：[docs/README.md](./docs/README.md)
- 配网与绑定逻辑索引：[docs/miniprogram-logic/README.md](./docs/miniprogram-logic/README.md)
- Tailwind 构建规范：[docs/weapp-tailwind.md](./docs/weapp-tailwind.md)
- 小程序工程红线：[.agents/rules/miniprogram.md](./.agents/rules/miniprogram.md)

## 常用命令

```bash
cd /home/yang/mojing/MagicMirrorFrontEndV2

# 1. TypeScript 严格类型检查
npm run typecheck

# 2. 运行全部自动化测试（Node test runner + vm/TS 转译执行）
npm run test:realtime

# 3. 监听开发或全量构建 dist/（微信开发者工具读取 dist/）
npm run dev
npm run build
```

## 目录结构

- `miniprogram/api/`：HTTP API 与 SSE 流式接口封装（`chat.ts`、`pairing.ts`、`device.ts`、`skincare-cabinet.ts`、`skin-diary.ts`、`deep-report.ts` 等）
- `miniprogram/pages/`：30 个主包页面（5 TabBar 页、`chat-detail/`、`bind-mirror/`、`wifi-setup/`、`bind-result/`、`device-detail/` 等）
- `miniprogram/package-scan/`、`package-profile/`、`package-report/`：3 个独立分包（7 个分包页；分包独立持有 `towxml` 等重依赖）
- `miniprogram/utils/`：网络层（`request.ts`）、SSE 流与 AI 协议解析（`sse-stream.ts`、`ai-protocol-stream.ts`）、Centrifugo 实时客户端（`centrifuge-client.js`、`ws-manager.js`、`task-realtime-manager.js`、`device-realtime-manager.js`）及硬件局域网配网客户端（`tcp-client.ts`）
- `miniprogram/mocks/local-private-mock.ts`：本地私有测试模式与自动化测试契约 Mock（冻结保留）
- `tests/`：Node 内置测试套件（`tests/*.test.cjs`）
- `dist/`：编译产出目录，由 `scripts/weapp-cli.cjs` + `@weapp-tailwindcss/cli` 生成
