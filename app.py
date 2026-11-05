# =============================================================
# 🐉 Smaug — Notes de frais & rapprochement bancaire
# v3 : auth multi-utilisateurs · alertes doublons · modification
#      de frais · dépôt centralisé des relevés bancaires + notifs
# =============================================================
import base64
import io
import json
import re
import unicodedata
import uuid
import zipfile
from datetime import date, datetime

import pandas as pd
import streamlit as st
from supabase import create_client

st.set_page_config(page_title="Smaug", page_icon="🐉", layout="wide")

CATEGORIES = [
    "Restaurant", "Hôtel", "Transport", "Carburant", "Péage / Parking",
    "Train / Avion", "Fournitures", "Téléphonie / IT", "Représentation", "Autre",
]
MOYENS = ["CB perso", "CB pro", "Espèces", "Virement", "Autre"]
STATUTS = ["A rapprocher", "Rapproché", "Remboursé"]
EMAIL_DOMAIN = st.secrets.get("EMAIL_DOMAIN", "novawatt.com")


# ---------- Client Supabase (par session, PAS de cache global) ----------
def get_client():
    if "sb" not in st.session_state:
        st.session_state["sb"] = create_client(
            st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_KEY"]
        )
    return st.session_state["sb"]


sb = get_client()


# ---------- Authentification ----------
def page_login():
    st.title("🐉 Smaug")
    st.caption("Notes de frais & rapprochement bancaire — pas une pièce ne manque au trésor.")
    with st.form("login"):
        email = st.text_input("Email")
        pwd = st.text_input("Mot de passe", type="password")
        if st.form_submit_button("Se connecter", type="primary", use_container_width=True):
            try:
                res = sb.auth.sign_in_with_password({"email": email, "password": pwd})
                sb.postgrest.auth(res.session.access_token)
                st.session_state["user"] = {"id": res.user.id, "email": res.user.email}
                st.rerun()
            except Exception:
                st.error("Email ou mot de passe incorrect.")
    st.stop()


if "user" not in st.session_state:
    page_login()

USER = st.session_state["user"]


# ---------- Rôles ----------
def charger_roles() -> tuple[set, set]:
    try:
        admins = {r["email"] for r in sb.table("admins").select("email").execute().data}
    except Exception:
        admins = set()
    try:
        gest = {r["email"] for r in sb.table("gestionnaires").select("email").execute().data}
    except Exception:
        gest = set()
    return admins, gest


ADMINS, GESTIONNAIRES = charger_roles()
EST_GESTIONNAIRE = USER["email"] in (ADMINS | GESTIONNAIRES)

with st.sidebar:
    role = " · 🏛️ gestionnaire" if EST_GESTIONNAIRE else ""
    st.markdown(f"👤 **{USER['email']}**{role}")
    if st.button("Se déconnecter"):
        try:
            sb.auth.sign_out()
        except Exception:
            pass
        st.session_state.clear()
        st.rerun()


# ---------- Email (optionnel : nécessite les secrets SMTP_*) ----------
def envoyer_email(dest: str, sujet: str, corps: str) -> bool:
    host = st.secrets.get("SMTP_HOST")
    if not host:
        return False
    try:
        import smtplib
        from email.mime.text import MIMEText

        msg = MIMEText(corps, "plain", "utf-8")
        msg["Subject"] = sujet
        msg["From"] = st.secrets.get("SMTP_FROM", st.secrets.get("SMTP_USER"))
        msg["To"] = dest
        with smtplib.SMTP(host, int(st.secrets.get("SMTP_PORT", 587))) as s:
            s.starttls()
            s.login(st.secrets["SMTP_USER"], st.secrets["SMTP_PASSWORD"])
            s.send_message(msg)
        return True
    except Exception:
        return False


# ---------- OCR via API Claude (optionnel) ----------
def ocr_justificatif(file_bytes: bytes, mime: str) -> dict | None:
    api_key = st.secrets.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        b64 = base64.standard_b64encode(file_bytes).decode()
        if mime == "application/pdf":
            content_block = {"type": "document",
                             "source": {"type": "base64", "media_type": mime, "data": b64}}
        else:
            content_block = {"type": "image",
                             "source": {"type": "base64", "media_type": mime, "data": b64}}
        msg = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=500,
            messages=[{
                "role": "user",
                "content": [
                    content_block,
                    {"type": "text", "text": (
                        "Voici un reçu ou une facture. Réponds UNIQUEMENT avec un objet JSON "
                        "(sans backticks, sans texte autour) avec ces clés : "
                        '{"date_facture": "YYYY-MM-DD", "fournisseur": str, '
                        '"montant_ttc": float, "montant_tva": float, '
                        '"categorie": str parmi ' + json.dumps(CATEGORIES) + ", "
                        '"description": str courte}. '
                        "Si une valeur est illisible, mets null."
                    )},
                ],
            }],
        )
        raw = "".join(b.text for b in msg.content if b.type == "text")
        raw = raw.replace("```json", "").replace("```", "").strip()
        return json.loads(raw)
    except Exception as e:
        st.warning(f"OCR indisponible ({e}) — saisie manuelle.")
        return None


# ---------- Extraction relevé PDF via API Claude ----------
def extraire_releve_pdf(file_bytes: bytes) -> pd.DataFrame | None:
    api_key = st.secrets.get("ANTHROPIC_API_KEY")
    if not api_key:
        st.error("Le parsing des relevés PDF nécessite la clé ANTHROPIC_API_KEY "
                 "dans les secrets. Sinon, utilise un relevé CSV.")
        return None
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        b64 = base64.standard_b64encode(file_bytes).decode()
        msg = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=16000,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "document",
                     "source": {"type": "base64", "media_type": "application/pdf",
                                "data": b64}},
                    {"type": "text", "text": (
                        "Voici un relevé de compte bancaire. Extrais TOUTES les opérations "
                        "au DÉBIT (paiements CB, prélèvements, virements émis, retraits). "
                        "Ignore les crédits, le solde et les totaux. "
                        "Réponds UNIQUEMENT avec un tableau JSON (sans backticks, sans texte "
                        "autour) : [{\"date\": \"YYYY-MM-DD\", \"libelle\": str, "
                        "\"montant\": float positif}]. "
                        "Utilise la date d'opération. Si l'année n'apparaît que dans "
                        "l'en-tête du relevé, applique-la aux opérations."
                    )},
                ],
            }],
        )
        raw = "".join(b.text for b in msg.content if b.type == "text")
        raw = raw.replace("```json", "").replace("```", "").strip()
        ops = json.loads(raw)
        df = pd.DataFrame(ops)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["montant"] = pd.to_numeric(df["montant"], errors="coerce").abs()
        df["libelle"] = df["libelle"].astype(str)
        return df.dropna(subset=["date", "montant"])
    except Exception as e:
        st.error(f"Extraction du PDF impossible : {e}")
        return None


