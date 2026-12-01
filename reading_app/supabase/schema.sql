-- 내 서재: Supabase schema, row-level security, and helper functions (group-based version).
-- Fresh project: run this whole file once in Supabase > SQL Editor.
-- Existing project from the friend-based version: run supabase/reset_old.sql first, then this file.
-- Login uses Supabase Auth (email + password).

-- Profiles (one per auth user) ------------------------------------------------

create table if not exists public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  nickname text not null check (char_length(nickname) between 1 and 20),
  avatar_url text not null default '' check (char_length(avatar_url) <= 500),
  created_at timestamptz not null default now()
);

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  insert into public.profiles (id, nickname)
  values (
    new.id,
    left(coalesce(new.raw_user_meta_data->>'nickname', split_part(new.email, '@', 1)), 20)
  );
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- Groups (모임) -----------------------------------------------------------------

create table if not exists public.groups (
  id bigint generated always as identity primary key,
  name text not null check (char_length(name) between 1 and 30),
  owner_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  cover_color text not null default '#1F6F6B' check (cover_color ~ '^#[0-9A-Fa-f]{6}$'),
  cover_emoji text not null default '📚' check (char_length(cover_emoji) between 1 and 8),
  cover_image_url text not null default '' check (char_length(cover_image_url) <= 500),
  created_at timestamptz not null default now()
);

create table if not exists public.group_members (
  group_id bigint not null references public.groups(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade,
  joined_at timestamptz not null default now(),
  color text check (color is null or color ~ '^#[0-9A-Fa-f]{6}$'),
  primary key (group_id, user_id)
);

create table if not exists public.group_invites (
  code text primary key default replace(gen_random_uuid()::text, '-', ''),
  group_id bigint not null references public.groups(id) on delete cascade,
  inviter_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default (now() + interval '7 days')
);

-- Helper: is the logged-in user a member of this group? (avoids policy recursion)
create or replace function public.is_group_member(gid bigint)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1 from public.group_members gm
    where gm.group_id = gid and gm.user_id = auth.uid()
  );
$$;

-- Books (personal 서재) -----------------------------------------------------------

create table if not exists public.books (
  id bigint generated always as identity primary key,
  owner_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  title text not null check (char_length(title) between 1 and 200),
  author text not null default '' check (char_length(author) <= 200),
  publisher text not null default '' check (char_length(publisher) <= 200),
  isbn text not null default '' check (char_length(isbn) <= 20),
  thumbnail_url text not null default '' check (char_length(thumbnail_url) <= 500),
  total_pages int not null check (total_pages between 1 and 10000),
  group_id bigint references public.groups(id) on delete cascade,
  created_at timestamptz not null default now()
);
create index if not exists books_group_id_idx on public.books(group_id);

-- Memos (감상평, posted into one group) ----------------------------------------------

create table if not exists public.memos (
  id bigint generated always as identity primary key,
  user_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  book_id bigint not null references public.books(id) on delete cascade,
  group_id bigint not null references public.groups(id) on delete cascade,
  page int not null check (page > 0),
  quote text check (quote is null or char_length(quote) <= 300),
  body text not null check (char_length(body) between 1 and 5000),
  created_at timestamptz not null default now()
);

create or replace function public.check_memo_page()
returns trigger
language plpgsql
as $$
declare
  total int;
begin
  select total_pages into total from public.books where id = new.book_id;
  if total is null or new.page > total then
    raise exception '페이지 번호는 1부터 % 사이여야 합니다.', total;
  end if;
  return new;
end;
$$;

drop trigger if exists memo_page_check on public.memos;
create trigger memo_page_check
  before insert or update of page, book_id on public.memos
  for each row execute function public.check_memo_page();

-- A memo must be posted into the same group as its book.

create or replace function public.check_memo_group()
returns trigger
language plpgsql
as $$
declare
  book_group bigint;
begin
  select group_id into book_group from public.books where id = new.book_id;
  if book_group is distinct from new.group_id then
    raise exception '이 책은 다른 모임의 책입니다.';
  end if;
  return new;
end;
$$;

drop trigger if exists memo_group_check on public.memos;
create trigger memo_group_check
  before insert or update of book_id, group_id on public.memos
  for each row execute function public.check_memo_group();

