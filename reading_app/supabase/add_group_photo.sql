-- Group cover photos. Run ONCE if the project already has the group schema (adds photo covers).
-- Fresh projects get the same content from schema.sql.

alter table public.groups
  add column if not exists cover_image_url text not null default ''
    check (char_length(cover_image_url) <= 500);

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

-- Run this ONCE in Supabase > SQL Editor. Fixes "new row violates row-level security policy" when uploading covers.
-- Storage needs a SELECT rule as well as INSERT: the upload reads the saved row back.
-- Cover photos are public anyway (the bucket is public), so anyone may read them.

drop policy if exists group_covers_public_read on storage.objects;
create policy group_covers_public_read on storage.objects
  for select to public
  using (bucket_id = 'group-covers');
