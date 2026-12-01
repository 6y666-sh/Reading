-- Run this ONCE if your project already has the group schema (adds group covers).
-- Then nothing else is needed. Fresh projects get these columns from schema.sql.

alter table public.groups
  add column if not exists cover_color text not null default '#1F6F6B'
    check (cover_color ~ '^#[0-9A-Fa-f]{6}$');
alter table public.groups
  add column if not exists cover_emoji text not null default '📚'
    check (char_length(cover_emoji) between 1 and 8);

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

