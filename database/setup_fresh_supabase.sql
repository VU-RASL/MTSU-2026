-- Complete VERA schema for a brand-new Supabase project.
-- Generated from the repository's numbered migrations in their documented order.
-- Run this file once in the new project's Supabase SQL Editor.
-- It intentionally refuses to run if any application tables already exist.
-- Do not also run the numbered files or database/sb_combined_reference.sql.

begin;

-- ===== Original migration: database/00_prerequisites.sql =====

-- VERA Supabase reference schema.
-- Run supabasereference.sql OR run the numbered split files in order, not both.
-- Target: Supabase PostgreSQL 15+; run as postgres through the SQL Editor.
-- Fresh-install reference, not an automatic migration of an existing database.
-- Existing application tables cause an error; do not drop existing data to make it run.
-- No sample users, credentials, or application data are inserted.
-- The backend uses its server-only Supabase secret key. Browser roles get no table access.
-- RLS does not replace backend authentication/authorization when using that secret key.
-- Replace X-User-Id / DEV_USER_ID before allowing real student sessions.
-- Current C++ expects numeric profiles.id but string-valued student_id / assigned_by.
-- profiles.profile_key preserves that API contract while allowing real foreign keys.
-- All application integer identity IDs fit the current C++ int parsers.
-- Future verified Supabase Auth identities map through profiles.auth_user_id.
-- Auth account removal does not erase educational records.
-- Transcripts persist until explicit deletion. Assignments should be archived.
-- DB state alone does not stop an OpenAI call: the backend must hang up the call.
-- This schema intentionally retains no audio recording or OpenAI credential.
-- No Supabase Realtime publication is required for OpenAI WebRTC.
-- Global concurrency, educator ownership checks, provider API calls, usage pricing,
-- and collector lease renewal remain backend responsibilities.

do $$
declare
    object_name text;
begin
    if to_regclass('auth.users') is null then
        raise exception 'Run this reference in Supabase: auth.users is required';
    end if;
    if not exists (select 1 from pg_roles where rolname = 'service_role')
       or not exists (select 1 from pg_roles where rolname = 'anon')
       or not exists (select 1 from pg_roles where rolname = 'authenticated') then
        raise exception 'Supabase API roles are required';
    end if;
    foreach object_name in array array[
        'profiles', 'personas', 'learning_topics', 'scenarios', 'assignments',
        'realtime_deleted_sessions', 'realtime_sessions',
        'realtime_transcript_turns', 'realtime_usage', 'session_results'
    ] loop
        if to_regclass('public.' || object_name) is not null then
            raise exception 'public.% already exists; use a reviewed migration instead', object_name;
        end if;
    end loop;
end;
$$;

create function public.vera_valid_transcript(value jsonb)
returns boolean
language sql
immutable
strict
set search_path = pg_catalog
as $$
    select case
        when jsonb_typeof(value) <> 'array' then false
        else not exists (
            select 1
            from jsonb_array_elements(value) as entries(turn)
            where not coalesce(
                jsonb_typeof(turn) = 'object'
                and turn ->> 'role' in ('student', 'patient')
                and jsonb_typeof(turn -> 'text') = 'string',
                false
            )
        )
    end;
$$;

revoke all on function public.vera_valid_transcript(jsonb)
    from public, anon, authenticated, service_role;
grant execute on function public.vera_valid_transcript(jsonb) to service_role;

-- ===== Original migration: database/01_profiles.sql =====

-- auth.cpp queries profiles.id and role.
-- The backend provisions profiles and assigns roles; never trust a requested client role.
-- Map a verified auth.users UUID to auth_user_id instead of treating UUIDs as numeric IDs.
create table public.profiles (
    id bigint generated always as identity primary key
        check (id between 1 and 999999999999999999),
    profile_key text generated always as (id::text) stored unique,
    auth_user_id uuid unique references auth.users(id) on delete set null,
    created_at timestamptz not null default now(),
    name text not null default '',
    email text unique,
    role text not null default 'student'
        check (role in ('student', 'educator', 'admin'))
);

alter table public.profiles enable row level security;
revoke all on public.profiles from public, anon, authenticated, service_role;
grant select, insert, update, delete on public.profiles to service_role;
revoke all on sequence public.profiles_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.profiles_id_seq to service_role;

-- ===== Original migration: database/02_personas.sql =====

-- Matches PersonaStore: id, created_at, title, data.
-- data contains the nested JSON returned by the persona serializer, excluding id/createdAt/title.
-- Existing references restrict deletion; archive instead when encounters must be retained.
create table public.personas (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    title text not null check (length(title) > 0),
    data jsonb not null default '{}'::jsonb check (jsonb_typeof(data) = 'object'),
    archived_at timestamptz
);

alter table public.personas enable row level security;
revoke all on public.personas from public, anon, authenticated, service_role;
grant select, insert, update, delete on public.personas to service_role;
revoke all on sequence public.personas_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.personas_id_seq to service_role;

-- ===== Original migration: database/03_learning_topics.sql =====

-- Matches LearningTopicStore exactly; lower position values appear first.
create table public.learning_topics (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    title text not null check (length(title) > 0),
    content text not null default '',
    position integer not null default 0
);

create index learning_topics_order_idx on public.learning_topics(position, id);

alter table public.learning_topics enable row level security;
revoke all on public.learning_topics from public, anon, authenticated, service_role;
grant select, insert, update, delete on public.learning_topics to service_role;
revoke all on sequence public.learning_topics_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.learning_topics_id_seq to service_role;

-- ===== Original migration: database/04_scenarios.sql =====

-- Proposed persistent backing for the currently in-memory ScenarioStore.
-- The future store must map snake_case DB columns to the existing camelCase C++ JSON fields.
-- text[] columns appear as JSON arrays through the Supabase Data API.
create table public.scenarios (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    title text not null check (length(title) > 0),
    summary text not null default '',
    setting text not null default '',
    difficulty text not null default '',
    learning_objectives text[] not null default '{}',
    instructions text not null default '',
    patient_situation text not null default '',
    required_tasks text[] not null default '{}',
    archived_at timestamptz
);

alter table public.scenarios enable row level security;
revoke all on public.scenarios from public, anon, authenticated, service_role;
grant select, insert, update, delete on public.scenarios to service_role;
revoke all on sequence public.scenarios_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.scenarios_id_seq to service_role;

-- ===== Original migration: database/05_assignments.sql =====

-- Preserves AssignmentStore's text-valued profile references and existing status values.
-- persona_id is nullable for compatibility with today's creation route.
-- The backend must select an authorized persona before starting a Realtime session.
-- Once linked to a session, assignment identity fields cannot be changed independently.
-- Educator access should be checked against assigned_by, with an explicit admin override.
create table public.assignments (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    scenario_id integer not null references public.scenarios(id) on delete restrict,
    persona_id integer references public.personas(id) on delete restrict,
    student_id text not null references public.profiles(profile_key) on delete restrict,
    assigned_by text references public.profiles(profile_key) on delete restrict,
    status text not null default 'assigned'
        check (status in ('assigned', 'in_progress', 'completed', 'reviewed')),
    archived_at timestamptz,
    unique (id, student_id),
    unique (id, student_id, scenario_id, persona_id)
);

create index assignments_student_idx on public.assignments(student_id, created_at desc, id desc);
create index assignments_educator_idx on public.assignments(assigned_by, created_at desc, id desc);
create index assignments_scenario_idx on public.assignments(scenario_id);
create index assignments_persona_idx on public.assignments(persona_id);

alter table public.assignments enable row level security;
revoke all on public.assignments from public, anon, authenticated, service_role;
grant select, insert, update, delete on public.assignments to service_role;
revoke all on sequence public.assignments_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.assignments_id_seq to service_role;

-- ===== Original migration: database/06_realtime_deleted_sessions.sql =====

-- Content-free tombstones stop retries from recreating a purged session.
-- Do not store student IDs, transcript text, or snapshots here.
create table public.realtime_deleted_sessions (
    session_id uuid primary key,
    deleted_at timestamptz not null default now()
);

alter table public.realtime_deleted_sessions enable row level security;
revoke all on public.realtime_deleted_sessions from public, anon, authenticated, service_role;
grant select on public.realtime_deleted_sessions to service_role;

-- ===== Original migration: database/07_realtime_sessions.sql =====

-- Realtime connection state is separate from assignment completion and educator review.
-- Reserve a row before creating the OpenAI call; save call_id after successful signaling.
-- request_key is a client-generated UUID reused for retries of the same start request.
-- Look up (student_id, request_key) before attempting a second provider call.
-- Snapshots must contain approved patient/scenario data, not browser-supplied instructions.
-- persona_id must already match the selected assignment persona.
-- A sideband collector claims collector_id / collector_lease_until using a conditional update.
-- The backend must enforce allowed state transitions and avoid reviving terminal calls.
create table public.realtime_sessions (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null default now(),
    assignment_id integer not null,
    student_id text not null,
    scenario_id integer not null,
    persona_id integer not null,
    request_key uuid not null,
    call_id text unique,
    model text not null check (length(model) between 1 and 128),
    voice text not null check (length(voice) between 1 and 64),
    instruction_version text not null check (length(instruction_version) between 1 and 128),
    persona_snapshot jsonb not null check (jsonb_typeof(persona_snapshot) = 'object'),
    scenario_snapshot jsonb not null check (jsonb_typeof(scenario_snapshot) = 'object'),
    status text not null default 'starting'
        check (status in ('starting', 'active', 'ending', 'ended', 'failed')),
    started_at timestamptz,
    deadline_at timestamptz not null,
    ended_at timestamptz,
    finalized_at timestamptz,
    end_reason text,
    transcript_complete boolean not null default false,
    budget_usd numeric(12, 6) not null default 3
        check (budget_usd > 0 and budget_usd <= 1000),
    max_output_tokens integer not null default 1024 check (max_output_tokens > 0),
    collector_id uuid,
    collector_lease_until timestamptz,
    foreign key (assignment_id, student_id, scenario_id, persona_id)
        references public.assignments(id, student_id, scenario_id, persona_id)
        on delete restrict,
    unique (student_id, request_key),
    unique (id, assignment_id, student_id),
    check (deadline_at > created_at and deadline_at <= created_at + interval '60 minutes'),
    check (started_at is null or started_at >= created_at),
    check (ended_at is null or ended_at >= coalesce(started_at, created_at)),
    check ((status in ('ended', 'failed')) = (ended_at is not null)),
    check (status not in ('active', 'ending') or (call_id is not null and started_at is not null)),
    check (finalized_at is null or (ended_at is not null and finalized_at >= ended_at)),
    check ((collector_id is null) = (collector_lease_until is null))
);

create unique index realtime_one_active_student_idx
    on public.realtime_sessions(student_id)
    where status in ('starting', 'active', 'ending');
create index realtime_sessions_assignment_idx
    on public.realtime_sessions(assignment_id, created_at desc);
