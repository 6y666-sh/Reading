-- Run this ONCE in Supabase > SQL Editor if you already ran the earlier schema (friend-based version).
-- It removes the old friend tables and functions. Test data in those tables will be deleted.
-- After this, run supabase/schema.sql.

drop table if exists public.replies cascade;
drop table if exists public.memos cascade;
drop table if exists public.books cascade;
drop table if exists public.friendships cascade;
drop table if exists public.invites cascade;

drop function if exists public.feed_memos();
drop function if exists public.feed_memos(bigint);
drop function if exists public.accept_invite(text);
drop function if exists public.is_me_or_friend(uuid);
