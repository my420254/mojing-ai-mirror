# 魔镜 AI（Mojing AI Mirror）

面向日常科学护肤与智能硬件魔镜场景的 **全栈 AI 护肤顾问平台**。  
打通 **微信小程序 + Go 业务网关 + Python AI Agent + PostgreSQL/pgvector + Redis** 全链路：用户既可以在微信小程序里拍照测肤、记录肌肤日记、管理个人护肤柜、追踪深度护肤报告任务，也可以通过桌面硬件魔镜进行语音交互，并在手机端随时回看按时间段智能切分的硬件对话记录。

---

## 小程序界面展示

<table>
  <tr>
    <td align="center" width="33%">
      <img src="./docs/assets/onboarding-guide.jpg" alt="新手引导与拍照测肤" width="260" /><br />
      <sub><b>新手引导与准备进度</b><br />直观展示拍照测肤与护肤品入柜进度，底部支持随时发起文字或语音对话</sub>
    </td>
    <td align="center" width="33%">
      <img src="./docs/assets/chat-skin-analysis.jpg" alt="拍照测肤与即时对话" width="260" /><br />
      <sub><b>拍照测肤与多轮护肤对话</b><br />上传正脸照后后台异步分析肤况，结合个人档案与天气输出护理建议</sub>
    </td>
    <td align="center" width="33%">
      <img src="./docs/assets/deep-report-card.jpg" alt="深度护肤报告任务卡片" width="260" /><br />
      <sub><b>异步长任务卡片（深度报告）</b><br />实时展示执行阶段与进度条，支持任务取消、失败重试与报告详情查看</sub>
    </td>
  </tr>
</table>

---

## 小程序核心功能矩阵

| 功能模块 | 用户能做什么 | 关键技术实现 |
| :--- | :--- | :--- |
| **AI 护肤对话顾问** | 结合用户肤质、过敏史、近期肌肤日记与所在城市实时天气，给出早晚护肤搭配与成分建议；孕期/哺乳期禁忌或高风险操作自动拦截提醒 | 三层路由（`CHAT` / `STANDARD` / `HARD`）+ 实时天气/定位隐私占位符注入 + 个人记忆 RAG 检索 |
| **拍照测肤与肌肤日记** | 在对话中直接上传正脸照完成多维度肤况检测，按天沉淀肌肤日记与变化趋势 | Go 统一签名直传对象存储 + 后台异步任务调度 + 结构化卡片回写 |
| **深度护肤报告** | 针对屏障修护、抗老维稳、季节换季等复杂诉求生成长文深度报告，支持在对话卡片内实时看阶段进度 | 异步任务状态机（`queued` / `active` / `completed`）+ 实时推送 + 历史报告归档 |
| **个人护肤柜与安全确认** | 拍照识别或输入产品名调研成分并入柜，自动标注核心功效与潜在刺激成分；删除或批量修改等敏感操作前弹出确认卡片 | 成分卡片渲染 + **HITL（人在回路）强确认机制**，未点确认绝不落库执行 |
| **硬件魔镜联动** | 小程序扫码配网、设备绑定/解绑；手机端按 `2 小时` 空闲窗口分段查看硬件魔镜的语音/图文历史 | Go 跨 Schema 窗口函数分段引擎 + Keyset 游标分页，保证手机与硬件记忆同源 |

---

## 仓库结构（Monorepo 单仓）

本项目采用单仓统一管理小程序前端、Go 业务网关与 Python AI Agent 服务，确保跨端协议与数据库迁移一次提交对齐：

```text
mojing/
├── MagicMirrorFrontEndV2/   # 微信小程序前端（TypeScript + Tailwind CSS + 实时推送）
├── mojing-backend/         # Go 业务网关与后台任务（Gin + PostgreSQL + Redis + Prometheus）
├── mojing_agent/           # Python AI Agent 服务（FastAPI + RAG + 长短时记忆 + 评测闭环）
├── docs/                   # 架构说明与界面截图资源
└── .github/workflows/      # 全中文自动化 CI/CD 门禁与线上回归评测流水线
```

