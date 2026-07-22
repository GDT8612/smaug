# 🐉 Smaug

App de gestion de notes de frais (« Smaug ») — comme le dragon, elle connaît chaque pièce du trésor et repère celle qui manque au relevé : capture photo sur iPhone, drag & drop sur ordinateur,
OCR automatique (API Claude, optionnel), rapprochement bancaire et export Excel.

## Déploiement (même pattern que novawatt-market-hub)

### 1. Supabase
1. Créer un projet (ou réutiliser l'existant).
2. SQL Editor → exécuter `schema.sql` (table + bucket `justificatifs`).
3. Récupérer **Project URL** et **anon key** (Settings → API).

### 2. GitHub
```bash
git init && git add . && git commit -m "NDF Tracker v1"
git remote add origin https://github.com/GDT8612/ndf-tracker.git
git push -u origin main
```

### 3. Streamlit Cloud
1. New app → repo `ndf-tracker` → `app.py`.
2. Settings → Secrets :
```toml
SUPABASE_URL = "https://xxxx.supabase.co"
SUPABASE_KEY = "eyJ..."          # anon key
ANTHROPIC_API_KEY = "sk-ant-..." # optionnel : active l'OCR automatique
```

### 4. iPhone
Ouvrir l'URL de l'app dans Safari → Partager → **« Sur l'écran d'accueil »**.
L'app se lance alors en plein écran comme une app native. L'uploader propose
directement « Prendre une photo », et l'onglet Caméra ouvre l'appareil photo.

## Rapprochement bancaire
Onglet 🏦 : importer le relevé en **PDF** (lecture automatique via l'API Claude —
extraction des opérations au débit, quel que soit le format de la banque) ou en
**CSV** (mapping manuel des colonnes). Puis lancer le matching (montant exact,
date ± N jours) et valider les suggestions une par une. Le statut passe à
« Rapproché » avec la référence du relevé, reprise dans l'export Excel.
⚠️ Le mode PDF nécessite la clé `ANTHROPIC_API_KEY` dans les secrets.

## Export Excel
- Onglet « Notes de frais » : lignes colorées (jaune = à rapprocher, vert = rapproché),
  liens hypertexte vers les justificatifs, filtres automatiques, totaux TTC/TVA,
  colonne d'écart en jours facture ↔ relevé.
- Onglet « Synthèse » : pivot mois × catégorie.

## Remarques
- **HEIC iPhone** : Safari convertit automatiquement en JPEG à l'upload dans la
  plupart des cas ; sinon régler Réglages → Appareil photo → Formats → « Le plus compatible ».
- L'OCR fonctionne aussi sur les factures PDF.
- Sans clé Anthropic, l'app fonctionne en saisie manuelle.

## Multi-utilisateurs (v2)
1. Exécuter `migration_v2_auth.sql` dans SQL Editor (base existante) — pour une
   installation neuve, exécuter `schema.sql` puis la migration.
2. Créer les comptes : **Authentication → Users → Add user** (email + mot de passe,
   cocher « Auto Confirm User »). Pas d'auto-inscription : c'est toi qui crées les accès.
3. Désactiver les inscriptions publiques : **Authentication → Sign In / Up →
   décocher « Allow new users to sign up »**.
4. Donner les droits compta : `insert into admins (email) values ('compta@...');`
   Les admins voient les frais de tous les employés ; chaque employé ne voit que les siens
   (contrôlé par la base elle-même via RLS, pas par l'app).

## Export compta (ZIP)
L'onglet 📊 attribue un **N° de pièce** (P001, P002…) à chaque frais exporté et
produit une archive : `Smaug_Tresor_xxx.xlsx` + dossier `justificatifs/` avec les
fichiers renommés `P001_2026-07-03_Fournisseur.jpg`. La compta croise l'Excel et
les pièces par le numéro, sans dépendre des liens hypertexte.

## v3 — Dépôt centralisé des relevés bancaires
1. Exécuter `migration_v3_releves.sql` dans SQL Editor.
2. Désigner les gestionnaires : `insert into gestionnaires (email) values ('compta@novawatt.com');`
   (les admins ont automatiquement accès à l'onglet 🏛️ Relevés).
3. Workflow : le gestionnaire dépose les relevés PDF/CSV (email du collaborateur deviné
   depuis le nom du fichier `prenom nom xxx.pdf` → `prenom.nom@novawatt.com`, modifiable).
   Le collaborateur voit une bannière à sa connexion, sélectionne le relevé dans l'onglet
   Rapprochement (plus besoin d'upload), traite les suggestions puis clôt le relevé —
   ce qui notifie le gestionnaire (statut dans le suivi + email si configuré).

## Email (optionnel)
Ajouter dans les secrets Streamlit pour activer les notifications par email
(dépôt de relevé → collaborateur ; clôture de rapprochement → gestionnaire) :
```toml
SMTP_HOST = "smtp.office365.com"   # ou smtp.gmail.com…
SMTP_PORT = 587
SMTP_USER = "smaug@novawatt.com"
SMTP_PASSWORD = "..."              # mot de passe d'application
SMTP_FROM = "smaug@novawatt.com"
EMAIL_DOMAIN = "novawatt.com"      # domaine pour deviner prenom.nom@…
```
Sans ces secrets, l'app fonctionne : les notifications restent visibles dans l'interface
(bannière côté collaborateur, tableau de suivi côté gestionnaire).