# ---------- Stockage & base : notes de frais ----------
def upload_justificatif(file_bytes: bytes, filename: str, mime: str) -> str:
    ext = filename.split(".")[-1].lower() if "." in filename else "jpg"
    path = f"{date.today():%Y/%m}/{uuid.uuid4().hex[:12]}.{ext}"
    sb.storage.from_("justificatifs").upload(path, file_bytes, {"content-type": mime})
    return sb.storage.from_("justificatifs").get_public_url(path)


def inserer_ndf(d: dict):
    d["user_id"] = USER["id"]
    d["user_email"] = USER["email"]
    sb.table("notes_de_frais").insert(d).execute()


def charger_ndf() -> pd.DataFrame:
    res = sb.table("notes_de_frais").select("*").order("date_facture", desc=True).execute()
    df = pd.DataFrame(res.data)
    if not df.empty:
        df["date_facture"] = pd.to_datetime(df["date_facture"]).dt.date
    return df


def supprimer_ndf(row: pd.Series):
    url = row.get("url_justificatif") or ""
    marker = "/justificatifs/"
    if marker in url:
        path = url.split(marker, 1)[1].split("?")[0]
        try:
            sb.storage.from_("justificatifs").remove([path])
        except Exception:
            pass
    sb.table("notes_de_frais").delete().eq("id", row["id"]).execute()


# ---------- Relevés bancaires déposés ----------
def charger_releves(pour_moi: bool = True) -> pd.DataFrame:
    try:
        q = sb.table("releves_bancaires").select("*").order("created_at", desc=True)
        if pour_moi:
            q = q.eq("user_email", USER["email"])
        return pd.DataFrame(q.execute().data)
    except Exception:
        return pd.DataFrame()


def deposer_releve(file_bytes: bytes, filename: str, user_email: str, periode: str):
    ext = filename.split(".")[-1].lower() if "." in filename else "pdf"
    mime = "application/pdf" if ext == "pdf" else "text/csv"
    path = f"{periode}/{uuid.uuid4().hex[:12]}.{ext}"
    sb.storage.from_("releves").upload(path, file_bytes, {"content-type": mime})
    sb.table("releves_bancaires").insert({
        "uploaded_by": USER["email"],
        "user_email": user_email,
        "periode": periode,
        "nom_fichier": filename,
        "storage_path": path,
        "statut": "Nouveau",
    }).execute()
    envoyer_email(
        user_email,
        f"Smaug 🐉 — relevé bancaire {periode} disponible",
        f"Bonjour,\n\nUn relevé bancaire ({filename}, période {periode}) a été déposé "
        f"pour toi dans Smaug par {USER['email']}.\n"
        "Connecte-toi et va dans l'onglet Rapprochement pour le traiter.\n\n— Smaug",
    )


def deviner_email(filename: str) -> str:
    """Devine prenom.nom@domaine depuis le nom de fichier."""
    base = filename.rsplit(".", 1)[0].lower()
    base = unicodedata.normalize("NFD", base).encode("ascii", "ignore").decode()
    stop = {"releve", "releves", "compte", "bancaire", "banque", "cb", "pro", "perso",
            "janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout",
            "septembre", "octobre", "novembre", "decembre"}
    tokens = [t for t in re.findall(r"[a-z]{2,}", base) if t not in stop]
    if len(tokens) >= 2:
        return f"{tokens[0]}.{tokens[1]}@{EMAIL_DOMAIN}"
    return ""


# ---------- Alertes à l'enregistrement ----------
def detecter_alertes(df: pd.DataFrame, d_fact: date, fourn: str, ttc: float) -> list[str]:
    alertes = []
    ecart_jours = abs((date.today() - d_fact).days)
    if ecart_jours > 365:
        alertes.append(
            f"📅 **Date lointaine** : {d_fact:%d/%m/%Y} est à plus d'un an d'aujourd'hui "
            f"({ecart_jours} jours) — vérifie l'année saisie."
        )
    if not df.empty:
        def norm(s):
            return re.sub(r"[^a-z0-9]", "", str(s).lower())

        candidats = df[df["montant_ttc"].astype(float).round(2) == round(float(ttc), 2)]
        for _, r in candidats.iterrows():
            meme_fournisseur = norm(r["fournisseur"]) == norm(fourn)
            date_proche = abs((pd.Timestamp(r["date_facture"]) - pd.Timestamp(d_fact)).days) <= 7
            if meme_fournisseur or date_proche:
                alertes.append(
                    f"👯 **Doublon possible** : {r['fournisseur']} — "
                    f"{float(r['montant_ttc']):.2f} € le "
                    f"{pd.Timestamp(r['date_facture']):%d/%m/%Y} existe déjà dans la base."
                )
    return alertes


def enregistrer_frais(entry: dict, file_bytes, filename, mime):
    url = None
    if file_bytes:
        url = upload_justificatif(file_bytes, filename, mime)
    inserer_ndf({**entry, "url_justificatif": url, "nom_fichier": filename})
    st.session_state.pop("ocr_result", None)
    st.session_state.pop("ocr_file_key", None)


