# 06: 零打扰静默识城（砍掉非天气定位弹窗 + 公网 IP 识城兜底）与清除位置记忆污染

**What to build:** 根治**小程序端**乱弹地理位置授权框与旧城市记忆污染两大体验痛点：移除普通非天气聊天发送前自动调用微信系统定位的逻辑；仅当用户明确询问天气且系统权限设置确认此前已授予过定位权限时，才静默读取定位并做本地缓存（从未授权时绝不主动弹窗讨要）；服务端补齐基于当次请求公网 IP 的城市级静默解析兜底（无法识别的代理/内网 IP 且无授权坐标时，问及当地天气由管家温和反问城市，严禁瞎猜默认城市）；彻底禁止任何记忆抽取器、显式记忆工具或后台整理将**天气城市信息**或经纬度写入长期/短期记忆与用户画像，并清理历史记忆中的残留城市字段与旧屏蔽补丁。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-LOC-01` 通过**：未授予定位权限下在**小程序端**发送日常护肤咨询，微信定位接口调用次数为 `0`（零弹窗打扰），首字延迟 `TTFT ≤ 1.5s`
- [x] **黄金用例 `G-LOC-02` 通过**：携带可解析城市公网 IP 或已授权定位缓存询问“今天紫外线强吗涂什么防晒”，管家准确结合对应城市天气给出成分与防护方向建议（不主动推销未提及品牌 SKU）；对话及后台整理结束后核查数据库，记忆表与画像文档中城市/经纬度记录数严格为 `0`，且话术绝不谎称“已永久记住所在城市”
- [x] **黄金用例 `G-LOC-03` 通过**：无授权定位且内网/特殊代理 IP 无法识城时询问“今天这边多少度”，不调用天气工具瞎猜默认城市，直接温和询问用户所在城市
- [x] 跑通前端协议单测、后端与智能体全量回归测试及变异反证，通过双盲 `code-review`

## Comments

- **Commits**: `mojing_agent` `9d77193`, `mojing-backend` `1f98f1e`, `MagicMirrorFrontEndV2` `7c4f3c3`.
- **零弹窗定位**: 小程序 `miniprogram/api/chat.ts` 移除非天气查询前的 `getAuthorizedUserLocation()` 调用，并先经 `wx.getSetting` 校验 `scope.userLocation === true` 才静默读定位；同步更新 `tests/chat-sse-stream.test.cjs` 以匹配新行为（新增 `G-LOC-01` 用例验证）。
- **静默 IP 识城与零位置记忆**: Go `internal/chat/send.go` 透传 `client_ip`；Python `Mojing/services/ip_geo.py` 与 `Mojing/api/routes/chat.py` 仅对公网 IP 静默解析城市并缓存，内网/回环 IP 返回 `None`；`MemoryKeeper.store_fact`/`append_fact` 拒绝位置/城市/经纬度写入（`location_memory_forbidden`），`providers.py` 始终过滤历史城市行，PG `agent.agent_memory_entries` 残留位置行=0。
- **验证**: Python `tests/runtime/test_convergence_06_location_and_memory.py`、`tests/memory/`、`tests/context/`（48 passed）+ 变异反证、`run_arch_watchdog.sh`（0 新增违规）、Go `internal/chat/... -race`、小程序 `typecheck + test:realtime + build` 全部通过。
