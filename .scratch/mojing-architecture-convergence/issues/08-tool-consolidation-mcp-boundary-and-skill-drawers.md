# 08: 本地工具合并砍半、外联专用 MCP 去套娃与 Skill 按需解锁专属工具

**What to build:** 对护肤大脑工具箱做彻底正交瘦身与按需披露治理：(1) 合并碎片与删除重复：将 3 个定时提醒工具合并为单一 `manage_reminder`（增删严守确认门禁）、删除护肤柜专用重复查状态工具统一归口至单一 `check_runtime_status`、将护肤柜 6 个碎工具收敛为只读查询 `list_skincare_cabinet` 与受控变更 `mutate_skincare_cabinet`（删除与替换严格走服务端 `0-Token` 原子确认卡门禁，确认标识对模型物理隐藏）；(2) 理顺 MCP 边界：仅保留「外部天气与公共药理检索」及「跨服务硬件控制桥」两套外联 MCP，消除同进程多余包装套娃；个人私有数据、配额与确认锁工具保持进程内强类型直调；(3) 落地「常驻极简 + `Skill` 抽屉按需解锁」：普通闲聊默认仅向模型暴露 `≤ 6` 个精简常驻基础工具，重任务发起与护肤柜变更工具须先通过 `load_skill` 加载对应场景剧本后才动态挂载到当前会话工具表。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集, 07: ReAct 真并行 7 步体面收尾护栏、复用 trim_messages、分级诚实重试、外部熔断与镜前防串台

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-TOOL-01` 通过**：普通闲聊回合发往大模型的工具清单 `≤ 6` 个，常驻工具 Schema Token 开销较改前基线下降 `≥ 45%`（`≤ 2,500 tokens`）；加载对应场景 `Skill` 后专属工具当轮准确解锁可用
- [x] **黄金用例 `G-HITL-01` & `G-HITL-02` 通过**：护肤柜删除/替换在未获用户确认前数据库记录零修改并生成待确认挂单，点击确认卡后走服务端原子裁决（`0 Token`、`≤ 200ms`）完成变更并淘汰缓存；用户泛求推荐时不推具体品牌 SKU，询问自用单品时正常分析适配度
- [x] 外联天气/公共成分与硬件控制 MCP 去除同进程多余套娃层，响应正常且失败严格返回 `ok=False`
- [x] 严格执行 Agent TDD 红绿循环、变异反证与全量场景回归，通过双盲 `code-review`

## Comments

- **Commit**: `mojing_agent` `b1acc65` on `feat/architecture-convergence`.
- **工具合并与 MCP 去套娃**: 3 个 cron 工具合并为 `ManageReminderTool`（`manage_reminder`，`should_defer=True`）；`check_runtime_status` 兼容 `skincare_cabinet` 目标并移除重复 `LookupSkincareCabinetProductStatusTool`；6 个护肤柜工具收敛为常驻只读 `ListSkincareCabinetTool`（`list_skincare_cabinet`）与延迟解锁 `MutateSkincareCabinetTool`（`mutate_skincare_cabinet`，保留删除/替换服务端 `0-Token` 原子确认卡门禁）；`composition/infrastructure.py` 移除未配置外联 URL 时的同进程 `ExternalMCPHub(server=...)` 套娃包装。
- **Skill 抽屉按需解锁**: `Mojing/tools/builtin/skill.py` 定义 `SKILL_UNLOCK_TOOLS` 并在 `LoadSkillTool.execute()` 中解锁对应专属工具；`MojingSessionLoop` 按迭代读取 `ToolRegistry.visible_tool_names()` 并精简常驻 6 工具 Schema（`<= 2500 tokens`）。
- **验证**: `tests/runtime/test_convergence_08_tool_consolidation_and_skills.py`（4 passed）+ 变异反证（改 `should_defer=False` 命中失败）+ `run_arch_watchdog.sh`（0 新增违规）全部通过。
