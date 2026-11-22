"""
【WorkItem 注意力包提供者 (WorkItem Attention Provider)】

================================================================================
【核心设计思路: 动态注意力冒泡与长任务防遗忘】
大语言模型在处理 10 轮以上的复杂对话时,存在严重的「迷失在中间 (Lost in the Middle)」效应:
- 早期制定的任务目标和待办步骤,随着对话历史滚入前中期,在庞大的上下文深处逐渐衰减失焦。
- 很多初学者框架直接把整个历史或者庞大的任务全量 JSON 塞在 System Prompt,这会导致:
  1. 破坏 System Prompt 的前缀缓存(Prefix Cache),每一轮都无法命中云厂商缓存,导致调用费暴涨、延迟极高;
  2. 距离最新生成的输出点太远,模型根本注意不到。

【本模块的创新解法: 浮动式 AttentionPacket】:
1. 「精确定位 (placement="before_last_user")」:
   把当前激活的任务标题、状态、Checklist 步骤以及关键证据,以最精简的 Markdown 文本形式,
   直接插在最新一条用户发言的正前方!
   这正是大模型在做自回归解码(Next Token Prediction)时注意力权重最高的黄金位置!
2. 「状态感知更新 (lifetime="until_changed")」:
   通过 `metadata` 生成基于任务更新时间戳的指纹(Signature)。只要任务和清单没发生变更,
   上下文构建器不会产生无效抖动;一旦步骤更新,立即无缝刷新!
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from Mojing.context.types import AttentionPacket, ContextBuildContext
from Mojing.workitem.protocol import ChecklistRecord, WorkEvidenceRecord, WorkItemRecord
from Mojing.workitem.store import WorkItemStore


@dataclass(slots=True)
class WorkItemAttentionProvider:
    """向下一轮 ReAct 推理浮动注入进行中 WorkItem 状态的注意力提供者。

    【参数说明】:
        store (WorkItemStore):
            【作用】任务事实存储库(可为内存版或数据库持久化版),用于查询当前激活的任务、清单与证据。
        max_items (int):
            【作用】单次注入的最大并发任务数(默认 3)。
            【意义】防止同时存在过多任务时撑爆上下文 Token,通常同一会话内聚焦 1~3 个核心活跃任务最佳。
        source (str):
            【作用】注意力数据包的来源标识符,默认为 "work_item_state",用于日志审计和去重。
        priority (int):
            【作用】排序优先级(数值越高越靠前),默认为 80,保证任务治理提示优先于普通弱提示。
    """

    store: WorkItemStore
    max_items: int = 3
    source: str = "work_item_state"
    priority: int = 80

    async def collect_attention(
        self, ctx: ContextBuildContext
    ) -> list[AttentionPacket]:
        """为当前轮次收集任务治理相关的 AttentionPacket。

        【执行流程】:
        1. 从 Store 中拉取当前租户/会话下所有未完结(非 completed/failed/cancelled)的活跃任务;
        2. 批量遍历每个任务,拉取其专属 Checklist 清单以及最新的履约证据(最多3条);
        3. 若没有活跃任务,静默返回空列表,不产生任何多余 Token 开销;
        4. 若有活跃任务,将其渲染为精炼的 Markdown 摘要,包装为 AttentionPacket 返回。
        """
        try:
            # 查询未完结任务列表,支持按租户与会话双重过滤
            items = await self.store.list_active_work_items(
                tenant_key=_optional_filter(ctx.tenant_key),
                session_key=_optional_filter(ctx.cache_session_key),
                limit=max(1, self.max_items),
            )
        except AttributeError:
            # 当 Store 没有实现 list_active_work_items 时安全保底
            return []
        except Exception as exc:
            # 捕获网络异常或 DB 异常,记录 warning 日志,绝不中断主对话循环
            logger.warning(
                "WorkItemAttentionProvider.list_active_work_items failed: {}", exc
            )
            return []

        if not items:
            return []

        # 分别收集每个活跃任务的证据列表与 Checklist 清单
        evidence_by_item: dict[str, list[WorkEvidenceRecord]] = {}
        checklist_by_item: dict[str, ChecklistRecord | None] = {}
        for item in items:
            try:
                checklist_by_item[item.work_item_id] = await self.store.get_checklist(
                    item.work_item_id,
                )
            except Exception as exc:
                logger.warning(
                    "WorkItemAttentionProvider.get_checklist failed: {}", exc
                )
                checklist_by_item[item.work_item_id] = None

            try:
                # 证据最多拉取最近 3 条,避免历史堆积
                evidence_by_item[item.work_item_id] = await self.store.list_evidence(
                    item.work_item_id,
                    limit=3,
                )
            except Exception as exc:
                logger.warning(
                    "WorkItemAttentionProvider.list_evidence failed: {}", exc
                )
                evidence_by_item[item.work_item_id] = []

        # 封装为单轮/有态注意力包
        return [
            AttentionPacket(
                content=_render_work_item_notice(
                    items, checklist_by_item, evidence_by_item
                ),
                source=self.source,
                priority=self.priority,
                lifetime="until_changed",  # 只要任务内容/时间戳未变,签名相同可复用
                placement="before_last_user",  # 核心：精准插在最新用户消息正前方,模型注意力最集中
                metadata={
                    # 构造包含各任务更新时间的签名指纹,由 ContextBuilder 进行去重比较
                    "work_items": [
                        _work_item_signature(
                            item, evidence_by_item.get(item.work_item_id, [])
                        )
                        | _checklist_signature(checklist_by_item.get(item.work_item_id))
                        for item in items
                    ],
                },
            )
        ]


def _render_work_item_notice(
    items: list[WorkItemRecord],
    checklist_by_item: dict[str, ChecklistRecord | None],
    evidence_by_item: dict[str, list[WorkEvidenceRecord]],
) -> str:
    """将活跃任务、Checklist 清单及证据渲染为人类与大模型都极度友好的纯文本提示。

    【输出格式样例】:
        当前 WorkItem / Checklist 状态：
        请根据 checklist 继续推进任务；完成步骤后调用 update_checklist 更新状态，必要时调用 attach_evidence 记录证据。
        - 全流程面部测肤与护肤配方定制(wi_12345) status=in_progress, goal=定制方案 - 正在分析第2张自拍
          Checklist:
          1. [done] 收集面部正面与侧面自拍 (check_001)
          2. [in_progress] 提取皮肤指标 (check_002), note=使用深度模型
          3. [pending] 生成7天修护计划 (check_003)
          Evidence: database_record, skin_report=rep_98765, 面部测肤数据已存库
    """
    lines = [
        "当前 WorkItem / Checklist 状态：",
        "请根据 checklist 继续推进任务；完成步骤后调用 update_checklist 更新状态，必要时调用 attach_evidence 记录证据。",
    ]
    for item in items:
        lines.append(_work_item_line(item))
        checklist = checklist_by_item.get(item.work_item_id)
        if checklist is not None and checklist.items:
            lines.append("  Checklist:")
            for index, checklist_item in enumerate(checklist.items, start=1):
                lines.append(f"  {index}. {_checklist_item_line(checklist_item)}")
        evidence = evidence_by_item.get(item.work_item_id, [])
        if evidence:
            lines.append(f"  Evidence: {_evidence_line(evidence[0])}")
    return "\n".join(lines)


def _work_item_line(item: WorkItemRecord) -> str:
    """格式化任务主行: `- 标题(ID) status=xxx, goal=xxx - 进展摘要`"""
    summary = f" - {item.current_summary}" if item.current_summary else ""
    return (
        f"- {item.title}({item.work_item_id}) "
        f"status={item.status}, goal={item.goal}{summary}"
    )


def _checklist_item_line(item) -> str:
    """格式化单条步骤行: `[status] 步骤内容 (ID), note=备注`"""
    note = f", note={item.note}" if item.note else ""
    return f"[{item.status}] {item.text} ({item.item_id}){note}"


def _evidence_line(evidence: WorkEvidenceRecord) -> str:
    """格式化客观证据行: `证据类型, 业务标识=主键, 摘要`"""
    ref = ""
    if evidence.business_ref_type and evidence.business_ref_id:
        ref = f", {evidence.business_ref_type}={evidence.business_ref_id}"
    elif evidence.business_ref_id:
        ref = f", business_ref_id={evidence.business_ref_id}"
    return f"{evidence.evidence_type}{ref}, {evidence.summary}"


def _work_item_signature(
    item: WorkItemRecord,
    evidence: list[WorkEvidenceRecord],
) -> dict:
    """生成任务的轻量唯一指纹,用于变更检测与缓存命中判断。"""
    return {
        "work_item_id": item.work_item_id,
        "status": item.status,
        "updated_at_ms": item.updated_at_ms,
        "current_summary": item.current_summary,
        "evidence": [
            {
                "evidence_id": ev.evidence_id,
                "business_ref_type": ev.business_ref_type,
                "business_ref_id": ev.business_ref_id,
            }
            for ev in evidence
        ],
    }


def _checklist_signature(checklist: ChecklistRecord | None) -> dict:
    """生成清单的轻量唯一指纹。"""
    if checklist is None:
        return {"checklist": None}
    return {
        "checklist": {
            "checklist_id": checklist.checklist_id,
            "updated_at_ms": checklist.updated_at_ms,
            "items": [
                {
                    "item_id": item.item_id,
                    "status": item.status,
                    "text": item.text,
                    "note": item.note,
                    "updated_at_ms": item.updated_at_ms,
                }
                for item in checklist.items
            ],
        }
    }


def _optional_filter(value: str | None) -> str | None:
    """规范化多租户或会话过滤键。将默认占位符 `__default__` 或空白串清洗为 None。"""
    text = str(value or "").strip()
    if not text or text == "__default__":
        return None
    return text
