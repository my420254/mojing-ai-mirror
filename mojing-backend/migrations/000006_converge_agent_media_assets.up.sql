-- 将 agent.agent_media_assets 的会话图片与分析任务字段收敛至统一的 backend.media_assets 表
alter table backend.media_assets
    add column if not exists media_id text,
    add column if not exists tenant_key text,
    add column if not exists session_id text,
    add column if not exists message_id text,
    add column if not exists media_kind text not null default 'unknown',
    add column if not exists image_id text,
    add column if not exists focus text,
    add column if not exists latest_analysis_status text,
    add column if not exists latest_analysis_external_task_id text,
    add column if not exists request_payload_json jsonb not null default '{}'::jsonb,
    add column if not exists result_json jsonb not null default '{}'::jsonb,
    add column if not exists summary_text text,
    add column if not exists metadata_json jsonb not null default '{}'::jsonb,
    add column if not exists owner_user_id uuid,
    add column if not exists binding_id uuid,
    add column if not exists started_at timestamptz,
    add column if not exists completed_at timestamptz,
    add column if not exists last_error text;

alter table backend.media_assets
    alter column object_key set default '';

create unique index if not exists uq_media_assets_media_id
    on backend.media_assets (media_id)
    where deleted = false and media_id is not null;

create index if not exists idx_media_assets_tenant_type_created
    on backend.media_assets (tenant_key, media_type, created_at desc)
    where deleted = false and tenant_key is not null;

create index if not exists idx_media_assets_owner_session_time
    on backend.media_assets (owner_user_id, session_id, created_at)
    where deleted = false and owner_user_id is not null;

create index if not exists idx_media_assets_binding_time
    on backend.media_assets (binding_id, created_at)
    where deleted = false and binding_id is not null;

do $$
begin
    if to_regclass('agent.agent_media_assets') is not null then
        insert into backend.media_assets (
            id,
            user_id,
            source_type,
            media_type,
            object_key,
            media_url,
            upload_status,
            media_id,
            tenant_key,
            session_id,
            message_id,
            media_kind,
            image_id,
            focus,
            latest_analysis_status,
            latest_analysis_external_task_id,
            request_payload_json,
            result_json,
            summary_text,
            metadata_json,
            owner_user_id,
            binding_id,
            started_at,
            completed_at,
            last_error,
            created_at,
            updated_at,
            deleted
        )
        select
            gen_random_uuid(),
            a.owner_user_id,
            coalesce(nullif(a.media_kind, ''), 'agent_chat'),
            coalesce(nullif(a.media_type, ''), 'image'),
            coalesce(nullif(a.image_id, ''), a.media_id),
            a.media_url,
            'uploaded',
            a.media_id,
            coalesce(nullif(a.tenant_key, ''), a.user_id),
            a.session_id,
            a.message_id,
            coalesce(nullif(a.media_kind, ''), 'unknown'),
            a.image_id,
            a.focus,
            a.latest_analysis_status,
            a.latest_analysis_external_task_id,
            coalesce(a.request_payload_json, '{}'::jsonb),
            coalesce(a.result_json, '{}'::jsonb),
            a.summary_text,
            coalesce(a.metadata_json, '{}'::jsonb),
            a.owner_user_id,
            a.binding_id,
            a.started_at,
            a.completed_at,
            a.last_error,
            a.created_at,
            a.updated_at,
            a.deleted
        from agent.agent_media_assets a
        where not exists (
            select 1
            from backend.media_assets ma
            where ma.media_id = a.media_id
        );
    end if;
end $$;