---

## 工程架构与关键设计

### 1. 数据边界与 Single-Writer 约束
- **PostgreSQL + pgvector 作为唯一事实源**：`backend.*`（用户、设备绑定、任务、媒体资产）由 Go 网关负责写入；`agent.*`（会话、消息、长期记忆、文档、向量块、Token 账本）由 Python Agent 写入，禁止跨界直写，并通过静态架构守卫脚本（`run_arch_watchdog.sh`）在 CI 中自动拦截越界写入。
- **硬件对话只读聚合**：Go 网关使用 PostgreSQL 多级 CTE 与窗口函数按 `(device_id, binding_id)` 分区并按 `2 小时` 间隔自动切分硬件对话段落与轮次，避免在业务层做全表扫描。

### 2. Redis 缓存与分布式限流体系
| 组件 | 使用的 Redis 数据结构 | 工程用途与保护机制 |
| :--- | :--- | :--- |
| **Go 网关限流器**（`internal/ratelimit`） | **ZSet（有序集合）+ Lua 脚本** | 在 Redis 单线程 Lua 沙箱内原子完成 `ZREMRANGEBYSCORE` → `ZCARD` → `ZADD` → `PEXPIRE`，实现**精确滑动时间窗口限流**（使用 `nowMs:atomicSeq` 防止高并发同毫秒漏记）；Redis 异常时执行 **Fail-Open** 放行并打点 |
| **Go 认证防爆破**（`internal/ratelimit`） | **String + Lua 脚本** | `INCR` + 首次写入 `PEXPIRE` 原子固定窗口计数，防止进程崩溃产生永不过期死键 |
| **Go / Agent 热数据缓存**（`internal/cache`、`Mojing/services`） | **String（`GET`/`MGET`/`SET EX`）** | 缓存实时天气与 7 天预报（带 `:stale` 兜底键）、城市 `loc_id`、坐标反查结果、个人护肤柜列表与用户记忆；配合 **Singleflight 单飞合并 + 60s 空值哨兵** 防止缓存击穿与雪崩 |

---

## 质量保障、指标与自动化门禁

仓库在 `.github/workflows/` 中内置了两条自动触发的 GitHub Actions 流水线：

1. **单仓快速 CI 门禁**（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）
   - **AI Agent 端**：执行 `compileall` 语法校验、架构越界守卫（`run_arch_watchdog.sh`）、回归集防篡改/只增不减校验、`pytest` 全量单测（连接真实 PostgreSQL 16 + pgvector 与 Redis 7 服务容器）以及 Docker 镜像构建校验。
   - **Go 后端端**：初始化 Agent 与 Backend PostgreSQL 基线迁移（`mojing-migrate up`），执行 `go vet ./...`、带竞争检测的 `go test -race -count=1 -p 1 ./...`（包含基于真实数据库的 HTTP 契约黄金快照回放）以及 Docker 镜像构建校验。
   - **小程序端**：执行 `npm run typecheck`、实时链路单测（`npm run test:realtime`）与 `npm run build` 打包校验。
2. **Agent 线上回归评测与发布门禁**（[`.github/workflows/eval-gate.yml`](.github/workflows/eval-gate.yml)）
   - 基于沉淀的黄金回归集运行 `run_convergence_eval.py`，执行自动裁判一致性校准（`calibrate_judge.py --min-kappa 0.80`，要求 **Cohen's Kappa ≥ 0.80**），并由 `release_gate.py` 校验核心质量、安全与延迟门禁后才允许放行。
3. **可观测性指标（Prometheus + Langfuse）**
   - Go 网关暴露限流决策计数指标 `mojing_ratelimit_requests_total`（按 `policy` 与 `decision` 分维度统计 `allowed/blocked/bypass/error`）。
   - Agent 侧记录 Turn 首字延迟（TTFT）、工具调用耗时、Token 账本消耗与 Langfuse 链路追踪。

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
