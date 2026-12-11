#!/usr/bin/env python3
"""
Manquants du jour : transforme la liste des ruptures et substitutions
(« substitutions_shortages_list_AAAAMMJJ.csv » ou .xlsx, déposée dans le
dossier Drive GITHUB/Manquants) en PDF « manquants_AAAAMMJJ.pdf » déposé dans
le même dossier.

Contenu du PDF, par rayon (lettre du chemin de préparation) :
  code-barres EAN13 scannable + EAN, libellé, promo (ligne colorée), prix
  unitaire, quantité manquante (à collecter - collectée), type de manquant.
Les lignes d'un même EAN sont regroupées, triées par quantité manquante
décroissante, avec un total par rayon (quantités et CA).

Le rayon vient de chemin_prepa_ramasse.csv (config Drive) : adresse magasin
(gencod_adresses.csv) si elle est dans le chemin, sinon nomenclature
(gencod_nomenclatures.csv, plus long préfixe commun), sinon adresse réserve.

Le fichier source contient des noms de clients et de préparateurs : seules
les colonnes produit sont lues, rien n'est imprimé dans les logs.

Usage : python3 manquants.py            (traite les fichiers sans PDF à jour)
        python3 manquants.py --force    (régénère tous les PDF)
        python3 manquants.py --local FICHIER [--sortie PDF]   (sans Drive)
"""

import csv
import html
import io
import os
import re
import sys
from datetime import datetime

import controle_stocks as cs
from pied_de_page_pdf import canvas_pied_de_page

PREFIXE_SOURCE = "substitutions_shortages_list"
DOSSIER_GITHUB = "GITHUB"
DOSSIER_MANQUANTS = "Manquants"

# Nom affiché de chaque lettre de rayon de chemin_prepa_ramasse.csv.
NOMS_RAYONS = {
    "A": "Réserve Cristaline",
    "B": "Réserve TG / gros volumes",
    "C": "Réserve",
    "D": "Réserve",
    "E": "Réserve",
    "F": "Allée transversale DPH",
    "G": "Liquides / apéritif",
    "H": "Bazar / animaux",
    "I": "Allée centrale",
    "J": "DPH / hygiène-beauté",
    "K": "Textile",
    "L": "Épicerie sucrée",
    "M": "Épicerie salée",
    "N": "Lait / œufs / saucisson",
    "O": "Charcuterie / traiteur LS",
    "P": "Boucherie / poissonnerie / coupe",
    "Q": "Ultra-frais / fromage LS",
    "R": "Fruits",
    "S": "Légumes",
    "T": "Surgelés",
    "U": "Pâtisserie / pain",
    "V": "Non adressé",
}
SANS_RAYON = "~"  # trié en dernier


# ─────────────────────────────────────────────────────────────────
# Lecture du fichier source
# ─────────────────────────────────────────────────────────────────

def _norm(texte):
    return re.sub(r"\s+", " ", str(texte or "")).strip().lower()


def lire_lignes(chemin):
    """Retourne la liste des lignes du fichier (liste de listes de str)."""
    if chemin.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(chemin, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        lignes = [["" if c is None else str(c) for c in row]
                  for row in ws.iter_rows(values_only=True)]
        wb.close()
        return lignes
    with open(chemin, "rb") as f:
        brut = f.read()
    try:
        texte = brut.decode("utf-8-sig")
    except UnicodeDecodeError:
        texte = brut.decode("cp1252")
    # Libellés exportés avec des entités HTML (« Natur'&amp;Oui ») : leur
    # « ; » décalait toutes les colonnes suivantes.
    texte = html.unescape(texte)
    sep = ";" if texte.split("\n", 1)[0].count(";") >= texte.split("\n", 1)[0].count(",") else ","
    return list(csv.reader(io.StringIO(texte), delimiter=sep))


def _float(valeur):
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(valeur or "").replace(" ", ""))
    return float(m.group(0).replace(",", ".")) if m else None


