-- Local self-contained domain tables for SkinDiary, DeepReport, SkinAnalysis,
-- SkincareCabinet, and LangGraph HITL Approvals.
-- Replaces external *.onrunlab.com black-box persistence with local PostgreSQL.

CREATE TABLE IF NOT EXISTS backend.skin_diaries (
    diary_id            TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES backend.users(id),
    task_id             TEXT NOT NULL DEFAULT '',
    session_id          TEXT NOT NULL DEFAULT '',
    message_id          TEXT NOT NULL DEFAULT '',
    diary_date          TEXT NOT NULL DEFAULT '',
    title               TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    morning_routine_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    evening_routine_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    skincare_tips_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    skin_image_url      TEXT NOT NULL DEFAULT '',
    weather_summary     TEXT NOT NULL DEFAULT '',
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted             BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_skin_diaries_user_created
    ON backend.skin_diaries (user_id, created_at DESC) WHERE deleted = FALSE;
CREATE INDEX IF NOT EXISTS idx_skin_diaries_task_id
    ON backend.skin_diaries (task_id) WHERE task_id <> '';

CREATE TABLE IF NOT EXISTS backend.deep_reports (
    report_id           TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES backend.users(id),
    task_id             TEXT NOT NULL DEFAULT '',
    title               TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    content_markdown    TEXT NOT NULL DEFAULT '',
    overall_score       INTEGER NOT NULL DEFAULT 0,
    signal_names_json   JSONB NOT NULL DEFAULT '[]'::jsonb,
    radar_dimensions_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    signals_json        JSONB NOT NULL DEFAULT '[]'::jsonb,
    skin_image_url      TEXT NOT NULL DEFAULT '',
    read_status         SMALLINT NOT NULL DEFAULT 0,
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted             BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_deep_reports_user_created
    ON backend.deep_reports (user_id, created_at DESC) WHERE deleted = FALSE;

CREATE TABLE IF NOT EXISTS backend.skin_analyses (
    analysis_id         TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES backend.users(id),
    task_id             TEXT NOT NULL DEFAULT '',
    session_id          TEXT NOT NULL DEFAULT '',
    message_id          TEXT NOT NULL DEFAULT '',
    overall_score       INTEGER NOT NULL DEFAULT 0,
    skin_type           TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    issues_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
    radar_dimensions_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    image_url           TEXT NOT NULL DEFAULT '',
    is_partial_face     BOOLEAN NOT NULL DEFAULT FALSE,
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted             BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_skin_analyses_user_created
    ON backend.skin_analyses (user_id, created_at DESC) WHERE deleted = FALSE;
CREATE INDEX IF NOT EXISTS idx_skin_analyses_task_id
    ON backend.skin_analyses (task_id) WHERE task_id <> '';

CREATE TABLE IF NOT EXISTS backend.skincare_cabinet_products (
    product_id          TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES backend.users(id),
    brand               TEXT NOT NULL DEFAULT '',
    product_name        TEXT NOT NULL DEFAULT '',
    spec                TEXT NOT NULL DEFAULT '',
    category            TEXT NOT NULL DEFAULT '',
    usage_status        TEXT NOT NULL DEFAULT 'using',
    usage_status_source TEXT NOT NULL DEFAULT 'user_confirmed',
    identity_status     TEXT NOT NULL DEFAULT 'confirmed',
    in_cabinet          BOOLEAN NOT NULL DEFAULT TRUE,
    backup_quantity     INTEGER NOT NULL DEFAULT 0,
    version             INTEGER NOT NULL DEFAULT 1,
    efficacy_tags_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    core_ingredients_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    commercial_img      TEXT NOT NULL DEFAULT '',
    user_photo          TEXT NOT NULL DEFAULT '',
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted             BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_skincare_cabinet_user_created
    ON backend.skincare_cabinet_products (user_id, created_at DESC) WHERE deleted = FALSE;

CREATE TABLE IF NOT EXISTS backend.hitl_approvals (
    approval_id         TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES backend.users(id),
    thread_id           TEXT NOT NULL DEFAULT '',
    task_id             TEXT NOT NULL DEFAULT '',
    action_type         TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status              TEXT NOT NULL DEFAULT 'pending',
    decision_note       TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_user_status
    ON backend.hitl_approvals (user_id, status, created_at DESC);