# ---------- Export Excel ----------
def generer_excel(df: pd.DataFrame) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Notes de frais"

    cols = [
        ("N° pièce", "num_piece", 10),
        ("Date facture", "date_facture", 13),
        ("Employé", "user_email", 24),
        ("Fournisseur", "fournisseur", 22),
        ("Description", "description", 28),
        ("Catégorie", "categorie", 16),
        ("Montant TTC", "montant_ttc", 13),
        ("TVA", "montant_tva", 10),
        ("Moyen paiement", "moyen_paiement", 15),
        ("Statut", "statut", 14),
        ("Réf. relevé", "ref_releve", 22),
        ("Date relevé", "date_releve", 13),
        ("Écart (j)", "_ecart", 9),
        ("Commentaire", "commentaire", 32),
        ("Justificatif", "url_justificatif", 12),
    ]
    keys = [k for _, k, _ in cols]
    L = {k: get_column_letter(i) for i, k in enumerate(keys, start=1)}
    idx_link = keys.index("url_justificatif") + 1

    header_fill = PatternFill("solid", fgColor="1F3864")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Border(*[Side(style="thin", color="D0D0D0")] * 4)
    fill_ok = PatternFill("solid", fgColor="E2EFDA")
    fill_todo = PatternFill("solid", fgColor="FFF2CC")

    for j, (titre, _, largeur) in enumerate(cols, start=1):
        c = ws.cell(row=1, column=j, value=titre)
        c.fill, c.font = header_fill, header_font
        c.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(j)].width = largeur

    for i, (_, row) in enumerate(df.iterrows(), start=2):
        for j, (_, key, _) in enumerate(cols, start=1):
            if key == "_ecart":
                ws.cell(row=i, column=j,
                        value=f'=IF({L["date_releve"]}{i}="","",'
                              f'{L["date_releve"]}{i}-{L["date_facture"]}{i})')
                continue
            val = row.get(key)
            if key == "url_justificatif" and val:
                c = ws.cell(row=i, column=j, value="Voir")
                c.hyperlink, c.font = val, Font(color="0563C1", underline="single")
            elif key in ("date_facture", "date_releve") and val:
                ws.cell(row=i, column=j, value=pd.to_datetime(val)).number_format = "DD/MM/YYYY"
            elif key in ("montant_ttc", "montant_tva"):
                ws.cell(row=i, column=j, value=float(val or 0)).number_format = "#,##0.00 €"
            else:
                ws.cell(row=i, column=j, value=val)
        fill = fill_ok if row.get("statut") in ("Rapproché", "Remboursé") else fill_todo
        for j in range(1, len(cols) + 1):
            ws.cell(row=i, column=j).border = thin
            if j != idx_link:
                ws.cell(row=i, column=j).fill = fill

    n = len(df) + 1
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{n}"
    ws.freeze_panes = "A2"

    tot = ws.cell(row=n + 2, column=keys.index("categorie") + 1, value="TOTAL")
    tot.font = Font(bold=True)
    for key in ("montant_ttc", "montant_tva"):
        c = ws.cell(row=n + 2, column=keys.index(key) + 1,
                    value=f"=SUM({L[key]}2:{L[key]}{n})")
        c.font, c.number_format = Font(bold=True), "#,##0.00 €"

    ws2 = wb.create_sheet("Synthèse")
    if not df.empty:
        tmp = df.copy()
        tmp["mois"] = pd.to_datetime(tmp["date_facture"]).dt.strftime("%Y-%m")
        pivot = tmp.pivot_table(index="mois", columns="categorie",
                                values="montant_ttc", aggfunc="sum", fill_value=0)
        pivot["TOTAL"] = pivot.sum(axis=1)
        ws2.append(["Mois"] + list(pivot.columns))
        for cell in ws2[1]:
            cell.fill, cell.font = header_fill, header_font
        for mois, r in pivot.iterrows():
            ws2.append([mois] + [round(v, 2) for v in r])
        for j in range(2, len(pivot.columns) + 2):
            ws2.column_dimensions[get_column_letter(j)].width = 14
            for i in range(2, len(pivot) + 2):
                ws2.cell(row=i, column=j).number_format = "#,##0.00 €"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generer_zip_compta(df: pd.DataFrame, excel_bytes: bytes) -> bytes:
    buf = io.BytesIO()
    horodatage = f"{datetime.now():%Y%m%d}"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"Smaug_Tresor_{horodatage}.xlsx", excel_bytes)
        for _, r in df.iterrows():
            url = r.get("url_justificatif") or ""
            if "/justificatifs/" not in url:
                continue
            path = url.split("/justificatifs/", 1)[1].split("?")[0]
            try:
                data = sb.storage.from_("justificatifs").download(path)
            except Exception:
                continue
            ext = path.split(".")[-1].lower()
            fournisseur = re.sub(r"[^A-Za-z0-9]+", "_", str(r["fournisseur"]))[:25].strip("_")
            nom = f"{r['num_piece']}_{r['date_facture']:%Y-%m-%d}_{fournisseur}.{ext}"
            z.writestr(f"justificatifs/{nom}", data)
    return buf.getvalue()