def _ean(valeur):
    texte = str(valeur or "").strip()
    if re.fullmatch(r"\d+\.0", texte):  # nombre Excel
        texte = texte[:-2]
    return texte.lstrip("0").zfill(13) if texte.isdigit() else texte


def lire_manquants(chemin):
    """Lit le fichier source. Retourne une liste de dicts par ligne :
    ean, libelle, promo, prix (texte brut), poids (kg, ligne), a_collecter,
    collectee, type."""
    lignes = lire_lignes(chemin)
    idx = None
    for n, ligne in enumerate(lignes):
        entetes = [_norm(c) for c in ligne]
        if "ean" in entetes and "libellé" in entetes:
            idx, debut = {h: i for i, h in reversed(list(enumerate(entetes)))}, n + 1
            break
    if idx is None:
        raise ValueError("En-têtes « Ean » / « Libellé » introuvables.")

    def col(ligne, nom):
        i = idx.get(nom)
        return ligne[i].strip() if i is not None and i < len(ligne) else ""

    resultat = []
    for ligne in lignes[debut:]:
        ean = _ean(col(ligne, "ean"))
        if not ean:
            continue
        resultat.append({
            "ean": ean,
            "libelle": col(ligne, "libellé"),
            "promo": bool(col(ligne, "promo")),
            "prix": col(ligne, "prix unitaire"),
            "poids": _float(col(ligne, "poids à collecter")),
            "a_collecter": _float(col(ligne, "quantité à collecter")) or 0,
            "collectee": _float(col(ligne, "quantité collectée")) or 0,
            "type": col(ligne, "type"),
        })
    return resultat


# ─────────────────────────────────────────────────────────────────
# Prix unitaire
# ─────────────────────────────────────────────────────────────────

_UNITES = {"kg": 1.0, "g": 0.001, "l": 1.0, "cl": 0.01, "ml": 0.001}
_NB = r"(\d+(?:[.,]\d+)?)"
_RE_SOIT = re.compile(rf"soit\s*{_NB}\s*(kg|g|cl|ml|l)\b", re.I)
_RE_MULTI = re.compile(rf"(\d+)\s*(?:[x×]|pots?\s+de|sachets?\s+de)\s*{_NB}\s*(kg|g|cl|ml|l)\b", re.I)
_RE_SIMPLE = re.compile(rf"{_NB}\s*(kg|g|cl|ml|l)\b", re.I)


def contenance_libelle(libelle):
    """Contenance (kg ou L) lue dans le libellé (« 200g », « 4x90g »,
    « 2 pots de 150g », « x9 soit 212g », « 75cl »). None si absente."""
    nb = lambda s: float(s.replace(",", "."))
    m = _RE_SOIT.search(libelle)
    if m:
        return nb(m.group(1)) * _UNITES[m.group(2).lower()]
    candidats = []
    for m in _RE_MULTI.finditer(libelle):
        candidats.append((m.end(), int(m.group(1)) * nb(m.group(2)) * _UNITES[m.group(3).lower()]))
    for m in _RE_SIMPLE.finditer(libelle):
        if not any(m.start() >= debut and m.end() <= fin
                   for debut, fin in ((x.start(), x.end()) for x in _RE_MULTI.finditer(libelle))):
            candidats.append((m.end(), nb(m.group(1)) * _UNITES[m.group(2).lower()]))
    if not candidats:
        return None
    return max(candidats)[1]  # dernière contenance du libellé


def prix_unitaire(ligne):
    """Prix unitaire en € d'une ligne. Le fichier donne le plus souvent un
    prix au kg/L : il est converti avec le poids à collecter (produits à
    poids variable) ou la contenance du libellé. None si impossible."""
    prix = _float(ligne["prix"])
    if prix is None:
        return None
    if "/" not in ligne["prix"]:
        return prix
    if ligne["poids"] and ligne["a_collecter"]:
        return prix * ligne["poids"] / ligne["a_collecter"]
    contenance = contenance_libelle(ligne["libelle"])
    return prix * contenance if contenance else None


