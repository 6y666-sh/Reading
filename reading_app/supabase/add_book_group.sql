-- Run ONCE if the project already has the group schema. Books now belong to one group (모임).
-- Books registered before this change have no group and will not show in any group's 서재.

alter table public.books
  add column if not exists group_id bigint references public.groups(id) on delete cascade;

create index if not exists books_group_id_idx on public.books(group_id);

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
