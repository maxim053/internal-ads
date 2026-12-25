-- Идемпотентная схема PostgreSQL для сервиса сравнения карточек WB (BaseWork).

create table if not exists public.compare_reports (
  id bigint generated always as identity primary key,
  title text not null,
  source_filename text not null,
  source_format text not null check (source_format in ('csv', 'xlsx')),
  content_hash text not null unique,
  our_article_id bigint not null check (our_article_id > 0),
  period_label text not null default '',
  prev_period_label text not null default '',
  period_start date,
  period_end date,
  report_date date not null,
  articles_count integer not null default 0 check (articles_count >= 0),
  queries_count integer not null default 0 check (queries_count >= 0),
  warehouses_count integer not null default 0 check (warehouses_count >= 0),
  payload jsonb not null,
  review_context jsonb not null default '{}'::jsonb,
  ads_stats jsonb not null default '{}'::jsonb,
  created_by text not null default 'local',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.compare_reports add column if not exists review_context jsonb not null default '{}'::jsonb;
alter table public.compare_reports add column if not exists ads_stats jsonb not null default '{}'::jsonb;

create table if not exists public.article_review_profiles (
  nm_id bigint primary key check (nm_id > 0),
  owner text not null default '',
  role_profile text not null default 'content_ads' check (role_profile in ('content_ads', 'full_owner')),
  photo_confirmed_ok boolean not null default false,
  target_drr_pct numeric(6,2),
  excluded_queries jsonb not null default '[]'::jsonb,
  updated_at timestamptz not null default now()
);

create index if not exists compare_reports_timeline_idx
  on public.compare_reports (report_date desc, created_at desc);

create index if not exists compare_reports_our_article_idx
  on public.compare_reports (our_article_id, report_date desc, created_at desc);

create table if not exists public.compare_report_articles (
  id bigint generated always as identity primary key,
  report_id bigint not null references public.compare_reports(id) on delete cascade,
  nm_id bigint not null check (nm_id > 0),
  report_date date not null,
  period_start date,
  period_end date,
  position_order integer not null check (position_order >= 0),
  is_our boolean not null default false,
  brand text not null default '',
  name text not null default '',
  subject text not null default '',
  category text not null default '',
  promo text not null default '',
  card_created_label text not null default '',
  price_min numeric(12,2),
  price_max numeric(12,2),
  price_median numeric(12,2),
  card_rating numeric(4,2),
  review_rating numeric(4,2),
  reviews_count integer,
  avg_position numeric(10,2),
  delivery_hours numeric(10,2),
  impressions integer,
  clicks integer,
  ctr numeric(8,2),
  carts integer,
  cr_cart numeric(8,2),
  orders integer,
  cr_order numeric(8,2),
  buyouts integer,
  buyout_pct numeric(8,2),
  cancels integer,
  photo_count integer,
  has_video boolean,
  desc_len integer,
  specs_filled integer,
  wb_stock_total integer,
  own_stock_total integer,
  avg_daily_orders numeric(10,2),
  metrics_json jsonb not null default '{}'::jsonb,
  unique (report_id, nm_id)
);

-- Идемпотентное добавление колонок дат для уже существующих таблиц.
alter table public.compare_report_articles add column if not exists report_date date;
alter table public.compare_report_articles add column if not exists period_start date;
alter table public.compare_report_articles add column if not exists period_end date;

update public.compare_report_articles a
set
  report_date = coalesce(a.report_date, r.report_date),
  period_start = coalesce(a.period_start, r.period_start),
  period_end = coalesce(a.period_end, r.period_end)
from public.compare_reports r
where r.id = a.report_id
  and a.report_date is null;

do $$
begin
  if exists (
    select 1
    from information_schema.columns
    where table_schema = 'public'
      and table_name = 'compare_report_articles'
      and column_name = 'report_date'
      and is_nullable = 'YES'
  ) then
    alter table public.compare_report_articles alter column report_date set not null;
  end if;
end $$;

-- Индекс на внешний ключ и составной индекс по артикулу и дате снимка.
create index if not exists compare_report_articles_report_id_idx
  on public.compare_report_articles (report_id, position_order);

create index if not exists compare_report_articles_nm_id_report_idx
  on public.compare_report_articles (nm_id, report_id desc);

create index if not exists compare_report_articles_nm_date_idx
  on public.compare_report_articles (nm_id, report_date desc, report_id desc);

create table if not exists public.wb_card_cache (
  nm_id bigint primary key check (nm_id > 0),
  basket text not null,
  vol integer not null,
  part integer not null,
  photo_count integer not null default 0,
  has_video boolean not null default false,
  desc_len integer not null default 0,
  title_text text not null default '',
  description_text text not null default '',
  options_json jsonb not null default '[]'::jsonb,
  cover_signature text not null default '',
  fetched_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.wb_card_cache add column if not exists cover_signature text not null default '';
alter table public.wb_card_cache add column if not exists brand_name text not null default '';
alter table public.wb_card_cache add column if not exists supplier_id bigint;
alter table public.wb_card_cache add column if not exists supplier_name text not null default '';
alter table public.wb_card_cache add column if not exists title_text text not null default '';
alter table public.wb_card_cache add column if not exists description_text text not null default '';

create table if not exists public.our_brands (
  brand_key text primary key,
  brand_name text not null,
  supplier_id bigint,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

alter table public.our_brands add column if not exists active boolean not null default true;

create table if not exists public.compare_presets (
  id bigint generated always as identity primary key,
  name text not null unique,
  our_article_id bigint not null check (our_article_id > 0),
  competitor_ids bigint[] not null default '{}',
  auto_track_daily boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists compare_presets_our_art_idx
  on public.compare_presets (our_article_id);

create table if not exists public.daily_article_snapshots (
  id bigint generated always as identity primary key,
  nm_id bigint not null check (nm_id > 0),
  metric_date date not null,
  brand text not null default '',
  is_our boolean not null default false,
  photo_count integer,
  has_video boolean,
  desc_len integer,
  specs_filled integer,
  cover_signature text,
  cover_changed boolean not null default false,
  desc_delta integer,
  specs_delta integer,
  price_avg numeric(12,2),
  clicks integer,
  carts integer,
  cr_cart numeric(8,2),
  orders integer,
  cr_order numeric(8,2),
  buyouts integer,
  buyout_pct numeric(8,2),
  cancels integer,
  wb_stock_total integer,
  own_stock_total integer,
  sources text[] not null default '{}',
  updated_at timestamptz not null default now(),
  unique (nm_id, metric_date)
);

create index if not exists daily_article_snapshots_nm_date_idx
  on public.daily_article_snapshots (nm_id, metric_date desc);

create index if not exists daily_article_snapshots_date_idx
  on public.daily_article_snapshots (metric_date desc, nm_id);

create table if not exists public.bw_attempts (
  attempt text primary key,
  channel text not null,
  verifier text not null,
  expires_at timestamptz not null
);

create index if not exists bw_attempts_expires_idx
  on public.bw_attempts (expires_at);

create table if not exists public.bw_sessions (
  token_hash text primary key,
  subject uuid not null,
  identity_json jsonb not null,
  expires_at timestamptz not null
);

create index if not exists bw_sessions_expires_idx
  on public.bw_sessions (expires_at);