# ─────────────────────────────────────────────────────────────────
# Regroupement par EAN et par rayon
# ─────────────────────────────────────────────────────────────────

def regrouper(lignes):
    """Regroupe les lignes par EAN (quantités manquantes sommées par type).
    Retourne {ean: produit} ; seules les quantités manquantes > 0 comptent."""
    produits = {}
    for ligne in lignes:
        manque = ligne["a_collecter"] - ligne["collectee"]
        if manque <= 0:
            continue
        p = produits.setdefault(ligne["ean"], {
            "ean": ligne["ean"], "libelle": ligne["libelle"], "promo": False,
            "prix": None, "prix_brut": ligne["prix"], "qte": 0, "types": {},
        })
        p["promo"] = p["promo"] or ligne["promo"]
        if p["prix"] is None:
            p["prix"] = prix_unitaire(ligne)
        p["qte"] += manque
        type_ = ligne["type"] or "Autre"
        p["types"][type_] = p["types"].get(type_, 0) + manque
    return produits


def charger_rayons():
    """Retourne une fonction ean -> lettre de rayon (SANS_RAYON si inconnu)."""
    rayons_chemin = cs.charger_rayons_chemin_prepa()
    adresses = cs._charger_mapping_gencod_csv("gencod_adresses.csv")
    nomenclatures = cs.charger_gencod_nomenclatures()

    def rayon(ean):
        adresse = adresses.get(ean)
        if adresse and adresse.startswith(("M1", "M2")) and adresse in rayons_chemin:
            return rayons_chemin[adresse]
        lettre = cs.rayon_gencod(ean, nomenclatures, rayons_chemin)
        if lettre:
            return lettre
        if adresse in rayons_chemin:
            return rayons_chemin[adresse]
        return SANS_RAYON
    return rayon


def par_rayon(produits, rayon_de):
    """{lettre: [produits triés par quantité manquante décroissante]},
    dans l'ordre des rayons."""
    rayons = {}
    for p in produits.values():
        rayons.setdefault(rayon_de(p["ean"]), []).append(p)
    for liste in rayons.values():
        liste.sort(key=lambda p: (-p["qte"], p["libelle"]))
    return dict(sorted(rayons.items()))


def nom_rayon(lettre):
    if lettre == SANS_RAYON:
        return "Sans rayon"
    nom = NOMS_RAYONS.get(lettre)
    return f"Rayon {lettre} — {nom}" if nom else f"Rayon {lettre}"


# ─────────────────────────────────────────────────────────────────
# PDF
# ─────────────────────────────────────────────────────────────────

def _euros(v):
    return f"{v:,.2f} €".replace(",", " ").replace(".", ",")


def _qte(v):
    return str(int(v)) if float(v).is_integer() else f"{v:g}".replace(".", ",")


