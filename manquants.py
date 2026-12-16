#!/usr/bin/env python3
"""
Manquants du jour : transforme la liste des ruptures et substitutions
(« substitutions_shortages_list_AAAAMMJJ.csv » ou .xlsx, déposée dans le
dossier Drive GITHUB/Manquants) en PDF « manquants_AAAAMMJJ.pdf » déposé dans
le même dossier. Lancé à la main depuis les tableaux de bord wf / wf2.

Contenu du PDF, pour les rayons ELDPH seulement (épicerie sucrée, épicerie
salée, liquides, DPH) ; les produits au rayon inconnu sont ignorés (sauf
hygiène/entretien reconnus au libellé, classés en DPH) :
  code-barres EAN13 scannable + EAN, libellé, promo, prix unitaire, quantité
  manquante (à collecter - collectée), type de manquant.
Les lignes d'un même EAN sont regroupées, triées par quantité manquante
décroissante, avec un total par rayon (quantités et CA).

Le rayon vient de chemin_prepa_ramasse.csv (config Drive) : adresse magasin
(gencod_adresses.csv) si elle est dans le chemin, sinon nomenclature
(gencod_nomenclatures.csv, plus long préfixe commun), sinon adresse réserve.

Archives dans MobUDrive_Config/Archives/manquants/ :
  pdf/MM_AAAA/ : manquants_JJ_MM.csv (fichier source tel quel) et
                 manquants_JJ_MM.pdf (sauvegarde du PDF généré) ;
  préparateurs/MM_AAAA/ : manquants_preparateurs_JJ_MM.csv (quantités et CA
                 manquants par préparateur, tous rayons). Les noms des préparateurs ne sont jamais imprimés dans
les logs ; les noms des clients ne sont pas lus.

Usage : python3 manquants.py   (fichier du dossier GITHUB/Manquants, le plus récent s'il y en a plusieurs)
        python3 manquants.py --local FICHIER [--sortie PDF]   (sans Drive)
"""

import csv
import html
import io
import os
import re
import sys

import confidentiel
import controle_stocks as cs
from pied_de_page_pdf import canvas_pied_de_page

PREFIXE_SOURCE = "substitutions_shortages_list"
DOSSIER_GITHUB = "GITHUB"
DOSSIER_MANQUANTS = "Manquants"
DOSSIER_ARCHIVE = "manquants"  # MobUDrive_Config/Archives/manquants
SOUS_DOSSIER_PDF = "pdf"  # …/manquants/pdf/MM_AAAA : PDF + fichier source
SOUS_DOSSIER_PREPARATEURS = "préparateurs"  # …/manquants/préparateurs/MM_AAAA