-- Replies (one level: a reply belongs to a memo) -------------------------------

create table if not exists public.replies (
  id bigint generated always as identity primary key,
  memo_id bigint not null references public.memos(id) on delete cascade,
  user_id uuid not null default auth.uid() references public.profiles(id) on delete cascade,
  body text not null check (char_length(body) between 1 and 2000),
  created_at timestamptz not null default now(),
  parent_id bigint references public.replies(id) on delete cascade
);
create index if not exists replies_parent_idx on public.replies(parent_id);

-- Row-level security -----------------------------------------------------------

alter table public.profiles enable row level security;
alter table public.groups enable row level security;
alter table public.group_members enable row level security;
alter table public.group_invites enable row level security;
alter table public.books enable row level security;
alter table public.memos enable row level security;
alter table public.replies enable row level security;

-- profiles: logged-in users can read nicknames; only I can change mine.
drop policy if exists profiles_read on public.profiles;
create policy profiles_read on public.profiles
  for select to authenticated using (true);

drop policy if exists profiles_update_own on public.profiles;
create policy profiles_update_own on public.profiles
  for update to authenticated using (id = auth.uid()) with check (id = auth.uid());

-- groups: members can see their groups; only the owner can change or delete. Creating goes through create_group().
drop policy if exists groups_member_read on public.groups;
create policy groups_member_read on public.groups
  for select to authenticated using (public.is_group_member(id));

drop policy if exists groups_owner_update on public.groups;
create policy groups_owner_update on public.groups
  for update to authenticated using (owner_id = auth.uid()) with check (owner_id = auth.uid());

drop policy if exists groups_owner_delete on public.groups;
create policy groups_owner_delete on public.groups
  for delete to authenticated using (owner_id = auth.uid());

-- group_members: members see who else is in their group; I can leave. Joining goes through join_group().
drop policy if exists group_members_read on public.group_members;
create policy group_members_read on public.group_members
  for select to authenticated using (user_id = auth.uid() or public.is_group_member(group_id));

drop policy if exists group_members_leave on public.group_members;
create policy group_members_leave on public.group_members
  for delete to authenticated using (user_id = auth.uid());

-- group_members: the owner can remove members.
drop policy if exists group_members_owner_remove on public.group_members;
create policy group_members_owner_remove on public.group_members
  for delete to authenticated
  using (
    exists (
      select 1 from public.groups g
      where g.id = group_id and g.owner_id = auth.uid()
    )
  );

-- group_members: a member changes their own color; the owner can change anyone's.
drop policy if exists group_members_update_color on public.group_members;
create policy group_members_update_color on public.group_members
  for update to authenticated
  using (
    user_id = auth.uid()
    or exists (select 1 from public.groups g where g.id = group_members.group_id and g.owner_id = auth.uid())
  )
  with check (
    user_id = auth.uid()
    or exists (select 1 from public.groups g where g.id = group_members.group_id and g.owner_id = auth.uid())
  );

-- group_invites: members can create and see invites for their group.
drop policy if exists group_invites_member_read on public.group_invites;
create policy group_invites_member_read on public.group_invites
  for select to authenticated using (public.is_group_member(group_id));

drop policy if exists group_invites_member_create on public.group_invites;
create policy group_invites_member_create on public.group_invites
  for insert to authenticated
  with check (inviter_id = auth.uid() and public.is_group_member(group_id));

-- books: group members can read their group's books; only the registering user can change or delete them.
drop policy if exists books_owner_all on public.books;
drop policy if exists books_read on public.books;
drop policy if exists books_owner_write on public.books;
drop policy if exists books_insert_own on public.books;
drop policy if exists books_update_own on public.books;
drop policy if exists books_delete_own on public.books;

create policy books_read on public.books
  for select to authenticated
  using (owner_id = auth.uid() or (group_id is not null and public.is_group_member(group_id)));

create policy books_insert_own on public.books
  for insert to authenticated
  with check (owner_id = auth.uid() and (group_id is null or public.is_group_member(group_id)));

create policy books_update_own on public.books
  for update to authenticated
  using (owner_id = auth.uid())
  with check (owner_id = auth.uid());

