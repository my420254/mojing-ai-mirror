# 魔镜工程开发工作流（第一性原理精简版）

> 唯一事实源原则：AI 改代码只需看 **2 层活文档**（全局 [GEMINI.md](/home/yang/GEMINI.md) + 对应子仓 `.agents/rules/*.md`），需要时再按需读具体源码或单份现状文档，不强迫每轮通读历史设计文档。

## 一、核心活文档索引（仅维护这 5 处）

| 层级 | 文件 | 职责 |
|---|---|---|
| **全局红线** | [GEMINI.md](/home/yang/GEMINI.md) | 跨仓库不可违背的行为与防偷懒底线 |
| **子仓编码规则** | [python-fastapi.md](./mojing_agent/.agents/rules/python-fastapi.md) / [go-backend.md](./mojing-backend/.agents/rules/go-backend.md) / [miniprogram.md](./MagicMirrorFrontEndV2/.agents/rules/miniprogram.md) | 改代码必守的语言与架构边界 |
| **运行与业务边界** | [mojing_agent/README.md](./mojing_agent/README.md) / [GLOSSARY.md](./mojing_agent/GLOSSARY.md) | 端口、启停、目录结构与护肤业务边界 |
| **架构现状与决策** | [AGENT_ARCHITECTURE.md](./mojing_agent/docs/AGENT_ARCHITECTURE.md) / [docs/adr/](./mojing_agent/docs/adr/) | 当前真实已落地链路与关键 ADR |
| **评测与 CI 门禁** | [EVAL_AND_PRODUCTION_ACCEPTANCE.md](./mojing_agent/docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md) | 评测金字塔、线上飞轮与 GitHub Actions 门禁 |

## 二、模型分工、按需调用 Skill 与本地/CI 边界（防 Token 空转）

- **Carbon / Hydrogen 分工**：开放式架构体检、跨模块边界取舍、编写 `.scratch/<slug>/spec.md` 与拆单用 **Carbon**；工单边界与验收命令锁定后，切 **Hydrogen** 执行 `/goal` 完成 TDD 编码与真链路验收（中途小切片不重复拉起双盲子代理审查，仅在全部工单绿灯收尾时做一次 `git diff` 终审）。
- **设计/拆单**：按需启用 `grilling`（对齐决策边界）、`domain-modeling`（术语与 ADR）、`codebase-design`（深模块接口），在 `/home/yang/mojing/.scratch/<slug>/` 产出 `spec.md` 与独立 `issues/*.md`；涉及数据库必读 `supabase-postgres-best-practices`，查第三方库 API 用 `context7-mcp`。
- **排障**：`mojing-verify-and-debug`（按 `trace_id` 查日志与本地服务）→ `diagnosing-bugs`（先构造复现信号再查根因，禁止加特例硬补丁）→ `variant-analysis`（扫同类变体）。
- **实现/测试/审查**：按 `tdd`（先红后绿）+ `boundary-and-stress-testing` / `property-based-testing`（真实边界、故障注入与变异反证，拒绝纯 Mock 假绿）落地；涉及鉴权、租户隔离、HITL、出域脱敏时跑 `security-audit`；收尾按需跑 `code-review`。
- **本地开发 vs CI/CD 自动门禁分工**：
  - **本地开发只跑增量**：日常改函数/单模块时，本地只跑受影响测试文件 +（若改了运行中服务/路由/DB）本地真实请求与日志验尸，免去每次手敲全量套件与哈希校验；
  - **全量防退化交给 CI**：`arch_watchdog`、全量单元测试、`docker build`、黄金集只读与回归集 Append-Only 校验统一由三端 `.github/workflows/ci.yml` 自动拦截；发布与主干合并前由 `eval-gate.yml` 自动执行 `release_gate.py`。

## 三、开发第一性纪律

1. **减法与无状态优先**：优先删死代码、复用 `langchain_core` 与标准库；业务进程保持水平无状态（跨轮状态/动态实验开关走 PG/Redis，禁止依赖单进程全局变量支撑多实例逻辑）。
2. **禁止硬补丁**：不把特定城市、测试坐标或评测原句写进业务代码和 Prompt；外部依赖失败必须显式暴露，禁止伪造成功或默认值。
3. **端到端验证高于浅 Mock**：改了正在跑的服务/路由/工具，必须在单测之外对真实本地进程与真实 PG/Redis 做端到端验证，并诚实报告已测与未测项。
