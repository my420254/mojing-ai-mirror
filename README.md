# 魔镜 AI（Mojing AI Mirror）

一款面向日常护肤与智能硬件场景的 **AI 护肤顾问平台**：用户可以通过微信小程序或硬件魔镜拍照测肤、记录肌肤日记、管理自己的护肤品化妆柜、生成深度护肤分析报告，并在对话中获得结合个人肤质与实时天气的个性化建议。

---

## 界面与功能展示

<table>
  <tr>
    <td align="center" width="33%">
      <img src="./docs/assets/onboarding-guide.jpg" alt="新手引导与拍照测肤" width="260" /><br />
      <sub><b>引导准备与快速上手</b>：清晰展示检测与入柜进度，随时在下方直接对话</sub>
    </td>
    <td align="center" width="33%">
      <img src="./docs/assets/chat-skin-analysis.jpg" alt="拍照测肤与对话分析" width="260" /><br />
      <sub><b>拍照测肤与即时对话</b>：上传正脸照后后台异步分析，自动同步肤况与护理建议</sub>
    </td>
    <td align="center" width="33%">
      <img src="./docs/assets/deep-report-card.jpg" alt="深度护肤报告任务卡片" width="260" /><br />
      <sub><b>深度护肤报告</b>：支持耗时任务卡片进度追踪、取消与结果查看</sub>
    </td>
  </tr>
</table>

### 核心功能一览

- **AI 护肤对话顾问**：结合用户的肤质档案、过敏禁忌、近期肌肤变化与当前所在城市天气，给出接地气、可落地的护肤搭配建议；遇到孕期/哺乳期禁忌或高风险操作会自动拦截提醒。
- **拍照测肤与肌肤日记**：在聊天里直接拍正脸照即可完成多维度肤况检测，并按天沉淀肌肤日记与趋势对比，方便长期追踪皮肤状态变化。
- **深度护肤报告**：针对复杂的皮肤问题（如屏障修护、抗老维稳、季节换季方案），在后台生成结构化的深度分析报告，支持小程序内实时查看进度与历史报告。
- **个人护肤柜管理**：拍照识别或输入产品名即可调研成分并录入护肤柜，自动标记潜在刺激成分与功效标签；涉及删除、替换产品等敏感操作前会弹出确认卡片，由用户确认后才执行。
- **硬件魔镜联动**：支持小程序扫码配网、设备绑定与硬件端语音/对话历史同步，让桌面魔镜与手机小程序共享同一套个人护肤记忆。

---

## 仓库结构（Monorepo 单仓）

本项目采用单仓统一管理前端、网关后端与 AI Agent 服务，方便跨端联调和一次提交完成全链路更新：

```text
mojing/
├── MagicMirrorFrontEndV2/   # 微信小程序前端（TypeScript + Tailwind CSS + 实时推送）
├── mojing-backend/         # Go 业务网关与后台服务（Gin + PostgreSQL + Redis + Kafka）
├── mojing_agent/           # Python AI Agent 服务（FastAPI + LangChain Core + RAG + 评测闭环）
├── docs/                   # 架构说明与界面截图资源
└── .github/workflows/      # 自动化 CI 门禁与线上回归评测流水线
```

---

## 快速开始（本地开发）

> 开始前请将各端目录下的 `.env.example` 复制为 `.env` 并填入本地数据库、Redis 与模型密钥（`.env` 已被 `.gitignore` 忽略，请勿提交真实密钥）。

1. **启动 Go 业务网关与后台任务（默认 `:8000` / `:8011` / `:8012`）**
   ```bash
   cd mojing-backend
   bash scripts/dev_stack.sh up
   ```

2. **启动 Python AI Agent 服务（默认 `:8003`）**
   ```bash
   cd mojing_agent
   ./script/start_local_agent.sh 8003
   ```

3. **构建微信小程序产物**
   ```bash
   cd MagicMirrorFrontEndV2
   npm install
   npm run build
   ```
   构建完成后，用微信开发者工具打开 `MagicMirrorFrontEndV2/` 目录即可预览调试。

---

## 质量保障与自动化流水线

为了防止“改好一个问题却弄坏另一个场景”，仓库内置了完整的自动化校验：

- **本地提交前 / PR 快门禁**（`.github/workflows/ci.yml`）：自动按改动目录分别执行 Python 单测与代码规范检查、Go 并发竞态测试、小程序类型检查与打包构建，并校验容器镜像可正常构建。
- **线上 Bad Case 回归与发布门禁**（`.github/workflows/eval-gate.yml`）：基于真实线上问题沉淀的只增不减回归集与二元裁判校准集，在合入主干或发版前自动拦截回归退化。
