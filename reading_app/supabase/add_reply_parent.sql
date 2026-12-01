-- Run ONCE on an existing project. Lets a reply answer another reply (nested replies).
-- Safe to run more than once.

alter table public.replies
  add column if not exists parent_id bigint references public.replies(id) on delete cascade;

create index if not exists replies_parent_idx on public.replies(parent_id);

-- Checks the parent reply without re-entering the replies policy (avoids "infinite recursion").
create or replace function public.reply_parent_on_memo(p_parent bigint, p_memo bigint)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (select 1 from public.replies p where p.id = p_parent and p.memo_id = p_memo);
$$;

-- A reply may only answer a reply on the same memo.
drop policy if exists replies_insert on public.replies;
create policy replies_insert on public.replies
  for insert to authenticated
  with check (
    user_id = auth.uid()
    and exists (
      select 1 from public.memos m
      where m.id = memo_id and (m.user_id = auth.uid() or public.is_group_member(m.group_id))
    )
    and (
      parent_id is null
      or public.reply_parent_on_memo(parent_id, memo_id)
    )
  );
