-- ai-eval run history: one row per suite run, one row per case result.
-- Applied to the Supabase project with the Supabase MCP / CLI (`supabase db push`).

create table public.eval_runs (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  suite text not null,
  repository text not null,
  git_ref text,
  commit_sha text,
  ci_run_url text,
  total integer not null check (total >= 0),
  passed integer not null check (passed >= 0 and passed <= total),
  pass_rate numeric(5,4) not null check (pass_rate between 0 and 1),
  gate_ok boolean not null,
  hard_failures text[] not null default '{}',
  dataset_hash text,
  summary jsonb not null default '{}'
);
create index eval_runs_suite_created_idx on public.eval_runs (suite, created_at desc);

create table public.eval_case_results (
  id bigint generated always as identity primary key,
  run_id bigint not null references public.eval_runs (id) on delete cascade,
  case_id text not null,
  status text not null check (status in ('passed', 'failed', 'skipped', 'error')),
  gate text not null default 'soft',
  tags text[] not null default '{}',
  detail text,
  latency_ms double precision,
  metrics jsonb not null default '{}',
  unique (run_id, case_id)
);
create index eval_case_results_case_idx on public.eval_case_results (case_id, run_id);

-- Results are public portfolio data: anyone may read, nobody may write through the Data API.
-- CI writes with a direct database connection (SUPABASE_DB_URL secret), which bypasses the API.
alter table public.eval_runs enable row level security;
alter table public.eval_case_results enable row level security;
create policy "eval runs are public" on public.eval_runs for select to anon, authenticated using (true);
create policy "eval case results are public" on public.eval_case_results for select to anon, authenticated using (true);
revoke insert, update, delete, truncate on public.eval_runs, public.eval_case_results from anon, authenticated;

-- Latest run per suite, for a results badge or dashboard
create view public.eval_latest with (security_invoker = true) as
  select distinct on (suite) suite, created_at, repository, commit_sha, total, passed, pass_rate, gate_ok, ci_run_url
  from public.eval_runs
  order by suite, created_at desc;
grant select on public.eval_latest to anon, authenticated;
