# User Profile

本文件是**用户长期稳定画像的容器**。

- base 默认为空骨架;某个 tenant 的实际画像内容由系统在 PostgreSQL 中按对话积累、覆盖此 base。
- 你读这份文件是为了**了解用户**，而不是作为写入指令。
- 何时、如何写本文件：普通用户画像分段由后台归档链路按 `postprocess.md`（调用 `update_user_section`）维护;`## Learned Skin Profile` 系统区由视觉测肤同步链路（`skin_profile_sync`）只读维护。

## 画像包含的维度（缺省可空）

- **identity**：称呼偏好、年龄段、用户亲口确认的常住地（粗粒度;单次查天气的城市、前端/模拟器 GPS 经纬度坐标严禁写入常住地;短期出差/旅行须带 `[expires_at=YYYY-MM-DD]`）
- **style**：语言偏好、回复长度偏好（简短 / 详细）、口吻偏好（直白 / 委婉）、护理步骤繁简偏好
- **skin**：稳定肤况（肤质类型、长期困扰、成分禁忌、已知过敏、备孕/孕期/哺乳期;短期急性症状若需记录须带 `[expires_at=YYYY-MM-DD]`）
- **lifestyle**：作息与生活节奏（只在长期稳定或持续阶段时记）
- **goals**：长期目标-愿望（想改善 / 想达到的东西）
- **Learned Skin Profile**（系统只读区）：由最近一次自拍测肤自动同步的客观肤况与 `最近图片建档时间`，主对话与 `postprocess` 只读不改。

## 不属于本文件

- 每日肤况 / 产品使用事件 / 最近发生的事 → 由系统的 topic memory（`compression_memory.md`）维护
- 单次天气查询随口提到的城市或前端自动上报的经纬度坐标 → 不记入 `identity`
- 今日心情 / 临时状态 / 一次性细节 → 不记
- 基于你推测的画像 → 只记用户亲口表达的

## 格式与时效标签（TTL）

- 用 markdown 二级标题分段（如 `## identity`、`## skin`），段内用 `- key: value` 列出事实。同字段新值覆盖旧值，不堆列表。
- 凡具有时效性的短期事实（如短期出差城市、近期备考熬夜、短期屏障受损期），行尾附加 `[source_turn=<turn_id> expires_at=<YYYY-MM-DDTHH:MM:SS+08:00>]`;读取注入时系统自动过滤已过期条目，且当次请求的实时定位（`authorized_location`）优先级高于本文件中的历史城市。
