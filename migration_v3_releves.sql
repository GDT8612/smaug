-- =============================================================
-- Smaug — Migration v3 : dépôt centralisé des relevés bancaires
-- À exécuter dans SQL Editor (après la migration v2)
-- =============================================================

-- 1. Gestionnaires : utilisateurs autorisés à déposer des relevés
--    (les admins ont automatiquement le même droit)
create table if not exists gestionnaires (email text primary key);
alter table gestionnaires enable row level security;
create policy "lecture gestionnaires" on gestionnaires for select using (true);

-- Désigne les gestionnaires :
-- insert into gestionnaires (email) values ('compta@novawatt.com');

-- 2. Fonction utilitaire : l'utilisateur courant est-il gestionnaire/admin ?
create or replace function est_gestionnaire() returns boolean
language sql stable security definer as $$
    select exists (select 1 from gestionnaires g where g.email = auth.jwt()->>'email')
        or exists (select 1 from admins a where a.email = auth.jwt()->>'email');
$$;

-- 3. Table des relevés déposés
create table if not exists releves_bancaires (
    id                  uuid primary key default gen_random_uuid(),
    created_at          timestamptz not null default now(),
    uploaded_by         text not null,          -- email du gestionnaire déposant
    user_email          text not null,          -- email du collaborateur concerné
    periode             text,                   -- ex : '2026-07'
    nom_fichier         text,
    storage_path        text not null,
    statut              text not null default 'Nouveau',  -- Nouveau | Vu | Rapproché
    date_rapprochement  timestamptz
);
create index if not exists idx_releves_user on releves_bancaires (user_email, statut);

alter table releves_bancaires enable row level security;

create policy "releves select" on releves_bancaires for select
    using (user_email = auth.jwt()->>'email' or est_gestionnaire());

create policy "releves insert" on releves_bancaires for insert
    with check (est_gestionnaire());

create policy "releves update" on releves_bancaires for update
    using (user_email = auth.jwt()->>'email' or est_gestionnaire());

create policy "releves delete" on releves_bancaires for delete
    using (est_gestionnaire());

-- 4. Bucket de stockage des relevés (PRIVÉ : accessible uniquement
--    via l'app authentifiée, contrairement aux justificatifs)
insert into storage.buckets (id, name, public)
values ('releves', 'releves', false)
on conflict (id) do nothing;

create policy "releves upload" on storage.objects
    for insert to authenticated with check (bucket_id = 'releves');
create policy "releves lecture" on storage.objects
    for select to authenticated using (bucket_id = 'releves');
create policy "releves suppression" on storage.objects
    for delete to authenticated using (bucket_id = 'releves');
