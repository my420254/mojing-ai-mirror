# Ticket 07: 打通商品鉴定全链路（修复 Base64 丢图与自拍串图，有图/纯文字统一走权威 SkinVault 引擎与 PG 单一事实源）

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、背景与根因（已现场实测定位）

外部权威商品鉴定服务 `SkinVault`（`https://skinvault-test.onrunlab.com`，`GET /api/health` 在线，内置 `PaddleOCR + Bocha/Exa 联网检索 + Kimi K2.6`）核心鉴品接口为 `POST /api/v2/cabinet/recognize`（multipart 表单：`recognitionMode="agent"`, `user_id`, `image`）。但现有 Agent 存在 4 处致命断裂导致“商品鉴定不出来”：

1. **`data:image/*;base64` 商品图被静默丢弃**：`Mojing/runtime/executors/skincare_cabinet.py` 第 37 行写死 `if not clean_img.startswith(("http://", "https://")): return None`，导致客户端上传的 `data:image/jpeg;base64,...` 商品图直接跳过 `SkinVault`。
2. **无商品图时盲取历史「人脸测肤自拍」冒充商品图**：`Mojing/tools/skincare_cabinet.py` (`ResearchSkincareProductTool.prepare_task` 第 347 行) 在本轮无 `media` 时直接调用 `self._image_repo.get_latest(eff_tenant)`（跨会话且不过滤 `latest_analysis_status`），把用户之前做测肤的人脸自拍照发给 `SkinVault`，返回 `{"ok":true,"data":{"recognitionStatus":"unrecognized"}}`。
3. **未拦截 `unrecognized` 且纯文字报商品名无联网鉴品入口**：`executors/skincare_cabinet.py` 未判断 `recognitionStatus == "unrecognized"`；且当本地 `AGENT_MQ_DRIVER=disabled`、用户纯文字报出「品牌 + 产品名」（或第 1 轮发图、第 2 轮文字确认）时，兜底查本地 `agent.personal_rag_chunks` (`tenant_key='__skinvault__'`)，而该表在库中为 **0 条商品记录**，导致纯文字商品鉴定 100% 报错 `product_not_found`。
4. **本地落库丢字段、远端残留临时草稿、且未触发完成唤醒卡片**：HTTP 直连分支落库时未提取 `SkinVault` 返回的 `commercial_image` 与 `specifications`，未清理 `SkinVault` 远端临时创建的草稿行（`DELETE /api/cabinet/products/{remote_id}`），也未调用 `SkincareCabinetCompletionCoordinator` 触发 Obligation 履约与完成卡片通知。

## 二、具体改造清单

1. **精准限定商品图片选取，彻底杜绝拿人脸自拍照充数**（`Mojing/storage/image_repo.py` + `Mojing/tools/skincare_cabinet.py`）：
   - 在 `ImageRepository` 新增只读查询方法 `get_latest_unconsumed_for_session(self, tenant_key: str, session_key: str, *, max_age_minutes: int = 15) -> str | None`：使用 `self._db.acquire_readonly(tenant_key=tenant_key)` 查询 `agent.agent_media_assets` 中满足 `user_id = $1 AND session_id = $2 AND media_type = 'image' AND latest_analysis_status = 'uploaded' AND deleted = false AND created_at >= NOW() - ($3 || ' minutes')::interval ORDER BY created_at DESC LIMIT 1` 的 `media_url`（即仅取**当前会话最近 15 分钟内刚上传、且从未被 `analyze_image` 标记为 `running`/`wait_external`/`succeeded`/`failed` 测肤照**的图片！）。
   - 在 `Mojing/tools/skincare_cabinet.py` 的 `ResearchSkincareProductTool.prepare_task`（及合并壳 `MutateSkincareCabinetTool` 对应路径）中：
     - 优先使用本轮 `eff_media[-1]`；
     - 若本轮无 `eff_media`，仅调用 `get_latest_unconsumed_for_session(eff_tenant, eff_session, max_age_minutes=15)`；**严禁再调用全租户无过滤的 `get_latest(eff_tenant)`**！若无未消费商品图则 `image_url = ""`，交由纯文字鉴品分支处理。