create index realtime_sessions_deadline_idx
    on public.realtime_sessions(deadline_at)
    where status in ('starting', 'active', 'ending');
create index realtime_sessions_collector_idx
    on public.realtime_sessions(collector_lease_until)
    where status in ('starting', 'active', 'ending');

alter table public.realtime_sessions enable row level security;
revoke all on public.realtime_sessions from public, anon, authenticated, service_role;
grant select, insert, update on public.realtime_sessions to service_role;

-- ===== Original migration: database/08_realtime_transcript_turns.sql =====

-- Canonical transcript. Assign sequence_no from conversation ordering, not transcript arrival.
-- Upsert by (session_id, item_id, content_index) to avoid duplicate turns.
-- previous_item_id supports reconstruction when provider events arrive out of order.
-- A completed generated utterance does not prove the student heard all of its audio.
-- Record interruptions explicitly. The backend must supply the actual provider timestamps.
create table public.realtime_transcript_turns (
    id uuid primary key default gen_random_uuid(),
    session_id uuid not null references public.realtime_sessions(id) on delete cascade,
    item_id text not null check (length(item_id) between 1 and 256),
    response_id text,
    previous_item_id text,
    content_index integer not null default 0 check (content_index >= 0),
    sequence_no bigint not null check (sequence_no >= 0),
    role text not null check (role in ('student', 'patient')),
    text text not null default '' check (octet_length(text) <= 262144),
    occurred_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    status text not null default 'partial'
        check (status in ('partial', 'completed', 'interrupted', 'failed')),
    unique (session_id, item_id, content_index),
    unique (session_id, sequence_no)
);

alter table public.realtime_transcript_turns enable row level security;
revoke all on public.realtime_transcript_turns from public, anon, authenticated, service_role;
grant select, insert, update on public.realtime_transcript_turns to service_role;

-- ===== Original migration: database/09_realtime_usage.sql =====

-- One row per provider response or input-transcription usage report.
-- provider_id should be response_id for responses and item/content identity for transcription.
-- usage stores usage counters only, never entire provider events containing transcript/audio.
-- pricing records the rate card used for the estimate. Compute cost in backend code.
-- Differentiate cached/uncached text/audio units; do not price total tokens at one rate.
create table public.realtime_usage (
    session_id uuid not null references public.realtime_sessions(id) on delete cascade,
    kind text not null check (kind in ('response', 'input_transcription')),
    provider_id text not null check (length(provider_id) between 1 and 512),
    created_at timestamptz not null default now(),
    model text not null,
    usage jsonb not null check (jsonb_typeof(usage) = 'object'),
    pricing jsonb not null check (jsonb_typeof(pricing) = 'object'),
    estimated_cost_usd numeric(16, 8) not null
        check (estimated_cost_usd >= 0 and estimated_cost_usd <= 1000000),
    primary key (session_id, kind, provider_id)
);

alter table public.realtime_usage enable row level security;
revoke all on public.realtime_usage from public, anon, authenticated, service_role;
grant select, insert, update on public.realtime_usage to service_role;

-- ===== Original migration: database/10_session_results.sql =====

-- Preserves the existing educator result/review response shape.
-- Legacy/manual submissions have a null realtime_session_id and outcome 'legacy'.
-- For Realtime calls, transcript is a finalized compatibility snapshot of canonical turns.
-- Realtime results must be created by finalize_realtime_session(), not the public submit route.
-- Existing transcript and autoScore submission endpoints still require backend hardening.
-- RESTRICT replaces the old cascade: deleting an assignment cannot erase its transcripts.
-- Explicit result deletion is provided by purge_session_result() below.
create table public.session_results (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    assignment_id integer not null,
    student_id text not null,
    realtime_session_id uuid unique,
    transcript jsonb not null default '[]'::jsonb
        check (public.vera_valid_transcript(transcript)),
    outcome text not null default 'legacy'
        check (outcome in ('legacy', 'completed', 'interrupted', 'failed')),
    transcript_complete boolean not null default false,
    auto_score jsonb check (auto_score is null or jsonb_typeof(auto_score) = 'object'),
    educator_score numeric check (educator_score between 0 and 100),
    educator_feedback text not null default '',
    reviewed_by text references public.profiles(profile_key) on delete restrict,
    reviewed_at timestamptz,
    foreign key (assignment_id, student_id)
        references public.assignments(id, student_id) on delete restrict,
    foreign key (realtime_session_id, assignment_id, student_id)
        references public.realtime_sessions(id, assignment_id, student_id) on delete restrict,
    check ((realtime_session_id is null) = (outcome = 'legacy'))
);

create index session_results_assignment_idx
    on public.session_results(assignment_id, created_at, id);
create index session_results_student_idx
    on public.session_results(student_id, created_at desc, id desc);
create index session_results_reviewer_idx on public.session_results(reviewed_by);

alter table public.session_results enable row level security;
revoke all on public.session_results from public, anon, authenticated, service_role;
grant select, insert, update on public.session_results to service_role;
revoke all on sequence public.session_results_id_seq from public, anon, authenticated, service_role;
grant usage, select on sequence public.session_results_id_seq to service_role;

-- ===== Original migration: database/11_realtime_functions.sql =====

-- All RPCs below are backend-only. The backend must authenticate the caller and authorize
-- the referenced assignment/result before invoking them. Do not send the secret key to React.
-- Permanent keys, WebRTC offers/answers, and client secrets are not stored by these functions.
-- Backend sequence:
-- 1. Reserve realtime_sessions with assignment identities, approved snapshots, and deadline.
-- 2. Create the provider call; save call_id, started_at, status='active'.
-- 3. Persist transcript turns and deduplicated usage while monitoring the deadline.
-- 4. Hang up OpenAI over HTTPS, then set ended_at, status='ended'/'failed', and end_reason.
-- 5. Drain late transcription for a bounded period; call finalize_realtime_session.
-- 6. Educators use existing GET result APIs. Use purge_session_result for explicit deletion.
-- If provider creation fails, set status='failed' and ended_at; release the active reservation.
-- SQL cannot hang up an external call and expiration does not automatically change status.
-- Global concurrency and collector claiming require backend transactions/conditional updates.
-- The old result-submit endpoint must not accept client-authored Realtime results or auto scores.

create function public.vera_guard_realtime_session()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    assignment_row public.assignments%rowtype;
begin
    if tg_op = 'INSERT' then
        perform pg_advisory_xact_lock(hashtextextended(new.id::text, 0));
        if exists (
            select 1 from public.realtime_deleted_sessions where session_id = new.id
        ) then
            raise exception 'This session was explicitly deleted';
        end if;
        if new.status <> 'starting' or new.finalized_at is not null then
            raise exception 'New sessions must start in starting state';
        end if;
        select * into assignment_row
        from public.assignments where id = new.assignment_id for update;
        if not found or assignment_row.archived_at is not null then
            raise exception 'Assignment is missing or archived';
        end if;
        if not exists (
            select 1 from public.profiles
            where profile_key = new.student_id and role = 'student'
        ) then
            raise exception 'Session owner must be a student';
        end if;
        if not exists (
            select 1 from public.personas where id = new.persona_id and archived_at is null
        ) or not exists (
            select 1 from public.scenarios where id = new.scenario_id and archived_at is null
        ) then
            raise exception 'Persona or scenario is missing or archived';
        end if;
    else
        if (new.id, new.assignment_id, new.student_id, new.scenario_id,
            new.persona_id, new.request_key, new.persona_snapshot,
            new.scenario_snapshot, new.instruction_version, new.created_at)
            is distinct from
           (old.id, old.assignment_id, old.student_id, old.scenario_id,
            old.persona_id, old.request_key, old.persona_snapshot,
            old.scenario_snapshot, old.instruction_version, old.created_at) then
            raise exception 'Session identity and snapshots are immutable';
        end if;
        if old.finalized_at is not null then
            raise exception 'Finalized sessions are immutable';
        end if;
        if old.status in ('ended', 'failed') and new.status <> old.status then
            raise exception 'Terminal sessions cannot be restarted';
        end if;
        if old.status in ('active', 'ending') and new.status = 'starting' then
            raise exception 'Session state cannot return to starting';
        end if;
        if old.status = 'ending' and new.status = 'active' then
            raise exception 'Ending sessions cannot become active';
        end if;
    end if;
    return new;
end;
$$;

create trigger vera_guard_realtime_session
before insert or update on public.realtime_sessions
for each row execute function public.vera_guard_realtime_session();

create function public.vera_guard_transcript_turn()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    parent_finalized timestamptz;
begin
    if tg_op = 'UPDATE' and
       (new.id, new.session_id, new.item_id, new.content_index, new.role)
       is distinct from
       (old.id, old.session_id, old.item_id, old.content_index, old.role) then
        raise exception 'Transcript turn identity is immutable';
    end if;
    select finalized_at into parent_finalized
    from public.realtime_sessions where id = new.session_id for update;
    if not found then
        raise exception 'Session is missing or deleted';
    end if;
    if parent_finalized is not null then
        raise exception 'Finalized transcripts cannot be overwritten';
    end if;
    new.updated_at = clock_timestamp();
    return new;
end;
$$;

create trigger vera_guard_transcript_turn
before insert or update on public.realtime_transcript_turns
for each row execute function public.vera_guard_transcript_turn();

-- RPC POST /rest/v1/rpc/finalize_realtime_session
-- Body: {"p_session_id":"UUID","p_transcript_complete":true}
-- Returns the existing/new result ID. Retries cannot create duplicate attempts.
-- Pass false for missing transcription or incomplete delivery of final events.
-- Interrupted patient speech remains marked in the saved transcript.
create function public.finalize_realtime_session(
    p_session_id uuid,
    p_transcript_complete boolean default true
)
returns integer
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    session_row public.realtime_sessions%rowtype;
    result_id integer;
    transcript_json jsonb;
    result_outcome text;
