# =============================================================
# 🐉 Smaug — Notes de frais & rapprochement bancaire
# Multi-utilisateurs (Supabase Auth + RLS) · Export compta ZIP
# =============================================================
import base64
import io
import json
import re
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


# ---------- Client Supabase (par session, PAS de cache global :
# chaque utilisateur doit avoir son propre client authentifié) ----------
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
                # Propage le jeton utilisateur aux requêtes base de données
                sb.postgrest.auth(res.session.access_token)
                st.session_state["user"] = {"id": res.user.id, "email": res.user.email}
                st.rerun()
            except Exception:
                st.error("Email ou mot de passe incorrect.")
    st.stop()


if "user" not in st.session_state:
    page_login()

USER = st.session_state["user"]

with st.sidebar:
    st.markdown(f"👤 **{USER['email']}**")
    if st.button("Se déconnecter"):
        try:
            sb.auth.sign_out()
        except Exception:
            pass
        st.session_state.clear()
        st.rerun()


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
                 "dans les secrets. Sinon, exporte ton relevé en CSV.")
        return None
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        b64 = base64.standard_b64encode(file_bytes).decode()
        msg = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=8000,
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


# ---------- Stockage & base ----------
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
    """RLS filtre côté base : chacun ne voit que ses lignes (les admins voient tout)."""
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


# ---------- Export ZIP compta (Excel + justificatifs numérotés) ----------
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
               tol_jours: int = 5) -> list[dict]:
    suggestions = []
    releve = df_releve.copy()
    releve["_utilise"] = False
    for _, ndf in df_ndf[df_ndf["statut"] == "A rapprocher"].iterrows():
        cand = releve[
            (~releve["_utilise"])
            & (releve["montant"].round(2) == round(float(ndf["montant_ttc"]), 2))
            & (abs((releve["date"] - pd.Timestamp(ndf["date_facture"])).dt.days) <= tol_jours)
        ]
        if not cand.empty:
            best = cand.iloc[(cand["date"] - pd.Timestamp(ndf["date_facture"])).abs().argsort().iloc[0]]
            releve.loc[best.name, "_utilise"] = True
            suggestions.append({
                "id": ndf["id"],
                "fournisseur": ndf["fournisseur"],
                "montant": float(ndf["montant_ttc"]),
                "date_facture": ndf["date_facture"],
                "ref_releve": str(best.get("libelle", "")),
                "date_releve": best["date"].date(),
            })
    return suggestions


# =============================================================
# UI
# =============================================================
st.title("🐉 Smaug")
st.caption("Notes de frais & rapprochement bancaire — pas une pièce ne manque au trésor.")

tab_add, tab_liste, tab_rappro, tab_export = st.tabs(
    ["➕ Ajouter", "📋 Mes frais", "🏦 Rapprochement", "📊 Export compta"]
)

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
        moyen = c6.selectbox("Moyen de paiement", MOYENS)
        desc = st.text_input("Description", value=ocr.get("description") or "")

        if st.form_submit_button("💾 Enregistrer", use_container_width=True, type="primary"):
            if not fourn or ttc <= 0:
                st.error("Fournisseur et montant TTC obligatoires.")
            else:
                url = None
                if file_bytes:
                    url = upload_justificatif(file_bytes, filename, mime)
                inserer_ndf({
                    "date_facture": str(d_fact), "fournisseur": fourn,
                    "description": desc, "categorie": cat,
                    "montant_ttc": ttc, "montant_tva": tva,
                    "moyen_paiement": moyen,
                    "url_justificatif": url, "nom_fichier": filename,
                })
                st.session_state.pop("ocr_result", None)
                st.session_state.pop("ocr_file_key", None)
                st.success(f"✅ {fourn} — {ttc:.2f} € enregistré.")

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

        with st.expander("🗑️ Supprimer un frais"):
            options = {
                f"{r['date_facture']:%d/%m/%Y} — {r['fournisseur']} — {r['montant_ttc']:.2f} €": r
                for _, r in m.iterrows()
            }
            if options:
                choix = st.selectbox("Frais à supprimer", list(options.keys()))
                confirme = st.checkbox("Je confirme la suppression (ligne + justificatif) — irréversible")
                if st.button("Supprimer définitivement", type="secondary", disabled=not confirme):
                    supprimer_ndf(options[choix])
                    st.success("Frais supprimé.")
                    st.rerun()

