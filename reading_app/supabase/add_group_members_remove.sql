-- Run ONCE if the project already has the group schema. Lets the group owner remove members.
-- Fresh projects get the same policy from schema.sql.

drop policy if exists group_members_owner_remove on public.group_members;
create policy group_members_owner_remove on public.group_members
  for delete to authenticated
  using (
    exists (
      select 1 from public.groups g
      where g.id = group_id and g.owner_id = auth.uid()
    )
  );