begin
    if p_transcript_complete is null then
        raise exception 'Transcript completeness must be specified';
    end if;
    select * into session_row
    from public.realtime_sessions where id = p_session_id for update;
    if not found then
        raise exception 'Session is missing or deleted';
    end if;

    select id into result_id from public.session_results
    where realtime_session_id = p_session_id;
    if found then
        return result_id;
    end if;

    if session_row.status not in ('ended', 'failed') then
        raise exception 'Hang up and end the provider call before finalizing';
    end if;
    if session_row.finalized_at is not null then
        raise exception 'Finalized session is missing its result';
    end if;
    if p_transcript_complete and (
        session_row.status = 'failed'
        or exists (
            select 1 from public.realtime_transcript_turns
            where session_id = p_session_id and status in ('partial', 'failed')
        )
        or not exists (
            select 1 from public.realtime_transcript_turns
            where session_id = p_session_id and role = 'student'
        )
        or not exists (
            select 1 from public.realtime_transcript_turns
            where session_id = p_session_id and role = 'patient'
        )
    ) then
        raise exception 'Cannot mark this transcript complete';
    end if;

    perform 1 from public.assignments
    where id = session_row.assignment_id for update;

    select coalesce(jsonb_agg(
        jsonb_build_object(
            'id', item_id,
            'contentIndex', content_index,
            'role', role,
            'text', text,
            'at', occurred_at,
            'status', status
        ) order by sequence_no
    ), '[]'::jsonb)
    into transcript_json
    from public.realtime_transcript_turns where session_id = p_session_id;

    result_outcome := case
        when session_row.status = 'failed' then 'failed'
        when p_transcript_complete then 'completed'
        else 'interrupted'
    end;

    insert into public.session_results (
        assignment_id, student_id, realtime_session_id,
        transcript, outcome, transcript_complete
    ) values (
        session_row.assignment_id, session_row.student_id, p_session_id,
        transcript_json, result_outcome, p_transcript_complete
    ) returning id into result_id;

    update public.realtime_sessions
    set finalized_at = clock_timestamp(),
        transcript_complete = p_transcript_complete,
        collector_id = null,
        collector_lease_until = null
    where id = p_session_id;

    if result_outcome = 'completed' and not exists (
        select 1 from public.realtime_sessions
        where assignment_id = session_row.assignment_id
          and status in ('starting', 'active', 'ending')
    ) then
        update public.assignments set status = 'completed'
        where id = session_row.assignment_id;
    end if;
    return result_id;
end;
$$;

-- RPC POST /rest/v1/rpc/purge_session_result
-- Body: {"p_result_id":123}
-- Authorize educator/admin ownership in Crow FIRST.
-- Deletes review content, transcript snapshot, canonical turns, usage, and session snapshots.
-- The only Realtime deletion record retained is the content-free session-ID tombstone.
-- Does not contact OpenAI or erase copies already exported by users or held in backups.
-- Backup expiration must be configured separately. No automatic retention TTL is installed.
create function public.purge_session_result(p_result_id integer)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    target_session uuid;
    target_assignment integer;
    call_status text;
    latest_result public.session_results%rowtype;
begin
    select realtime_session_id, assignment_id into target_session, target_assignment
    from public.session_results where id = p_result_id;
    if not found then
        return false;
    end if;

    if target_session is not null then
        perform pg_advisory_xact_lock(hashtextextended(target_session::text, 0));
        select status into call_status from public.realtime_sessions
        where id = target_session for update;
        if not found then
            return false;
        end if;
        if call_status not in ('ended', 'failed') then
            raise exception 'End the provider call before deleting its result';
        end if;
    end if;

    perform 1 from public.assignments where id = target_assignment for update;
    perform 1 from public.session_results where id = p_result_id for update;
    if not found then
        return false;
    end if;

    if target_session is not null then
        insert into public.realtime_deleted_sessions(session_id)
        values (target_session) on conflict (session_id) do nothing;
    end if;
    delete from public.session_results where id = p_result_id;
    if target_session is not null then
        delete from public.realtime_sessions where id = target_session;
    end if;

    if not exists (
        select 1 from public.realtime_sessions
        where assignment_id = target_assignment
          and status in ('starting', 'active', 'ending')
    ) then
        select * into latest_result from public.session_results
        where assignment_id = target_assignment order by created_at desc, id desc limit 1;
        update public.assignments
        set status = case
            when latest_result.reviewed_at is not null then 'reviewed'
            when latest_result.outcome in ('completed', 'legacy') then 'completed'
            else 'assigned'
        end
        where id = target_assignment;
    end if;
    return true;
end;
$$;

-- Restrict finalization snapshot edits while retaining existing manual results and review updates.
-- The guard allows only the schema owner (the SECURITY DEFINER finalizer) to create
-- Realtime-linked results. Ordinary backend service-role table inserts cannot forge them.
create function public.vera_guard_session_result()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if tg_op = 'INSERT' and new.realtime_session_id is not null
       and current_user = 'service_role' then
        raise exception 'Use finalize_realtime_session for Realtime results';
    end if;
    if tg_op = 'UPDATE' then
        if (new.id, new.assignment_id, new.student_id, new.realtime_session_id)
            is distinct from
           (old.id, old.assignment_id, old.student_id, old.realtime_session_id) then
            raise exception 'Result identity is immutable';
        end if;
        if old.realtime_session_id is not null and
           (new.transcript, new.outcome, new.transcript_complete)
           is distinct from
           (old.transcript, old.outcome, old.transcript_complete) then
            raise exception 'Finalized Realtime transcript snapshots are immutable';
        end if;
    end if;
    return new;
end;
$$;

create trigger vera_guard_session_result
before insert or update on public.session_results
for each row execute function public.vera_guard_session_result();

revoke all on function public.vera_guard_realtime_session()
    from public, anon, authenticated, service_role;
revoke all on function public.vera_guard_transcript_turn()
    from public, anon, authenticated, service_role;
revoke all on function public.vera_guard_session_result()
    from public, anon, authenticated, service_role;
revoke all on function public.finalize_realtime_session(uuid, boolean)
    from public, anon, authenticated, service_role;
revoke all on function public.purge_session_result(integer)
    from public, anon, authenticated, service_role;
grant execute on function public.finalize_realtime_session(uuid, boolean) to service_role;
grant execute on function public.purge_session_result(integer) to service_role;

-- Only the listed application objects receive privileges; unrelated Supabase tables are untouched.
-- Database permissions are deliberately backend-only. No permissive browser RLS policies exist.
grant usage on schema public to service_role;
notify pgrst, 'reload schema';

-- ===== Original migration: database/12_realtime_functions.sql =====

create or replace function public.vera_reserve_realtime(
    p_student text, p_assignment integer, p_request uuid,
    p_model text, p_voice text, p_version text,
    p_persona jsonb, p_scenario jsonb
) returns jsonb
language plpgsql security definer
set search_path = pg_catalog
as $$
declare
    a public.assignments%rowtype;
    r public.realtime_sessions%rowtype;