# Rayons du PDF (lettres de chemin_prepa_ramasse.csv), dans l'ordre d'affichage.
RAYONS_PDF = {
    "L": "Épicerie sucrée",
    "M": "Épicerie salée",
    "G": "Liquides",
    "J": "DPH",
}
# Libellé des autres lettres (hors PDF).
NOMS_RAYONS = dict(RAYONS_PDF, **{
    "A": "Réserve", "B": "Réserve", "C": "Réserve", "D": "Réserve", "E": "Réserve",
    "F": "Allée transversale ELDPH", "H": "Bazar", "I": "Allée centrale",
    "K": "Textile", "N": "Lait / œufs / saucisson", "O": "Charcuterie / traiteur LS",
    "P": "Boucherie / poissonnerie / coupe", "Q": "Ultra-frais / fromage LS",
    "R": "Fruits", "S": "Légumes", "T": "Surgelés", "U": "Pâtisserie / pain",
    "V": "Non adressé",
})
SANS_RAYON = "~"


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
    collectee, type, preparateur (la colonne Client n'est pas lue)."""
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
            "preparateur": " ".join(col(ligne, "préparateur collecte").upper().split()),
            "ean_subst": _ean(col(ligne, "ean substituant")),
            "libelle_subst": col(ligne, "libellé substituant"),
            "prix_subst": _float(col(ligne, "prix unitaire substituant")),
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


_RE_PIECES = re.compile(r"(?<![\d.,])(?:(\d+)\s*)?[x×]\s*(\d+)\b(?![.,]?\d*\s*(?:kg|g|cl|ml|l|m|cm)\b)", re.I)


def nombre_pieces(libelle):
    """Nombre de pièces lu dans le libellé (« x12 » → 12, « 2x22 » → 44,
    « x4 » → 4). 1 si absent ; « 4x90g » ou « 1x10m » ne comptent pas."""
    m = None
    for m in _RE_PIECES.finditer(libelle):
        pass
    if not m:
        return 1
    return int(m.group(1) or 1) * int(m.group(2))


def prix_unitaire(ligne):
    """Prix unitaire en € d'une ligne. Le fichier donne le plus souvent un
    prix au kg/L : il est converti avec le poids à collecter (produits à
    poids variable) ou la contenance du libellé. Un prix sans unité est un
    prix à la pièce : multiplié par le nombre de pièces du libellé
    (serviettes « x12 » à 0,17 € → 2,04 €). None si impossible."""
    prix = _float(ligne["prix"])
    if prix is None:
        return None
    if "/" not in ligne["prix"]:
        return prix * nombre_pieces(ligne["libelle"])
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
    # Prix connu par ailleurs dans le fichier : le même EAN proposé en
    # substitution, ou un substituant au même libellé (autre parfum).
    prix_ean, prix_libelle = {}, {}
    for ligne in lignes:
        if ligne.get("prix_subst") is not None:
            if ligne.get("ean_subst"):
                prix_ean.setdefault(ligne["ean_subst"], ligne["prix_subst"])
            prix_libelle.setdefault(_norm(ligne.get("libelle_subst")), ligne["prix_subst"])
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
    for p in produits.values():
        if p["prix"] is None:
            p["prix"] = prix_ean.get(p["ean"], prix_libelle.get(_norm(p["libelle"])))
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


# Produits sans adresse ni nomenclature (« inconnus ») : rayon DPH reconnu
# au libellé (hygiène, beauté, entretien), sinon ignorés dans le PDF.
_RE_DPH = re.compile(
    r"\b(shampo+ing|apr[eè]s[- ]shampo+ing|gel douche|douche|savon|dentifrice|brosse [àa] dents|"
    r"d[ée]odorant|coloration|rasoirs?|lames|mousse [àa] raser|cr[eè]me (mains|visage|corps)|"
    r"lessive|adoucissant|liquide vaisselle|vaisselle|nettoyant|d[ée]tartrant|javel|"
    r"papier toilette|essuie[- ]tout|mouchoirs?|lingettes?|couches?|cotons?|"
    r"protections? (hygi[ée]niques?|f[ée]minines?)|serviettes? hygi[ée]niques?|tampons?)\b",
    re.I)


def rayon_produit(rayon_de, ean, libelle):
    """Lettre de rayon d'un produit ; DPH (J) pour un produit inconnu dont le
    libellé est un produit d'hygiène/entretien."""
    lettre = rayon_de(ean)
    if lettre == SANS_RAYON and _RE_DPH.search(libelle or ""):
        return "J"
    return lettre


def par_rayon(produits, rayon_de):
    """{lettre: [produits triés par quantité manquante décroissante]} pour les
    rayons du PDF (RAYONS_PDF, dans cet ordre) ; les autres rayons et les
    produits au rayon inconnu sont écartés."""
    rayons = {}
    for p in produits.values():
        lettre = rayon_produit(rayon_de, p["ean"], p["libelle"])
        if lettre in RAYONS_PDF:
            rayons.setdefault(lettre, []).append(p)
    for liste in rayons.values():
        liste.sort(key=lambda p: (-p["qte"], p["libelle"]))
    return {l: rayons[l] for l in RAYONS_PDF if l in rayons}


def nom_rayon(lettre):
    if lettre == SANS_RAYON:
        return "Rayon inconnu"
    return NOMS_RAYONS.get(lettre, "Autre rayon")


# ─────────────────────────────────────────────────────────────────
# Totaux par préparateur (CSV)
# ─────────────────────────────────────────────────────────────────

def _decimal(v):
    return "" if v is None else f"{v:.2f}".replace(".", ",")


def lignes_preparateurs(lignes):
    """Lignes du CSV : une ligne par préparateur (tous rayons) avec la
    quantité manquante et le CA manquant, triées par nom."""
    totaux = {}
    for ligne in lignes:
        manque = ligne["a_collecter"] - ligne["collectee"]
        if manque <= 0:
            continue
        prep = ligne["preparateur"] or "(sans préparateur)"
        t = totaux.setdefault(prep, [0, 0.0])
        t[0] += manque
        prix = prix_unitaire(ligne)
        if prix is not None:
            t[1] += prix * manque
    return [["Préparateur", "Qté manquante", "CA"]] + [
        [prep, _qte(q), _decimal(ca)] for prep, (q, ca) in sorted(totaux.items())]


def ecrire_csv(lignes_csv, chemin):
    """CSV pour Excel : UTF-8 avec BOM, séparateur « ; », fins de ligne CRLF."""
    with open(chemin, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, delimiter=";", lineterminator="\r\n").writerows(lignes_csv)
    return chemin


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
    from reportlab.platypus import (CondPageBreak, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)
    from reportlab.graphics.barcode import createBarcodeDrawing

    BLEU = colors.HexColor("#006797")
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
    if not rayons:
        elements.append(Paragraph("Aucun manquant dans les rayons ELDPH.", styles["Normal"]))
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
        for p in produits:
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
                Paragraph("Oui" if p["promo"] else "Non", petit_c),
                Paragraph(prix_txt, petit_c),
                Paragraph(_qte(p["qte"]), qte_s),
                Paragraph(texte_types(p["types"]), petit_c),
            ])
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
        # Rayons à la suite : saut de page seulement s'il ne reste pas la
        # place du titre, de l'en-tête et de deux lignes.
        elements.append(CondPageBreak(45 * mm))
        elements.append(Paragraph(nom_rayon(lettre), titre_rayon))
        elements.append(tableau)
        elements.append(Spacer(1, 4 * mm))

    doc = SimpleDocTemplate(chemin_pdf, pagesize=A4, topMargin=8 * mm,
                            bottomMargin=10 * mm, leftMargin=8 * mm, rightMargin=8 * mm,
                            title=re.sub(r"<[^>]+>", "", titre))
    doc.build(elements, canvasmaker=canvas_pied_de_page())
    return chemin_pdf


