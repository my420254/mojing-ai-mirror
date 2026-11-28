---
trigger: glob
globs: "miniprogram/**/*"
---

# 微信小程序前端生产工程规范（`MagicMirrorFrontEndV2`）

## 1. 流式通信、实时推送与状态机韧性
- **SSE 流式边界安全**：严格处理微信 `onChunkReceived` 分片、CRLF 跨包截断、多字节 UTF-8 / Emoji 跨包拼接及 `<think>` 块剥离，禁止因分片边界产生空聊天气泡或重复回放。
- **Centrifugo 共享实时连接**：全局复用单一连接并支持未认证态重连、Token 到期前带内续期；遇到 `REALTIME_TOKEN_SECRET_UNRESOLVED` 立即终止无限重连定时器。
- **成对决策与幂等保护**：决策卡确认（`cardId` 与 `optionId`）必须成对校验，缺失任一字段立即拒绝发送（`CARD_OPTION_INVALID`），防止降级成普通文本导致后端不执行卡片动作。

## 2. 按需上下文采集与零硬编码
- **即时定位采集**：普通对话不阻塞等待慢速 `wx.getLocation`（仅后台预热）；当用户明确询问天气且本地无新鲜定位缓存时，发送前即时等待定位（上限 `1.5s`），确保首轮天气请求即携带真实坐标，禁止首轮缺定位、次轮才带定位造成前后回答矛盾。
- **ID 类型兼容**：护肤柜产品 ID、报告 ID、日记 ID 兼容后端返回的字符串 ID（如 `prod_...`）与大整数 ID，严禁用纯数字正则拒收合法字符串 ID。
- **保留契约 Mock**：`local-private-mock.ts` 仍在测试与本地私有模式中使用，严禁删除。

## 3. 安全、生命周期与构建验收
- **结构与文档索引**：常用命令与目录结构以 [README.md](../../README.md) 为准，构建规则见 [docs/weapp-tailwind.md](../../docs/weapp-tailwind.md)。
- **生命周期与安全底线**：禁止向控制台打印明文 `psk` / `password` / `token` / `pairing_token`，禁止残留本地调试 HTTP 上报（如 `127.0.0.1` ingest）；所有页面与组件的 `setTimeout`/`setInterval`/流任务及系统监听必须在 `onUnload`/`detached` 清理；服务层必须显式校验业务响应 `code === 0`，禁止吞错假成功。
- **交付前更新 `dist/`**：微信开发者工具实际加载的是 `dist/` 目录；修改 `miniprogram/` 后，在交付或需要微信端验证前执行 `npm run build`。
- **类型检查与测试范围**：禁止仅用文件存在/正则匹配充当测试；日常与交付按技能 `mojing-verify-and-debug` 执行 `npm run typecheck`、`npm run test:realtime`（`node --test tests/*.test.cjs`），修改代码后确认 `npm run build` 成功再提示用户在微信开发者工具重新编译确认。