def generer_pdf(rayons, titre, chemin_pdf):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)
    from reportlab.graphics.barcode import createBarcodeDrawing

    BLEU = colors.HexColor("#006797")
    PROMO_FOND = colors.HexColor("#FFE0B2")
    PROMO_TEXTE = colors.HexColor("#E65100")
    TOTAL_FOND = colors.HexColor("#DCEBF3")

    styles = getSampleStyleSheet()
    petit = ParagraphStyle("petit", fontSize=8, leading=10)
    petit_c = ParagraphStyle("petit_c", parent=petit, alignment=1)
    tiny_c = ParagraphStyle("tiny_c", fontSize=7, leading=8, alignment=1)
    entete = ParagraphStyle("entete", fontSize=8, leading=10, alignment=1,
                            textColor=colors.white, fontName="Helvetica-Bold")
    titre_rayon = ParagraphStyle("rayon", parent=styles["Heading2"], textColor=BLEU,
                                 spaceBefore=4, spaceAfter=3)
    qte_s = ParagraphStyle("qte", fontSize=11, leading=13, alignment=1,
                           fontName="Helvetica-Bold")

    largeurs = [112, 211, 48, 52, 40, 76]  # ≈ 539 pt
    sans_marge = TableStyle([(k, (0, 0), (-1, -1), 0) for k in
                             ("TOPPADDING", "BOTTOMPADDING", "LEFTPADDING", "RIGHTPADDING")]
                            + [("ALIGN", (0, 0), (-1, -1), "CENTER")])

    def cellule_code_barres(ean):
        try:
            if len(ean) != 13:
                raise ValueError
            dessin = createBarcodeDrawing("EAN13", value=ean, width=104, height=30,
                                          humanReadable=False)
        except Exception:
            try:
                dessin = createBarcodeDrawing("Code128", value=ean, width=104, height=30,
                                              humanReadable=False)
            except Exception:
                return Paragraph(ean, petit)
        return Table([[dessin], [Paragraph(ean, tiny_c)]], colWidths=[largeurs[0]],
                     style=sans_marge)

    def texte_types(types):
        if len(types) == 1:
            return next(iter(types))
        return "<br/>".join(f"{t} : {_qte(q)}" for t, q in sorted(types.items()))

    elements = [Paragraph(titre, styles["Title"]), Spacer(1, 3 * mm)]
    for lettre, produits in rayons.items():
        donnees = [[Paragraph(t, entete) for t in
                    ("Code-barres", "Libellé", "Promo", "Prix", "Qté", "Type")]]
        style = TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), BLEU),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.lightgrey),
            ("TOPPADDING", (0, 1), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 6),
        ])
        qte_totale, ca, sans_prix = 0, 0.0, 0
        for i, p in enumerate(produits, 1):
            if p["prix"] is not None:
                prix_txt = _euros(p["prix"])
                ca += p["prix"] * p["qte"]
            else:
                prix_txt = p["prix_brut"].replace("€", "").strip()
                prix_txt = (prix_txt.replace(".", ",") + " €") if prix_txt else "—"
                sans_prix += 1
            qte_totale += p["qte"]
            donnees.append([
                cellule_code_barres(p["ean"]),
                Paragraph(html.escape(p["libelle"]), petit),
                Paragraph("<b>PROMO</b>" if p["promo"] else "Non", petit_c),
                Paragraph(prix_txt, petit_c),
                Paragraph(_qte(p["qte"]), qte_s),
                Paragraph(texte_types(p["types"]), petit_c),
            ])
            if p["promo"]:
                style.add("BACKGROUND", (0, i), (-1, i), PROMO_FOND)
                style.add("TEXTCOLOR", (2, i), (2, i), PROMO_TEXTE)
        total = (f"<b>Total : {_qte(qte_totale)} article(s) manquant(s) — "
                 f"CA {_euros(ca)}</b>")
        if sans_prix:
            total += f" <font size=7>(hors {sans_prix} produit(s) au kg sans poids connu)</font>"
        n = len(donnees)
        donnees.append([Paragraph(total, petit), "", "", "", "", ""])
        style.add("SPAN", (0, n), (-1, n))
        style.add("BACKGROUND", (0, n), (-1, n), TOTAL_FOND)

        tableau = Table(donnees, colWidths=largeurs, repeatRows=1)
        tableau.setStyle(style)
        elements.append(KeepTogether([Paragraph(nom_rayon(lettre), titre_rayon), tableau]))
        elements.append(Spacer(1, 4 * mm))

    doc = SimpleDocTemplate(chemin_pdf, pagesize=A4, topMargin=8 * mm,
                            bottomMargin=10 * mm, leftMargin=8 * mm, rightMargin=8 * mm,
                            title=re.sub(r"<[^>]+>", "", titre))
    doc.build(elements, canvasmaker=canvas_pied_de_page())
    return chemin_pdf


def construire(chemin_source, chemin_pdf, rayon_de):
    nom = os.path.basename(chemin_source)
    m = re.search(r"(\d{4})(\d{2})(\d{2})", nom)
    jour = f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else ""
    produits = regrouper(lire_manquants(chemin_source))
    rayons = par_rayon(produits, rayon_de)
    titre = f"Manquants du {jour}" if jour else "Manquants"
    generer_pdf(rayons, titre, chemin_pdf)
    print(f"  {len(produits)} produit(s) manquant(s) sur {len(rayons)} rayon(s) → "
          f"{os.path.basename(chemin_pdf)}")
    return chemin_pdf


