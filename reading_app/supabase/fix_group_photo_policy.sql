-- Run ONCE in Supabase > SQL Editor. Fixes "new row violates row-level security policy" when uploading covers.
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
