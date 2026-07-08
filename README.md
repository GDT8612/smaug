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
