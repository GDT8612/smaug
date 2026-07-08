-- =============================================================
-- Smaug — Migration v2 : authentification multi-utilisateurs
-- À exécuter dans SQL Editor sur ta base EXISTANTE
-- =============================================================

-- 1. Colonnes utilisateur sur les frais
alter table notes_de_frais add column if not exists user_id uuid default auth.uid();
alter table notes_de_frais add column if not exists user_email text;

-- (Optionnel) rattache tes frais déjà saisis à ton compte, une fois créé :
-- update notes_de_frais set user_id = 'TON-UUID', user_email = 'ton@email.fr'
-- where user_id is null;
-- (ton UUID est visible dans Authentication → Users)

-- 2. Table des admins (compta, direction) : ces emails voient TOUS les frais
create table if not exists admins (email text primary key);
alter table admins enable row level security;
create policy "lecture admins" on admins for select using (true);

-- Ajoute les emails compta :
-- insert into admins (email) values ('compta@tasociete.fr'), ('toi@tasociete.fr');

-- 3. Remplacement des policies : chacun ne voit / modifie que SES lignes,
--    les admins voient et modifient tout
drop policy if exists "acces complet ndf" on notes_de_frais;

create policy "ndf select" on notes_de_frais for select
    using (user_id = auth.uid()
           or exists (select 1 from admins a where a.email = auth.jwt()->>'email'));

create policy "ndf insert" on notes_de_frais for insert
    with check (auth.uid() is not null and user_id = auth.uid());

create policy "ndf update" on notes_de_frais for update
    using (user_id = auth.uid()
           or exists (select 1 from admins a where a.email = auth.jwt()->>'email'));

create policy "ndf delete" on notes_de_frais for delete
    using (user_id = auth.uid()
           or exists (select 1 from admins a where a.email = auth.jwt()->>'email'));

-- 4. Storage : upload réservé aux utilisateurs connectés
drop policy if exists "upload justificatifs" on storage.objects;
drop policy if exists "lecture justificatifs" on storage.objects;

create policy "upload justificatifs" on storage.objects
    for insert to authenticated with check (bucket_id = 'justificatifs');
create policy "lecture justificatifs" on storage.objects
    for select using (bucket_id = 'justificatifs');
create policy "suppression justificatifs" on storage.objects
    for delete to authenticated using (bucket_id = 'justificatifs');