def _jour_source(nom_source):
    """(AAAA, MM, JJ) lu dans le nom du fichier source, ou None."""
    m = re.search(r"(\d{4})(\d{2})(\d{2})", nom_source)
    return m.groups() if m else None


def construire(chemin_source, chemin_pdf, rayon_de, chemin_csv=None):
    """Génère le PDF (et le CSV préparateurs si chemin_csv)."""
    jour = _jour_source(os.path.basename(chemin_source))
    lignes = lire_manquants(chemin_source)
    confidentiel.masquer(*{l["preparateur"] for l in lignes if l["preparateur"]})
    produits = regrouper(lignes)
    rayons = par_rayon(produits, rayon_de)
    titre = f"Manquants du {jour[2]}/{jour[1]}/{jour[0]}" if jour else "Manquants"
    generer_pdf(rayons, titre, chemin_pdf)
    print(f"  {sum(len(v) for v in rayons.values())} produit(s) manquant(s) ELDPH "
          f"sur {len(produits)} → {os.path.basename(chemin_pdf)}")
    if chemin_csv:
        ecrire_csv(lignes_preparateurs(lignes), chemin_csv)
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
    jour = _jour_source(nom_source)
    return f"manquants_{''.join(jour)}.pdf" if jour else \
        "manquants_" + os.path.splitext(nom_source)[0][len(PREFIXE_SOURCE):].strip("_") + ".pdf"


def choisir_source(fichiers):
    """Fichier source à traiter : celui du dossier (le plus récent s'il y en
    a plusieurs : date du nom, puis date de modification). None si absent."""
    sources = [f for f in fichiers
               if f["name"].startswith(PREFIXE_SOURCE)
               and f["name"].lower().endswith((".csv", ".xlsx", ".xlsm"))]
    if not sources:
        return None
    return max(sources, key=lambda f: ("".join(_jour_source(f["name"]) or ()), f["modifiedTime"]))


def _deposer(svc, chemin, dossier_id, nom_fichier, mime):
    from googleapiclient.http import MediaFileUpload
    existant = svc.files().list(
        q=f"name='{nom_fichier}' and '{dossier_id}' in parents and trashed=false",
        fields="files(id)").execute().get("files", [])
    media = MediaFileUpload(chemin, mimetype=mime)
    if existant:
        svc.files().update(fileId=existant[0]["id"], media_body=media).execute()
    else:
        svc.files().create(body={"name": nom_fichier, "parents": [dossier_id]},
                           media_body=media, fields="id").execute()