# ---------- Onglet Rapprochement ----------
with tab_rappro:
    st.markdown(
        "Importe ton **relevé de compte en PDF ou CSV**. "
        "Le matching se fait sur **montant exact** et **date ± N jours**."
    )
    up_rel = st.file_uploader("Relevé bancaire (PDF ou CSV)", type=["pdf", "csv"], key="releve")

    rel = None
    if up_rel and up_rel.name.lower().endswith(".pdf"):
        cache_key = f"releve_pdf_{up_rel.name}_{up_rel.size}"
        if cache_key not in st.session_state:
            with st.spinner("Lecture du relevé PDF…"):
                st.session_state[cache_key] = extraire_releve_pdf(up_rel.getvalue())
        rel = st.session_state[cache_key]
        if rel is not None:
            st.success(f"{len(rel)} opérations au débit extraites "
                       f"({rel['montant'].sum():,.2f} €). Vérifie l'aperçu :")
            st.dataframe(
                rel.assign(date=rel["date"].dt.strftime("%d/%m/%Y")).head(50),
                use_container_width=True, hide_index=True,
            )
            tol = st.slider("Tolérance sur la date (jours)", 0, 15, 5)
            if st.button("🔍 Lancer le rapprochement", type="primary"):
                st.session_state["suggestions"] = rapprocher(charger_ndf(), rel, tol)

    elif up_rel:
        try:
            df_rel = pd.read_csv(up_rel, sep=None, engine="python", decimal=",")
        except Exception:
            up_rel.seek(0)
            df_rel = pd.read_csv(up_rel)
        st.dataframe(df_rel.head(), use_container_width=True)

        c1, c2, c3 = st.columns(3)
        col_date = c1.selectbox("Colonne date", df_rel.columns)
        col_lib = c2.selectbox("Colonne libellé", df_rel.columns)
        col_mnt = c3.selectbox("Colonne montant", df_rel.columns)
        tol = st.slider("Tolérance sur la date (jours)", 0, 15, 5)

        if st.button("🔍 Lancer le rapprochement", type="primary"):
            rel = pd.DataFrame({
                "date": pd.to_datetime(df_rel[col_date], dayfirst=True, errors="coerce"),
                "libelle": df_rel[col_lib].astype(str),
                "montant": pd.to_numeric(
                    df_rel[col_mnt].astype(str).str.replace(",", ".").str.replace(" ", ""),
                    errors="coerce",
                ).abs(),
            }).dropna(subset=["date", "montant"])
            st.session_state["suggestions"] = rapprocher(charger_ndf(), rel, tol)

    for s in st.session_state.get("suggestions", []):
        c1, c2 = st.columns([4, 1])
        c1.write(
            f"**{s['fournisseur']}** — {s['montant']:.2f} € du {s['date_facture']:%d/%m/%Y} "
            f"↔ relevé « {s['ref_releve'][:60]} » du {s['date_releve']:%d/%m/%Y}"
        )
        if c2.button("✅ Valider", key=f"val_{s['id']}"):
            sb.table("notes_de_frais").update({
                "statut": "Rapproché",
                "ref_releve": s["ref_releve"],
                "date_releve": str(s["date_releve"]),
            }).eq("id", s["id"]).execute()
            st.session_state["suggestions"] = [
                x for x in st.session_state["suggestions"] if x["id"] != s["id"]
            ]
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
            # Numérotation des pièces : ordre chronologique, stable dans l'Excel ET le ZIP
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
