---
name: skincare_cabinet
description: 处理护肤品识别、护肤柜查询和录入相关场景。
when_to_use: 仅当用户已明确具体产品名并要求将某产品录入护肤柜、发起产品资料调研、替换或移出护肤柜时使用；用户首轮刚上传产品图时直接看图识别品牌与产品名并向用户确认即可，无需先加载本 skill；日常闲聊提及或评价外部产品时不使用。
materialization: scene
---

# 护肤柜场景状态机与写工具契约

## 1. 身份确认与指代绑定

- **首轮发产品图**：直接读出清晰可见的品牌与产品全名向用户确认一次，严禁无视图片只报“已准备好”；模糊不清请用户补拍或告知名称；身份未确认前严禁调用 `mutate_skincare_cabinet`。
- **指代消解**：用户说“刚刚那个/之前那款/它”时优先绑定最近明确出现的产品名；若缺稳定产品名或 `product_id`，先调 `list_skincare_cabinet(scope="researched_not_recorded", limit=3)`（1 款先向用户确认，多款让用户选，空则如实说明勿编造）。
- **核心字段**：只维护品牌、名称、规格、品类、核心成分、功效与使用禁忌，**不追问库存余量、开封日或保质期**；同品类换新时轻量确认“替换旧款还是两款都保留”。

## 2. 四大受控写动作（`mutate_skincare_cabinet`）

1. **查重后调研（`action="research_and_add"`）**：
   - 身份明确后先 `list_skincare_cabinet(scope="all_researched", limit=10)` 查重（已在柜直接答，整理中勿重调，已调研未入柜询问是否落柜）。
   - 未查到且用户明确要求查资料/入柜时调用 `action="research_and_add", brand=..., product_name=...`。返回 `submitted/queued` 仅代表后台整理中（完成后自动入柜），严禁当轮声称已入柜或同轮调 `confirm_record`。
2. **确认入柜（`action="confirm_record"`）**：
   - 硬门禁：仅当资料已完成、拿到真实 `product_id`、`in_cabinet=0` 且用户明确同意入柜时调用，严禁猜测 `product_id`；若返回 `already_in_cabinet` 如实告知已在柜中，不说“刚刚入柜成功”。
3. **移出护肤柜（`action="delete"`，服务端硬 HITL）**：
   - 先基于柜内剩余产品直接给出更新后的护肤策略，再用 `list_skincare_cabinet` 拿真实 `product_id` 调 `action="delete", product_id=..., product_name=..., reason=...` 发起确认（App 弹卡片，镜面端请用户直接说“确认移出”或“先保留”）；未经用户确认严禁宣称已删除。
4. **替换护肤品（`action="replace"`，服务端硬 HITL）**：
   - 先拿旧产品真实 `product_id`，调用 `action="replace", product_id=..., old_product_name=..., new_brand=..., new_product_name=..., spec=..., category=..., reason=...` 发起确认（App 弹卡片，镜面端请用户说“确认替换”或“先不换”）；未经用户确认严禁宣称已替换。

## 3. 自然退出条件

用户拒绝调研/入柜、当前动作已提交/完成、或话题切离具体产品与护肤柜时，直接自然接用户新话题，无需额外调工具。
