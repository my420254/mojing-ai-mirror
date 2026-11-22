"""
【后台异步任务状态变更注意力注入器 (Runtime Task Attention Provider)】

================================================================================
【一、模块定位与设计哲学】
在多步长异步任务（Durable Tasks）系统中，后台 Worker 会异步执行长耗时任务（如异步识图、
生成长文档分析等）。当任务状态翻转（例如从 `running` 变为 `succeeded` 或 `failed`）时：
- 如何让大模型在用户发送下一句话时，**第一时间“感知”到这个后台任务已经做完了**？
- 传统糟糕做法：把所有后台任务的完整历史一股脑塞进 Prompt，瞬间挤爆上下文窗口。
- 本模块解决方案（注意力数据包 AttentionPacket 机制）：
  1. 仅监听当前会话与租户下发生状态变更的高优关键任务（`succeeded`、`failed`、`wait_external`）；
  2. 精炼压缩为单行高密度文本通知（`_render_runtime_task_notice`）；
  3. 按照高优先级（`priority=85`）精准注入在当前用户问题之前（`placement="before_last_user"`）；
  4. 模型一睁眼就能看到：“后台任务 X 已成功完成，业务 ID=123”，从而流畅衔接回复！
================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from Mojing.context.types import AttentionPacket, ContextBuildContext
from Mojing.runtime.task_protocol import RuntimeTaskRecord, RuntimeTaskStatus
from Mojing.runtime.task_state import RuntimeTaskStore


@dataclass(slots=True)
class RuntimeTaskAttentionProvider:
    """将后台运行时任务的状态变更动态提取为注意力包注入给大模型上下文"""

    # 底层任务持久化状态数据库
    store: RuntimeTaskStore

    # 注入提示词的最大任务记录数上限，防止一次呈现过多稀释模型注意力
    max_items: int = 5

    # 关注的任务状态集合：仅关注完成、失败或等待外部介入的任务
    statuses: set[RuntimeTaskStatus] = field(
        default_factory=lambda: {"wait_external", "succeeded", "failed"}
    )

    # 注意力包溯源标识
    source: str = "runtime_task_delta"

    # 优先级权重（0-100，85 属于极高优先级，排在普通记忆之上）
    priority: int = 85

    async def collect_attention(
        self, ctx: ContextBuildContext
    ) -> list[AttentionPacket]:
        """为当前轮次上下文组装收集任务状态注意力包

        Args:
            ctx (ContextBuildContext): 当前轮次的上下文构建环境（包含租户键、会话键等）。

        Returns:
            list[AttentionPacket]: 包含精炼任务通报的注意力包列表（若无重要变更则返回空列表）。
        """
        try:
            # 1. 从数据库按租户和会话过滤捞取最近更新的任务列表
            records = await self.store.list_recent_updates(
                tenant_key=_optional_filter(ctx.tenant_key),
                session_key=_optional_filter(ctx.cache_session_key),
                limit=max(1, self.max_items * 2),
            )
        except AttributeError:
            # 单测或轻量环境未实现 list_recent_updates 时优雅降级
            return []
        except Exception as exc:
            logger.warning(
                "RuntimeTaskAttentionProvider.list_recent_updates failed: {}", exc
            )
            return []

        # 2. 状态过滤：仅保留进入终态或需人工关注的关键任务，并截取前 max_items 条
        important = [record for record in records if record.status in self.statuses][
            : max(1, self.max_items)
        ]

        # 若无可通知任务，直接返回空，绝不生成垃圾 Prompt
        if not important:
            return []

        # 3. 构造标准的注意力数据包 (AttentionPacket)
        return [
            AttentionPacket(
                content=_render_runtime_task_notice(important),
                source=self.source,
                priority=self.priority,
                lifetime="until_changed",  # 生命期：状态保持直到任务再次发生变更
                placement="before_last_user",  # 位置：紧贴在用户最新一条输入之前，让模型立刻注意到
                metadata={
                    "runtime_tasks": [
                        _record_signature(record) for record in important
                    ],
                },
            )
        ]


def _render_runtime_task_notice(records: list[RuntimeTaskRecord]) -> str:
    """将重点任务记录渲染为人类直观、模型友好的精简 Markdown 清单文本"""
    lines = ["后台任务状态更新："]
    lines.extend(_record_line(record) for record in records)
    return "\n".join(lines)


def _record_line(record: RuntimeTaskRecord) -> str:
    """单条任务状态通知的精炼渲染逻辑"""
    label = record.tool_name or record.task_type or "runtime_task"
    task_id = record.task_id

    # 成功状态：高亮关联的业务实体（如产品 ID、报告 ID）
    if record.status == "succeeded":
        ref = _business_ref(record)
        suffix = f"，{ref}" if ref else ""
        return f"- {label}({task_id}) 已完成{suffix}。{_summary(record)}".rstrip()

    # 失败状态：突出错误原因，供大模型反思向用户汇报
    if record.status == "failed":
        error = record.error or record.summary or "unknown error"
        return f"- {label}({task_id}) 失败：{error}"

    # 等待外部系统：告知当前处于外部系统挂起等待中
    if record.status == "wait_external":
        external = (
            f"，external_job_id={record.external_job_id}"
            if record.external_job_id
            else ""
        )
        return f"- {label}({task_id}) 正在等待外部系统完成{external}。{_summary(record)}".rstrip()

    # 其他默认状态呈现
    return f"- {label}({task_id}) 状态：{record.status}。{_summary(record)}".rstrip()


def _summary(record: RuntimeTaskRecord) -> str:
    """提取清理后的摘要"""
    return str(record.summary or "").strip()


def _business_ref(record: RuntimeTaskRecord) -> str:
    """提取业务对象关联标签（如 'skin_diary_id=987'）"""
    if record.business_ref_type and record.business_ref_id:
        return f"{record.business_ref_type}={record.business_ref_id}"
    if record.business_ref_id:
        return f"business_ref_id={record.business_ref_id}"
    return ""


def _record_signature(record: RuntimeTaskRecord) -> dict:
    """提取轻量级元数据指纹，用于去重与追踪"""
    return {
        "task_id": record.task_id,
        "status": record.status,
        "updated_at_ms": record.updated_at_ms,
        "business_ref_type": record.business_ref_type,
        "business_ref_id": record.business_ref_id,
        "external_job_id": record.external_job_id,
        "error": record.error,
    }


def _optional_filter(value: str | None) -> str | None:
    """清洗空值与默认通配符过滤键"""
    text = str(value or "").strip()
    if not text or text == "__default__":
        return None
    return text