create policy books_delete_own on public.books
  for delete to authenticated
  using (owner_id = auth.uid());

-- memos: I can read my memos and memos posted in my groups. I can post on my own books, into a group I'm in.
drop policy if exists memos_read on public.memos;
create policy memos_read on public.memos
  for select to authenticated using (user_id = auth.uid() or public.is_group_member(group_id));

drop policy if exists memos_insert_own on public.memos;
create policy memos_insert_own on public.memos
  for insert to authenticated
  with check (
    user_id = auth.uid()
    and public.is_group_member(group_id)
    and exists (
      select 1 from public.books b
      where b.id = memos.book_id and b.group_id = memos.group_id and public.is_group_member(b.group_id)
    )
  );

drop policy if exists memos_update_own on public.memos;
create policy memos_update_own on public.memos
  for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists memos_delete_own on public.memos;
create policy memos_delete_own on public.memos
  for delete to authenticated using (user_id = auth.uid());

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

-- replies: readable if I can see the memo; I can reply only to memos I can see.
drop policy if exists replies_read on public.replies;
create policy replies_read on public.replies
  for select to authenticated
  using (exists (
    select 1 from public.memos m
    where m.id = memo_id and (m.user_id = auth.uid() or public.is_group_member(m.group_id))
  ));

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

drop policy if exists replies_delete_own on public.replies;
create policy replies_delete_own on public.replies
  for delete to authenticated using (user_id = auth.uid());

-- Functions the app calls -----------------------------------------------------------

-- Create a group and make me its first member.
create or replace function public.create_group(p_name text)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  g public.groups%rowtype;
begin
  if auth.uid() is null then
    raise exception '로그인이 필요합니다.';
  end if;
  insert into public.groups (name, owner_id) values (trim(p_name), auth.uid())
    returning * into g;
  insert into public.group_members (group_id, user_id) values (g.id, auth.uid());
  return jsonb_build_object('id', g.id, 'name', g.name, 'owner_id', g.owner_id,
    'cover_color', g.cover_color, 'cover_emoji', g.cover_emoji);
end;
$$;

-- Join a group with an invite code (codes can be used by several people until they expire).
create or replace function public.join_group(p_code text)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  inv public.group_invites%rowtype;
  g public.groups%rowtype;
begin
  if auth.uid() is null then
    raise exception '로그인이 필요합니다.';
  end if;
  select * into inv from public.group_invites where code = p_code;
  if not found then
    raise exception '초대 코드를 찾을 수 없습니다.';
  end if;
  if inv.expires_at < now() then
    raise exception '만료된 초대 코드입니다.';
  end if;
  select * into g from public.groups where id = inv.group_id;
  insert into public.group_members (group_id, user_id) values (g.id, auth.uid())
    on conflict do nothing;
  return jsonb_build_object('id', g.id, 'name', g.name, 'owner_id', g.owner_id,
    'cover_color', g.cover_color, 'cover_emoji', g.cover_emoji);
end;
$$;

-- Feed for one group: its memos, newest first. Only for members of that group.
create or replace function public.feed_memos(p_group_id bigint)
returns table (
  id bigint,
  user_id uuid,
  book_id bigint,
  group_id bigint,
  page int,
  quote text,
  body text,
  created_at timestamptz,
  book_title text,
  author_nickname text
)
language sql
stable
security definer
set search_path = public
as $$
  select m.id, m.user_id, m.book_id, m.group_id, m.page, m.quote, m.body, m.created_at,
         b.title, p.nickname
  from public.memos m
  join public.books b on b.id = m.book_id
  join public.profiles p on p.id = m.user_id
  where m.group_id = p_group_id and public.is_group_member(p_group_id)
  order by m.created_at desc, m.id desc
  limit 200;
$$;

-- Group cover photos (storage bucket and owner-only policies).
alter table public.groups
  add column if not exists cover_image_url text not null default ''
    check (char_length(cover_image_url) <= 500);

-- Anyone may read cover photos (needed for the upload to read the saved row back).
drop policy if exists group_covers_public_read on storage.objects;
create policy group_covers_public_read on storage.objects
  for select to public
  using (bucket_id = 'group-covers');

