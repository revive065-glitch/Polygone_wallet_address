-- ============================================================
--  슈퍼세이브 기록 위키 — Supabase 스키마
--  Supabase 대시보드 > SQL Editor 에 전체 붙여넣고 Run 한 번.
--  다시 실행해도 안전합니다 (idempotent).
-- ============================================================

-- ------------------------------------------------------------
-- 1. 회원 (가입 승인제)
-- ------------------------------------------------------------
create table if not exists public.profiles (
  id          uuid primary key references auth.users(id) on delete cascade,
  email       text,
  display_name text not null default '',
  cafe_nick   text not null default '',          -- 카페 닉네임 (승인 대조용)
  role        text not null default 'pending',   -- pending | member | admin
  note        text default '',
  approved_by uuid references public.profiles(id),
  approved_at timestamptz,
  created_at  timestamptz not null default now()
);
alter table public.profiles enable row level security;

-- 가입하면 프로필 자동 생성 (role = pending)
create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  insert into public.profiles (id, email, display_name)
  values (new.id, new.email, coalesce(new.raw_user_meta_data->>'display_name',''))
  on conflict (id) do nothing;
  return new;
end $$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- 권한 판별 헬퍼 (RLS 안에서 재귀 없이 쓰기 위해 security definer)
create or replace function public.my_role()
returns text language sql stable security definer set search_path = public as $$
  select coalesce((select role from public.profiles where id = auth.uid()), 'anon')
$$;
create or replace function public.is_member()
returns boolean language sql stable as $$ select public.my_role() in ('member','admin') $$;
create or replace function public.is_admin()
returns boolean language sql stable as $$ select public.my_role() = 'admin' $$;

-- ------------------------------------------------------------
-- 2. 타임라인 항목 (= 문서 1개)
-- ------------------------------------------------------------
create table if not exists public.entries (
  id            uuid primary key default gen_random_uuid(),
  slug          text unique not null,
  occurred_on   date,                       -- 정확한 날짜를 알 때
  occurred_text text not null default '',   -- "2024년 말경" 같은 불확실 표기
  sort_key      text generated always as
                (coalesce(to_char(occurred_on,'YYYY-MM-DD'), '9999-'||occurred_text)) stored,
  category      text not null default '기타',
  -- 운영정책 | 정산 | 토큰 | 거래소 | 앱 | 법적 | 기타
  title         text not null,
  body          text not null default '',
  confidence    text not null default 'unverified', -- verified | partial | unverified
  status        text not null default 'published',  -- published | deleted
  rev_no        int  not null default 1,
  created_by    uuid references public.profiles(id),
  created_at    timestamptz not null default now(),
  updated_by    uuid references public.profiles(id),
  updated_at    timestamptz not null default now()
);
alter table public.entries enable row level security;
create index if not exists entries_sort on public.entries(sort_key);
create index if not exists entries_status on public.entries(status);

-- ------------------------------------------------------------
-- 3. 수정 이력 — 추가만 되고 절대 지워지지 않습니다
-- ------------------------------------------------------------
create table if not exists public.entry_revisions (
  id            bigserial primary key,
  entry_id      uuid not null references public.entries(id) on delete cascade,
  rev_no        int not null,
  op            text not null,              -- create | edit | delete | restore | rollback
  occurred_on   date,
  occurred_text text,
  category      text,
  title         text,
  body          text,
  confidence    text,
  status        text,
  edit_summary  text not null default '',
  author_id     uuid references public.profiles(id),
  created_at    timestamptz not null default now(),
  unique (entry_id, rev_no)
);
alter table public.entry_revisions enable row level security;
create index if not exists rev_entry on public.entry_revisions(entry_id, rev_no desc);
create index if not exists rev_recent on public.entry_revisions(created_at desc);