2. **打通 `base64` / `https` 实拍图 + 纯文字商品名 CJK 标准名牌卡统一鉴品**（`Mojing/runtime/executors/skincare_cabinet.py`）：
   - 支持获取图片字节流的两种合法来源：
     - 若 `clean_img.startswith("data:image/")` 且含 `;base64,`：直接用标准库 `base64.b64decode` 解码出二进制字节与真实 MIME（`image/jpeg` / `image/png` / `image/webp`）；
     - 若 `clean_img.startswith(("http://", "https://"))`：按既有 `needs_fresh_download_url` + `fresh_download_url` 预签名下载字节流。
   - 新增纯文字商品名标准名牌渲染函数 `_render_product_query_card_jpeg(brand: str, product_name: str, category: str = "", spec: str = "") -> bytes`：
     - 使用已安装的 `PIL` (`Image`, `ImageDraw`, `ImageFont`) 在内存中生成 `640x480` 白底黑字清晰产品信息卡 JPEG（按序探测系统已装中文字体 `/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc`、`/usr/share/fonts/opentype/unifont/unifont_jp.otf`、`/usr/share/fonts/opentype/unifont/unifont.otf`，严禁在有中文时退回无中文字符集的 `load_default()` 导致乱码方框；若系统无任何可用中文字体则显式抛错绝不静默产出空白框）。
     - 当 `image_url` 为空（用户纯文字报出 `brand + product_name`），或实拍图无法识别但 `brand + product_name` 明确非空时，渲染该标准名牌图调用同一权威接口 `POST {base_url}/api/v2/cabinet/recognize`（`timeout=httpx.Timeout(180.0, connect=10.0)`，`trust_env=False`，对齐 Go 网关 180s 超时）。
   - **严格校验 `SkinVault` 返回载荷**：
     - 解包 `inner = data.get("data") or data.get("product") or data`；
     - 若 `str(inner.get("recognitionStatus") or "").lower() == "unrecognized"`，明确视为未识别（返回 `None`，绝不当作合法空成分字典吞掉错误）！
     - 若远端生成了临时产品记录 `remote_id = str(inner.get("id") or "").strip()`，在提取完字段后最佳努力调用 `DELETE {base_url}/api/cabinet/products/{remote_id}`（`params={"user_id": user_id}`，失败仅打 debug 日志不阻断主流程），防止远端库堆积游离草稿，确保本地 PG `backend.skincare_cabinet_products` 为唯一事实源。
   - **完整字段落库与完成态统一唤醒**：
     - 将 `SkinVault` 返回的 `commercial_image`（或 `commercialImg`）、`specifications`（或 `spec`）、`category`、`core_efficacy`（或 `efficacy_tags`）、`core_ingredients`、`risk_ingredients` 完整传入 `skincare_cabinet_service.save_researched_product(...)`；
     - 在 `make_cabinet_product_research_executor`（及 `Mojing/api/composition/background.py` 装配处）注入 `completion_coordinator: SkincareCabinetCompletionCoordinator | None = None`（或复用 `SkincareCabinetCompletionCoordinator.handle_completed`），使 HTTP/本地直连模式在成功写入本地 PG 后，与 Kafka 模式 100% 一致地触发 `DEPENDENCY_CABINET_PRODUCT_RESEARCH_SUCCEEDED` 承诺履约及用户会话卡片唤醒！
   - 将 `requirements.txt` 显式补齐 `Pillow>=10.0.0`（环境 `.venv` 已安装，不触发联网新装包）。

## 三、红绿 TDD 与验收标准

1. 更新 `tests/runtime/test_convergence_12_cabinet_research.py`（先写红灯测试再改实现）：
   - 用例 1（防自拍串图）：当 `agent_media_assets` 最新一条为 `latest_analysis_status='succeeded'`（已测肤人脸照）且本轮无 `media` 时，`ResearchSkincareProductTool.prepare_task` 产出的 `imageUrl` 必须为 `""`，绝不把人脸照传给 `SkinVault`；当同 `session_key` 存在 5 分钟内 `status='uploaded'` 未消费图片时则正确拾取。
   - 用例 2（Base64 商品图解码上传）：传入合法 `data:image/jpeg;base64,...` 时，`_recognize_skinvault_image` 正确解码字节并发起 `POST /api/v2/cabinet/recognize`，完整保存 `commercial_image`、`specifications`、`core_ingredients` 并清理远端临时 `id`。
   - 用例 3（纯文字商品名鉴品 & `unrecognized` 拒绝空壳）：当 `imageUrl=""` 且传入中文 `brand="理肤泉"`、`product_name="新B5多效修复霜"` 时，自动渲染非空 CJK JPEG 名牌发往 `/api/v2/cabinet/recognize`；若上游返回 `{"ok": true, "data": {"recognitionStatus": "unrecognized"}}` 且本地无有效成分，则明确返回 `TaskExecutionResult.failed("product_not_found", ...)`，绝不写入空壳记录。
   - 用例 4（完成态一致性）：调研落库成功后自动触发 Obligation 派发与完成唤醒。
2. 运行 `.venv/bin/python -m pytest tests/runtime/test_convergence_12_cabinet_research.py tests/runtime/test_deep_report_and_cabinet_hitl.py -q` 全绿，更新本工单顶部 `Status: resolved`。