# ---------- Rapprochement automatique ----------
def rapprocher(df_ndf: pd.DataFrame, df_releve: pd.DataFrame,
               tol_jours: int = 5, tol_montant: float = 0.0) -> dict:
    """Matching NDF ↔ lignes de relevé.
    Retourne suggestions + frais sans ligne bancaire + lignes bancaires sans frais."""
    releve = df_releve.reset_index(drop=True).copy()
    releve["date"] = pd.to_datetime(releve["date"], errors="coerce")
    releve["montant"] = pd.to_numeric(releve["montant"], errors="coerce")
    releve = releve.dropna(subset=["date", "montant"])
    releve["_utilise"] = False
    releve["_deja"] = False

    # Lignes déjà lettrées lors d'un rapprochement précédent : on les retire
    # (ni candidates, ni « orphelines »). Clé : date relevé + libellé, ou date + montant.
    if not df_ndf.empty and "date_releve" in df_ndf:
        deja = df_ndf[df_ndf["statut"].isin(["Rapproché", "Remboursé"])
                      & df_ndf["date_releve"].notna()]
        norm = lambda s: re.sub(r"\s+", " ", str(s)).strip().upper()
        lib_norm = releve["libelle"].map(norm)
        def marquer(m):
            if m.any():
                releve.loc[m[m].index[0], ["_utilise", "_deja"]] = True

        for _, r in deja.iterrows():
            ref = str(r.get("ref_releve") or "")
            segments = SEG_RE.findall(ref)
            if segments:   # lettrage manuel : plusieurs lignes « LIB [AAAA-MM-JJ 12.34] »
                for lib, d_seg, mnt_seg in segments:
                    libre = ((~releve["_utilise"])
                             & (releve["date"].dt.normalize() == pd.Timestamp(d_seg))
                             & ((releve["montant"] - float(mnt_seg)).abs() <= 0.005))
                    m = libre & (lib_norm == norm(lib))
                    marquer(m if m.any() else libre)
                continue
            d_rel = pd.Timestamp(r["date_releve"]).normalize()
            libre = (~releve["_utilise"]) & (releve["date"].dt.normalize() == d_rel)
            m = libre & (lib_norm == norm(ref))
            if not m.any():
                m = libre & ((releve["montant"] - float(r["montant_ttc"])).abs() <= 0.005)
            marquer(m)

    a_traiter = df_ndf[df_ndf["statut"] == "A rapprocher"] if not df_ndf.empty else df_ndf
    suggestions, sans_ligne = [], []
    for _, ndf in a_traiter.iterrows():
        ttc = round(float(ndf["montant_ttc"]), 2)
        d = pd.Timestamp(ndf["date_facture"])
        ecart_mnt = (releve["montant"].round(2) - ttc).abs()
        ecart_j = (releve["date"] - d).dt.days.abs()
        cand = releve[(~releve["_utilise"])
                      & (ecart_mnt <= tol_montant + 0.005)
                      & (ecart_j <= tol_jours)]
        if cand.empty:
            ligne = {"_id": ndf["id"], "Date": d.strftime("%d/%m/%Y"),
                     "Fournisseur": ndf["fournisseur"],
                     "Montant TTC": ttc, "Moyen": ndf.get("moyen_paiement")}
            # Diagnostic : ligne du relevé la plus proche en montant
            if not releve.empty:
                p = releve.loc[ecart_mnt.idxmin()]
                ligne["Plus proche au relevé"] = (f"{p['libelle'][:40]} — {p['montant']:.2f} € "
                                                  f"le {p['date']:%d/%m/%Y}")
                ligne["Écart montant (€)"] = round(float(p["montant"]) - ttc, 2)
                ligne["Écart date (j)"] = int((p["date"] - d).days)
            sans_ligne.append(ligne)
            continue
        # meilleur candidat : montant le plus proche, puis date la plus proche
        score = ecart_mnt[cand.index] * 1000 + ecart_j[cand.index]
        best = releve.loc[score.idxmin()]
        releve.loc[best.name, "_utilise"] = True
        suggestions.append({
            "id": ndf["id"],
            "fournisseur": ndf["fournisseur"],
            "montant": ttc,
            "montant_releve": float(best["montant"]),
            "date_facture": ndf["date_facture"],
            "ref_releve": str(best.get("libelle", "")),
            "date_releve": best["date"].date(),
        })
    orph_raw = [{"date": r["date"], "libelle": str(r["libelle"]), "montant": float(r["montant"])}
                for _, r in releve[~releve["_utilise"]].iterrows()]
    orphelines = releve[~releve["_utilise"]][["date", "libelle", "montant"]].copy()
    orphelines["date"] = orphelines["date"].dt.strftime("%d/%m/%Y")
    return {"suggestions": suggestions, "sans_ligne": sans_ligne,
            "orphelines": orphelines.rename(columns={"date": "Date", "libelle": "Libellé",
                                                      "montant": "Montant"}),
            "nb_ndf": len(a_traiter), "nb_lignes": len(releve),
            "nb_deja": int(releve["_deja"].sum()), "orph_raw": orph_raw}


SEG_RE = re.compile(r"([^|\[]+?) \[(\d{4}-\d{2}-\d{2}) (-?[\d.]+)\]")


def lettrer_manuellement(ndf_id, lignes: list[dict], commentaire: str):
    """Rapproche un frais avec une ou plusieurs lignes du relevé (échanges SNCF…)."""
    ref = " | ".join(f"{l['libelle'].strip()} [{l['date']:%Y-%m-%d} {l['montant']:.2f}]"
                     for l in lignes)
    sb.table("notes_de_frais").update({
        "statut": "Rapproché",
        "ref_releve": ref,
        "date_releve": str(max(l["date"] for l in lignes).date()),
        "commentaire": commentaire or None,
    }).eq("id", ndf_id).execute()


def valider_suggestion(s: dict):
    sb.table("notes_de_frais").update({
        "statut": "Rapproché",
        "ref_releve": s["ref_releve"],
        "date_releve": str(s["date_releve"]),
    }).eq("id", s["id"]).execute()


# =============================================================
# UI
# =============================================================
st.title("🐉 Smaug")
st.caption("Notes de frais & rapprochement bancaire — pas une pièce ne manque au trésor.")

# Bannière : relevés en attente pour l'utilisateur connecté
mes_releves = charger_releves(pour_moi=True)
nb_nouveaux = 0 if mes_releves.empty else int((mes_releves["statut"] == "Nouveau").sum())
if nb_nouveaux:
    st.info(f"📄 **{nb_nouveaux} relevé(s) bancaire(s)** ont été déposés pour toi — "
            "retrouve-les dans l'onglet 🏦 Rapprochement.")

labels = ["➕ Ajouter", "📋 Mes frais", "🏦 Rapprochement", "📊 Export compta"]
if EST_GESTIONNAIRE:
    labels.append("🏛️ Relevés (gestion)")
tabs = st.tabs(labels)
tab_add, tab_liste, tab_rappro, tab_export = tabs[0], tabs[1], tabs[2], tabs[3]
tab_gestion = tabs[4] if EST_GESTIONNAIRE else None

