-- =============================================================
-- NDF Tracker — Schéma Supabase
-- À exécuter dans SQL Editor de Supabase (une seule fois)
-- =============================================================

create table if not exists notes_de_frais (
    id              uuid primary key default gen_random_uuid(),
    created_at      timestamptz not null default now(),
    date_facture    date not null,
    fournisseur     text not null,
    description     text,
    categorie       text not null default 'Autre',
    montant_ttc     numeric(10,2) not null,
    montant_tva     numeric(10,2) default 0,
    devise          text not null default 'EUR',
    moyen_paiement  text not null default 'CB perso',
    url_justificatif text,
    nom_fichier     text,
    -- Rapprochement bancaire
    statut          text not null default 'A rapprocher',  -- 'A rapprocher' | 'Rapproché' | 'Remboursé'
    ref_releve      text,                                   -- libellé / réf de la ligne du relevé
    date_releve     date,
    commentaire     text
);

create index if not exists idx_ndf_date on notes_de_frais (date_facture desc);
create index if not exists idx_ndf_statut on notes_de_frais (statut);

-- Bucket de stockage des justificatifs (photos / PDF)
insert into storage.buckets (id, name, public)
values ('justificatifs', 'justificatifs', true)
on conflict (id) do nothing;

-- Politiques d'accès (app mono-utilisateur avec clé service ou anon)
-- Si tu utilises la clé anon, autorise lecture/écriture sur le bucket :
create policy "upload justificatifs" on storage.objects
    for insert with check (bucket_id = 'justificatifs');
create policy "lecture justificatifs" on storage.objects
    for select using (bucket_id = 'justificatifs');

-- RLS sur la table : app perso -> accès complet via anon key
alter table notes_de_frais enable row level security;
create policy "acces complet ndf" on notes_de_frais
    for all using (true) with check (true);
