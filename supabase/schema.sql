-- PNL Dashboard: users, parties and uploaded files.
-- Safe to run more than once. Nothing here deletes data.

create table if not exists public.app_users (
    id            uuid primary key default gen_random_uuid(),
    username      text not null unique
                  check (username = lower(username) and username ~ '^[a-z0-9._-]{3,40}$'),
    display_name  text not null,
    password_hash text not null,
    role          text not null default 'user' check (role in ('admin', 'user')),
    active        boolean not null default true,
    created_at    timestamptz not null default now()
);

create table if not exists public.parties (
    id            uuid primary key default gen_random_uuid(),
    name          text not null check (length(btrim(name)) between 1 and 80),
    profile       text not null default 'ziron'
                  check (profile in ('ziron', 'shopify', 'shiprocket')),
    meta_accounts text not null default '',
    created_by    text not null,
    created_at    timestamptz not null default now()
);
create unique index if not exists parties_name_key on public.parties (lower(btrim(name)));

-- One row per upload. A new upload adds a row; it never replaces an old one.
create table if not exists public.party_files (
    id          bigint generated always as identity primary key,
    party_id    uuid not null references public.parties (id) on delete restrict,
    slot        text not null check (slot in ('orders', 'fship', 'cost', 'shipping')),
    filename    text not null,
    size_bytes  integer not null,
    sha256      text not null,
    content_gz  bytea not null,
    uploaded_by text not null,
    uploaded_at timestamptz not null default now()
);
create index if not exists party_files_latest
    on public.party_files (party_id, slot, id desc);

-- The database itself refuses deletes, whatever the app or a user asks for.
create or replace function public.pnl_block_change() returns trigger
language plpgsql set search_path = '' as $$
begin
    raise exception '% is not allowed on %: PNL data is kept permanently',
        tg_op, tg_table_name;
end $$;

create or replace trigger keep_users   before delete or truncate on public.app_users
    for each statement execute function public.pnl_block_change();
create or replace trigger keep_parties before delete or truncate on public.parties
    for each statement execute function public.pnl_block_change();
create or replace trigger keep_files   before update or delete or truncate on public.party_files
    for each statement execute function public.pnl_block_change();

-- Only the server's secret key may reach these tables. No RLS policy exists,
-- so the public (publishable) key sees nothing.
alter table public.app_users   enable row level security;
alter table public.parties     enable row level security;
alter table public.party_files enable row level security;

revoke all on public.app_users, public.parties, public.party_files
    from public, anon, authenticated, service_role;
grant usage on schema public to service_role;
grant select, insert, update on public.app_users, public.parties to service_role;
grant select, insert on public.party_files to service_role;
