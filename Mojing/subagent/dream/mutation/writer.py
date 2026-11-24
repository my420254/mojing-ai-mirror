"""Dream 记忆变更集的确定性事务写入器(消除模型直接改库的幻觉风险)。"""

from __future__ import annotations

from typing import Any

from Mojing.memory.exact_records import is_exact_record_topic
from Mojing.memory.keeper import MemoryKeeper
from Mojing.subagent.dream.protocol import MemoryChangeSet


class MemoryChangeSetWriter:
    def __init__(self, db: Any) -> None:
        self._db = db

    async def apply(
        self,
        *,
        tenant_key: str,
        changeset: MemoryChangeSet,
        full_mutation_allowed: bool,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for action in changeset.actions:
            allowed = full_mutation_allowed or (
                action.memory_type == "skin" and action.source == "main"
            )
            if not allowed:
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "mutation_disabled",
                    }
                )
                continue
            keeper = MemoryKeeper(self._db, tenant_key=tenant_key, source=action.source)
            if action.memory_type == "record" or is_exact_record_topic(
                action.target_topic
            ):
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "exact_record_protected",
                    }
                )
                continue
            if any(is_exact_record_topic(topic) for topic in action.merge_from_topics):
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "exact_record_protected",
                    }
                )
                continue
            if action.operation == "noop":
                results.append({"action_id": action.action_id, "status": "noop"})
                continue
            if action.operation == "delete":
                await keeper.delete_fact(key=action.target_topic)
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "applied",
                        "operation": "delete",
                    }
                )
                continue
            if not action.target_topic or not action.description or not action.content:
                results.append(
                    {
                        "action_id": action.action_id,
                        "status": "rejected",
                        "reason": "missing_memory_fields",
                    }
                )
                continue
            meta = {
                "change_source": "dream_subagent",
                "action_id": action.action_id,
                "reason": action.reason,
                "confidence": action.confidence,
                "evidence_refs": action.evidence_refs,
            }
            if action.operation == "merge" and action.merge_from_topics:
                await keeper.merge_topics(
                    from_keys=action.merge_from_topics,
                    into_key=action.target_topic,
                    content_override=action.content,
                    description_override=action.description,
                    memory_type=action.memory_type,
                    metadata=meta,
                    writer="dream_subagent",
                )
            else:
                await keeper.store_fact(
                    key=action.target_topic,
                    content=action.content,
                    description=action.description,
                    memory_type=action.memory_type,
                    metadata=meta,
                    writer="dream_subagent",
                )
            results.append(
                {
                    "action_id": action.action_id,
                    "status": "applied",
                    "operation": action.operation,
                }
            )
        return {
            "ok": all(item["status"] != "rejected" for item in results),
            "results": results,
            "applied_count": sum(1 for item in results if item["status"] == "applied"),
        }
