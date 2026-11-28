# 05: 清退本地报告与看图识品旁路、修复化妆品成分调研空壳坑、清净公共百科脏数据与统一五维肤质评估

**What to build:** 彻底清退违背第一性原理的两条本地模型凑数旁路并修补化妆品入柜真坑：(1) 废除深度报告重新生成接口调用的本地 5 步大模型同步编造管道，保留每日上限 2 次与有效测肤自拍前置硬门禁，改为投入事务发件箱异步委托外部深度报告**外部领域生成引擎**生成并返回已受理任务单号；(2) 移除业务总管在护肤品拍照识别时优先截胡调用护肤大脑本地看图猜品的分支，100% 切回外部产品识别引擎（保留独立条码查询）；(3) 清除公共成分药理知识库中误混入的 8 条测试用户私人历史脏数据，修复聊天文字报品名入柜在回退路径下写入空成分数组却谎称整理完成的缺陷（真实对接外部产品识别引擎回填核心成分与风险成分，查无此品则诚实告知）；(4) 全端统一锁定**五维肤质评估**名称为「匀净度、水油平衡、纹理细腻度、紧致抗老度、屏障健康度」。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集, 04: 消除任务卡片双写竞态、单点表写主权收口（Single-Writer）与 Python 缓存防击穿合并锁

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-ENG-01` 通过**：深度报告生成与重新生成均 100% 委托外部深度报告引擎异步执行（本地 5 步生成管道不再被任何路由调用）；当日第 3 次重生成或无测肤照请求在调外部服务前即被硬门禁拦截且消耗 `0 Token`（若需同步更新业务总管本地单测对重生成异步返回状态的断言，须先单列差异经人工确认，且严禁改动契约回放夹具）
- [x] **黄金用例 `G-ENG-02` & `G-ENG-03` 通过**：拍照识品实测直连外部产品识别引擎；数据库中公共药理表的 `user_skin_history` 脏数据行数为 `0`；文字录入真实长尾护肤品在调研完成后入柜记录必含非空核心成分，录入虚构不存在品名诚实返回未找到且绝不写入空成分壳子记录
- [x] **黄金用例 `G-ENG-04` 通过**：测肤归档、深度报告概览、肌肤日记与**小程序端**五边形雷达图展示的维度名称 100% 统一为上述 5 个标准名称
- [x] 严格执行 TDD 红绿循环、真库真外部接口联调核验与变异反证，通过双盲 `code-review`

## Comments

- **Commits**: `mojing_agent` `8403806`, `mojing-backend` `5f82218`, `MagicMirrorFrontEndV2` `e9ac03d`.
- **旁路清退与外部引擎直连**: Go `deepreport/handler.go` 重生成改为前置检验每日 2 次上限与有效测肤自拍后直连外部 `POST /api/deep-report/generate` 并返回 `status: "queued"`；Go `skincarecabinet/handler.go` 移除 `agentRecognize` 截胡分支，100% 直连外部 `POST /api/v2/cabinet/recognize`；Python `/internal/deep-report/regenerate` 与 `/internal/cabinet/recognize` 均返回 `410 Gone`。
- **SkinVault 脏数据清理与防空壳**: PostgreSQL `agent.skinvault_rag_chunks` 已清理 `DELETE 8`（`remaining_user_skin_history=0`），`search_skincare_knowledge.py` 与 `external_sources_server.py` 移除 `user_skin_history` 枚举；`Mojing/runtime/executors/skincare_cabinet.py` 补齐外部 SkinVault 查询，未查到或 `core_ingredients` 为空时返回 `product_not_found` 失败而绝不写空壳记录。
- **五维统一与验证**: 小程序 `growth-tracking/index.js` 与 `local-private-mock.ts` 统一为 `匀净度、水油平衡、纹理细腻度、紧致抗老度、屏障健康度`；Go `scripts/check.sh` + `deepreport`/`skincarecabinet` `-race`、Python `17 passed` + 变异反证、`run_arch_watchdog.sh`（0 新增违规）、小程序 `typecheck + test:realtime + build` 全部通过。