# ---------- Onglet Ajouter ----------
with tab_add:
    mode = st.radio("Source du justificatif", ["📁 Fichier / Drag & drop", "📷 Caméra"],
                    horizontal=True, label_visibility="collapsed")

    file_bytes, filename, mime = None, None, None
    if mode == "📁 Fichier / Drag & drop":
        up = st.file_uploader(
            "Glisse ta facture ici (photo ou PDF) — sur iPhone : « Prendre une photo »",
            type=["jpg", "jpeg", "png", "heic", "pdf"],
        )
        if up:
            file_bytes, filename = up.getvalue(), up.name
            mime = up.type or "image/jpeg"
    else:
        cam = st.camera_input("Photographie le reçu")
        if cam:
            file_bytes, filename, mime = cam.getvalue(), "photo.jpg", "image/jpeg"

    # OCR relancé à chaque NOUVEAU fichier (empreinte nom+taille)
    if file_bytes:
        file_key = f"{filename}_{len(file_bytes)}"
        if st.session_state.get("ocr_file_key") != file_key:
            if st.secrets.get("ANTHROPIC_API_KEY"):
                with st.spinner("Lecture automatique du justificatif…"):
                    st.session_state["ocr_result"] = ocr_justificatif(file_bytes, mime) or {}
            else:
                st.session_state["ocr_result"] = {}
            st.session_state["ocr_file_key"] = file_key
    ocr = st.session_state.get("ocr_result", {}) if file_bytes else {}

    with st.form("form_ndf", clear_on_submit=True):
        c1, c2, c3 = st.columns(3)
        d_fact = c1.date_input(
            "Date de la facture",
            value=pd.to_datetime(ocr.get("date_facture")).date() if ocr.get("date_facture") else date.today(),
        )
        fourn = c2.text_input("Fournisseur", value=ocr.get("fournisseur") or "")
        cat = c3.selectbox(
            "Catégorie", CATEGORIES,
            index=CATEGORIES.index(ocr["categorie"]) if ocr.get("categorie") in CATEGORIES else len(CATEGORIES) - 1,
        )
        c4, c5, c6 = st.columns(3)
        ttc = c4.number_input("Montant TTC (€)", min_value=0.0, step=0.01,
                              value=float(ocr.get("montant_ttc") or 0))
        tva = c5.number_input("TVA (€)", min_value=0.0, step=0.01,
                              value=float(ocr.get("montant_tva") or 0))
        moyen = c6.selectbox("Moyen de paiement", MOYENS, index=MOYENS.index("CB pro"))
        desc = st.text_input("Description", value=ocr.get("description") or "")

        submitted = st.form_submit_button("💾 Enregistrer", use_container_width=True,
                                          type="primary")

    if submitted:
        if not fourn or ttc <= 0:
            st.error("Fournisseur et montant TTC obligatoires.")
        else:
            entry = {
                "date_facture": str(d_fact), "fournisseur": fourn,
                "description": desc, "categorie": cat,
                "montant_ttc": ttc, "montant_tva": tva,
                "moyen_paiement": moyen,
            }
            alertes = detecter_alertes(charger_ndf(), d_fact, fourn, ttc)
            if alertes:
                st.session_state["pending_entry"] = entry
                st.session_state["pending_alertes"] = alertes
            else:
                enregistrer_frais(entry, file_bytes, filename, mime)
                st.success(f"✅ {fourn} — {ttc:.2f} € enregistré.")

    # Alertes en attente de confirmation
    if st.session_state.get("pending_entry"):
        p = st.session_state["pending_entry"]
        st.warning(f"⚠️ Vérification avant d'enregistrer **{p['fournisseur']} — "
                   f"{p['montant_ttc']:.2f} € du {p['date_facture']}** :")
        for a in st.session_state["pending_alertes"]:
            st.warning(a)
        c_ok, c_ko = st.columns(2)
        if c_ok.button("✅ Enregistrer quand même", type="primary", use_container_width=True):
            enregistrer_frais(p, file_bytes, filename, mime)
            st.session_state.pop("pending_entry", None)
            st.session_state.pop("pending_alertes", None)
            st.success(f"✅ {p['fournisseur']} — {p['montant_ttc']:.2f} € enregistré.")
        if c_ko.button("❌ Annuler", use_container_width=True):
            st.session_state.pop("pending_entry", None)
            st.session_state.pop("pending_alertes", None)
            st.rerun()

# ---------- Onglet Liste ----------
with tab_liste:
    df = charger_ndf()
    if df.empty:
        st.info("Aucune note de frais pour le moment.")
    else:
        multi_users = df["user_email"].nunique() > 1 if "user_email" in df else False
        c1, c2, c3 = st.columns(3)
        f_statut = c1.multiselect("Statut", STATUTS, default=STATUTS)
        mois_dispo = sorted(pd.to_datetime(df["date_facture"]).dt.strftime("%Y-%m").unique(), reverse=True)
        f_mois = c2.multiselect("Mois", mois_dispo, default=mois_dispo[:3])
        f_cat = c3.multiselect("Catégorie", CATEGORIES, default=CATEGORIES)

        m = df[
            df["statut"].isin(f_statut)
            & pd.to_datetime(df["date_facture"]).dt.strftime("%Y-%m").isin(f_mois)
            & df["categorie"].isin(f_cat)
        ]
        if multi_users:
            f_emp = st.multiselect("Employé", sorted(df["user_email"].dropna().unique()),
                                   default=sorted(df["user_email"].dropna().unique()))
            m = m[m["user_email"].isin(f_emp)]

        k1, k2, k3 = st.columns(3)
        k1.metric("Total TTC", f"{m['montant_ttc'].sum():,.2f} €")
        k2.metric("À rapprocher", f"{m.loc[m['statut'] == 'A rapprocher', 'montant_ttc'].sum():,.2f} €")
        k3.metric("Nombre de reçus", len(m))

        cols_aff = ["date_facture", "fournisseur", "description", "categorie",
                    "montant_ttc", "moyen_paiement", "statut", "ref_releve", "url_justificatif"]
        if multi_users:
            cols_aff.insert(1, "user_email")
        st.dataframe(
            m[cols_aff],
            use_container_width=True, hide_index=True,
            column_config={
                "url_justificatif": st.column_config.LinkColumn("Justificatif", display_text="Voir"),
                "montant_ttc": st.column_config.NumberColumn("TTC", format="%.2f €"),
                "date_facture": st.column_config.DateColumn("Date", format="DD/MM/YYYY"),
                "user_email": st.column_config.TextColumn("Employé"),
            },
        )

        def libelle(r):
            return (f"{r['date_facture']:%d/%m/%Y} — {r['fournisseur']} — "
                    f"{r['montant_ttc']:.2f} €")

        with st.expander("✏️ Modifier un frais"):
            options_mod = {libelle(r): r for _, r in m.iterrows()}
            if options_mod:
                choix_mod = st.selectbox("Frais à modifier", list(options_mod.keys()),
                                         key="sel_mod")
                r = options_mod[choix_mod]
                with st.form(f"form_mod_{r['id']}"):
                    c1, c2, c3 = st.columns(3)
                    e_date = c1.date_input("Date de la facture",
                                           value=pd.to_datetime(r["date_facture"]).date())
                    e_fourn = c2.text_input("Fournisseur", value=r["fournisseur"] or "")
                    e_cat = c3.selectbox(
                        "Catégorie", CATEGORIES,
                        index=CATEGORIES.index(r["categorie"]) if r["categorie"] in CATEGORIES
                        else len(CATEGORIES) - 1,
                    )
                    c4, c5, c6 = st.columns(3)
                    e_ttc = c4.number_input("Montant TTC (€)", min_value=0.0, step=0.01,
                                            value=float(r["montant_ttc"] or 0))
                    e_tva = c5.number_input("TVA (€)", min_value=0.0, step=0.01,
                                            value=float(r["montant_tva"] or 0))
                    e_moyen = c6.selectbox(
                        "Moyen de paiement", MOYENS,
                        index=MOYENS.index(r["moyen_paiement"]) if r["moyen_paiement"] in MOYENS
                        else MOYENS.index("CB pro"),
                    )
                    c7, c8 = st.columns(2)
                    e_desc = c7.text_input("Description", value=r["description"] or "")
                    e_statut = c8.selectbox(
                        "Statut", STATUTS,
                        index=STATUTS.index(r["statut"]) if r["statut"] in STATUTS else 0,
                    )
                    if st.form_submit_button("💾 Mettre à jour", type="primary",
                                             use_container_width=True):
                        sb.table("notes_de_frais").update({
                            "date_facture": str(e_date), "fournisseur": e_fourn,
                            "description": e_desc, "categorie": e_cat,
                            "montant_ttc": e_ttc, "montant_tva": e_tva,
                            "moyen_paiement": e_moyen, "statut": e_statut,
                        }).eq("id", r["id"]).execute()
                        st.success("✅ Frais mis à jour.")
                        st.rerun()

        with st.expander("🗑️ Supprimer un frais"):
            options = {libelle(r): r for _, r in m.iterrows()}
            if options:
                choix = st.selectbox("Frais à supprimer", list(options.keys()), key="sel_del")
                confirme = st.checkbox("Je confirme la suppression (ligne + justificatif) — irréversible")
                if st.button("Supprimer définitivement", type="secondary", disabled=not confirme):
                    supprimer_ndf(options[choix])
                    st.success("Frais supprimé.")
                    st.rerun()