-- Public storage bucket for cover photos: 2 MB max, JPG / PNG / WEBP only.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('group-covers', 'group-covers', true, 2097152, array['image/jpeg', 'image/png', 'image/webp'])
on conflict (id) do update
  set public = excluded.public,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

-- Only the owner of a group can add, replace or remove its cover photo.
-- Files are stored under "<group id>/<file name>", so the first folder tells which group they belong to.
drop policy if exists group_covers_owner_insert on storage.objects;
create policy group_covers_owner_insert on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'group-covers'
    and exists (
      select 1 from public.groups g
      where g.id::text = (storage.foldername(name))[1] and g.owner_id = auth.uid()
    )
  );

drop policy if exists group_covers_owner_update on storage.objects;
create policy group_covers_owner_update on storage.objects
  for update to authenticated
  using (
    bucket_id = 'group-covers'
    and exists (
      select 1 from public.groups g
      where g.id::text = (storage.foldername(name))[1] and g.owner_id = auth.uid()
    )
  );

drop policy if exists group_covers_owner_delete on storage.objects;
create policy group_covers_owner_delete on storage.objects
  for delete to authenticated
  using (
    bucket_id = 'group-covers'
    and exists (
      select 1 from public.groups g
      where g.id::text = (storage.foldername(name))[1] and g.owner_id = auth.uid()
    )
  );

-- Cover photo upload rules (owner check through a helper function).
-- The upload rule now checks ownership with a small helper function, so it no longer depends on
-- the groups table's read rule.

create or replace function public.is_group_owner_folder(folder text)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1 from public.groups g
    where g.id::text = folder and g.owner_id = auth.uid()
  );
$$;

grant execute on function public.is_group_owner_folder(text) to authenticated;

drop policy if exists group_covers_owner_insert on storage.objects;
create policy group_covers_owner_insert on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'group-covers'
    and public.is_group_owner_folder((storage.foldername(name))[1])
  );

drop policy if exists group_covers_owner_update on storage.objects;
create policy group_covers_owner_update on storage.objects
  for update to authenticated
  using (
    bucket_id = 'group-covers'
    and public.is_group_owner_folder((storage.foldername(name))[1])
  );

drop policy if exists group_covers_owner_delete on storage.objects;
create policy group_covers_owner_delete on storage.objects
  for delete to authenticated
  using (
    bucket_id = 'group-covers'
    and public.is_group_owner_folder((storage.foldername(name))[1])
  );

-- Profile photos (storage bucket and own-folder rules).
-- Public storage bucket for profile photos: 2 MB max, JPG / PNG / WEBP only.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('avatars', 'avatars', true, 2097152, array['image/jpeg', 'image/png', 'image/webp'])
on conflict (id) do update
  set public = excluded.public,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

-- Everyone may look at profile photos; each user can add, replace or remove only their own.
-- Files live under "<user id>/<file name>", so the first folder tells whose photo it is.
drop policy if exists avatars_public_read on storage.objects;
create policy avatars_public_read on storage.objects
  for select to public
  using (bucket_id = 'avatars');

drop policy if exists avatars_own_insert on storage.objects;
create policy avatars_own_insert on storage.objects
  for insert to authenticated
  with check (bucket_id = 'avatars' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists avatars_own_update on storage.objects;
create policy avatars_own_update on storage.objects
  for update to authenticated
  using (bucket_id = 'avatars' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists avatars_own_delete on storage.objects;
create policy avatars_own_delete on storage.objects
  for delete to authenticated
  using (bucket_id = 'avatars' and (storage.foldername(name))[1] = auth.uid()::text);

-- Feedback inbox (문의하기): users send and read their own; the worker classifies them.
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

-- Table and function access for logged-in users. Row-level security above decides which rows they see.
grant usage on schema public to authenticated;
grant select, insert, update, delete on all tables in schema public to authenticated;
grant usage, select on all sequences in schema public to authenticated;
grant execute on function public.is_group_member(bigint) to authenticated;
grant execute on function public.create_group(text) to authenticated;
grant execute on function public.join_group(text) to authenticated;
grant execute on function public.feed_memos(bigint) to authenticated;