begin
    perform pg_advisory_xact_lock(hashtextextended(p_student, 505));

    select * into r from public.realtime_sessions
    where student_id = p_student and request_key = p_request;

    if found then
        if r.assignment_id <> p_assignment then
            return jsonb_build_object(
                'code', 409,
                'error', 'Request key belongs to another assignment'
            );
        end if;

        return jsonb_build_object(
            'code', 200,
            'created', false,
            'session', to_jsonb(r),
            'deadline_epoch', extract(epoch from r.deadline_at)
        );
    end if;

    select * into a
    from public.assignments
    where id = p_assignment
    for update;

    if not found or a.student_id <> p_student or a.archived_at is not null then
        return jsonb_build_object(
            'code', 403,
            'error', 'Assignment is not available'
        );
    end if;

    if exists (
        select 1 from public.realtime_sessions
        where student_id = p_student
          and status in ('starting', 'active', 'ending')
    ) then
        return jsonb_build_object(
            'code', 409,
            'error', 'Student already has an unfinished session'
        );
    end if;

    if a.persona_id is null
       or (p_persona #>> '{source,id}') is distinct from a.persona_id::text
       or (p_scenario #>> '{source,id}') is distinct from a.scenario_id::text
       or (p_scenario ->> 'instructionVersion') is distinct from p_version
       or jsonb_typeof(p_scenario -> 'instructions') is distinct from 'string'
       or octet_length(p_scenario ->> 'instructions') not between 1 and 32768
       or octet_length(p_persona::text) > 262144
       or octet_length(p_scenario::text) > 262144 then
        return jsonb_build_object(
            'code', 409,
            'error', 'Instruction snapshots are invalid'
        );
    end if;

    insert into public.realtime_sessions (
        assignment_id, student_id, scenario_id, persona_id, request_key,
        model, voice, instruction_version, persona_snapshot, scenario_snapshot,
        deadline_at, max_output_tokens
    ) values (
        a.id, p_student, a.scenario_id, a.persona_id, p_request,
        p_model, p_voice, p_version, p_persona, p_scenario,
        clock_timestamp() + interval '10 minutes', 1024
    )
    returning * into r;

    return jsonb_build_object(
        'code', 201,
        'created', true,
        'session', to_jsonb(r),
        'deadline_epoch', extract(epoch from r.deadline_at)
    );
end;
$$;

create or replace function public.vera_change_realtime_setup(
    p_id uuid,
    p_call text,
    p_action text,
    p_reason text default null
) returns boolean
language plpgsql security definer
set search_path = pg_catalog
as $$
declare
    r public.realtime_sessions%rowtype;
begin
    select * into r
    from public.realtime_sessions
    where id = p_id
    for update;

    if not found then
        return false;
    end if;

    if r.call_id is not null and r.call_id is distinct from p_call then
        return false;
    end if;

    if p_action = 'bind' then
        if r.status <> 'starting' or p_call is null then
            return false;
        end if;

        update public.realtime_sessions
        set call_id = p_call
        where id = p_id;

    elsif p_action = 'activate' then
        if r.status <> 'starting'
           or r.call_id is null
           or r.deadline_at <= clock_timestamp() then
            return false;
        end if;

        update public.realtime_sessions
        set status = 'active',
            started_at = clock_timestamp()
        where id = p_id;

    elsif p_action in ('failed', 'ended') then
        if r.status in ('failed', 'ended') then
            return true;
        end if;

        if p_reason not in (
            'setup_failed', 'client_end', 'deadline',
            'monitor_lost', 'server_shutdown'
        ) or p_reason is null then
            return false;
        end if;

        update public.realtime_sessions
        set status = p_action,
            call_id = coalesce(call_id, p_call),
            ended_at = greatest(
                clock_timestamp(),
                coalesce(started_at, created_at)
            ),
            end_reason = p_reason,
            collector_id = null,
            collector_lease_until = null
        where id = p_id;

    else
        return false;
    end if;

    return true;
end;
$$;

revoke all on function public.vera_reserve_realtime(
    text, integer, uuid, text, text, text, jsonb, jsonb
) from public, anon, authenticated;

grant execute on function public.vera_reserve_realtime(
    text, integer, uuid, text, text, text, jsonb, jsonb
) to service_role;

revoke all on function public.vera_change_realtime_setup(
    uuid, text, text, text
) from public, anon, authenticated;

grant execute on function public.vera_change_realtime_setup(
    uuid, text, text, text
) to service_role;


notify pgrst, 'reload schema';

-- ===== Original migration: database/13_realtime_collection.sql =====

alter table public.realtime_sessions
    add column collector_generation bigint not null default 0,
    add column collection_gap boolean not null default false,
    add column ordering_complete boolean not null default false,
    add column collection_closed_at timestamptz,
    add column stop_requested_at timestamptz,
    add column collected_event_count bigint not null default 0;

alter table public.realtime_usage
    alter column estimated_cost_usd drop not null,
    add column response_status text,
    add column usage_ready boolean not null default false;

alter table public.realtime_transcript_turns
    add column audio_end_ms integer check (audio_end_ms >= 0),
    add column context_deleted boolean not null default false,
    add column timestamp_source text not null default 'received'
        check (timestamp_source in ('received', 'provider')),
    drop constraint realtime_transcript_turns_session_id_sequence_no_key,
    add constraint realtime_transcript_turns_session_id_sequence_no_key
        unique (session_id, sequence_no) deferrable initially deferred;

create table public.realtime_collected_events (
    session_id uuid not null
        references public.realtime_sessions(id) on delete cascade,
    event_id text not null check (length(event_id) between 1 and 256),
    event_type text not null check (length(event_type) between 1 and 128),
    received_at timestamptz not null default clock_timestamp(),
    primary key (session_id, event_id)
);

create table public.realtime_conversation_items (
    session_id uuid not null
        references public.realtime_sessions(id) on delete cascade,
    item_id text not null check (length(item_id) between 1 and 256),
    previous_item_id text,
    previous_known boolean not null default false,
    first_seen integer not null,
    role text check (role in ('student', 'patient')),
    response_id text,
    context_deleted boolean not null default false,
    primary key (session_id, item_id),
    unique (session_id, first_seen)
);

alter table public.realtime_collected_events enable row level security;
alter table public.realtime_conversation_items enable row level security;

revoke all on public.realtime_collected_events,
    public.realtime_conversation_items
from public, anon, authenticated, service_role;

grant select on public.realtime_collected_events,
    public.realtime_conversation_items
to service_role;

-- Canonical writes must pass through the lease-checked RPC.
revoke insert, update on public.realtime_transcript_turns,
    public.realtime_usage
from service_role;

create function public.vera_claim_collector(p_session uuid)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    r public.realtime_sessions%rowtype;
    owner_id uuid;
begin
    select * into r
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found
       or r.finalized_at is not null
       or r.collection_closed_at is not null
       or r.status not in ('starting', 'active', 'ending')
       or r.call_id is null then
        return jsonb_build_object('acquired', false);
    end if;

    if r.collector_lease_until > clock_timestamp() then
        return jsonb_build_object('acquired', false);
    end if;

    owner_id := gen_random_uuid();

    update public.realtime_sessions
    set collector_id = owner_id,
        collector_lease_until = clock_timestamp() + interval '90 seconds',
        collector_generation = collector_generation + 1,
        collection_gap =
            collection_gap or collector_generation > 0 or status <> 'starting'
    where id = p_session
    returning * into r;

    return jsonb_build_object(
        'acquired', true,
        'owner', owner_id,
        'sessionId', r.id,
        'callId', r.call_id,
        'studentId', r.student_id,
        'assignmentId', r.assignment_id,
        'requestKey', r.request_key,
        'deadlineEpoch', extract(epoch from r.deadline_at),
        'instructions', r.scenario_snapshot->>'instructions',
        'status', r.status,
        'gap', r.collection_gap,
        'stop', r.stop_requested_at is not null
    );
end;
$$;

create function public.vera_collector_heartbeat(
    p_session uuid,
    p_owner uuid
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    r public.realtime_sessions%rowtype;
begin
    select * into r
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found
       or r.collector_id is distinct from p_owner
       or r.collector_lease_until is null
       or r.collector_lease_until <= clock_timestamp()
       or r.finalized_at is not null
       or r.collection_closed_at is not null then
        return jsonb_build_object('owned', false);
    end if;

    update public.realtime_sessions
    set collector_lease_until = clock_timestamp() + interval '90 seconds'
    where id = p_session;

    return jsonb_build_object(
        'owned', true,
        'stop', r.stop_requested_at is not null
    );
end;
$$;

create function public.vera_recoverable_collectors()
returns jsonb
language sql
security definer
set search_path = pg_catalog
as $$
    select coalesce(jsonb_agg(id), '[]'::jsonb)
    from (
        select id
        from public.realtime_sessions
        where status in ('starting', 'active', 'ending')
          and call_id is not null
          and finalized_at is null
          and collection_closed_at is null
          and (
              collector_lease_until is null
              or collector_lease_until <= clock_timestamp()
          )
          and created_at < clock_timestamp() - interval '30 seconds'
        order by deadline_at
        limit 5
    ) candidates;
$$;

create function public.vera_request_realtime_stop(p_session uuid)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    update public.realtime_sessions
    set stop_requested_at =
        coalesce(stop_requested_at, clock_timestamp())
    where id = p_session
      and status in ('starting', 'active', 'ending');

    return found;
end;
$$;

-- Private helper. The caller holds the parent session lock.
create function public.vera_collect_node(
    p_session uuid,
    p_item text,
    p_role text default null,
    p_known boolean default false,
    p_previous text default null,
    p_response text default null
)
returns void
language plpgsql
set search_path = pg_catalog
as $$
begin
    if p_item is null or length(p_item) not between 1 and 256 then
        raise exception 'Invalid item identifier';
    end if;

    insert into public.realtime_conversation_items(
        session_id, item_id, first_seen, role,
        previous_known, previous_item_id, response_id
    )
    select p_session, p_item, coalesce(max(first_seen), -1) + 1,
           p_role, p_known, p_previous, p_response
    from public.realtime_conversation_items
    where session_id = p_session
    on conflict (session_id, item_id) do update
    set role = coalesce(
            realtime_conversation_items.role, excluded.role
        ),
        previous_known =
            realtime_conversation_items.previous_known
            or excluded.previous_known,
        previous_item_id =
            case when excluded.previous_known
                then excluded.previous_item_id
                else realtime_conversation_items.previous_item_id
            end,
        response_id = coalesce(
            excluded.response_id,
            realtime_conversation_items.response_id
        );

    if p_role is not null and exists (
        select 1
        from public.realtime_conversation_items
        where session_id = p_session
          and item_id = p_item
          and role <> p_role
    ) then
        raise exception 'Conflicting item role';
    end if;

    if p_response is not null then
        update public.realtime_transcript_turns
        set response_id = p_response
        where session_id = p_session
          and item_id = p_item
          and response_id is null;
    end if;
end;
$$;

create function public.vera_collect_turn(
    p_session uuid,
    p_item text,
    p_role text,
    p_index integer,
    p_text text,
    p_append boolean,
    p_status text,
    p_response text default null,
    p_audio_end integer default null
)
returns void
language plpgsql
set search_path = pg_catalog
as $$
declare
    response_key text;
    response_state text;
    effective_status text := p_status;
    deleted boolean;
begin
    if p_index is null
       or p_index not between 0 and 63
       or octet_length(coalesce(p_text, '')) > 262144 then
        raise exception 'Invalid transcript part';
    end if;

    perform public.vera_collect_node(
        p_session, p_item, p_role, false, null, p_response
    );

    select response_id, context_deleted
    into response_key, deleted
    from public.realtime_conversation_items
    where session_id = p_session and item_id = p_item;

    if response_key is not null then
        insert into public.realtime_usage(
            session_id, kind, provider_id, model, usage, pricing,
            estimated_cost_usd, response_status, usage_ready
        )
        select id, 'response', response_key, model, '{}'::jsonb,
               '{"status":"unpriced"}'::jsonb,
               null, 'in_progress', false
        from public.realtime_sessions
        where id = p_session
        on conflict (session_id, kind, provider_id) do nothing;

        select response_status into response_state
        from public.realtime_usage
        where session_id = p_session
          and kind = 'response'
          and provider_id = response_key;

        if response_state in ('cancelled', 'incomplete') then
            effective_status := 'interrupted';
        end if;

        if response_state = 'failed' then
            effective_status := 'failed';
        end if;
    end if;

    insert into public.realtime_transcript_turns(
        session_id, item_id, role, content_index, sequence_no, text,
        status, response_id, audio_end_ms, context_deleted
    )
    select p_session, p_item, p_role, p_index,
           coalesce(max(sequence_no), -1) + 1,
           coalesce(p_text, ''), effective_status,
           response_key, p_audio_end, deleted
    from public.realtime_transcript_turns
    where session_id = p_session
    on conflict (session_id, item_id, content_index) do update
    set text =
        case
            when p_text is null then realtime_transcript_turns.text
            when p_append then
                case when realtime_transcript_turns.status = 'partial'
                    then realtime_transcript_turns.text || p_text
                    else realtime_transcript_turns.text
                end
            when p_status = 'partial'
                 and realtime_transcript_turns.status <> 'partial'
                then realtime_transcript_turns.text
            else p_text
        end,
        status =
        case
            when realtime_transcript_turns.status = 'failed'
                 or effective_status = 'failed' then 'failed'
            when realtime_transcript_turns.status = 'interrupted'
                 or effective_status = 'interrupted' then 'interrupted'
            when realtime_transcript_turns.status = 'completed'
                 or effective_status = 'completed' then 'completed'
            else 'partial'
        end,
        response_id = coalesce(
            response_key, realtime_transcript_turns.response_id
        ),
        audio_end_ms =
        case
            when p_audio_end is null
                then realtime_transcript_turns.audio_end_ms
            else least(
                coalesce(realtime_transcript_turns.audio_end_ms, p_audio_end),
                p_audio_end
            )
        end,
        context_deleted =
            realtime_transcript_turns.context_deleted or deleted;
end;
$$;

create function public.vera_collect_item(
    p_session uuid,
    p_item jsonb,
    p_known boolean,
    p_previous text,
    p_response text,
    p_final boolean
)
returns void
language plpgsql
set search_path = pg_catalog
as $$
declare
    role_name text;
    part jsonb;
    part_index integer := 0;
    response_key text;
begin
    role_name :=
        case p_item->>'role'
            when 'user' then 'student'
            when 'assistant' then 'patient'
            else null
        end;

    perform public.vera_collect_node(
        p_session, p_item->>'id', role_name,
        p_known, p_previous, p_response
    );

    select response_id into response_key
    from public.realtime_conversation_items
    where session_id = p_session
      and item_id = p_item->>'id';

    if role_name is null
       or (role_name = 'patient' and response_key is null) then
        return;
    end if;

    for part in
        select value
        from jsonb_array_elements(coalesce(p_item->'content', '[]'::jsonb))
    loop
        if role_name = 'student'
           and part->>'type' in ('input_audio', 'audio') then
            perform public.vera_collect_turn(
                p_session, p_item->>'id', role_name,
                part_index, null, false, 'partial'
            );

        elsif role_name = 'student'
              and part->>'type' in ('input_text', 'text') then
            perform public.vera_collect_turn(
                p_session, p_item->>'id', role_name,
                part_index, coalesce(part->>'text', ''),
                false, 'completed'
            );

        elsif role_name = 'patient'
              and part->>'type' in (
                  'output_audio', 'audio', 'output_text', 'text'
              ) then
            perform public.vera_collect_turn(
                p_session, p_item->>'id', role_name,
                part_index,
                coalesce(part->>'transcript', part->>'text'),
                false,
                case when p_final then 'completed' else 'partial' end,
                response_key
            );
        end if;

        part_index := part_index + 1;
    end loop;
end;
$$;

create function public.vera_order_collected_turns(p_session uuid)
returns void
language plpgsql
set search_path = pg_catalog
as $$
declare
    node_count integer;
    reached integer;
    roots integer;
    forks boolean;
begin
    select count(*),
           count(*) filter (
               where previous_known and previous_item_id is null
           )
    into node_count, roots
    from public.realtime_conversation_items
    where session_id = p_session;

    if node_count > 2048 then
        raise exception 'Conversation item limit exceeded';
    end if;

    select exists (
        select previous_item_id
        from public.realtime_conversation_items
        where session_id = p_session
          and previous_known
          and previous_item_id is not null
        group by previous_item_id
        having count(*) > 1
    ) into forks;

    with recursive walk as (
        select item_id,
               array[item_id] as visited,
               array[first_seen] as path
        from public.realtime_conversation_items
        where session_id = p_session
          and previous_known
          and previous_item_id is null

        union all

        select child.item_id,
               walk.visited || child.item_id,
               walk.path || child.first_seen
        from walk
        join public.realtime_conversation_items child
          on child.session_id = p_session
         and child.previous_known
         and child.previous_item_id = walk.item_id
        where not child.item_id = any(walk.visited)
    ), ranked as (
        select t.id,
               n.previous_item_id,
               row_number() over (
                   order by walk.path nulls last,
                            n.first_seen,
                            t.content_index
               ) - 1 as seq
        from public.realtime_transcript_turns t
        join public.realtime_conversation_items n
          on n.session_id = t.session_id
         and n.item_id = t.item_id
        left join walk on walk.item_id = t.item_id
        where t.session_id = p_session
    ), reordered as (
        update public.realtime_transcript_turns t
        set sequence_no = ranked.seq,
            previous_item_id = ranked.previous_item_id
        from ranked
        where t.id = ranked.id
        returning t.id
    )
    select count(*) into reached from walk;

    update public.realtime_sessions
    set ordering_complete =
        node_count = 0
        or (roots = 1 and reached = node_count and not forks)
    where id = p_session;
end;
$$;

create function public.vera_collect_events(
    p_session uuid,
    p_owner uuid,
    p_events jsonb,
    p_gap boolean default false
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    r public.realtime_sessions%rowtype;
    e jsonb;
    event_name text;
    index_no integer;
    item jsonb;
    part jsonb;
    response jsonb;
    counters jsonb;
    response_state text;
    inserted integer;
begin
    select * into r
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found
       or r.collector_id is distinct from p_owner
       or r.collector_lease_until is null
       or r.collector_lease_until <= clock_timestamp()
       or r.finalized_at is not null
       or r.collection_closed_at is not null then
        return false;
    end if;

    if jsonb_typeof(p_events) is distinct from 'array'
       or jsonb_array_length(p_events) > 16
       or octet_length(p_events::text) > 2097152 then
        raise exception 'Invalid collector batch';
    end if;

    update public.realtime_sessions
    set collection_gap = collection_gap or coalesce(p_gap, true)
    where id = p_session;

    for e in select value from jsonb_array_elements(p_events)
    loop
        event_name := e->>'type';

        if jsonb_typeof(e) <> 'object'
           or e->>'event_id' is null
           or event_name is null then
            raise exception 'Invalid collector event';
        end if;

        insert into public.realtime_collected_events(
            session_id, event_id, event_type
        )
        values (p_session, e->>'event_id', event_name)
        on conflict (session_id, event_id) do nothing;

        get diagnostics inserted = row_count;
        if inserted = 0 then
            continue;
        end if;

        update public.realtime_sessions
        set collected_event_count = collected_event_count + 1
        where id = p_session;

        index_no := coalesce((e->>'content_index')::integer, 0);

        if event_name in (
            'conversation.item.added',
            'conversation.item.created',
            'conversation.item.done'
        ) then
            perform public.vera_collect_item(
                p_session, e->'item',
                e ? 'previous_item_id', e->>'previous_item_id',
                null, event_name = 'conversation.item.done'
            );

        elsif event_name = 'input_audio_buffer.committed' then
            perform public.vera_collect_node(
                p_session, e->>'item_id', 'student',
                e ? 'previous_item_id', e->>'previous_item_id'
            );
            perform public.vera_collect_turn(
                p_session, e->>'item_id', 'student',
                0, null, false, 'partial'
            );

        elsif event_name in (
            'response.output_item.added',
            'response.output_item.done'
        ) then
            perform public.vera_collect_item(
                p_session, e->'item', false, null,
                e->>'response_id',
                event_name = 'response.output_item.done'
            );

        elsif event_name in (
            'response.content_part.added',
            'response.content_part.done'
        ) then
            part := e->'part';

            if part->>'type' in (
                'audio', 'output_audio', 'text', 'output_text'
            ) then
                perform public.vera_collect_turn(
                    p_session, e->>'item_id', 'patient', index_no,
                    coalesce(part->>'transcript', part->>'text'),
                    false,
                    case
                        when event_name = 'response.content_part.done'
                            then 'completed'
                        else 'partial'
                    end,
                    e->>'response_id'
                );
            end if;

        elsif event_name in (
            'response.output_audio_transcript.delta',
            'response.output_text.delta',
            'response.output_audio_transcript.done',
            'response.output_text.done'
        ) then
            perform public.vera_collect_turn(
                p_session, e->>'item_id', 'patient', index_no,
                coalesce(e->>'transcript', e->>'text', e->>'delta'),
                right(event_name, 6) = '.delta',
                case
                    when right(event_name, 5) = '.done' then 'completed'
                    else 'partial'
                end,
                e->>'response_id'
            );

        elsif event_name in (
            'conversation.item.input_audio_transcription.delta',
            'conversation.item.input_audio_transcription.completed',
            'conversation.item.input_audio_transcription.failed'
        ) then
            perform public.vera_collect_turn(
                p_session, e->>'item_id', 'student', index_no,
                coalesce(e->>'transcript', e->>'delta'),
                right(event_name, 6) = '.delta',
                case
                    when right(event_name, 7) = '.failed' then 'failed'
                    when right(event_name, 10) = '.completed'
                        then 'completed'
                    else 'partial'
                end
            );

            if right(event_name, 10) = '.completed' then
                counters := coalesce(e->'usage', '{}'::jsonb);

                insert into public.realtime_usage(
                    session_id, kind, provider_id, model, usage,
                    pricing, estimated_cost_usd, usage_ready
                )
                values (
                    p_session,
                    'input_transcription',
                    (e->>'item_id') || ':' || index_no,
                    'unknown',
                    counters,
                    '{"status":"unpriced"}'::jsonb,
                    null,
                    (
                        counters ? 'input_tokens'
                        and counters ? 'output_tokens'
                    ) or counters ? 'seconds'
                )
                on conflict (session_id, kind, provider_id) do update
                set usage = excluded.usage,
                    usage_ready = excluded.usage_ready,
                    pricing = excluded.pricing,
                    estimated_cost_usd = null;
            end if;

        elsif event_name in ('response.created', 'response.done') then
            response := e->'response';
            response_state :=
                coalesce(response->>'status', 'in_progress');
            counters := coalesce(response->'usage', '{}'::jsonb);

            insert into public.realtime_usage(
                session_id, kind, provider_id, model, usage, pricing,
                estimated_cost_usd, response_status, usage_ready
            )
            values (
                p_session,
                'response',
                response->>'id',
                r.model,
                counters,
                '{"status":"unpriced"}'::jsonb,
                null,
                response_state,
                event_name = 'response.done'
                    and counters ? 'input_tokens'
                    and counters ? 'output_tokens'
            )
            on conflict (session_id, kind, provider_id) do update
            set usage = excluded.usage,
                response_status = excluded.response_status,
                usage_ready = excluded.usage_ready,
                pricing = excluded.pricing,
                estimated_cost_usd = null
            where event_name = 'response.done';

            if event_name = 'response.done' then
                if response->>'conversation_id' is not null then
                    for item in
                        select value
                        from jsonb_array_elements(
                            coalesce(response->'output', '[]'::jsonb)
                        )
                    loop
                        perform public.vera_collect_item(
                            p_session, item, false, null,
                            response->>'id', true
                        );
                    end loop;
                end if;

                if response_state in (
                    'cancelled', 'incomplete', 'failed'
                ) then
                    update public.realtime_transcript_turns
                    set status =
                        case when response_state = 'failed'
                            then 'failed'
                            else 'interrupted'
                        end
                    where session_id = p_session
                      and response_id = response->>'id'
                      and status <> 'failed';
                end if;
            end if;

        elsif event_name = 'conversation.item.truncated' then
            perform public.vera_collect_turn(
                p_session, e->>'item_id', 'patient', index_no,
                null, false, 'interrupted', null,
                (e->>'audio_end_ms')::integer
            );

        elsif event_name = 'conversation.item.deleted' then
            perform public.vera_collect_node(
                p_session, e->>'item_id'
            );

            update public.realtime_conversation_items
            set context_deleted = true
            where session_id = p_session
              and item_id = e->>'item_id';

            update public.realtime_transcript_turns
            set context_deleted = true
            where session_id = p_session
              and item_id = e->>'item_id';

        else
            raise exception 'Unsupported collected event';
        end if;
    end loop;

    if (
        select collected_event_count > 50000
        from public.realtime_sessions
        where id = p_session
    ) or (
        select count(*) > 2048
            or coalesce(sum(octet_length(text)), 0) > 2097152
        from public.realtime_transcript_turns
        where session_id = p_session
    ) then
        raise exception 'Collection limit exceeded';
    end if;

    perform public.vera_order_collected_turns(p_session);
    return true;
end;
$$;

create function public.vera_finish_collection(
    p_session uuid,
    p_owner uuid,
    p_status text,
    p_reason text,
    p_gap boolean
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    r public.realtime_sessions%rowtype;
begin
    select * into r
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found then
        return false;
    end if;

    if r.collection_closed_at is not null
       and r.status in ('ended', 'failed') then
        return true;
    end if;

    if r.collector_id is distinct from p_owner
       or r.collector_lease_until is null
       or r.collector_lease_until <= clock_timestamp()
       or r.finalized_at is not null then
        return false;
    end if;

    if p_status is null
       or p_status not in ('ended', 'failed')
       or p_reason is null
       or p_reason not in (
           'client_end', 'deadline', 'server_shutdown',
           'monitor_lost', 'setup_failed'
       ) then
        raise exception 'Invalid collection termination';
    end if;

    -- Backend invokes this only after confirmed provider hangup.
    update public.realtime_sessions
    set status = p_status,
        ended_at = greatest(
            clock_timestamp(), coalesce(started_at, created_at)
        ),
        end_reason = p_reason,
        collection_closed_at = clock_timestamp(),
        collection_gap =
            collection_gap
            or coalesce(p_gap, true)
            or not ordering_complete
            or exists (
                select 1
                from public.realtime_transcript_turns
                where session_id = p_session
                  and status in ('partial', 'failed')
            )
            or exists (
                select 1
                from public.realtime_usage
                where session_id = p_session
                  and not usage_ready
            ),
        collector_id = null,
        collector_lease_until = null
    where id = p_session;

    return true;
end;
$$;

create function public.vera_guard_collection_completion()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if old.collection_gap and not new.collection_gap then
        raise exception 'A recorded collection gap cannot be cleared';
    end if;

    if new.transcript_complete and (
        new.collection_gap
        or not new.ordering_complete
        or new.collection_closed_at is null
    ) then
        raise exception 'Collection is incomplete';
    end if;

    return new;
end;
$$;

create trigger vera_guard_collection_completion
before update on public.realtime_sessions
for each row execute function public.vera_guard_collection_completion();

revoke all on function
    public.vera_claim_collector(uuid),
    public.vera_collector_heartbeat(uuid, uuid),
    public.vera_recoverable_collectors(),
    public.vera_request_realtime_stop(uuid),
    public.vera_collect_node(uuid, text, text, boolean, text, text),
    public.vera_collect_turn(
        uuid, text, text, integer, text, boolean, text, text, integer
    ),
    public.vera_collect_item(uuid, jsonb, boolean, text, text, boolean),
    public.vera_order_collected_turns(uuid),
    public.vera_collect_events(uuid, uuid, jsonb, boolean),
    public.vera_finish_collection(uuid, uuid, text, text, boolean),
    public.vera_guard_collection_completion()
from public, anon, authenticated, service_role;

grant execute on function
    public.vera_claim_collector(uuid),
    public.vera_collector_heartbeat(uuid, uuid),
    public.vera_recoverable_collectors(),
    public.vera_request_realtime_stop(uuid),
    public.vera_collect_events(uuid, uuid, jsonb, boolean),
    public.vera_finish_collection(uuid, uuid, text, text, boolean)
to service_role;

notify pgrst, 'reload schema';

-- ===== Original migration: database/13_scenario_estimated_time.sql =====

-- Adds the scenario's estimated length in whole minutes.
-- The Student Portal shows it as "Duration"; the API calls it estimatedTime.
-- Safe on the live database: existing scenarios get 0 (unknown).
alter table public.scenarios
    add column if not exists estimated_time integer not null default 0
        check (estimated_time >= 0);

-- ===== Original migration: database/14_realtime_ordering_fix.sql =====

create or replace function public.vera_collect_node(
    p_session uuid,
    p_item text,
    p_role text default null,
    p_known boolean default false,
    p_previous text default null,
    p_response text default null
)
returns void
language plpgsql
set search_path = pg_catalog
as $$
begin
    if p_item is null or length(p_item) not between 1 and 256 then
        raise exception 'Invalid item identifier';
    end if;

    insert into public.realtime_conversation_items(
        session_id, item_id, first_seen, role,
        previous_known, previous_item_id, response_id
    )
    select p_session, p_item, coalesce(max(first_seen), -1) + 1,
           p_role, p_known, p_previous, p_response
    from public.realtime_conversation_items
    where session_id = p_session
    on conflict (session_id, item_id) do update
    set role = coalesce(
            realtime_conversation_items.role,
            excluded.role
        ),
        previous_known =
            realtime_conversation_items.previous_known
            or excluded.previous_known,
        previous_item_id =
            case when excluded.previous_known then
                coalesce(
                    excluded.previous_item_id,
                    realtime_conversation_items.previous_item_id
                )
            else
                realtime_conversation_items.previous_item_id
            end,
        response_id = coalesce(
            excluded.response_id,
            realtime_conversation_items.response_id
        );

    if p_role is not null and exists (
        select 1
        from public.realtime_conversation_items
        where session_id = p_session
          and item_id = p_item
          and role <> p_role
    ) then
        raise exception 'Conflicting item role';
    end if;

    if p_response is not null then
        update public.realtime_transcript_turns
        set response_id = p_response
        where session_id = p_session
          and item_id = p_item
          and response_id is null;
    end if;
end;
$$;

-- Keep this helper private to the database functions.
revoke all on function
    public.vera_collect_node(uuid, text, text, boolean, text, text)
from public, anon, authenticated, service_role;

-- ===== Original migration: database/15_conversation_tree.sql =====

-- Conversation tree (dialogue tree) storage.
--
-- One "conversation" = one practice attempt at an assignment. A student can
-- start as many attempts as they want; each one is its own tree.
-- One "dialogue node" = one line someone said. parent_id points at the line
-- right before it. Two lines with the same parent = a branch (the student
-- rewound and rephrased). Nothing is ever deleted when a student rewinds.
--
-- Matches the frontend ConversationTree / DialogueNode types in
-- frontend/src/types/tree.ts. childrenIds is NOT stored; the backend works it
-- out when it reads the tree.
--
-- How voice lines get here:
--   1. Starting a voice call links the realtime session to a conversation and
--      to the node it continues from (vera_attach_conversation).
--   2. The existing collector saves realtime_transcript_turns as usual.
--   3. After the call's collection closes, vera_build_conversation_nodes copies
--      that call's ordered turns into dialogue_nodes, chained from the start
--      node, and moves the conversation's bookmark (active_node_id) to the end.
--
-- Backend-only, like the other realtime tables: the browser never talks to
-- these directly.

create table public.conversations (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    assignment_id integer not null,
    student_id text not null,
    status text not null default 'in_progress'
        check (status in ('in_progress', 'completed')),
    completed_at timestamptz,
    root_node_id uuid,
    active_node_id uuid,
    foreign key (assignment_id, student_id)
        references public.assignments(id, student_id)
        on delete restrict,
    check ((status = 'completed') = (completed_at is not null))
);

create index conversations_assignment_idx
    on public.conversations(assignment_id, created_at desc);

create table public.dialogue_nodes (
    id uuid primary key default gen_random_uuid(),
    conversation_id uuid not null
        references public.conversations(id) on delete cascade,
    parent_id uuid references public.dialogue_nodes(id) on delete restrict,
    sender text not null check (sender in ('student', 'persona', 'system')),
    text text not null check (octet_length(text) <= 262144),
    created_at timestamptz not null default now(),
    -- 'interrupted' = the line was cut off (the student talked over the
    -- patient, or the call ended mid-sentence).
    status text not null default 'completed'
        check (status in ('completed', 'interrupted')),
    realtime_session_id uuid,
    item_id text,
    check ((parent_id is null) = (sender = 'system')),
    unique (realtime_session_id, item_id)
);

create index dialogue_nodes_conversation_idx
    on public.dialogue_nodes(conversation_id, created_at);
create index dialogue_nodes_parent_idx
    on public.dialogue_nodes(parent_id);

alter table public.conversations
    add foreign key (root_node_id) references public.dialogue_nodes(id)
        deferrable initially deferred,
    add foreign key (active_node_id) references public.dialogue_nodes(id)
        deferrable initially deferred;

-- Which conversation each voice call belongs to, and where in the tree it
-- picks up. Kept in its own table so Will's guarded realtime_sessions table is
-- not altered.
create table public.conversation_sessions (
    session_id uuid primary key
        references public.realtime_sessions(id) on delete cascade,
    conversation_id uuid not null
        references public.conversations(id) on delete cascade,
    start_node_id uuid not null references public.dialogue_nodes(id),
    built_at timestamptz
);

create index conversation_sessions_conversation_idx
    on public.conversation_sessions(conversation_id);

-- Link a realtime session to a conversation.
--   p_conversation null -> start a brand-new attempt (new tree with a root).
--   otherwise           -> continue that attempt from p_from_node, or from
--                          its bookmark when p_from_node is null. Continuing
--                          from an earlier line is how a rewind branches.
-- Safe to retry: a session that is already linked returns its existing link.
-- Returns {"conversationId": ..., "startNodeId": ...}.
create function public.vera_attach_conversation(
    p_session uuid,
    p_conversation uuid default null,
    p_from_node uuid default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    s public.realtime_sessions%rowtype;
    c public.conversations%rowtype;
    link public.conversation_sessions%rowtype;
    start_node uuid;
begin
    select * into s
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found then
        raise exception 'Session not found';
    end if;

    select * into link
    from public.conversation_sessions
    where session_id = p_session;

    if found then
        return jsonb_build_object(
            'conversationId', link.conversation_id,
            'startNodeId', link.start_node_id
        );
    end if;

    if s.status in ('ended', 'failed') then
        raise exception 'Session already ended';
    end if;

    if p_conversation is null then
        if p_from_node is not null then
            raise exception 'A starting line needs its conversation';
        end if;

        insert into public.conversations (assignment_id, student_id)
        values (s.assignment_id, s.student_id)
        returning * into c;

        insert into public.dialogue_nodes (
            conversation_id, parent_id, sender, text, created_at
        ) values (
            c.id, null, 'system', 'Conversation started', c.created_at
        ) returning id into start_node;

        update public.conversations
        set root_node_id = start_node,
            active_node_id = start_node
        where id = c.id;
    else
        select * into c
        from public.conversations
        where id = p_conversation
        for update;

        if not found
           or c.assignment_id <> s.assignment_id
           or c.student_id <> s.student_id then
            raise exception 'Conversation does not belong to this assignment';
        end if;

        -- make sure earlier calls are in the tree before picking a spot
        perform public.vera_build_conversation_nodes(cs.session_id)
        from public.conversation_sessions cs
        where cs.conversation_id = c.id and cs.built_at is null;

        select active_node_id into c.active_node_id
        from public.conversations where id = c.id;

        start_node := coalesce(p_from_node, c.active_node_id);

        if not exists (
            select 1 from public.dialogue_nodes
            where id = start_node and conversation_id = c.id
        ) then
            raise exception 'Starting line is not in this conversation';
        end if;

        update public.conversations
        set active_node_id = start_node,
            updated_at = clock_timestamp()
        where id = c.id;
    end if;

    insert into public.conversation_sessions (
        session_id, conversation_id, start_node_id
    ) values (
        p_session, c.id, start_node
    );

    return jsonb_build_object(
        'conversationId', c.id,
        'startNodeId', start_node
    );
end;
$$;

-- Copy one finished call's transcript into the tree.
-- Does nothing (returns false) until the call's collection has closed, so it
-- is safe to call any time. Returns true once the call's lines are in.
-- Safe to retry: a call is only ever copied once.
create function public.vera_build_conversation_nodes(p_session uuid)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    link public.conversation_sessions%rowtype;
    s public.realtime_sessions%rowtype;
    turn record;
    previous uuid;
    added uuid;
begin
    select * into link
    from public.conversation_sessions
    where session_id = p_session
    for update;

    if not found then
        return false;
    end if;
    if link.built_at is not null then
        return true;
    end if;

    select * into s
    from public.realtime_sessions
    where id = p_session;

    if not found
       or s.status not in ('ended', 'failed')
       or s.collection_closed_at is null then
        return false;
    end if;

    perform 1 from public.conversations
    where id = link.conversation_id
    for update;

    previous := link.start_node_id;

    for turn in
        select item_id, role, text, occurred_at, status
        from public.realtime_transcript_turns
        where session_id = p_session
          and btrim(text) <> ''
        order by sequence_no
    loop
        insert into public.dialogue_nodes (
            conversation_id, parent_id, sender, text, created_at,
            status, realtime_session_id, item_id
        ) values (
            link.conversation_id,
            previous,
            case when turn.role = 'student' then 'student' else 'persona' end,
            btrim(turn.text),
            turn.occurred_at,
            case when turn.status = 'completed' then 'completed'
                 else 'interrupted' end,
            p_session,
            turn.item_id
        )
        on conflict (realtime_session_id, item_id) do nothing
        returning id into added;

        if added is not null then
            previous := added;
        end if;
    end loop;

    update public.conversation_sessions
    set built_at = clock_timestamp()
    where session_id = p_session;

    -- The bookmark only moves if nobody moved it since this call started.
    update public.conversations
    set active_node_id = previous,
        updated_at = clock_timestamp()
    where id = link.conversation_id
      and active_node_id = link.start_node_id;

    return true;
end;
$$;

-- Bring every attempt for an assignment up to date (copies any finished
-- calls that have not been copied yet). Called before reading trees so a
-- missed copy (for example after a server restart) heals itself.
create function public.vera_sync_assignment_conversations(p_assignment integer)
returns void
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    perform public.vera_build_conversation_nodes(cs.session_id)
    from public.conversation_sessions cs
    join public.conversations c on c.id = cs.conversation_id
    where c.assignment_id = p_assignment
      and cs.built_at is null;
end;
$$;

alter table public.conversations enable row level security;
alter table public.dialogue_nodes enable row level security;
alter table public.conversation_sessions enable row level security;

revoke all on public.conversations, public.dialogue_nodes,
    public.conversation_sessions
from public, anon, authenticated, service_role;

grant select, update on public.conversations to service_role;
grant select on public.dialogue_nodes, public.conversation_sessions
to service_role;

revoke all on function
    public.vera_attach_conversation(uuid, uuid, uuid),
    public.vera_build_conversation_nodes(uuid),
    public.vera_sync_assignment_conversations(integer)
from public, anon, authenticated, service_role;

grant execute on function
    public.vera_attach_conversation(uuid, uuid, uuid),
    public.vera_build_conversation_nodes(uuid),
    public.vera_sync_assignment_conversations(integer)
to service_role;

notify pgrst, 'reload schema';

-- ===== Original migration: database/16_classes_modules.sql =====

-- Classes and modules for the Educator Portal (issue #73), plus
-- "End conversation = complete".
--
--   module        = a reusable practice setup: name + scenario + persona.
--   class         = a course section an educator owns, with real students.
--   class_modules = which modules a class has been given.
--
-- Giving a module to a class creates one real assignment per student
-- (assignments.class_id / module_id say where it came from). A student added
-- to a class later automatically gets the class's existing modules.
--
-- Removing a module or student (or deleting a class/module) deletes the
-- matching assignments ONLY if the student has not started them. Assignments
-- with any attempt are kept, so practice history is never lost.
--
-- Every function here is backend-only. The C++ routes check the caller is
-- the educator who owns the class/module (or an admin) before calling them.

-- ---------------------------------------------------------------------------
-- Student emails, so educators can pick real students.
-- New profiles copy their email from Supabase Auth; existing ones backfill.
-- ---------------------------------------------------------------------------

create function public.vera_profile_email()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    if new.auth_user_id is not null and new.email is null then
        select u.email into new.email
        from auth.users u
        where u.id = new.auth_user_id;
    end if;
    return new;
end;
$$;

create trigger vera_profile_email
before insert or update of auth_user_id on public.profiles
for each row execute function public.vera_profile_email();

update public.profiles p
set email = u.email
from auth.users u
where u.id = p.auth_user_id
  and p.email is null;

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

create table public.modules (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    name text not null check (length(btrim(name)) between 1 and 200),
    scenario_id integer not null references public.scenarios(id) on delete restrict,
    persona_id integer not null references public.personas(id) on delete restrict,
    created_by text not null references public.profiles(profile_key) on delete restrict,
    archived_at timestamptz
);

create index modules_owner_idx on public.modules(created_by, created_at desc);

create table public.classes (
    id integer generated always as identity primary key,
    created_at timestamptz not null default now(),
    course_code text not null check (length(btrim(course_code)) between 1 and 100),
    section text not null default '' check (length(section) <= 100),
    owner_id text not null references public.profiles(profile_key) on delete restrict
);

create index classes_owner_idx on public.classes(owner_id, created_at desc);

create table public.class_members (
    class_id integer not null references public.classes(id) on delete cascade,
    student_id text not null references public.profiles(profile_key) on delete restrict,
    added_at timestamptz not null default now(),
    primary key (class_id, student_id)
);

create table public.class_modules (
    class_id integer not null references public.classes(id) on delete cascade,
    module_id integer not null references public.modules(id) on delete cascade,
    assigned_at timestamptz not null default now(),
    primary key (class_id, module_id)
);

alter table public.assignments
    add column class_id integer references public.classes(id) on delete set null,
    add column module_id integer references public.modules(id) on delete set null;

create index assignments_class_module_idx
    on public.assignments(class_id, module_id, student_id);

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

-- True once a student has started this assignment in any way.
create function public.vera_assignment_has_attempts(p_assignment integer)
returns boolean
language sql
stable
security definer
set search_path = pg_catalog
as $$
    select exists (select 1 from public.conversations where assignment_id = p_assignment)
        or exists (select 1 from public.realtime_sessions where assignment_id = p_assignment)
        or exists (select 1 from public.session_results where assignment_id = p_assignment);
$$;

-- Give one student every module their class already has (skips ones they have).
-- Returns how many assignments were created.
create function public.vera_fill_class_assignments(p_class integer, p_student text)
returns integer
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    made integer;
begin
    insert into public.assignments (
        scenario_id, persona_id, student_id, assigned_by, class_id, module_id
    )
    select m.scenario_id, m.persona_id, p_student, c.owner_id, c.id, m.id
    from public.class_modules cm
    join public.classes c on c.id = cm.class_id
    join public.modules m on m.id = cm.module_id
    where cm.class_id = p_class
      and m.archived_at is null
      and not exists (
          select 1 from public.assignments a
          where a.class_id = p_class
            and a.module_id = m.id
            and a.student_id = p_student
            and a.archived_at is null
      );
    get diagnostics made = row_count;
    return made;
end;
$$;

-- Delete matching class assignments nobody has started.
-- Returns {"removed": n, "kept": n}.
create function public.vera_clear_class_assignments(
    p_class integer,
    p_module integer default null,
    p_student text default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    removed integer;
    kept integer;
begin
    delete from public.assignments a
    where a.class_id = p_class
      and (p_module is null or a.module_id = p_module)
      and (p_student is null or a.student_id = p_student)
      and not public.vera_assignment_has_attempts(a.id);
    get diagnostics removed = row_count;

    select count(*) into kept
    from public.assignments a
    where a.class_id = p_class
      and (p_module is null or a.module_id = p_module)
      and (p_student is null or a.student_id = p_student);

    return jsonb_build_object('removed', removed, 'kept', kept);
end;
$$;

-- ---------------------------------------------------------------------------
-- Actions the routes call
-- ---------------------------------------------------------------------------

-- Add a student to a class; they get the class's existing modules.
-- Returns {"created": n}. Safe to repeat.
create function public.vera_add_class_member(p_class integer, p_student text)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    perform 1 from public.classes where id = p_class for update;
    if not found then
        raise exception 'Class not found';
    end if;
    if not exists (
        select 1 from public.profiles
        where profile_key = p_student and role = 'student'
    ) then
        raise exception 'Not a student account';
    end if;

    insert into public.class_members (class_id, student_id)
    values (p_class, p_student)
    on conflict do nothing;

    return jsonb_build_object(
        'created', public.vera_fill_class_assignments(p_class, p_student)
    );
end;
$$;

-- Remove a student from a class. Their unstarted class assignments go away;
-- started ones stay. Returns {"removed": n, "kept": n}.
create function public.vera_remove_class_member(p_class integer, p_student text)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    perform 1 from public.classes where id = p_class for update;
    delete from public.class_members
    where class_id = p_class and student_id = p_student;
    return public.vera_clear_class_assignments(p_class, null, p_student);
end;
$$;

-- Give a module to a whole class: one assignment per student.
-- Returns {"created": n}. Safe to repeat (nobody gets it twice).
create function public.vera_assign_module_to_class(p_class integer, p_module integer)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    made integer := 0;
    member record;
begin
    perform 1 from public.classes where id = p_class for update;
    if not found then
        raise exception 'Class not found';
    end if;
    if not exists (
        select 1 from public.modules where id = p_module and archived_at is null
    ) then
        raise exception 'Module not found';
    end if;

    insert into public.class_modules (class_id, module_id)
    values (p_class, p_module)
    on conflict do nothing;

    for member in
        select student_id from public.class_members where class_id = p_class
    loop
        made := made + public.vera_fill_class_assignments(p_class, member.student_id);
    end loop;

    return jsonb_build_object('created', made);
end;
$$;

-- Take a module away from a class. Unstarted assignments go away; started
-- ones stay. Returns {"removed": n, "kept": n}.
create function public.vera_unassign_module_from_class(p_class integer, p_module integer)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    perform 1 from public.classes where id = p_class for update;
    delete from public.class_modules
    where class_id = p_class and module_id = p_module;
    return public.vera_clear_class_assignments(p_class, p_module, null);
end;
$$;

-- Delete a class. Unstarted assignments go away; started ones stay (they just
-- stop pointing at the class). Returns {"removed": n, "kept": n}.
create function public.vera_delete_class(p_class integer)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    result jsonb;
begin
    perform 1 from public.classes where id = p_class for update;
    if not found then
        raise exception 'Class not found';
    end if;
    result := public.vera_clear_class_assignments(p_class, null, null);
    delete from public.classes where id = p_class;
    return result;
end;
$$;

-- Delete a module: take it away from every class (same keep-if-started rule),
-- then hide it. It's archived, not erased, because kept assignments may still
-- point at it. Returns {"removed": n, "kept": n}.
create function public.vera_delete_module(p_module integer)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    removed integer := 0;
    kept integer := 0;
    one jsonb;
    cm record;
begin
    perform 1 from public.modules where id = p_module for update;
    if not found then
        raise exception 'Module not found';
    end if;

    for cm in
        select class_id from public.class_modules where module_id = p_module
    loop
        one := public.vera_unassign_module_from_class(cm.class_id, p_module);
        removed := removed + (one->>'removed')::integer;
        kept := kept + (one->>'kept')::integer;
    end loop;

    update public.modules set archived_at = clock_timestamp()
    where id = p_module and archived_at is null;

    return jsonb_build_object('removed', removed, 'kept', kept);
end;
$$;

-- "End conversation" = complete. Called after the student presses End and
-- the call has ended. Marks that attempt completed and the assignment
-- completed (an already "reviewed" assignment stays reviewed).
-- A call that failed or was cut off is NOT marked complete.
-- Returns true if anything was marked.
create function public.vera_complete_conversation(p_session uuid)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    link public.conversation_sessions%rowtype;
    s public.realtime_sessions%rowtype;
begin
    select * into s from public.realtime_sessions where id = p_session;
    if not found or s.status <> 'ended' then
        return false;
    end if;

    select * into link from public.conversation_sessions where session_id = p_session;
    if found then
        update public.conversations
        set status = 'completed',
            completed_at = coalesce(completed_at, clock_timestamp()),
            updated_at = clock_timestamp()
        where id = link.conversation_id;
    end if;

    update public.assignments
    set status = 'completed'
    where id = s.assignment_id
      and status in ('assigned', 'in_progress');

    return true;
end;
$$;

-- ---------------------------------------------------------------------------
-- Permissions (backend only, same as the other tables)
-- ---------------------------------------------------------------------------

alter table public.modules enable row level security;
alter table public.classes enable row level security;
alter table public.class_members enable row level security;
alter table public.class_modules enable row level security;

revoke all on public.modules, public.classes, public.class_members, public.class_modules
from public, anon, authenticated, service_role;

grant select, insert, update on public.modules to service_role;
grant select, insert, update on public.classes to service_role;
grant select on public.class_members, public.class_modules to service_role;
revoke all on sequence public.modules_id_seq, public.classes_id_seq
from public, anon, authenticated, service_role;
grant usage, select on sequence public.modules_id_seq, public.classes_id_seq to service_role;

revoke all on function
    public.vera_profile_email(),
    public.vera_assignment_has_attempts(integer),
    public.vera_fill_class_assignments(integer, text),
    public.vera_clear_class_assignments(integer, integer, text),
    public.vera_add_class_member(integer, text),
    public.vera_remove_class_member(integer, text),
    public.vera_assign_module_to_class(integer, integer),
    public.vera_unassign_module_from_class(integer, integer),
    public.vera_delete_class(integer),
    public.vera_delete_module(integer),
    public.vera_complete_conversation(uuid)
from public, anon, authenticated, service_role;

grant execute on function
    public.vera_add_class_member(integer, text),
    public.vera_remove_class_member(integer, text),
    public.vera_assign_module_to_class(integer, integer),
    public.vera_unassign_module_from_class(integer, integer),
    public.vera_delete_class(integer),
    public.vera_delete_module(integer),
    public.vera_complete_conversation(uuid)
to service_role;

notify pgrst, 'reload schema';

-- ===== Original migration: database/17_conversation_resume.sql =====

-- Pause / Resume / Rewind for voice conversations.
--
-- Resume and rewind both start a NEW voice call that continues an existing
-- practice attempt (conversation) from one of its lines:
--   resume -> from the attempt's bookmark (where the student left off)
--   rewind -> from an earlier line the student clicked; their next line
--             becomes a new branch. Nothing is deleted.
-- The backend gives the AI that branch's lines as "conversation so far",
-- so the patient remembers exactly what is on that branch and nothing else.
--
-- Requires 15_conversation_tree.sql.

-- The lines on the path from the top of the tree down to one line, oldest
-- first, for the AI's "conversation so far". Run before a resume/rewind call
-- starts. Returns {"code": ...}:
--   "ok"        -> also "startNodeId" and "lines": [{sender, text}, ...]
--   "saving"    -> the previous call is still being saved; retry shortly
--   "not_found" -> no such attempt for this student and assignment
--   "bad_line"  -> that line isn't in this attempt
create function public.vera_conversation_history(
    p_conversation uuid,
    p_from_node uuid,
    p_student text,
    p_assignment integer
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    c public.conversations%rowtype;
    start_node uuid;
    path jsonb;
begin
    select * into c
    from public.conversations
    where id = p_conversation
      and student_id = p_student
      and assignment_id = p_assignment;

    if not found then
        return jsonb_build_object('code', 'not_found');
    end if;

    -- copy any finished calls into the tree first
    perform public.vera_build_conversation_nodes(cs.session_id)
    from public.conversation_sessions cs
    where cs.conversation_id = c.id and cs.built_at is null;

    if exists (
        select 1 from public.conversation_sessions
        where conversation_id = c.id and built_at is null
    ) then
        return jsonb_build_object('code', 'saving');
    end if;

    select active_node_id into c.active_node_id
    from public.conversations where id = c.id;

    start_node := coalesce(p_from_node, c.active_node_id);

    if not exists (
        select 1 from public.dialogue_nodes
        where id = start_node and conversation_id = c.id
    ) then
        return jsonb_build_object('code', 'bad_line');
    end if;

    with recursive up as (
        select id, parent_id, sender, text, 0 as depth
        from public.dialogue_nodes
        where id = start_node
        union all
        select n.id, n.parent_id, n.sender, n.text, up.depth + 1
        from public.dialogue_nodes n
        join up on n.id = up.parent_id
        where up.depth < 10000
    )
    select coalesce(
        jsonb_agg(
            jsonb_build_object('sender', sender, 'text', text)
            order by depth desc
        ),
        '[]'::jsonb
    ) into path
    from up
    where sender <> 'system';

    return jsonb_build_object(
        'code', 'ok',
        'startNodeId', start_node,
        'lines', path
    );
end;
$$;

-- Same as in 15_conversation_tree.sql, with two changes for continuing an
-- attempt: refuse while an earlier call is still being saved (otherwise its
-- lines could land on the wrong branch), and reopen a completed attempt
-- (pressing End again completes it again).
create or replace function public.vera_attach_conversation(
    p_session uuid,
    p_conversation uuid default null,
    p_from_node uuid default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    s public.realtime_sessions%rowtype;
    c public.conversations%rowtype;
    link public.conversation_sessions%rowtype;
    start_node uuid;
begin
    select * into s
    from public.realtime_sessions
    where id = p_session
    for update;

    if not found then
        raise exception 'Session not found';
    end if;

    select * into link
    from public.conversation_sessions
    where session_id = p_session;

    if found then
        return jsonb_build_object(
            'conversationId', link.conversation_id,
            'startNodeId', link.start_node_id
        );
    end if;

    if s.status in ('ended', 'failed') then
        raise exception 'Session already ended';
    end if;

    if p_conversation is null then
        if p_from_node is not null then
            raise exception 'A starting line needs its conversation';
        end if;

        insert into public.conversations (assignment_id, student_id)
        values (s.assignment_id, s.student_id)
        returning * into c;

        insert into public.dialogue_nodes (
            conversation_id, parent_id, sender, text, created_at
        ) values (
            c.id, null, 'system', 'Conversation started', c.created_at
        ) returning id into start_node;

        update public.conversations
        set root_node_id = start_node,
            active_node_id = start_node
        where id = c.id;
    else
        select * into c
        from public.conversations
        where id = p_conversation
        for update;

        if not found
           or c.assignment_id <> s.assignment_id
           or c.student_id <> s.student_id then
            raise exception 'Conversation does not belong to this assignment';
        end if;

        perform public.vera_build_conversation_nodes(cs.session_id)
        from public.conversation_sessions cs
        where cs.conversation_id = c.id and cs.built_at is null;

        if exists (
            select 1 from public.conversation_sessions
            where conversation_id = c.id and built_at is null
        ) then
            raise exception 'Previous call is still being saved';
        end if;

        select active_node_id into c.active_node_id
        from public.conversations where id = c.id;

        start_node := coalesce(p_from_node, c.active_node_id);

        if not exists (
            select 1 from public.dialogue_nodes
            where id = start_node and conversation_id = c.id
        ) then
            raise exception 'Starting line is not in this conversation';
        end if;

        update public.conversations
        set active_node_id = start_node,
            status = 'in_progress',
            completed_at = null,
            updated_at = clock_timestamp()
        where id = c.id;
    end if;

    insert into public.conversation_sessions (
        session_id, conversation_id, start_node_id
    ) values (
        p_session, c.id, start_node
    );

    return jsonb_build_object(
        'conversationId', c.id,
        'startNodeId', start_node
    );
end;
$$;

-- Same as in 15_conversation_tree.sql, with one fix: a call that failed
-- before it ever connected (no call_id) has nothing to collect, so the
-- collector never "closes" it. Treat it as done with no lines; otherwise
-- the attempt would wait on it forever.
create or replace function public.vera_build_conversation_nodes(p_session uuid)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    link public.conversation_sessions%rowtype;
    s public.realtime_sessions%rowtype;
    turn record;
    previous uuid;
    added uuid;
begin
    select * into link
    from public.conversation_sessions
    where session_id = p_session
    for update;

    if not found then
        return false;
    end if;
    if link.built_at is not null then
        return true;
    end if;

    select * into s
    from public.realtime_sessions
    where id = p_session;

    if not found or s.status not in ('ended', 'failed') then
        return false;
    end if;
    if s.collection_closed_at is null
       and not (s.status = 'failed' and s.call_id is null) then
        return false;
    end if;

    perform 1 from public.conversations
    where id = link.conversation_id
    for update;

    previous := link.start_node_id;

    for turn in
        select item_id, role, text, occurred_at, status
        from public.realtime_transcript_turns
        where session_id = p_session
          and btrim(text) <> ''
        order by sequence_no
    loop
        insert into public.dialogue_nodes (
            conversation_id, parent_id, sender, text, created_at,
            status, realtime_session_id, item_id
        ) values (
            link.conversation_id,
            previous,
            case when turn.role = 'student' then 'student' else 'persona' end,
            btrim(turn.text),
            turn.occurred_at,
            case when turn.status = 'completed' then 'completed'
                 else 'interrupted' end,
            p_session,
            turn.item_id
        )
        on conflict (realtime_session_id, item_id) do nothing
        returning id into added;

        if added is not null then
            previous := added;
        end if;
    end loop;

    update public.conversation_sessions
    set built_at = clock_timestamp()
    where session_id = p_session;

    update public.conversations
    set active_node_id = previous,
        updated_at = clock_timestamp()
    where id = link.conversation_id
      and active_node_id = link.start_node_id;

    return true;
end;
$$;

revoke all on function
    public.vera_build_conversation_nodes(uuid),
    public.vera_conversation_history(uuid, uuid, text, integer),
    public.vera_attach_conversation(uuid, uuid, uuid)
from public, anon, authenticated, service_role;

grant execute on function
    public.vera_build_conversation_nodes(uuid),
    public.vera_conversation_history(uuid, uuid, text, integer),
    public.vera_attach_conversation(uuid, uuid, uuid)
to service_role;

notify pgrst, 'reload schema';

commit;
