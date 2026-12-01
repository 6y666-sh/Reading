-- Run this ONCE in Supabase > SQL Editor. Fixes "new row violates row-level security policy" when uploading covers.
-- Storage needs a SELECT rule as well as INSERT: the upload reads the saved row back.
-- Cover photos are public anyway (the bucket is public), so anyone may read them.

drop policy if exists group_covers_public_read on storage.objects;
create policy group_covers_public_read on storage.objects
  for select to public
  using (bucket_id = 'group-covers');
