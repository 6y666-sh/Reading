-- Run ONCE if the project already has the group schema. Adds the 문의하기 / 제보 inbox.
-- Users can send a message and read back only their own. The classifier worker (which runs with the
-- project's service key, never inside the app) fills in the classification columns afterwards.

create table if not exists public.feedback (
  id bigint generated always as identity primary key,
  user_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  group_id bigint references public.groups(id) on delete set null,
  body text not null check (char_length(body) between 1 and 2000),
  meta text not null default '' check (char_length(meta) <= 300),
  status text not null default 'received' check (status in ('received', 'classified', 'failed')),
  -- filled in by the worker:
  type text check (type in ('bug', 'question', 'suggestion', 'report', 'other')),
  area text,
  severity int check (severity between 1 and 5),
  answerable boolean,
  summary text,
  suggested_reply text,
  duplicate_of text,
  classification jsonb,
  classify_error text,
  model text,
  variant text,
  cost_usd numeric,
  latency_ms int,
  classified_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists feedback_status_created_idx on public.feedback (status, created_at);
create index if not exists feedback_user_created_idx on public.feedback (user_id, created_at desc);

alter table public.feedback enable row level security;

-- Read: only my own messages (so I can see their status and the reply).
drop policy if exists feedback_read_own on public.feedback;
create policy feedback_read_own on public.feedback
  for select to authenticated using (user_id = auth.uid());

-- Send: only as myself, and only a fresh message: nobody can pre-fill a classification.
drop policy if exists feedback_insert_own on public.feedback;
create policy feedback_insert_own on public.feedback
  for insert to authenticated
  with check (
    user_id = auth.uid()
    and status = 'received'
    and type is null and area is null and severity is null and answerable is null
    and summary is null and suggested_reply is null and duplicate_of is null
    and classification is null and classify_error is null and classified_at is null
    and (group_id is null or public.is_group_member(group_id))
  );

-- No update or delete policy on purpose: the service key (worker) bypasses row-level security.

-- A simple brake against spam: at most 20 messages per user per day.
create or replace function public.limit_feedback_rate()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  if (select count(*) from public.feedback
      where user_id = new.user_id and created_at > now() - interval '1 day') >= 20 then
    raise exception '하루에 보낼 수 있는 문의는 20개까지예요. 내일 다시 보내 주세요.';
  end if;
  return new;
end;
$$;

drop trigger if exists feedback_rate_limit on public.feedback;
create trigger feedback_rate_limit
  before insert on public.feedback
  for each row execute function public.limit_feedback_rate();

grant select, insert on public.feedback to authenticated;