-- 항목이 생기거나 바뀔 때마다 이력을 자동으로 남깁니다.
-- 앱에서 따로 호출할 필요 없습니다.
create or replace function public.log_entry_revision()
returns trigger language plpgsql security definer set search_path = public as $$
declare v_op text; v_rev int;
begin
  if (TG_OP = 'INSERT') then
    v_op := 'create'; v_rev := 1;
    new.rev_no := 1;
    new.created_by := coalesce(new.created_by, auth.uid());
    new.updated_by := new.created_by;
  else
    v_rev := old.rev_no + 1;
    new.rev_no := v_rev;
    new.updated_by := auth.uid();
    new.updated_at := now();
    new.created_by := old.created_by;
    new.created_at := old.created_at;
    if (old.status = 'published' and new.status = 'deleted') then v_op := 'delete';
    elsif (old.status = 'deleted' and new.status = 'published') then v_op := 'restore';
    else v_op := coalesce(nullif(current_setting('app.op', true),''), 'edit');
    end if;
  end if;

  insert into public.entry_revisions
    (entry_id, rev_no, op, occurred_on, occurred_text, category, title, body,
     confidence, status, edit_summary, author_id)
  values
    (new.id, v_rev, v_op, new.occurred_on, new.occurred_text, new.category, new.title,
     new.body, new.confidence, new.status,
     coalesce(nullif(current_setting('app.summary', true),''), ''), auth.uid());

  perform set_config('app.op','',true);
  perform set_config('app.summary','',true);
  return new;
end $$;

drop trigger if exists entries_revision_log on public.entries;
create trigger entries_revision_log
  before insert or update on public.entries
  for each row execute function public.log_entry_revision();

-- 편집 요약을 함께 저장하기 위한 래퍼.
-- 프론트엔드는 update 대신 이 함수를 호출합니다.
create or replace function public.save_entry(
  p_id uuid, p_slug text, p_occurred_on date, p_occurred_text text,
  p_category text, p_title text, p_body text, p_confidence text,
  p_status text, p_summary text, p_op text default 'edit')
returns uuid language plpgsql security definer set search_path = public as $$
declare v_id uuid;
begin
  if not public.is_member() then raise exception '권한이 없습니다'; end if;
  perform set_config('app.summary', coalesce(p_summary,''), true);
  perform set_config('app.op', coalesce(p_op,'edit'), true);
  if p_id is null then
    insert into public.entries
      (slug, occurred_on, occurred_text, category, title, body, confidence, status, created_by)
    values
      (p_slug, p_occurred_on, coalesce(p_occurred_text,''), p_category, p_title,
       coalesce(p_body,''), coalesce(p_confidence,'unverified'),
       coalesce(p_status,'published'), auth.uid())
    returning id into v_id;
  else
    update public.entries set
      slug = p_slug, occurred_on = p_occurred_on, occurred_text = coalesce(p_occurred_text,''),
      category = p_category, title = p_title, body = coalesce(p_body,''),
      confidence = coalesce(p_confidence,'unverified'), status = coalesce(p_status,'published')
    where id = p_id
    returning id into v_id;
  end if;
  return v_id;
end $$;

-- 특정 판으로 되돌리기 — 지우지 않고 새 판으로 덮어씁니다.
create or replace function public.rollback_entry(p_entry uuid, p_rev int, p_summary text)
returns uuid language plpgsql security definer set search_path = public as $$
declare r public.entry_revisions%rowtype;
begin
  if not public.is_member() then raise exception '권한이 없습니다'; end if;
  select * into r from public.entry_revisions where entry_id = p_entry and rev_no = p_rev;
  if not found then raise exception '그 판을 찾을 수 없습니다'; end if;
  perform set_config('app.summary',
    coalesce(nullif(p_summary,''), 'rev '||p_rev||' 로 되돌림'), true);
  perform set_config('app.op', 'rollback', true);
  update public.entries set
    occurred_on = r.occurred_on, occurred_text = r.occurred_text, category = r.category,
    title = r.title, body = r.body, confidence = r.confidence, status = r.status
  where id = p_entry;
  return p_entry;
end $$;

