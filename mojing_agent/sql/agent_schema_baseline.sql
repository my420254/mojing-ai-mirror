CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
--
-- PostgreSQL database dump
--


-- Dumped from database version 16.15 (Debian 16.15-1.pgdg12+2)
-- Dumped by pg_dump version 18.6 (Ubuntu 18.6-0ubuntu0.26.04.1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: agent; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA IF NOT EXISTS agent;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: agent_completion_events; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_completion_events (
    event_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    source_session_id text,
    task_id text,
    task_type text,
    activation_kind text,
    status text DEFAULT 'pending'::text NOT NULL,
    business_ref_type text,
    business_ref_id text,
    summary text,
    reminder_text text,
    dedupe_key text,
    trace_id text,
    payload_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    activation_ingress_id text,
    consumed_by text,
    consumed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_cron_jobs; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_cron_jobs (
    cron_job_id text NOT NULL,
    user_id text NOT NULL,
    job_type text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    schedule_expr text NOT NULL,
    next_run_at timestamp with time zone NOT NULL,
    last_run_at timestamp with time zone,
    payload_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_documents; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_documents (
    document_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    document_type text NOT NULL,
    document_name text NOT NULL,
    content_markdown text DEFAULT ''::text NOT NULL,
    content_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    source_task_id text,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_media_assets; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_media_assets (
    media_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    message_id text,
    media_type text DEFAULT 'image'::text NOT NULL,
    media_kind text DEFAULT 'unknown'::text NOT NULL,
    media_url text NOT NULL,
    image_id text,
    focus text,
    latest_analysis_status text,
    latest_analysis_external_task_id text,
    request_payload_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    result_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    summary_text text,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    owner_user_id uuid,
    binding_id uuid,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_memory_entries; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_memory_entries (
    memory_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    source text NOT NULL,
    memory_type text DEFAULT 'general'::text NOT NULL,
    topic text NOT NULL,
    description text,
    content text DEFAULT ''::text NOT NULL,
    token_count integer DEFAULT 0 NOT NULL,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_referenced_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL,
    state text DEFAULT 'active'::text NOT NULL,
    valid_from timestamp with time zone DEFAULT now() NOT NULL,
    valid_to timestamp with time zone,
    superseded_by text,
    access_count integer DEFAULT 0 NOT NULL,
    last_accessed_at timestamp with time zone,
    importance smallint DEFAULT 3 NOT NULL,
    embedding public.vector(384)
);


--
-- Name: agent_memory_ledgers; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_memory_ledgers (
    ledger_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    source text NOT NULL,
    trigger_type text,
    status text NOT NULL,
    runtime_task_id text,
    trace_id text,
    message_seq_start integer,
    message_seq_end integer,
    last_consolidated_from integer,
    last_consolidated_to integer,
    dropped_count integer,
    tokens_before integer,
    tokens_after integer,
    source_chunk_hash text,
    source_chunk_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    memory_before_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    memory_actions_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    memory_after_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    business_snapshot_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    dream_status text DEFAULT 'pending'::text NOT NULL,
    last_error text,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_messages; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_messages (
    message_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text NOT NULL,
    seq integer NOT NULL,
    role text NOT NULL,
    message_type text,
    source_type text,
    source_id text,
    activation_kind text,
    runtime_task_id text,
    tool_call_id text,
    tool_name text,
    text_content text,
    content_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    message_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    tokens_estimate integer DEFAULT 0 NOT NULL,
    visible_to_user boolean DEFAULT true NOT NULL,
    owner_user_id uuid,
    binding_id uuid,
    trace_id text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_obligations; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_obligations (
    obligation_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    status text DEFAULT 'pending'::text NOT NULL,
    action_type text NOT NULL,
    dependency_type text,
    payload_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    evidence_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    dispatched_task_id text,
    dedupe_key text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_runtime_tasks; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_runtime_tasks (
    task_id text NOT NULL,
    task_type text NOT NULL,
    stream_name text,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    dedupe_key text,
    trace_id text,
    service_role text,
    tool_name text,
    status text DEFAULT 'queued'::text NOT NULL,
    attempt integer DEFAULT 1 NOT NULL,
    max_attempts integer DEFAULT 3 NOT NULL,
    input_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    output_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    queue_message_id text,
    external_service text,
    external_task_id text,
    external_status text,
    external_stage text,
    business_ref_type text,
    business_ref_id text,
    output_summary text,
    last_error text,
    claimed_by text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_sessions; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_sessions (
    session_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_type text DEFAULT 'main'::text NOT NULL,
    is_primary boolean DEFAULT true NOT NULL,
    last_consolidated_seq integer DEFAULT 0 NOT NULL,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_subagent_runs; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_subagent_runs (
    run_id text NOT NULL,
    user_id text NOT NULL,
    session_id text,
    parent_task_id text,
    subagent_name text NOT NULL,
    status text NOT NULL,
    input_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    output_summary text,
    output_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_error text,
    trace_id text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: agent_tool_invocations; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.agent_tool_invocations (
    invocation_id text NOT NULL,
    user_id text NOT NULL,
    tenant_key text,
    session_id text,
    message_seq integer,
    source_message_id text,
    tool_call_id text,
    tool_name text NOT NULL,
    tool_category text,
    execution_mode text,
    status text NOT NULL,
    input_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    output_summary text,
    runtime_task_id text,
    business_ref_type text,
    business_ref_id text,
    trace_id text,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    deleted boolean DEFAULT false NOT NULL
);


--
-- Name: personal_rag_chunks; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.personal_rag_chunks (
    chunk_id text NOT NULL,
    tenant_key text NOT NULL,
    source_type text NOT NULL,
    doc_id text NOT NULL,
    doc_name text DEFAULT ''::text NOT NULL,
    parent_id text NOT NULL,
    section_path text DEFAULT ''::text NOT NULL,
    chunk_type text DEFAULT 'text'::text NOT NULL,
    child_content text NOT NULL,
    parent_content text NOT NULL,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    embedding public.vector(1024),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    search_tsv tsvector
);


--
-- Name: skinvault_rag_chunks; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.skinvault_rag_chunks (
    doc_id text NOT NULL,
    category text NOT NULL,
    title text NOT NULL,
    content text NOT NULL,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    pregnancy_risk boolean DEFAULT false NOT NULL,
    embedding public.vector(1024) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: token_ledger; Type: TABLE; Schema: agent; Owner: -
--

CREATE TABLE agent.token_ledger (
    ledger_id text NOT NULL,
    tenant_key text NOT NULL,
    task_id text DEFAULT ''::text NOT NULL,
    task_type text NOT NULL,
    model_name text DEFAULT ''::text NOT NULL,
    prompt_tokens integer DEFAULT 0 NOT NULL,
    completion_tokens integer DEFAULT 0 NOT NULL,
    cost_amount double precision,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: agent_completion_events agent_completion_events_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_completion_events
    ADD CONSTRAINT agent_completion_events_pkey PRIMARY KEY (event_id);


--
-- Name: agent_cron_jobs agent_cron_jobs_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_cron_jobs
    ADD CONSTRAINT agent_cron_jobs_pkey PRIMARY KEY (cron_job_id);


--
-- Name: agent_documents agent_documents_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_documents
    ADD CONSTRAINT agent_documents_pkey PRIMARY KEY (document_id);


--
-- Name: agent_media_assets agent_media_assets_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_media_assets
    ADD CONSTRAINT agent_media_assets_pkey PRIMARY KEY (media_id);


--
-- Name: agent_memory_entries agent_memory_entries_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_memory_entries
    ADD CONSTRAINT agent_memory_entries_pkey PRIMARY KEY (memory_id);


--
-- Name: agent_memory_ledgers agent_memory_ledgers_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_memory_ledgers
    ADD CONSTRAINT agent_memory_ledgers_pkey PRIMARY KEY (ledger_id);


--
-- Name: agent_messages agent_messages_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_messages
    ADD CONSTRAINT agent_messages_pkey PRIMARY KEY (message_id);


--
-- Name: agent_messages agent_messages_session_id_seq_key; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_messages
    ADD CONSTRAINT agent_messages_session_id_seq_key UNIQUE (session_id, seq);


--
-- Name: agent_obligations agent_obligations_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_obligations
    ADD CONSTRAINT agent_obligations_pkey PRIMARY KEY (obligation_id);


--
-- Name: agent_runtime_tasks agent_runtime_tasks_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_runtime_tasks
    ADD CONSTRAINT agent_runtime_tasks_pkey PRIMARY KEY (task_id);


--
-- Name: agent_sessions agent_sessions_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_sessions
    ADD CONSTRAINT agent_sessions_pkey PRIMARY KEY (session_id);


--
-- Name: agent_subagent_runs agent_subagent_runs_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_subagent_runs
    ADD CONSTRAINT agent_subagent_runs_pkey PRIMARY KEY (run_id);


--
-- Name: agent_tool_invocations agent_tool_invocations_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.agent_tool_invocations
    ADD CONSTRAINT agent_tool_invocations_pkey PRIMARY KEY (invocation_id);


--
-- Name: personal_rag_chunks personal_rag_chunks_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.personal_rag_chunks
    ADD CONSTRAINT personal_rag_chunks_pkey PRIMARY KEY (chunk_id);


--
-- Name: skinvault_rag_chunks skinvault_rag_chunks_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.skinvault_rag_chunks
    ADD CONSTRAINT skinvault_rag_chunks_pkey PRIMARY KEY (doc_id);


--
-- Name: token_ledger token_ledger_pkey; Type: CONSTRAINT; Schema: agent; Owner: -
--

ALTER TABLE ONLY agent.token_ledger
    ADD CONSTRAINT token_ledger_pkey PRIMARY KEY (ledger_id);


--
-- Name: idx_agent_media_binding_time; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_media_binding_time ON agent.agent_media_assets USING btree (binding_id, created_at) WHERE ((deleted = false) AND (binding_id IS NOT NULL));


--
-- Name: idx_agent_media_owner_session_time; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_media_owner_session_time ON agent.agent_media_assets USING btree (owner_user_id, session_id, created_at) WHERE ((deleted = false) AND (owner_user_id IS NOT NULL));


--
-- Name: idx_agent_memory_entries_active_state; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_memory_entries_active_state ON agent.agent_memory_entries USING btree (user_id, source, state, updated_at DESC) WHERE (deleted = false);


--
-- Name: idx_agent_memory_entries_embedding_hnsw; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_memory_entries_embedding_hnsw ON agent.agent_memory_entries USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: idx_agent_messages_binding_time; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_messages_binding_time ON agent.agent_messages USING btree (binding_id, created_at) WHERE ((deleted = false) AND (binding_id IS NOT NULL));


--
-- Name: idx_agent_messages_owner_session_time; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_messages_owner_session_time ON agent.agent_messages USING btree (owner_user_id, session_id, created_at) WHERE ((deleted = false) AND (owner_user_id IS NOT NULL));


--
-- Name: idx_agent_runtime_tasks_user_dedupe; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_runtime_tasks_user_dedupe ON agent.agent_runtime_tasks USING btree (user_id, task_type, dedupe_key, created_at DESC) WHERE ((deleted = false) AND (dedupe_key IS NOT NULL));


--
-- Name: idx_agent_tool_invocations_source_message; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_agent_tool_invocations_source_message ON agent.agent_tool_invocations USING btree (source_message_id, created_at) WHERE ((deleted = false) AND (source_message_id IS NOT NULL));


--
-- Name: idx_personal_rag_embedding_hnsw; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_personal_rag_embedding_hnsw ON agent.personal_rag_chunks USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: idx_personal_rag_tenant_source; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_personal_rag_tenant_source ON agent.personal_rag_chunks USING btree (tenant_key, source_type, updated_at DESC);


--
-- Name: idx_personal_rag_trgm_gin; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_personal_rag_trgm_gin ON agent.personal_rag_chunks USING gin (child_content public.gin_trgm_ops);


--
-- Name: idx_personal_rag_tsv_gin; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_personal_rag_tsv_gin ON agent.personal_rag_chunks USING gin (search_tsv);


--
-- Name: idx_skinvault_rag_category; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_skinvault_rag_category ON agent.skinvault_rag_chunks USING btree (category);


--
-- Name: idx_skinvault_rag_embedding_hnsw; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_skinvault_rag_embedding_hnsw ON agent.skinvault_rag_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_skinvault_rag_metadata_gin; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_skinvault_rag_metadata_gin ON agent.skinvault_rag_chunks USING gin (metadata_json);


--
-- Name: idx_token_ledger_tenant_created; Type: INDEX; Schema: agent; Owner: -
--

CREATE INDEX idx_token_ledger_tenant_created ON agent.token_ledger USING btree (tenant_key, created_at DESC);


--
-- Name: uq_agent_cron_jobs_active_once; Type: INDEX; Schema: agent; Owner: -
--

CREATE UNIQUE INDEX uq_agent_cron_jobs_active_once ON agent.agent_cron_jobs USING btree (user_id, job_type, next_run_at, ((payload_json ->> 'task'::text))) WHERE ((deleted = false) AND (status = 'active'::text) AND (job_type = 'once'::text));


--
-- Name: uq_agent_cron_jobs_active_recurring; Type: INDEX; Schema: agent; Owner: -
--

CREATE UNIQUE INDEX uq_agent_cron_jobs_active_recurring ON agent.agent_cron_jobs USING btree (user_id, job_type, COALESCE(schedule_expr, ''::text), ((payload_json ->> 'task'::text)), COALESCE((payload_json ->> 'interval_s'::text), ''::text)) WHERE ((deleted = false) AND (status = 'active'::text) AND (job_type = ANY (ARRAY['cron'::text, 'interval'::text])));


--
-- Name: uq_agent_runtime_tasks_active_dedupe; Type: INDEX; Schema: agent; Owner: -
--

CREATE UNIQUE INDEX uq_agent_runtime_tasks_active_dedupe ON agent.agent_runtime_tasks USING btree (user_id, task_type, dedupe_key) WHERE ((deleted = false) AND (dedupe_key IS NOT NULL) AND (status = ANY (ARRAY['queued'::text, 'sending'::text, 'running'::text, 'wait_external'::text])));


--
-- PostgreSQL database dump complete
--


