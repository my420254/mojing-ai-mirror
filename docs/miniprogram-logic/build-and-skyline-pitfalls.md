# 构建流程 & Skyline 渲染坑点备忘

> 记录 2026-04-06 调试「深度破译页面无数据」过程中踩到的两个坑，避免重复浪费时间。

---

## 坑一：改了源码，DevTools 不生效

### 现象
修改 `miniprogram/` 下的文件，在微信开发者工具里编译后看不到效果，console 日志也没有变化。

### 原因
`project.config.json` 中配置的是：
```json
"miniprogramRoot": "dist/"
```
微信开发者工具加载的是 **`dist/`** 目录，不是 `miniprogram/`。

### 正确工作流

| 场景 | 操作 |
|------|------|
| 开发调试 | 在 `ui/` 目录下运行 `npm run dev`，监听 `miniprogram/` 并自动构建到 `dist/` |
| 手动同步单个文件（应急） | `cp miniprogram/xxx dist/xxx`，然后在 DevTools 点编译 |
| 完整构建 | `npm run build` |

### 判断是否加载了新代码
在改动的 JS 文件里加一行 `console.log('NEW CODE')`，编译后看 console 有没有输出。如果没有，说明 DevTools 还在用旧的 `dist/`。

---

## 坑二：Skyline 组件首次渲染时 observer 的 setData 不生效

### 现象
`skin-decode` 组件内用 `observers: { 'signals': ... }` 监听父组件传入的 signals 数组，数据明明已经传进来，但进入「深度破译」tab 时下方信号卡片一片空白。切换一下子 tab（色素性 → 结构与纹理性）才显示数据。

### 原因
Skyline 渲染引擎（Glass Easel）会把**组件挂载帧**内所有的 setData 批量合并成一次渲染。observer 在挂载帧内触发，setData 被纳入同一批次，但渲染时用的是挂载前的初始数据（`viewSignals: []`），导致 observer 的更新被忽略。

切换子 tab 时 `handleSignalTabTap` 触发了新的 setData，才强制触发了下一帧渲染，数据才出来。

### 与 `wx:hidden` 的区别
使用 `wx:hidden` 时，组件始终挂载，API 返回后 observer 触发 setData，但 Skyline 对**隐藏节点跳过 DOM 更新**，同样导致不渲染。

### 修复方案

**`deep-report/index.wxml`**：把 `wx:hidden` 改为 `wx:if`
```xml
<!-- 改前 -->
<skin-decode wx:hidden="{{activeTab !== 'decode'}}" ... />

<!-- 改后 -->
<skin-decode wx:if="{{activeTab === 'decode'}}" ... />
```
保证组件只在 tab 激活时挂载，避免 Skyline 跳过隐藏节点更新。

**`skin-decode/index.js`**：把 observer 逻辑提取为 `_processSignals`，同时在 `attached` 生命周期里也调用一次
```javascript
lifetimes: {
  attached() {
    // attached 在首次渲染前执行，弥补 Skyline 挂载帧 observer setData 被批处理忽略的问题
    this._processSignals(this.data.signals)
  },
},
observers: {
  'signals': function(rawSignals) {
    this._processSignals(rawSignals)  // 父组件后续更新时触发
  },
},
```

> **注意**：`attached` 里 `this.data.signals` 已经是父组件传入的值（Glass Easel 在 attached 前完成属性注入）。observer 和 attached 都调用 `_processSignals` 是幂等的，不会有副作用。

### 排查 checklist
1. console 有没有 `[skin-decode] _processSignals, count: N`？没有 → 检查构建产物（坑一）
2. count 是 0？→ 父组件 `decodeSignals` 没有传到，检查 API 响应和 `_distributePageData`
3. count > 0 但 `type` 是 undefined？→ 后端合并逻辑没有把 slow model 的 `type` 字段带过来，检查 `ReportServiceImpl.mergeSignalsByCode`
4. count > 0，type 正确，但页面仍空白？→ Skyline 渲染批处理问题，用 `attached` + `wx:if` 方案

---

## 相关文件

| 文件 | 说明 |
|------|------|
| `miniprogram/pages/deep-report/index.wxml` | skin-decode 的 `wx:if` 挂载控制 |
| `miniprogram/components/biz/skin-decode/index.js` | `_processSignals` + `attached` 修复 |
| `miniprogram/services/deepreport.js` | 报告 API 调用 |
| `ruoyi-vue-pro/.../ReportServiceImpl.java` | 三路信号合并（slow + deep + agent） |
| `ruoyi-vue-pro/.../AgentFieldGeneratorService.java` | Agent 字段生成（注意不要丢失 type/name 等原始字段） |