# ─────────────────────────────────────────────────────────────────
# Drive
# ─────────────────────────────────────────────────────────────────

def _sous_dossier(svc, parent_id, nom):
    res = svc.files().list(
        q=(f"name='{nom}' and '{parent_id}' in parents "
           f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
        fields="files(id)").execute()
    files = res.get("files", [])
    return files[0]["id"] if files else None


def nom_pdf(nom_source):
    m = re.search(r"(\d{8})", nom_source)
    return f"manquants_{m.group(1)}.pdf" if m else \
        "manquants_" + os.path.splitext(nom_source)[0][len(PREFIXE_SOURCE):].strip("_") + ".pdf"


def a_traiter(fichiers, force=False):
    """Fichiers source dont le PDF est absent ou plus ancien que la source."""
    pdfs = {f["name"]: f for f in fichiers if f["name"].lower().endswith(".pdf")}
    sources = [f for f in fichiers
               if f["name"].startswith(PREFIXE_SOURCE)
               and f["name"].lower().endswith((".csv", ".xlsx", ".xlsm"))]
    resultat = []
    for f in sorted(sources, key=lambda f: f["name"]):
        pdf = pdfs.get(nom_pdf(f["name"]))
        if force or not pdf or pdf["modifiedTime"] < f["modifiedTime"]:
            resultat.append((f, pdf))
    return resultat


def main_drive(force=False):
    from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

    svc = cs._get_drive_service()
    if not svc:
        print("ERREUR : Drive inaccessible.")
        return 1
    github_id = _sous_dossier(svc, "root", DOSSIER_GITHUB)
    dossier_id = github_id and _sous_dossier(svc, github_id, DOSSIER_MANQUANTS)
    if not dossier_id:
        print(f"ERREUR : dossier Drive {DOSSIER_GITHUB}/{DOSSIER_MANQUANTS} introuvable.")
        return 1
    fichiers = svc.files().list(
        q=f"'{dossier_id}' in parents and trashed=false",
        fields="files(id,name,modifiedTime)", pageSize=1000).execute().get("files", [])
    travaux = a_traiter(fichiers, force)
    if not travaux:
        print("Aucun fichier de manquants à traiter.")
        return 0

    rayon_de = charger_rayons()
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    for source, pdf_existant in travaux:
        print(f"Traitement de {source['name']}")
        local = os.path.join(cs.WORK_DIR, source["name"])
        with open(local, "wb") as fh:
            dl = MediaIoBaseDownload(fh, svc.files().get_media(fileId=source["id"]))
            fini = False
            while not fini:
                _, fini = dl.next_chunk()
        nom_sortie = nom_pdf(source["name"])
        chemin_pdf = construire(local, os.path.join(cs.WORK_DIR, nom_sortie), rayon_de)
        media = MediaFileUpload(chemin_pdf, mimetype="application/pdf")
        if pdf_existant:
            svc.files().update(fileId=pdf_existant["id"], media_body=media).execute()
        else:
            svc.files().create(body={"name": nom_sortie, "parents": [dossier_id]},
                               media_body=media, fields="id").execute()
        print(f"  {nom_sortie} déposé dans {DOSSIER_GITHUB}/{DOSSIER_MANQUANTS}.")
    return 0


def main():
    args = sys.argv[1:]
    if "--local" in args:
        source = args[args.index("--local") + 1]
        sortie = (args[args.index("--sortie") + 1] if "--sortie" in args
                  else os.path.join(os.path.dirname(source) or ".", nom_pdf(os.path.basename(source))))
        construire(source, sortie, charger_rayons())
        return 0
    return main_drive(force="--force" in args)


if __name__ == "__main__":
    sys.exit(main())