# ---------- Onglet Rapprochement ----------
with tab_rappro:
    st.markdown(
        "Choisis un **relevé déposé pour toi** ou importe le tien (**PDF ou CSV**). "
        "Le matching se fait sur **montant exact** et **date ± N jours**."
    )

    data_bytes, data_name = None, None
    releve_sel = None

    sources = ["📁 Upload manuel"]
    if not mes_releves.empty:
        sources.insert(0, f"📥 Relevés déposés pour moi ({len(mes_releves)})")
    src = st.radio("Source", sources, horizontal=True, label_visibility="collapsed")

    if src.startswith("📥"):
        opts = {
            f"{r['periode']} — {r['nom_fichier']} — {r['statut']}": r
            for _, r in mes_releves.iterrows()
        }
        choix_rel = st.selectbox("Relevé", list(opts.keys()))
        releve_sel = opts[choix_rel]
        dl_key = f"dl_{releve_sel['id']}"
        if dl_key not in st.session_state:   # téléchargé une seule fois par session
            try:
                st.session_state[dl_key] = sb.storage.from_("releves").download(
                    releve_sel["storage_path"])
                if releve_sel["statut"] == "Nouveau":
                    sb.table("releves_bancaires").update({"statut": "Vu"}) \
                        .eq("id", releve_sel["id"]).execute()
            except Exception as e:
                st.error(f"Impossible de télécharger ce relevé : {e}")
        data_bytes = st.session_state.get(dl_key)
        data_name = releve_sel["nom_fichier"]
    else:
        up_rel = st.file_uploader("Relevé bancaire (PDF ou CSV)", type=["pdf", "csv"],
                                  key="releve_manuel")
        if up_rel:
            data_bytes, data_name = up_rel.getvalue(), up_rel.name

    # Changer de relevé efface les résultats du précédent
    releve_courant = f"{data_name}_{len(data_bytes)}" if data_bytes else None
    if st.session_state.get("rappro_releve") != releve_courant:
        st.session_state.pop("rappro", None)
        st.session_state["rappro_releve"] = releve_courant

    # --- Construction du DataFrame relevé (PDF ou CSV) ---
    rel = None
    if data_bytes and data_name.lower().endswith(".pdf"):
        cache_key = f"releve_pdf_{data_name}_{len(data_bytes)}"
        if cache_key not in st.session_state:
            with st.spinner("Lecture du relevé PDF…"):
                st.session_state[cache_key] = extraire_releve_pdf(data_bytes)
        rel = st.session_state[cache_key]
        if rel is not None:
            with st.expander(f"📄 {len(rel)} opérations au débit extraites "
                             f"({rel['montant'].sum():,.2f} €) — vérifier la lecture"):
                st.dataframe(rel.assign(date=rel["date"].dt.strftime("%d/%m/%Y")),
                             use_container_width=True, hide_index=True)
    elif data_bytes:
        try:
            df_rel = pd.read_csv(io.BytesIO(data_bytes), sep=None, engine="python", decimal=",")
        except Exception:
            df_rel = pd.read_csv(io.BytesIO(data_bytes))
        st.dataframe(df_rel.head(), use_container_width=True)
        c1, c2, c3 = st.columns(3)
        col_date = c1.selectbox("Colonne date", df_rel.columns)
        col_lib = c2.selectbox("Colonne libellé", df_rel.columns)
        col_mnt = c3.selectbox("Colonne montant", df_rel.columns)
        mnt = pd.to_numeric(
            df_rel[col_mnt].astype(str).str.replace(" ", "").str.replace(" ", "")
            .str.replace(",", "."), errors="coerce")
        rel = pd.DataFrame({
            "date": pd.to_datetime(df_rel[col_date], dayfirst=True, errors="coerce"),
            "libelle": df_rel[col_lib].astype(str),
            # débits seulement : montants négatifs si le relevé est signé
            "montant": (mnt[mnt < 0].abs() if (mnt < 0).any() else mnt.abs()),
        }).dropna(subset=["date", "montant"])

    # --- Paramètres + lancement ---
    if rel is not None:
        df_all = charger_ndf()
        # Un relevé appartient à UNE personne : on ne rapproche que ses frais
        proprio = (releve_sel["user_email"] if releve_sel is not None
                   else USER["email"]).strip().lower()
        if not df_all.empty and "user_email" in df_all:
            emails = df_all["user_email"].fillna("").str.strip().str.lower()
            garder = emails == proprio
            # Frais saisis avant la v2 (sans email) : rattachés à l'utilisateur connecté
            if proprio == USER["email"].lower():
                sans_email = emails == ""
                if "user_id" in df_all:
                    sans_email &= df_all["user_id"].isna() | (df_all["user_id"] == USER["id"])
                garder |= sans_email
            df_cible = df_all[garder]
        else:
            df_cible = df_all

        nb_a_rappro = int((df_cible["statut"] == "A rapprocher").sum()) if not df_cible.empty else 0
        st.caption(f"Frais de **{proprio}** au statut « A rapprocher » : **{nb_a_rappro}** "
                   f"(sur {len(df_cible)} frais de ce collaborateur).")

        c1, c2 = st.columns(2)
        tol = c1.slider("Tolérance sur la date (jours)", 0, 15, 5)
        tol_mnt = c2.number_input("Tolérance sur le montant (€)", 0.0, 50.0, 0.0, 0.5,
                                  help="Utile pour les paiements en devise avec frais bancaires.")
        if st.button("🔍 Lancer le rapprochement", type="primary", use_container_width=True):
            st.session_state["rappro_params"] = (tol, tol_mnt)
            st.session_state["rappro"] = rapprocher(df_cible, rel, tol, tol_mnt)
        elif st.session_state.pop("rappro_refresh", False) and "rappro_params" in st.session_state:
            st.session_state["rappro"] = rapprocher(df_cible, rel,
                                                    *st.session_state["rappro_params"])

    # --- Résultats ---
    res = st.session_state.get("rappro")
    if res:
        st.divider()
        m0, m1, m2, m3 = st.columns(4)
        m0.metric("Lignes déjà rapprochées", res.get("nb_deja", 0),
                  help="Lettrées lors d'un rapprochement précédent")
        m1.metric("Correspondances proposées", len(res["suggestions"]))
        m2.metric("Frais sans ligne bancaire", len(res["sans_ligne"]),
                  help=f"sur {res['nb_ndf']} frais « à rapprocher »")
        m3.metric("Lignes bancaires sans justificatif", len(res["orphelines"]),
                  help=f"sur {res['nb_lignes']} lignes du relevé")

        if res["nb_ndf"] == 0:
            st.info("Aucun frais au statut « A rapprocher » pour ce collaborateur — "
                    "rien à apparier. Saisis d'abord les frais du mois.")
        elif not res["suggestions"]:
            st.warning("Aucune correspondance trouvée. Vérifie que les dates du relevé "
                       "ont été bien lues, ou élargis les tolérances.")

        if res["suggestions"]:
            st.subheader("✅ Correspondances proposées")
            exactes = [s for s in res["suggestions"]
                       if abs(s["montant_releve"] - s["montant"]) <= 0.005]
            if exactes and st.button(f"Tout valider — correspondances exactes ({len(exactes)})",
                                     type="primary"):
                for s in exactes:
                    valider_suggestion(s)
                ids = {s["id"] for s in exactes}
                res["suggestions"] = [x for x in res["suggestions"] if x["id"] not in ids]
                st.rerun()
            if len(exactes) < len(res["suggestions"]):
                st.caption("Les correspondances avec un écart de montant se valident une par "
                           "une, après vérification (pourboire, frais bancaires…).")
            for s in list(res["suggestions"]):
                c1, c2 = st.columns([5, 1])
                ecart = (f" · écart {s['montant_releve'] - s['montant']:+.2f} €"
                         if abs(s["montant_releve"] - s["montant"]) > 0.005 else "")
                c1.write(
                    f"**{s['fournisseur']}** — {s['montant']:.2f} € du "
                    f"{pd.Timestamp(s['date_facture']):%d/%m/%Y} ↔ « {s['ref_releve'][:55]} » "
                    f"du {s['date_releve']:%d/%m/%Y}{ecart}"
                )
                if c2.button("Valider", key=f"val_{s['id']}"):
                    valider_suggestion(s)
                    res["suggestions"] = [x for x in res["suggestions"] if x["id"] != s["id"]]
                    st.rerun()

        if res["sans_ligne"]:
            with st.expander(f"🧾 Frais sans ligne bancaire ({len(res['sans_ligne'])}) — "
                             "payés autrement (CB perso, espèces) ou sur une autre période ?",
                             expanded=not res["suggestions"]):
                st.dataframe(pd.DataFrame(res["sans_ligne"]).drop(columns=["_id"],
                                                                     errors="ignore"),
                             use_container_width=True, hide_index=True)
        if not res["orphelines"].empty:
            with st.expander(f"🐉 Lignes bancaires sans justificatif "
                             f"({len(res['orphelines'])}) — pièces manquantes au trésor"):
                st.dataframe(res["orphelines"], use_container_width=True, hide_index=True,
                             column_config={"Montant": st.column_config.NumberColumn(
                                 format="%.2f €")})

        # --- Lettrage manuel : 1 frais ↔ 1 ou plusieurs lignes ---
        frais_dispo = {x["_id"]: f"{x['Date']} — {x['Fournisseur']} — {x['Montant TTC']:.2f} €"
                       for x in res["sans_ligne"] if x.get("_id")}
        frais_dispo.update({x["id"]: f"{pd.Timestamp(x['date_facture']):%d/%m/%Y} — "
                                     f"{x['fournisseur']} — {x['montant']:.2f} €"
                            for x in res["suggestions"]})
        montants_frais = {x["_id"]: x["Montant TTC"] for x in res["sans_ligne"] if x.get("_id")}
        montants_frais.update({x["id"]: x["montant"] for x in res["suggestions"]})

        lignes_dispo = list(res.get("orph_raw", []))
        lignes_dispo += [{"date": pd.Timestamp(x["date_releve"]), "libelle": x["ref_releve"],
                          "montant": x["montant_releve"]} for x in res["suggestions"]]
        lignes_dispo.sort(key=lambda l: l["date"])

        if frais_dispo and lignes_dispo:
            with st.expander("🔗 Lettrage manuel — un frais ↔ une ou plusieurs lignes "
                             "(échanges SNCF, paiements fractionnés, pourboires…)"):
                f_id = st.selectbox("Frais", list(frais_dispo.keys()),
                                    format_func=lambda k: frais_dispo[k], key="lm_frais")
                idx = st.multiselect(
                    "Ligne(s) du relevé correspondantes", range(len(lignes_dispo)),
                    format_func=lambda i: (f"{lignes_dispo[i]['date']:%d/%m/%Y} — "
                                           f"{lignes_dispo[i]['libelle'][:50]} — "
                                           f"{lignes_dispo[i]['montant']:.2f} €"),
                    key=f"lm_lignes_{f_id}",
                )
                if idx:
                    total = sum(lignes_dispo[i]["montant"] for i in idx)
                    ecart = round(total - float(montants_frais[f_id]), 2)
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Total des lignes", f"{total:,.2f} €")
                    c2.metric("Montant du frais", f"{float(montants_frais[f_id]):,.2f} €")
                    c3.metric("Écart", f"{ecart:+,.2f} €")
                    comm = st.text_input(
                        "Commentaire (repris dans l'export compta)",
                        value="" if abs(ecart) < 0.005 else
                        f"Écart {ecart:+.2f} € — échange de billet / complément",
                        key=f"lm_comm_{f_id}",
                    )
                    if st.button("🔗 Lettrer ce frais", type="primary", key=f"lm_ok_{f_id}"):
                        lettrer_manuellement(f_id, [lignes_dispo[i] for i in idx], comm)
                        st.session_state["rappro_refresh"] = True
                        st.success("Frais lettré ✔️")
                        st.rerun()

    # Clôture d'un relevé déposé → notifie le gestionnaire qui l'a déposé
    if releve_sel is not None and releve_sel["statut"] != "Rapproché":
        st.divider()
        if st.button("🏁 Clore le rapprochement de ce relevé "
                     "(préviens le gestionnaire)", use_container_width=True):
            sb.table("releves_bancaires").update({
                "statut": "Rapproché",
                "date_rapprochement": datetime.now().isoformat(),
            }).eq("id", releve_sel["id"]).execute()
            envoi = envoyer_email(
                releve_sel["uploaded_by"],
                f"Smaug 🐉 — rapprochement terminé ({releve_sel['periode']})",
                f"Bonjour,\n\n{USER['email']} a terminé le rapprochement du relevé "
                f"{releve_sel['nom_fichier']} (période {releve_sel['periode']}).\n\n— Smaug",
            )
            st.success("Relevé clos ✔️" + (" — email envoyé au gestionnaire."
                                           if envoi else " — statut visible côté gestion."))
            st.rerun()

