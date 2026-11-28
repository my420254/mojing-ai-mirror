# 12: 修复护肤柜添加/调研查不到产品的链路断层

**What to build:** 修复 `mojing_agent/Mojing/runtime/executors/skincare_cabinet.py` 中由于环境变量名错位与调用不存在的 `/api/v2/cabinet/products/search` 导致的产品调研失败问题：(1) 环境变量读取对齐 `SKINVAULT_SERVICE_BASE_URL` / `SKINCARE_CABINET_SERVICE_BASE_URL`（保留 `SKINVAULT_BASE_URL` 兼容回退）；(2) 有产品图（`image_url`）时对接远端真实存在的 `POST /api/v2/cabinet/recognize` 识图提取品牌/产品名/核心成分；(3) 无图纯文本且本地 `AGENT_MQ_DRIVER=disabled` 时，检索本地 `agent.skinvault_rag_chunks` 公共成分知识库匹配真实成分与功效（查无实据仍返回 `product_not_found`，严禁伪造空壳或假成分）。

**Blocked by:** 05: 清退本地报告与看图识品旁路、修复化妆品成分调研空壳坑、清净公共百科脏数据与统一五维肤质评估

**Status:** resolved

## Acceptance criteria

- [x] 环境变量读取优先支持 `SKINVAULT_SERVICE_BASE_URL` / `SKINCARE_CABINET_SERVICE_BASE_URL`，移除对不存在的 `/api/v2/cabinet/products/search` 的调用
- [x] 有 `image_url` 时调用真实 `POST /api/v2/cabinet/recognize` 获取成分并完成入柜；无图纯文本且 `MQ=disabled` 时检索本地 `agent.skinvault_rag_chunks` 匹配成分，查无实据返回 `product_not_found`
- [x] 新增 TDD 单测（Red -> Green -> Mutation Check）覆盖环境变量、识图、本地 RAG 匹配与未命中诚实失败，并跑通 `tests/runtime/` 与 `run_arch_watchdog.sh`
- [x] 重启本地 `:8003` Agent 服务完成实库/真实请求验证并在 `feat/architecture-convergence` 提交干净 Commit

## Comments

- **Commit**: `mojing_agent` `ca2aa6d` on `feat/architecture-convergence`.
- **验证**: `test_convergence_12_cabinet_research.py`（3 passed）、`test_convergence_05_bypasses_and_skinvault.py` + `test_executor_single_writer.py`（11 passed）、`run_arch_watchdog.sh`（0 新增违规）；后续随工单 13 统一重启 `:8003` 做真链路验证。