def main_drive():
    from googleapiclient.http import MediaIoBaseDownload

    svc = cs._get_drive_service()
    if not svc:
        print("ERREUR : Drive inaccessible.")
        return 1
    github_id = _sous_dossier(svc, "root", DOSSIER_GITHUB)
    dossier_id = github_id and _sous_dossier(svc, github_id, DOSSIER_MANQUANTS)
    if not dossier_id:
        print(f"ERREUR : dossier Drive {DOSSIER_GITHUB}/{DOSSIER_MANQUANTS} introuvable.")
        return 1
    confidentiel.masquer(github_id, dossier_id)
    fichiers = svc.files().list(
        q=f"'{dossier_id}' in parents and trashed=false",
        fields="files(id,name,modifiedTime)", pageSize=1000).execute().get("files", [])
    source = choisir_source(fichiers)
    if not source:
        print(f"ERREUR : aucun fichier {PREFIXE_SOURCE} dans {DOSSIER_GITHUB}/{DOSSIER_MANQUANTS}.")
        return 1

    print(f"Traitement de {source['name']}")
    rayon_de = charger_rayons()
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    local = os.path.join(cs.WORK_DIR, source["name"])
    with open(local, "wb") as fh:
        dl = MediaIoBaseDownload(fh, svc.files().get_media(fileId=source["id"]))
        fini = False
        while not fini:
            _, fini = dl.next_chunk()

    nom_sortie = nom_pdf(source["name"])
    a, m, j = _jour_source(source["name"]) or (None, None, None)
    nom_csv = f"manquants_preparateurs_{j}_{m}.csv" if j else None
    chemin_csv = os.path.join(cs.WORK_DIR, nom_csv) if nom_csv else None
    chemin_pdf = construire(local, os.path.join(cs.WORK_DIR, nom_sortie), rayon_de, chemin_csv)
    _deposer(svc, chemin_pdf, dossier_id, nom_sortie, "application/pdf")
    print(f"  {nom_sortie} déposé dans {DOSSIER_GITHUB}/{DOSSIER_MANQUANTS}.")

    if nom_csv:
        archives = cs._get_or_create_subfolder_drive(svc, cs.DRIVE_CONFIG_FOLDER_ID, "Archives")
        manquants = archives and cs._get_or_create_subfolder_drive(svc, archives, DOSSIER_ARCHIVE)
        confidentiel.masquer(archives, manquants)

        def dossier_mois(sous_dossier):
            parent = manquants and cs._get_or_create_subfolder_drive(svc, manquants, sous_dossier)
            mois = parent and cs._get_or_create_subfolder_drive(svc, parent, f"{m}_{a}")
            confidentiel.masquer(parent, mois)
            if not mois:
                print(f"ERREUR : dossier Archives/{DOSSIER_ARCHIVE}/{sous_dossier}/{m}_{a} introuvable.")
            return mois

        mois_pdf = dossier_mois(SOUS_DOSSIER_PDF)
        mois_prep = dossier_mois(SOUS_DOSSIER_PREPARATEURS)
        if not (mois_pdf and mois_prep):
            return 1
        rep_pdf = f"Archives/{DOSSIER_ARCHIVE}/{SOUS_DOSSIER_PDF}/{m}_{a}"
        rep_prep = f"Archives/{DOSSIER_ARCHIVE}/{SOUS_DOSSIER_PREPARATEURS}/{m}_{a}"
        # Sauvegarde du PDF généré.
        nom_pdf_archive = f"manquants_{j}_{m}.pdf"
        _deposer(svc, chemin_pdf, mois_pdf, nom_pdf_archive, "application/pdf")
        print(f"  {nom_pdf_archive} déposé dans {rep_pdf}.")
        # Fichier source archivé tel quel (mêmes octets, même extension).
        nom_brut = f"manquants_{j}_{m}{os.path.splitext(source['name'])[1].lower()}"
        _deposer(svc, local, mois_pdf, nom_brut,
                 "text/csv" if nom_brut.endswith(".csv") else
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        print(f"  {nom_brut} déposé dans {rep_pdf}.")
        _deposer(svc, chemin_csv, mois_prep, nom_csv, "text/csv")
        print(f"  {nom_csv} déposé dans {rep_prep}.")
    return 0


def main():
    args = sys.argv[1:]

    def option(nom):
        return args[args.index(nom) + 1] if nom in args and args.index(nom) + 1 < len(args) else None

    if "--local" in args:
        source = option("--local")
        sortie = option("--sortie") or os.path.join(os.path.dirname(source) or ".",
                                                      nom_pdf(os.path.basename(source)))
        csv_sortie = os.path.splitext(sortie)[0] + "_preparateurs.csv"
        construire(source, sortie, charger_rayons(), csv_sortie)
        return 0
    return main_drive()


if __name__ == "__main__":
    sys.exit(main())
