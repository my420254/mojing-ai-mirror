-- Ticket 09: 个人安全本体表（强阳性过敏原 / 带有效期孕哺及医美术后状态 / 护肤柜风险成分映射）
CREATE TABLE IF NOT EXISTS agent.user_safety_ontology (
    ontology_id     TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    category        TEXT NOT NULL,
    item_name       TEXT NOT NULL,
    polarity        TEXT NOT NULL DEFAULT 'positive',
    source_type     TEXT NOT NULL,
    source_id       TEXT NOT NULL DEFAULT '',
    expires_at      TIMESTAMPTZ,
    metadata_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted         BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_user_safety_ontology_user_active
    ON agent.user_safety_ontology (user_id, category, updated_at DESC)
    WHERE deleted = FALSE;

CREATE INDEX IF NOT EXISTS idx_user_safety_ontology_source
    ON agent.user_safety_ontology (user_id, source_type, source_id)
    WHERE deleted = FALSE;