# ---------- Onglet Export ----------
with tab_export:
    df = charger_ndf()
    if df.empty:
        st.info("Rien à exporter.")
    else:
        mois_dispo = sorted(pd.to_datetime(df["date_facture"]).dt.strftime("%Y-%m").unique(), reverse=True)
        sel = st.multiselect("Mois à exporter", mois_dispo, default=mois_dispo)
        exp = df[pd.to_datetime(df["date_facture"]).dt.strftime("%Y-%m").isin(sel)].copy()

        if not exp.empty:
            exp = exp.sort_values(["date_facture", "created_at"]).reset_index(drop=True)
            exp["num_piece"] = [f"P{i + 1:03d}" for i in range(len(exp))]

            st.write(f"{len(exp)} lignes — total {exp['montant_ttc'].sum():,.2f} € TTC")
            excel_bytes = generer_excel(exp)

            c1, c2 = st.columns(2)
            c1.download_button(
                "📥 Rapport Excel seul",
                data=excel_bytes,
                file_name=f"Smaug_Tresor_{datetime.now():%Y%m%d}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )
            if c2.button("📦 Préparer l'export compta (ZIP)", type="primary",
                         use_container_width=True):
                with st.spinner("Téléchargement des justificatifs…"):
                    st.session_state["zip_compta"] = generer_zip_compta(exp, excel_bytes)
            if "zip_compta" in st.session_state:
                st.download_button(
                    "⬇️ Télécharger le ZIP (Excel + justificatifs numérotés)",
                    data=st.session_state["zip_compta"],
                    file_name=f"Smaug_Compta_{datetime.now():%Y%m%d}.zip",
                    mime="application/zip",
                    type="primary", use_container_width=True,
                )

# ---------- Onglet Gestion des relevés (gestionnaires uniquement) ----------
if tab_gestion is not None:
    with tab_gestion:
        st.markdown(
            "Dépose ici les **relevés bancaires des collaborateurs**. "
            "L'email est deviné depuis le nom du fichier "
            f"(`prenom nom xxx.pdf` → `prenom.nom@{EMAIL_DOMAIN}`) — vérifie-le avant dépôt. "
            "Le collaborateur voit une alerte à sa prochaine connexion"
            + (" et reçoit un email." if st.secrets.get("SMTP_HOST") else
               " (email non configuré : ajouter les secrets SMTP_* pour l'activer).")
        )
        fichiers = st.file_uploader("Relevés (PDF ou CSV)", type=["pdf", "csv"],
                                    accept_multiple_files=True, key="rel_gestion")
        for i, f in enumerate(fichiers or []):
            deja = st.session_state.get(f"depose_{f.name}_{f.size}")
            c1, c2, c3, c4 = st.columns([3, 3, 2, 2])
            c1.write(f"📄 {f.name}")
            email_dest = c2.text_input("Email collaborateur", value=deviner_email(f.name),
                                       key=f"email_{i}", label_visibility="collapsed",
                                       placeholder=f"prenom.nom@{EMAIL_DOMAIN}")
            periode = c3.text_input("Période", value=f"{date.today():%Y-%m}",
                                    key=f"per_{i}", label_visibility="collapsed")
            if c4.button("✅ Déposé" if deja else "📤 Déposer", key=f"dep_{i}",
                         disabled=bool(deja), use_container_width=True):
                if not re.match(r"^[a-z0-9.\-_]+@[a-z0-9.\-]+$", email_dest.strip().lower()):
                    st.error(f"Email invalide pour {f.name}.")
                else:
                    deposer_releve(f.getvalue(), f.name, email_dest.strip().lower(), periode)
                    st.session_state[f"depose_{f.name}_{f.size}"] = True
                    st.rerun()

        st.divider()
        st.subheader("Suivi des relevés déposés")
        tous = charger_releves(pour_moi=False)
        if tous.empty:
            st.info("Aucun relevé déposé pour le moment.")
        else:
            aff = tous[["created_at", "periode", "user_email", "nom_fichier",
                        "statut", "uploaded_by", "date_rapprochement"]].copy()
            aff["created_at"] = pd.to_datetime(aff["created_at"]).dt.strftime("%d/%m/%Y")
            st.dataframe(
                aff, use_container_width=True, hide_index=True,
                column_config={
                    "created_at": "Déposé le", "periode": "Période",
                    "user_email": "Collaborateur", "nom_fichier": "Fichier",
                    "statut": "Statut", "uploaded_by": "Déposé par",
                    "date_rapprochement": "Rapproché le",
                },
            )
            en_attente = int((tous["statut"] != "Rapproché").sum())
            st.caption(f"⏳ {en_attente} relevé(s) en attente de rapprochement · "
                       f"✅ {len(tous) - en_attente} rapproché(s)")
