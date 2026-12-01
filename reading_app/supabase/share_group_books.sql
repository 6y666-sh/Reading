-- Run ONCE if the project already has the group schema. Books of a group are shared with its members.
-- Members can read the group's books and add 감상평 to them. Only the person who registered a book can edit or delete it.

-- Books: members of the book's group can read it; the registering user can change or delete it.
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

-- Memos: any member of the book's group can add 감상평 to that book, posted into the same group.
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
