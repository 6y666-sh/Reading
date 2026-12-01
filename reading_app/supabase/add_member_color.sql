-- Run ONCE if the project already has the group schema. Each member can have a color in a group.
-- Members change their own color; the group owner can change anyone's.

alter table public.group_members
  add column if not exists color text check (color is null or color ~ '^#[0-9A-Fa-f]{6}$');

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
