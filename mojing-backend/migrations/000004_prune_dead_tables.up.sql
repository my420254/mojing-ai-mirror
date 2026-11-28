-- Ticket 10: 安全下线 13 张死表、废弃 LangGraph 检查点表、只写不读黑洞表、错位缓存表与 Python 旧迁移元数据表
DROP TABLE IF EXISTS public.checkpoints CASCADE;
DROP TABLE IF EXISTS public.checkpoint_blobs CASCADE;
DROP TABLE IF EXISTS public.checkpoint_writes CASCADE;
DROP TABLE IF EXISTS public.checkpoint_migrations CASCADE;
DROP TABLE IF EXISTS agent.skin_diary_outbox CASCADE;
DROP TABLE IF EXISTS agent.agent_document_versions CASCADE;
DROP TABLE IF EXISTS agent.agent_runtime_task_events CASCADE;
DROP TABLE IF EXISTS agent.agent_llm_prefix_caches CASCADE;
DROP TABLE IF EXISTS agent.agent_action_usage CASCADE;
DROP TABLE IF EXISTS agent.agent_subagent_artifacts CASCADE;
DROP TABLE IF EXISTS agent.agent_document_block_meta CASCADE;
DROP TABLE IF EXISTS agent.agent_user_state CASCADE;
DROP TABLE IF EXISTS agent.schema_migrations CASCADE;