-- ------------------------------------------------------------
-- 4. 증빙 첨부 (이미지 등)
-- ------------------------------------------------------------
create table if not exists public.attachments (
  id          uuid primary key default gen_random_uuid(),
  entry_id    uuid not null references public.entries(id) on delete cascade,
  path        text not null,                -- storage 경로
  mime        text default '',
  bytes       bigint default 0,
  caption     text not null default '',
  source_note text not null default '',     -- 출처: 앱 공지 / 카톡 / 카페글 / 거래소 화면 등
  captured_on date,                         -- 자료에 찍힌 날짜
  status      text not null default 'published',  -- published | deleted
  uploaded_by uuid references public.profiles(id),
  created_at  timestamptz not null default now()
);
alter table public.attachments enable row level security;
create index if not exists att_entry on public.attachments(entry_id);

-- ------------------------------------------------------------
-- 5. RLS — 승인된 회원만 읽고 씁니다. 물리적 삭제는 아무도 못 합니다.
-- ------------------------------------------------------------
drop policy if exists p_self   on public.profiles;
drop policy if exists p_admin  on public.profiles;
drop policy if exists p_upd    on public.profiles;
drop policy if exists p_roster on public.profiles;
create policy p_self   on public.profiles for select using (id = auth.uid());
create policy p_roster on public.profiles for select using (public.is_member());
create policy p_upd    on public.profiles for update using (id = auth.uid() or public.is_admin())
                                           with check (id = auth.uid() or public.is_admin());

drop policy if exists e_read on public.entries;
drop policy if exists e_ins  on public.entries;
drop policy if exists e_upd  on public.entries;
create policy e_read on public.entries for select using (public.is_member());
create policy e_ins  on public.entries for insert with check (public.is_member());
create policy e_upd  on public.entries for update using (public.is_member())
                                        with check (public.is_member());
-- DELETE 정책 없음 = 행을 물리적으로 지울 수 없습니다. status='deleted' 로만 가려집니다.

drop policy if exists r_read on public.entry_revisions;
create policy r_read on public.entry_revisions for select using (public.is_member());
-- INSERT/UPDATE/DELETE 정책 없음 = 트리거(security definer)만 이력을 씁니다.
-- 관리자도 이력을 고치거나 지울 수 없습니다.

drop policy if exists a_read on public.attachments;
drop policy if exists a_ins  on public.attachments;
drop policy if exists a_upd  on public.attachments;
create policy a_read on public.attachments for select using (public.is_member());
create policy a_ins  on public.attachments for insert with check (public.is_member());
create policy a_upd  on public.attachments for update using (public.is_member())
                                            with check (public.is_member());

-- ------------------------------------------------------------
-- 6. 스토리지 — 증빙 이미지 버킷
-- ------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit)
values ('evidence','evidence', false, 20971520)
on conflict (id) do update set public = false, file_size_limit = 20971520;

drop policy if exists s_read on storage.objects;
drop policy if exists s_ins  on storage.objects;
create policy s_read on storage.objects for select
  using (bucket_id = 'evidence' and public.is_member());
create policy s_ins on storage.objects for insert
  with check (bucket_id = 'evidence' and public.is_member());
-- 업로드된 파일도 지울 수 없습니다. attachments.status 로만 가립니다.

-- ------------------------------------------------------------
-- 7. 최근 변경 보기 (작성자 이름 붙여서)
-- ------------------------------------------------------------
create or replace view public.v_recent_changes
with (security_invoker = true) as
select r.id, r.entry_id, r.rev_no, r.op, r.title, r.edit_summary, r.created_at,
       coalesce(nullif(p.display_name,''), nullif(p.cafe_nick,''), '알 수 없음') as author,
       e.slug, e.status as current_status
from public.entry_revisions r
left join public.profiles p on p.id = r.author_id
left join public.entries  e on e.id = r.entry_id
order by r.created_at desc;

-- ------------------------------------------------------------
-- 8. 첫 관리자 지정
--    아래 줄의 이메일을 본인 것으로 바꾸고, 가입을 한 번 마친 뒤 실행하세요.
-- ------------------------------------------------------------
-- update public.profiles set role = 'admin', approved_at = now()
-- where email = '여기에@본인이메일.com';
