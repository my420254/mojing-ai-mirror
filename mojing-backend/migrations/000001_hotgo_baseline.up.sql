create schema if not exists backend;

create schema if not exists agent;

create table if not exists backend.schema_migrations (
			version text primary key,
			name text not null,
			applied_at timestamptz not null default now()
		);

create table if not exists backend.users (
			id uuid primary key,
			mobile text,
			email text,
			username text,
			password_hash text,
			password_updated_at timestamptz,
			nickname text,
			avatar_url text,
			locale text,
			timezone text,
			has_phone_identity boolean not null default false,
			has_email_identity boolean not null default false,
			has_username_identity boolean not null default false,
			has_wechat_miniapp_identity boolean not null default false,
			has_wechat_app_identity boolean not null default false,
			auth_identity_count integer not null default 0,
			has_bound_device boolean not null default false,
			bound_device_count integer not null default 0,
			last_login_at timestamptz,
			status text not null default 'active',
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.users add column if not exists locale text;

alter table backend.users add column if not exists timezone text;

alter table backend.users add column if not exists has_bound_device boolean not null default false;

alter table backend.users add column if not exists bound_device_count integer not null default 0;

alter table backend.users add column if not exists primary_device_id uuid;

alter table backend.users add column if not exists primary_device_code text;

alter table backend.users add column if not exists primary_device_name text;

alter table backend.users add column if not exists primary_device_type text;

alter table backend.users add column if not exists primary_device_lifecycle_status text;

alter table backend.users add column if not exists primary_device_firmware_version text;

alter table backend.users add column if not exists primary_device_bound_at timestamptz;

alter table backend.users add column if not exists bound_devices_snapshot jsonb not null default '[]'::jsonb;

create table if not exists backend.auth_identities (
			id uuid primary key,
			user_id uuid not null,
			provider text not null,
			provider_channel text,
			provider_app_id text,
			provider_subject text,
			subject_type text,
			identity_type text not null,
			issuer text,
			subject text not null,
			verified_at timestamptz,
			last_login_at timestamptz,
			raw_profile jsonb not null default '{}'::jsonb,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.auth_tokens (
			id uuid primary key,
			user_id uuid not null,
			identity_id uuid,
			client_id text,
			client_platform text,
			access_token_hash text not null,
			refresh_token_hash text,
			access_expires_at timestamptz not null,
			refresh_expires_at timestamptz,
			revoked_at timestamptz,
			revoke_reason text,
			last_used_at timestamptz,
			last_ip text,
			last_user_agent text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.auth_verification_events (
			id uuid primary key,
			target_type text not null,
			target text not null,
			scene text not null,
			code_hash text not null,
			status text not null default 'sent',
			provider text,
			sent_at timestamptz not null default now(),
			expires_at timestamptz not null,
			verified_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.auth_verification_events add column if not exists sent_at timestamptz not null default now();

create table if not exists backend.devices (
			id uuid primary key,
			device_code text not null unique,
			device_sn text,
			device_type text not null default 'mojing_mirror',
			display_name text,
			hardware_model text not null default 'mojing_mirror_v1',
			firmware_channel text not null default 'stable',
			current_firmware_version text,
			current_firmware_version_code integer,
			target_firmware_release_id uuid,
			target_firmware_version text,
			target_firmware_version_code integer,
			ota_status text not null default 'idle',
			last_ota_command_id text,
			last_ota_result_at timestamptz,
			last_ota_error_code text,
			last_ota_error_message text,
			hardware_fingerprint_hint text,
			hardware_fingerprint_hash text,
			hardware_public_key text,
			factory_batch_id text,
			factory_manufactured_at timestamptz,
			registration_secret_version text,
			registration_secret text,
			last_registration_error_code text,
			last_registration_error_message text,
			last_registration_trace_id text,
			hardware_cleanup_status text not null default 'idle',
			last_unbind_command_id text,
			lifecycle_status text not null default 'registered',
			activated_at timestamptz,
			disabled_at timestamptz,
			retired_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.user_device_bindings (
			id uuid primary key,
			user_id uuid not null,
			device_id uuid not null,
			device_alias text,
			is_primary boolean not null default false,
			status text not null default 'active',
			bind_source text,
			bound_at timestamptz not null default now(),
			unbound_at timestamptz,
			unbind_reason text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.user_device_bindings add column if not exists device_alias text;

alter table backend.user_device_bindings add column if not exists is_primary boolean not null default false;

alter table backend.user_device_bindings add column if not exists bind_source text;

alter table backend.user_device_bindings add column if not exists unbind_reason text;

alter table backend.user_device_bindings add column if not exists updated_at timestamptz not null default now();

create table if not exists backend.device_mqtt_credentials (
			id uuid primary key,
			device_id uuid not null,
			provider text not null default 'baidu-iot',
			provider_instance_id text,
			region text,
			mqtt_device_key text not null,
			mqtt_secret_ref text,
			broker_host text,
			broker_port integer,
			auth_type text,
			credential_status text not null default 'active',
			assigned_at timestamptz not null default now(),
			rotated_at timestamptz,
			revoked_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.device_mqtt_credentials add column if not exists assigned_at timestamptz not null default now();

create table if not exists backend.device_state_current (
			id uuid primary key,
			device_id uuid not null,
			online_state text not null default 'unknown',
			mqtt_state text not null default 'unknown',
			battery_percent integer,
			signal_percent integer,
			volume_percent integer,
			brightness_percent integer,
			color_temp_percent integer,
			last_connected_at timestamptz,
			last_disconnected_at timestamptz,
			last_message_at timestamptz,
			reported_at timestamptz,
			raw_state jsonb not null default '{}'::jsonb,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.device_state_current add column if not exists battery_percent integer;

alter table backend.device_state_current add column if not exists signal_percent integer;

create unique index if not exists uq_device_state_current_device on backend.device_state_current (device_id) where deleted = false;

create table if not exists backend.device_commands (
			id uuid primary key,
			command_id text not null,
			device_id uuid not null,
			user_id uuid,
			source text not null,
			command_name text not null,
			request_params jsonb not null default '{}'::jsonb,
			response_payload jsonb not null default '{}'::jsonb,
			status text not null,
			mqtt_topic text,
			mqtt_qos integer,
			published_at timestamptz,
			acked_at timestamptz,
			timeout_at timestamptz,
			error_code text,
			error_message text,
			trace_id text,
			owner_instance text,
			result_type text,
			result_asset_id uuid,
			result_ready boolean not null default false,
			result_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.device_commands add column if not exists result_at timestamptz;

create unique index if not exists uq_device_commands_command_id on backend.device_commands (command_id) where deleted = false;

create table if not exists backend.media_assets (
			id uuid primary key,
			user_id uuid,
			device_id uuid,
			source_command_id uuid,
			source_type text not null,
			media_type text not null,
			object_key text not null,
			media_url text,
			mime_type text,
			byte_size bigint,
			quality text,
			upload_status text not null default 'uploading',
			access_policy text not null default 'owner_private',
			uploaded_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.chat_sessions (
			id uuid primary key,
			session_id text not null,
			user_id uuid not null,
			device_id uuid,
			session_type text not null default 'app',
			title text,
			status text not null default 'active',
			trace_id text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.chat_messages (
			id uuid primary key,
			message_id text not null,
			session_id text not null,
			message_seq bigint not null default 0,
			user_id uuid not null,
			device_id uuid,
			sender_type text not null,
			message_type text not null default 'text',
			content text,
			media_asset_id uuid,
			image_url text,
			voice_url text,
			command_id text,
			task_id text,
			trace_id text,
			source_type text,
			source_id text,
			idempotency_key text,
			card_json jsonb,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.backend_tasks (
			id uuid primary key,
			task_id text not null,
			external_task_id text,
			user_id uuid not null,
			session_id text,
			message_id text,
			service_domain text not null,
			task_type text not null,
			status text not null,
			stage text,
			progress_percent integer,
			status_changed_at timestamptz,
			title text,
			result_summary text,
			card_json jsonb,
			content_id text,
			render_view_id text,
			detail_url text,
			result_read_at timestamptz,
			failure_code text,
			failure_message text,
			retryable boolean not null default false,
			trace_id text,
			last_event_type text,
			last_event_msg_id text,
			last_idempotency_key text,
			last_event_at timestamptz,
			last_event_sequence bigint,
			created_by text,
			created_at timestamptz not null default now(),
			updated_by text,
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.firmware_releases (
			id uuid primary key,
			device_type text not null default 'mojing_mirror',
			hardware_model text not null default 'mojing_mirror_v1',
			firmware_channel text not null default 'stable',
			version_code integer not null,
			version_name text not null,
			artifact_object_key text not null,
			artifact_media_asset_id uuid,
			file_size_bytes bigint,
			checksum_md5 text,
			checksum_sha256 text,
			release_status text not null default 'released',
			is_latest boolean not null default false,
			released_at timestamptz,
			description text,
			release_notes text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.device_licenses (
			id uuid primary key,
			device_id uuid not null,
			license_provider text not null,
			product_no text,
			provider_device_id_hash text,
			license_type text,
			provider_device_type text,
			license_status text not null default 'bound',
			bound_at timestamptz,
			activated_at timestamptz,
			credential_object_key text,
			credential_media_asset_id uuid,
			trace_id text,
			retry_count integer not null default 0,
			last_retry_at timestamptz,
			last_error_code text,
			last_error_message text,
			provider_payload jsonb not null default '{}'::jsonb,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.hardware_dialogue_session_links (
			id uuid primary key,
			session_key text not null,
			origin_session_key text,
			device_id uuid not null,
			user_id uuid not null,
			chat_session_id text not null,
			trace_id text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create table if not exists backend.notifications (
			id uuid primary key,
			user_id uuid not null,
			notification_type text not null,
			level text not null default 'info',
			title text not null,
			body text,
			source_type text,
			source_id text,
			dedupe_key text,
			action_type text,
			action_params jsonb not null default '{}'::jsonb,
			read_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create unique index if not exists uq_notifications_user_dedupe on backend.notifications (user_id, dedupe_key) where deleted = false and dedupe_key is not null;

alter table backend.chat_sessions add column if not exists last_message_id text;

alter table backend.chat_sessions add column if not exists last_message_at timestamptz;

create unique index if not exists uq_chat_sessions_session_id on backend.chat_sessions (session_id) where deleted = false;

create index if not exists idx_chat_sessions_user_time on backend.chat_sessions (user_id, updated_at desc) where deleted = false;

create index if not exists idx_chat_messages_session_seq on backend.chat_messages (session_id, message_seq asc) where deleted = false;

create unique index if not exists uq_backend_tasks_task_id on backend.backend_tasks (task_id);

create index if not exists idx_backend_tasks_user_created on backend.backend_tasks (user_id, created_at desc) where deleted = false;

create unique index if not exists uq_hardware_dialogue_session_links_session on backend.hardware_dialogue_session_links (session_key) where deleted = false;

create unique index if not exists uq_user_device_bindings_active on backend.user_device_bindings (user_id, device_id) where deleted = false and status = 'active';

create index if not exists idx_user_device_bindings_user on backend.user_device_bindings (user_id, is_primary desc, bound_at desc) where deleted = false and status = 'active';

create index if not exists idx_user_device_bindings_device on backend.user_device_bindings (device_id, bound_at desc) where deleted = false and status = 'active';

create unique index if not exists uq_device_mqtt_credentials_device_active on backend.device_mqtt_credentials (device_id) where deleted = false and credential_status = 'active';

create index if not exists idx_device_mqtt_credentials_key on backend.device_mqtt_credentials (mqtt_device_key) where deleted = false;

create index if not exists idx_device_commands_device_created on backend.device_commands (device_id, created_at desc) where deleted = false;

create index if not exists idx_media_assets_user_created on backend.media_assets (user_id, created_at desc) where deleted = false;

create index if not exists idx_media_assets_object_key on backend.media_assets (object_key) where deleted = false;

create index if not exists idx_notifications_user_created on backend.notifications (user_id, created_at desc) where deleted = false;

create table if not exists backend.mq_consumed_messages (
			id uuid primary key,
			consumer_name text not null,
			consumer_group text not null default '',
			msg_id text,
			broker_message_id text,
			schema_version text,
			idempotency_key text not null,
			trace_id text,
			event_type text,
			producer_name text,
			user_id uuid,
			session_id text,
			task_id text,
			status text not null default 'processing',
			consume_attempts integer not null default 1,
			started_at timestamptz not null default now(),
			finished_at timestamptz,
			last_error_code text,
			last_error_message text,
			envelope_snapshot jsonb not null default '{}'::jsonb,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create unique index if not exists uq_mq_consumed_messages_consumer_idempotency on backend.mq_consumed_messages (consumer_name, idempotency_key) where deleted = false;

create index if not exists idx_mq_consumed_messages_task_event on backend.mq_consumed_messages (task_id, created_at desc) where deleted = false;

create table if not exists backend.service_call_states (
			task_id text primary key,
			state text not null,
			updated_at timestamptz not null default now()
		);

create schema if not exists dashboard;

create table if not exists dashboard.app_behavior_events (
			id uuid primary key,
			schema_version smallint not null,
			event_id text not null,
			user_id uuid not null,
			mini_session_id text not null,
			page_view_id text,
			page_id text not null,
			event_type text not null,
			trigger_id text not null,
			source_page_id text,
			occurred_at bigint not null,
			device_id text,
			value jsonb,
			app_version text not null,
			trace_id text,
			received_at timestamptz not null default now(),
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false,
			constraint app_behavior_events_schema_version_check check (schema_version = 1),
			constraint app_behavior_events_event_type_check check (event_type in ('enter','leave','action'))
		);

alter table dashboard.app_behavior_events add column if not exists id uuid;

alter table dashboard.app_behavior_events add column if not exists schema_version smallint;

alter table dashboard.app_behavior_events add column if not exists event_id text;

alter table dashboard.app_behavior_events add column if not exists user_id uuid;

alter table dashboard.app_behavior_events add column if not exists mini_session_id text;

alter table dashboard.app_behavior_events add column if not exists page_view_id text;

alter table dashboard.app_behavior_events add column if not exists page_id text;

alter table dashboard.app_behavior_events add column if not exists event_type text;

alter table dashboard.app_behavior_events add column if not exists trigger_id text;

alter table dashboard.app_behavior_events add column if not exists source_page_id text;

alter table dashboard.app_behavior_events add column if not exists occurred_at bigint;

alter table dashboard.app_behavior_events add column if not exists device_id text;

alter table dashboard.app_behavior_events add column if not exists value jsonb;

alter table dashboard.app_behavior_events add column if not exists app_version text;

alter table dashboard.app_behavior_events add column if not exists trace_id text;

alter table dashboard.app_behavior_events add column if not exists received_at timestamptz;

alter table dashboard.app_behavior_events add column if not exists created_at timestamptz;

alter table dashboard.app_behavior_events add column if not exists updated_at timestamptz;

alter table dashboard.app_behavior_events add column if not exists deleted boolean;

update dashboard.app_behavior_events
		set received_at = coalesce(received_at, created_at, updated_at, now()),
			created_at = coalesce(created_at, received_at, updated_at, now()),
			updated_at = coalesce(updated_at, received_at, created_at, now()),
			deleted = coalesce(deleted, false);

update dashboard.app_behavior_events
		set deleted = true
		where id is null or schema_version is null or nullif(btrim(event_id), '') is null
			or user_id is null or nullif(btrim(mini_session_id), '') is null
			or nullif(btrim(page_id), '') is null or nullif(btrim(event_type), '') is null
			or nullif(btrim(trigger_id), '') is null or occurred_at is null
			or nullif(btrim(app_version), '') is null;

update dashboard.app_behavior_events
		set id = coalesce(id, gen_random_uuid()),
			schema_version = 1,
			event_id = coalesce(nullif(btrim(event_id), ''), 'legacy_' || gen_random_uuid()::text),
			user_id = coalesce(user_id, '00000000-0000-0000-0000-000000000000'::uuid),
			mini_session_id = coalesce(nullif(btrim(mini_session_id), ''), 'legacy_' || gen_random_uuid()::text),
			page_id = coalesce(nullif(btrim(page_id), ''), 'page.legacy_unknown'),
			event_type = case when event_type in ('enter','leave','action') then event_type else 'action' end,
			trigger_id = coalesce(nullif(btrim(trigger_id), ''), 'legacy.migrated'),
			occurred_at = coalesce(occurred_at, (extract(epoch from coalesce(received_at, created_at, now())) * 1000)::bigint),
			app_version = coalesce(nullif(btrim(app_version), ''), 'legacy');

alter table dashboard.app_behavior_events alter column schema_version set default 1;

alter table dashboard.app_behavior_events alter column received_at set default now();

alter table dashboard.app_behavior_events alter column created_at set default now();

alter table dashboard.app_behavior_events alter column updated_at set default now();

alter table dashboard.app_behavior_events alter column deleted set default false;

alter table dashboard.app_behavior_events
			alter column id set not null,
			alter column schema_version set not null,
			alter column event_id set not null,
			alter column user_id set not null,
			alter column mini_session_id set not null,
			alter column page_id set not null,
			alter column event_type set not null,
			alter column trigger_id set not null,
			alter column occurred_at set not null,
			alter column app_version set not null,
			alter column received_at set not null,
			alter column created_at set not null,
			alter column updated_at set not null,
			alter column deleted set not null;

with duplicate_ids as (
			select ctid, row_number() over (partition by id order by received_at, ctid) as duplicate_number
			from dashboard.app_behavior_events
		)
		update dashboard.app_behavior_events event
		set id = gen_random_uuid(), deleted = true
		from duplicate_ids duplicate
		where event.ctid = duplicate.ctid and duplicate.duplicate_number > 1;

do $migration$
		declare existing_primary_key text;
		begin
			select conname into existing_primary_key
			from pg_constraint
			where conrelid = 'dashboard.app_behavior_events'::regclass and contype = 'p'
			limit 1;

			if existing_primary_key is not null and not exists (
				select 1 from pg_constraint
				where conrelid = 'dashboard.app_behavior_events'::regclass
					and contype = 'p' and pg_get_constraintdef(oid) = 'PRIMARY KEY (id)'
			) then
				execute format('alter table dashboard.app_behavior_events drop constraint %I', existing_primary_key);
			end if;

			if not exists (
				select 1 from pg_constraint
				where conrelid = 'dashboard.app_behavior_events'::regclass
					and contype = 'p' and pg_get_constraintdef(oid) = 'PRIMARY KEY (id)'
			) then
				alter table dashboard.app_behavior_events
					add constraint app_behavior_events_pkey primary key (id);
			end if;
		end;
		$migration$;

alter table dashboard.app_behavior_events drop constraint if exists app_behavior_events_schema_version_check;

alter table dashboard.app_behavior_events add constraint app_behavior_events_schema_version_check check (schema_version = 1);

alter table dashboard.app_behavior_events drop constraint if exists app_behavior_events_event_type_check;

alter table dashboard.app_behavior_events add constraint app_behavior_events_event_type_check check (event_type in ('enter','leave','action'));

with duplicate_event_ids as (
			select ctid, row_number() over (partition by event_id order by received_at, ctid) as duplicate_number
			from dashboard.app_behavior_events
		)
		update dashboard.app_behavior_events event
		set event_id = left(event.event_id, 80) || '_legacy_' || event.id::text,
			deleted = true
		from duplicate_event_ids duplicate
		where event.ctid = duplicate.ctid and duplicate.duplicate_number > 1;

drop index if exists dashboard.uq_app_behavior_events_event_id;

create unique index uq_app_behavior_events_event_id on dashboard.app_behavior_events (event_id);

drop index if exists dashboard.idx_app_behavior_events_user_time;

create index idx_app_behavior_events_user_time on dashboard.app_behavior_events (user_id, occurred_at) where deleted = false;

drop index if exists dashboard.idx_app_behavior_events_session_time;

create index idx_app_behavior_events_session_time on dashboard.app_behavior_events (mini_session_id, occurred_at) where deleted = false;

drop index if exists dashboard.idx_app_behavior_events_page_time;

create index idx_app_behavior_events_page_time on dashboard.app_behavior_events (page_id, occurred_at) where deleted = false;

drop index if exists dashboard.idx_app_behavior_events_page_view_time;

create index idx_app_behavior_events_page_view_time on dashboard.app_behavior_events (page_view_id, occurred_at) where deleted = false and page_view_id is not null;

drop index if exists dashboard.idx_app_behavior_events_trigger_time;

create index idx_app_behavior_events_trigger_time on dashboard.app_behavior_events (trigger_id, occurred_at) where deleted = false;

drop index if exists dashboard.idx_app_behavior_events_received_at;

create index idx_app_behavior_events_received_at on dashboard.app_behavior_events (received_at) where deleted = false;

alter table agent.agent_messages add column if not exists owner_user_id uuid;

alter table agent.agent_messages add column if not exists binding_id uuid;

alter table agent.agent_media_assets add column if not exists owner_user_id uuid;

alter table agent.agent_media_assets add column if not exists binding_id uuid;

create index if not exists idx_agent_messages_owner_session_time on agent.agent_messages (owner_user_id, session_id, created_at) where deleted=false and owner_user_id is not null;

create index if not exists idx_agent_messages_binding_time on agent.agent_messages (binding_id, created_at) where deleted=false and binding_id is not null;

create index if not exists idx_agent_media_owner_session_time on agent.agent_media_assets (owner_user_id, session_id, created_at) where deleted=false and owner_user_id is not null;

create index if not exists idx_agent_media_binding_time on agent.agent_media_assets (binding_id, created_at) where deleted=false and binding_id is not null;

with matched as (
		  select m.message_id,
		         (select b.user_id from backend.user_device_bindings b
		          where b.device_id::text=substring(m.session_id from 6)
		            and m.created_at>=b.bound_at and (b.unbound_at is null or m.created_at<b.unbound_at)
		            and b.deleted=false order by b.bound_at desc, b.created_at desc limit 1) as owner_user_id,
		         (select b.id from backend.user_device_bindings b
		          where b.device_id::text=substring(m.session_id from 6)
		            and m.created_at>=b.bound_at and (b.unbound_at is null or m.created_at<b.unbound_at)
		            and b.deleted=false order by b.bound_at desc, b.created_at desc limit 1) as binding_id
		  from agent.agent_messages m
		  where m.owner_user_id is null and m.binding_id is null and m.session_id like 'main:%'
		)
		update agent.agent_messages m set owner_user_id=matched.owner_user_id, binding_id=matched.binding_id
		from matched where m.message_id=matched.message_id and matched.owner_user_id is not null and matched.binding_id is not null;

with matched as (
		  select a.media_id,
		         (select b.user_id from backend.user_device_bindings b
		          where b.device_id::text=substring(a.session_id from 6)
		            and a.created_at>=b.bound_at and (b.unbound_at is null or a.created_at<b.unbound_at)
		            and b.deleted=false order by b.bound_at desc, b.created_at desc limit 1) as owner_user_id,
		         (select b.id from backend.user_device_bindings b
		          where b.device_id::text=substring(a.session_id from 6)
		            and a.created_at>=b.bound_at and (b.unbound_at is null or a.created_at<b.unbound_at)
		            and b.deleted=false order by b.bound_at desc, b.created_at desc limit 1) as binding_id
		  from agent.agent_media_assets a
		  where a.owner_user_id is null and a.binding_id is null and a.session_id like 'main:%'
		)
		update agent.agent_media_assets a set owner_user_id=matched.owner_user_id, binding_id=matched.binding_id
		from matched where a.media_id=matched.media_id and matched.owner_user_id is not null and matched.binding_id is not null;

alter table backend.chat_messages add column if not exists source_type text;

alter table backend.chat_messages add column if not exists source_id text;

alter table backend.chat_messages add column if not exists idempotency_key text;

alter table backend.chat_messages add column if not exists card_json jsonb;

create unique index if not exists uq_chat_messages_agent_idempotency on backend.chat_messages (user_id, idempotency_key) where deleted = false and idempotency_key is not null;

alter table backend.backend_tasks add column if not exists external_task_id text;

alter table backend.backend_tasks add column if not exists progress_percent integer;

alter table backend.backend_tasks add column if not exists card_json jsonb;

alter table backend.devices add column if not exists hardware_model text;

update backend.devices set hardware_model = 'mojing_mirror_v1' where hardware_model is null or btrim(hardware_model) = '';

alter table backend.devices alter column hardware_model set default 'mojing_mirror_v1';

alter table backend.devices alter column hardware_model set not null;

alter table backend.devices add column if not exists firmware_channel text;

update backend.devices set firmware_channel = 'stable' where firmware_channel is null or btrim(firmware_channel) = '';

alter table backend.devices alter column firmware_channel set default 'stable';

alter table backend.devices alter column firmware_channel set not null;

alter table backend.devices add column if not exists current_firmware_version_code integer;

alter table backend.devices add column if not exists target_firmware_release_id uuid;

alter table backend.devices add column if not exists target_firmware_version text;

alter table backend.devices add column if not exists target_firmware_version_code integer;

alter table backend.devices add column if not exists ota_status text not null default 'idle';

alter table backend.devices add column if not exists last_ota_command_id text;

alter table backend.devices add column if not exists last_ota_result_at timestamptz;

alter table backend.devices add column if not exists last_ota_error_code text;

alter table backend.devices add column if not exists last_ota_error_message text;

alter table backend.devices add column if not exists hardware_public_key text;

alter table backend.devices add column if not exists device_sn text;

update backend.devices d
		 set device_sn = upper(btrim(d.hardware_fingerprint_hint))
		 where d.device_sn is null and nullif(btrim(d.hardware_fingerprint_hint), '') is not null
		   and not exists (
		     select 1 from backend.devices other
		     where other.id <> d.id and other.deleted = false
		       and upper(btrim(other.hardware_fingerprint_hint)) = upper(btrim(d.hardware_fingerprint_hint))
		   );

create unique index if not exists uq_devices_device_sn on backend.devices (device_sn) where deleted = false and device_sn is not null;

alter table backend.devices add column if not exists factory_batch_id text;

alter table backend.devices add column if not exists factory_manufactured_at timestamptz;

alter table backend.devices add column if not exists registration_secret_version text;

alter table backend.devices add column if not exists registration_secret text;

update backend.devices set registration_secret = null where registration_secret is not null;

alter table backend.devices add column if not exists last_registration_error_code text;

alter table backend.devices add column if not exists last_registration_error_message text;

alter table backend.devices add column if not exists last_registration_trace_id text;

alter table backend.devices add column if not exists hardware_cleanup_status text;

update backend.devices set hardware_cleanup_status = 'idle' where hardware_cleanup_status is null or btrim(hardware_cleanup_status) = '';

alter table backend.devices alter column hardware_cleanup_status set default 'idle';

alter table backend.devices alter column hardware_cleanup_status set not null;

alter table backend.devices drop constraint if exists devices_hardware_cleanup_status_check;

alter table backend.devices add constraint devices_hardware_cleanup_status_check check (hardware_cleanup_status in ('idle','pending','completed'));

alter table backend.devices add column if not exists last_unbind_command_id text;

alter table backend.devices drop constraint if exists devices_lifecycle_status_check;

alter table backend.devices add constraint devices_lifecycle_status_check check (lifecycle_status in ('provisioning','registered','activated','disabled','retired'));

alter table backend.devices drop constraint if exists devices_ota_status_check;

alter table backend.devices add constraint devices_ota_status_check check (ota_status in ('idle','pending','sent','downloading','ack_success','ack_failed','failed','completed','timeout'));

alter table backend.firmware_releases add column if not exists hardware_model text;

update backend.firmware_releases set hardware_model = coalesce(nullif(btrim(hardware_model), ''), 'mojing_mirror_v1') where hardware_model is null or btrim(hardware_model) = '';

alter table backend.firmware_releases alter column hardware_model set default 'mojing_mirror_v1';

alter table backend.firmware_releases alter column hardware_model set not null;

alter table backend.firmware_releases add column if not exists firmware_channel text;

update backend.firmware_releases set firmware_channel = coalesce(nullif(btrim(firmware_channel), ''), 'stable') where firmware_channel is null or btrim(firmware_channel) = '';

alter table backend.firmware_releases alter column firmware_channel set default 'stable';

alter table backend.firmware_releases alter column firmware_channel set not null;

alter table backend.firmware_releases add column if not exists artifact_media_asset_id uuid;

alter table backend.firmware_releases add column if not exists checksum_md5 text;

alter table backend.firmware_releases add column if not exists is_latest boolean not null default false;

alter table backend.firmware_releases add column if not exists release_notes text;

drop index if exists backend.uq_firmware_releases_version_code;

drop index if exists backend.uq_firmware_releases_version_name;

drop index if exists backend.idx_firmware_releases_latest;

create unique index if not exists uq_firmware_releases_hw_channel_version_code on backend.firmware_releases (hardware_model, firmware_channel, version_code) where deleted = false;

create unique index if not exists uq_firmware_releases_hw_channel_version_name on backend.firmware_releases (hardware_model, firmware_channel, version_name) where deleted = false;

create unique index if not exists uq_firmware_releases_hw_channel_latest on backend.firmware_releases (hardware_model, firmware_channel) where deleted = false and release_status = 'released' and is_latest = true;

create index if not exists idx_firmware_releases_hw_channel_latest_select on backend.firmware_releases (hardware_model, firmware_channel, release_status, is_latest, version_code desc) where deleted = false;

alter table backend.device_licenses add column if not exists credential_media_asset_id uuid;

alter table backend.device_licenses add column if not exists trace_id text;

alter table backend.device_licenses add column if not exists retry_count integer not null default 0;

alter table backend.device_licenses add column if not exists last_retry_at timestamptz;

alter table backend.device_licenses add column if not exists provider_payload jsonb not null default '{}'::jsonb;

alter table backend.device_licenses drop constraint if exists chk_device_licenses_provider_payload_object;

alter table backend.device_licenses add constraint chk_device_licenses_provider_payload_object check (jsonb_typeof(provider_payload) = 'object');

create table if not exists backend.admin_operation_audits (
			id uuid primary key,
			actor_admin_id text,
			action text not null,
			target_type text not null,
			target_id text not null,
			reason text not null,
			before_summary jsonb not null default '{}'::jsonb,
			after_summary jsonb not null default '{}'::jsonb,
			trace_id text,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create index if not exists idx_admin_operation_audits_target on backend.admin_operation_audits (target_type, target_id, created_at desc) where deleted = false;

create index if not exists idx_admin_operation_audits_trace on backend.admin_operation_audits (trace_id) where deleted = false and trace_id is not null;

create table if not exists backend.device_mqtt_inbound_events (
			id uuid primary key,
			mqtt_device_key text,
			device_id uuid,
			topic text not null,
			message_type text not null,
			processing_status text not null,
			error_code text,
			error_message text,
			payload jsonb not null default '{}'::jsonb,
			result_summary jsonb not null default '{}'::jsonb,
			trace_id text,
			received_at timestamptz not null default now(),
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create index if not exists idx_device_mqtt_inbound_events_device on backend.device_mqtt_inbound_events (device_id, received_at desc) where deleted = false and device_id is not null;

create index if not exists idx_device_mqtt_inbound_events_key on backend.device_mqtt_inbound_events (mqtt_device_key, received_at desc) where deleted = false and mqtt_device_key is not null;

create index if not exists idx_device_mqtt_inbound_events_status on backend.device_mqtt_inbound_events (processing_status, received_at desc) where deleted = false;

alter table backend.device_mqtt_inbound_events add column if not exists command_id text;

alter table backend.device_mqtt_inbound_events add column if not exists raw_payload_preview text;

create index if not exists idx_device_mqtt_inbound_events_retention on backend.device_mqtt_inbound_events (received_at) where deleted = false;

alter table backend.device_commands drop constraint if exists device_commands_status_check;

alter table backend.device_commands add constraint device_commands_status_check check (status in ('created','accepted','published','sent','executing','publish_failed','ack_success','ack_failed','timeout'));

alter table backend.device_commands drop constraint if exists device_commands_source_check;

alter table backend.device_commands add constraint device_commands_source_check check (source in ('miniapp','app','agent','internal','test','admin','system','vendor'));

drop index if exists backend.idx_device_commands_waiting_timeout;

create index idx_device_commands_waiting_timeout on backend.device_commands (timeout_at) where deleted = false and timeout_at is not null and status in ('created','accepted','published','sent','executing');

create index if not exists idx_device_state_current_stale_online on backend.device_state_current (last_message_at) where deleted = false and online_state = 'online';

create table if not exists backend.device_rtc_rooms (
			id uuid primary key,
			device_id uuid not null,
			user_id uuid,
			room_id text not null,
			task_id text not null,
			rtc_user_id text not null,
			bot_user_id text not null,
			rtc_token_hash text,
			token_expires_at timestamptz,
			auto_leave_at timestamptz,
			room_status text not null default 'active',
			start_status text not null default 'pending',
			start_request jsonb not null default '{}'::jsonb,
			start_response jsonb not null default '{}'::jsonb,
			last_error_code text,
			last_error_message text,
			trace_id text,
			ended_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.device_rtc_rooms add column if not exists auto_leave_at timestamptz;

alter table backend.device_rtc_rooms drop constraint if exists device_rtc_rooms_room_status_check;

alter table backend.device_rtc_rooms add constraint device_rtc_rooms_room_status_check check (room_status in ('active','closing','replaced','closed','failed'));

alter table backend.device_rtc_rooms drop constraint if exists device_rtc_rooms_start_status_check;

alter table backend.device_rtc_rooms add constraint device_rtc_rooms_start_status_check check (start_status in ('pending','started','failed'));

create index if not exists idx_device_rtc_rooms_device_active on backend.device_rtc_rooms (device_id, created_at desc) where deleted = false and room_status = 'active';

create index if not exists idx_device_rtc_rooms_auto_leave on backend.device_rtc_rooms (auto_leave_at) where deleted = false and room_status = 'active' and auto_leave_at is not null;

create index if not exists idx_device_rtc_rooms_room on backend.device_rtc_rooms (room_id, created_at desc) where deleted = false;

create index if not exists idx_device_rtc_rooms_trace on backend.device_rtc_rooms (trace_id) where deleted = false and trace_id is not null;

create table if not exists backend.device_rtc_callback_events (
			id uuid primary key,
			rtc_room_id uuid not null,
			device_id uuid not null,
			user_id uuid,
			room_id text not null,
			task_id text not null,
			event_kind text not null,
			event_name text,
			external_event_id text,
			external_event_time bigint,
			round_id bigint,
			signature_valid boolean not null default false,
			payload_sha256 text not null,
			payload jsonb not null default '{}'::jsonb,
			trace_id text,
			received_at timestamptz not null default now(),
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

alter table backend.device_rtc_callback_events drop constraint if exists device_rtc_callback_events_kind_check;

alter table backend.device_rtc_callback_events add constraint device_rtc_callback_events_kind_check check (event_kind in ('status','subtitle','function_call'));

create unique index if not exists uq_device_rtc_callback_events_payload on backend.device_rtc_callback_events (room_id, event_kind, payload_sha256) where deleted = false;

create index if not exists idx_device_rtc_callback_events_room on backend.device_rtc_callback_events (room_id, received_at desc) where deleted = false;

create index if not exists idx_device_rtc_callback_events_device on backend.device_rtc_callback_events (device_id, received_at desc) where deleted = false;

create index if not exists idx_device_rtc_callback_events_trace on backend.device_rtc_callback_events (trace_id) where deleted = false and trace_id is not null;

create table if not exists backend.device_tokens (
				id uuid primary key,
				device_id uuid not null,
			token_hash text not null,
			token_scope text not null default 'hardware_api',
			expires_at timestamptz,
			revoked_at timestamptz,
			last_used_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
			);

alter table backend.device_tokens alter column expires_at drop not null;

update backend.device_tokens
		 set expires_at=null, updated_at=now()
		 where revoked_at is null and deleted=false and expires_at is not null;

create unique index if not exists uq_device_tokens_hash_active on backend.device_tokens (token_hash) where deleted = false and revoked_at is null;

create index if not exists idx_device_tokens_device_scope on backend.device_tokens (device_id, token_scope, expires_at desc) where deleted = false;

alter table backend.device_tokens add column if not exists proof_nonce_hash text;

create unique index if not exists uq_device_tokens_proof_nonce on backend.device_tokens (device_id, proof_nonce_hash) where deleted=false and proof_nonce_hash is not null;

create table if not exists backend.device_pairing_sessions (
				id uuid primary key,
				user_id uuid not null,
				device_id uuid,
				device_hint text,
				pairing_token_hash text not null,
				status text not null default 'pending',
				started_at timestamptz not null default now(),
				expires_at timestamptz not null,
				wifi_sent_at timestamptz,
				device_registered_at timestamptz,
				mqtt_online_at timestamptz,
				activated_at timestamptz,
				bound_at timestamptz,
				completed_at timestamptz,
				cancelled_at timestamptz,
				failed_at timestamptz,
				last_error_code text,
				last_error_message text,
				trace_id text,
				created_at timestamptz not null default now(),
				updated_at timestamptz not null default now(),
				deleted boolean not null default false
			);

alter table backend.device_pairing_sessions add column if not exists operation_type text not null default 'initial' check (operation_type in ('initial','reconfigure'));

alter table backend.device_pairing_sessions add column if not exists registration_response_ciphertext text;

alter table backend.device_pairing_sessions drop constraint if exists device_pairing_sessions_status_check;

alter table backend.device_pairing_sessions add constraint device_pairing_sessions_status_check check (status in ('pending','wifi_sent','device_registered','mqtt_online','activated','bound','success','timeout','cancelled','failed'));

create unique index if not exists uq_device_pairing_sessions_token_active on backend.device_pairing_sessions (pairing_token_hash) where deleted = false;

create index if not exists idx_device_pairing_sessions_user_status on backend.device_pairing_sessions (user_id, status, created_at desc) where deleted = false;

create index if not exists idx_device_pairing_sessions_device on backend.device_pairing_sessions (device_id, created_at desc) where deleted = false and device_id is not null;

create table if not exists backend.vendor_test_tokens (
			id uuid primary key,
			name text not null,
			token_hash text not null,
			enabled boolean not null default true,
			last_used_at timestamptz,
			revoked_at timestamptz,
			created_at timestamptz not null default now(),
			updated_at timestamptz not null default now(),
			deleted boolean not null default false
		);

create unique index if not exists uq_vendor_test_tokens_hash_active on backend.vendor_test_tokens (token_hash) where deleted = false;

create index if not exists idx_vendor_test_tokens_enabled on backend.vendor_test_tokens (enabled, created_at desc) where deleted = false;

create unique index if not exists uq_users_mobile_active on backend.users (mobile) where deleted = false and mobile is not null and btrim(mobile) <> '';

create unique index if not exists uq_auth_identities_phone_subject_active on backend.auth_identities (subject) where deleted = false and identity_type = 'phone';

create unique index if not exists uq_auth_identities_user_phone_active on backend.auth_identities (user_id) where deleted = false and identity_type = 'phone';

