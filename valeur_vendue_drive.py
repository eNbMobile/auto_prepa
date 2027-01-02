#!/usr/bin/env python3
"""
Valeur vendue au Drive du jour : somme, sur tous les gencods vendus, de
(UVC vendues × prix de vente), le prix venant de la colonne « Prix Vte » de
l'export de stocks du matin du même jour (Archives/stocks/
stock_JJ_MM_AAAA_matin.xlsx).

Le résultat est inscrit dans le classeur Drive « CA DRIVE AAAA.xlsx »,
onglet « RÉALISATION », dans un tableau « VALEUR VENDUE DRIVE » placé sous
le tableau « NB COMMANDES DRIVE » (colonnes K à R, mêmes lignes que le tableau
« CA MAGASIN » en A..H : une ligne par semaine « S n », une colonne par jour
du lundi au samedi, totaux par semaine et par jour). Ces lignes changent
d'une année à l'autre (58 à 113 en 2026, qui a une S 53 ; 57 à 111 en 2027) :
elles sont repérées dans le classeur (cf. _disposition).

Le classeur est un .xlsx (pas un Google Sheets natif) : il est téléchargé,
seul le XML de l'onglet RÉALISATION est modifié (les autres parties du
fichier sont recopiées octet pour octet, pour ne rien perdre de la mise en
forme, des commentaires…), puis réimporté sous le même identifiant Drive.

Un second tableau, « VALEUR VENDUE DRIVE CLASSEURS CDE » (T à AA, même
disposition), reçoit la même valeur restreinte aux produits rangés, dans le
stock du jour, dans les classeurs DRIVE EPICERIE, DRIVE DPH, DRIVE LIQUIDES,
DRIVE ANIMAUX, DRIVE PALETTE COMPLETE, un classeur « DRIVE CARTE U <mois> »
ou un classeur de semaine « DRIVE Snn … » (aucun autre). Le classeur d'un
produit change d'un jour à l'autre : il est lu dans le même export que les
prix (ou, si cet export n'a pas de colonne « Classeur », dans l'export
archivé le plus proche qui en a une).
"""
import io
import os
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from datetime import date

import controle_stocks as cs

ONGLET = "RÉALISATION"
TITRE_TABLEAU = "VALEUR VENDUE DRIVE"
TITRE_TABLEAU_CLASSEURS = "VALEUR VENDUE DRIVE CLASSEURS CDE"

# Classeurs retenus pour le tableau « CLASSEURS CDE » : voir
# cs.est_classeur_cde (DRIVE EPICERIE, DPH, LIQUIDES, ANIMAUX, PALETTE
# COMPLETE, « DRIVE S<n°> … » et « DRIVE CARTE U <mois> »).
CLASSEURS_CDE = cs.CLASSEURS_CDE
est_classeur_cde = cs.est_classeur_cde

# Tableau modèle (CA MAGASIN, A..H) et tableaux cibles, sur les mêmes lignes.
TITRE_MODELE = "CA MAGASIN"
COLS_MODELE = ["A", "B", "C", "D", "E", "F", "G", "H"]
COLS_CIBLE  = ["K", "L", "M", "N", "O", "P", "Q", "R"]
COLS_CIBLE_CLASSEURS = ["T", "U", "V", "W", "X", "Y", "Z", "AA"]

_NS  = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RNS = "http://schemas.openxmlformats.org/package/2006/relationships"
_ONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ─────────────────────────────────────────────────────────────────
# Calcul
# ─────────────────────────────────────────────────────────────────

def lire_prix(chemin):
    """{gencod: prix de vente} depuis un export de stocks (colonne « Prix Vte »)."""
    ext = os.path.splitext(chemin)[1].lower()
    rows = cs._rows_depuis_xlsx(chemin) if ext in (".xlsx", ".xls") else cs._rows_depuis_csv(chemin)
    prix = {}
    idx_gencod = idx_prix = None
    for row in rows:
        if idx_gencod is None:
            norm = [c.strip().lower() for c in row]
            if "gencod" in norm:
                idx_gencod = norm.index("gencod")
                for i, h in enumerate(norm):
                    if re.match(r"prix\s*v", h):
                        idx_prix = i
                if idx_prix is None:
                    raise ValueError(f"Colonne 'Prix Vte' introuvable dans {chemin}.")
            continue
        if len(row) <= max(idx_gencod, idx_prix):
            continue
        g = row[idx_gencod].strip()
        if g.isdigit():
            g = g.lstrip("0").zfill(13)
        if not re.match(r"^\d{5,}$", g):
            continue
        try:
            prix[g] = float(row[idx_prix].strip().replace(",", ".").replace(" ", ""))
        except ValueError:
            pass
    if idx_gencod is None:
        raise ValueError(f"Colonne 'Gencod' introuvable dans {chemin}.")
    return prix


def calculer_valeur_vendue(ventes, prix):
    """Retourne (valeur arrondie au centime, [gencods vendus sans prix])."""
    total = 0.0
    sans_prix = []
    for gencod, qty in ventes.items():
        p = prix.get(gencod)
        if p is None:
            sans_prix.append(gencod)
            continue
        total += qty * p
    return round(total, 2), sorted(sans_prix)


def filtrer_classeurs_cde(ventes, classeurs):
    """Ventes restreintes aux gencods rangés dans un classeur retenu."""
    return {g: q for g, q in ventes.items() if est_classeur_cde(classeurs.get(g, ""))}


# ─────────────────────────────────────────────────────────────────
# Écriture dans le .xlsx (XML de l'onglet uniquement)
# ─────────────────────────────────────────────────────────────────

def _chemin_onglet(zf, nom_onglet):
    cible = unicodedata.normalize("NFC", nom_onglet)
    rid = None
    for sh in ET.fromstring(zf.read("xl/workbook.xml")).iter(f"{{{_NS}}}sheet"):
        if unicodedata.normalize("NFC", sh.get("name", "")) == cible:
            rid = sh.get(f"{{{_ONS}}}id")
            break
    if rid is None:
        raise ValueError(f"Onglet « {nom_onglet} » introuvable dans le classeur.")
    for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")).iter(f"{{{_RNS}}}Relationship"):
        if rel.get("Id") == rid:
            t = rel.get("Target", "").lstrip("/")
            return t if t.startswith("xl/") else f"xl/{t}"
    raise ValueError(f"Fichier de l'onglet « {nom_onglet} » introuvable.")


_RE_CELLULE = re.compile(r'<c r="([A-Z]+)(\d+)"([^>]*?)(?:/>|>(.*?)</c>)', re.S)


def _cellules(contenu_ligne):
    """{colonne: (attributs, contenu interne ou None)} d'une ligne."""
    return {m.group(1): (m.group(3), m.group(4)) for m in _RE_CELLULE.finditer(contenu_ligne)}


def _style(attrs):
    m = re.search(r'\ss="(\d+)"', attrs or "")
    return f' s="{m.group(1)}"' if m else ""


def _nombre(contenu):
    m = re.search(r"<v>([^<]*)</v>", contenu or "")
    if not m or "<f" in (contenu or ""):
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _fmt(x):
    x = round(x, 2)
    return str(int(x)) if x == int(x) else repr(x)


def _col_idx(col):
    return cs._col_index(col)


def _textes_partages(zf):
    """Liste des textes de xl/sharedStrings.xml."""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    racine = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.iter(f"{{{_NS}}}t"))
            for si in racine.findall(f"{{{_NS}}}si")]


def _disposition(xml_onglet, textes):
    """(ligne du titre, ligne « Total ») du tableau CA MAGASIN, d'après les
    libellés de la colonne A. La ligne des jours suit le titre, puis « S 1 »."""
    titre = None
    for m in re.finditer(r'<row r="(\d+)"[^>]*>(.*?)</row>', xml_onglet, re.S):
        attrs, contenu = _cellules(m.group(2)).get("A", ("", None))
        v = re.search(r"<v>(\d+)</v>", contenu or "")
        if 't="s"' not in (attrs or "") or not v or int(v.group(1)) >= len(textes):
            continue
        texte = textes[int(v.group(1))].strip().upper()
        if titre is None:
            if texte == TITRE_MODELE:
                titre = int(m.group(1))
        elif texte == "TOTAL":
            return titre, int(m.group(1))
    raise ValueError(f"Tableau « {TITRE_MODELE} » introuvable dans l'onglet {ONGLET}.")


def inscrire_valeur(xml_onglet, disposition, semaine, jour_idx, valeur,
                    cols_cible=COLS_CIBLE, titre=TITRE_TABLEAU):
    """Construit/met à jour le tableau `cols_cible` dans le XML de l'onglet, sur
    les lignes `disposition` (cf. _disposition), et y inscrit `valeur` pour la
    semaine ISO `semaine` et le jour `jour_idx` (0 = lundi … 5 = samedi). Les
    valeurs déjà présentes dans le tableau sont conservées. Retourne le
    nouveau XML."""
    ligne_titre, ligne_total = disposition
    ligne_jours = ligne_titre + 1
    ligne_s1 = ligne_titre + 2
    derniere_semaine = ligne_total - 1
    if not 1 <= semaine <= ligne_total - ligne_s1 or not 0 <= jour_idx <= 5:
        raise ValueError(f"Semaine {semaine} / jour {jour_idx} hors tableau.")

    lignes = {}
    for n in range(ligne_titre, ligne_total + 1):
        m = re.search(r'<row r="%d"([^>]*)>(.*?)</row>' % n, xml_onglet, re.S)
        if not m:
            raise ValueError(f"Ligne {n} absente de l'onglet {ONGLET}.")
        lignes[n] = m

    # Valeurs déjà saisies (L..Q, lignes des semaines)
    valeurs = {}
    for n in range(ligne_s1, derniere_semaine + 1):
        cells = _cellules(lignes[n].group(2))
        for j, col in enumerate(cols_cible[1:7]):
            if col in cells:
                v = _nombre(cells[col][1])
                if v is not None:
                    valeurs[(n, j)] = v
    valeurs[(ligne_s1 + semaine - 1, jour_idx)] = round(valeur, 2)

    def somme_ligne(n):
        return sum(valeurs.get((n, j), 0.0) for j in range(6))

    def somme_jour(j):
        return sum(valeurs.get((n, j), 0.0) for n in range(ligne_s1, derniere_semaine + 1))

    morceaux = []
    pos = 0
    for n in range(ligne_titre, ligne_total + 1):
        m = lignes[n]
        cells = _cellules(m.group(2))
        modele = {c: cells.get(c, ("", None)) for c in COLS_MODELE}
        nouvelles = {}
        for k, (cm, cc) in enumerate(zip(COLS_MODELE, cols_cible)):
            attrs, contenu = modele[cm]
            s = _style(attrs)
            ref = f"{cc}{n}"
            if n == ligne_titre:
                if k == 0:
                    nouvelles[cc] = (f'<c r="{ref}"{s} t="inlineStr"><is><t>{titre}</t></is></c>')
                else:
                    nouvelles[cc] = f'<c r="{ref}"{s}/>'
            elif n == ligne_jours or (k == 0):
                # En-têtes des jours / libellés « S n » / « Total » : recopie du modèle
                t = re.search(r'\st="[^"]*"', attrs or "")
                t = t.group(0) if t else ""
                if contenu is None or "<f" in contenu:
                    nouvelles[cc] = f'<c r="{ref}"{s}/>'
                else:
                    nouvelles[cc] = f'<c r="{ref}"{s}{t}>{contenu}</c>'
            elif n == ligne_total:
                if k == 7:
                    tot = sum(somme_jour(j) for j in range(6))
                    f = f"SUM({cols_cible[1]}{n}:{cols_cible[6]}{n})"
                else:
                    tot = somme_jour(k - 1)
                    f = f"SUM({cc}{ligne_s1}:{cc}{derniere_semaine})"
                nouvelles[cc] = f'<c r="{ref}"{s}><f>{f}</f><v>{_fmt(tot)}</v></c>'
            elif k == 7:
                f = f"SUM({cols_cible[1]}{n}:{cols_cible[6]}{n})"
                nouvelles[cc] = f'<c r="{ref}"{s}><f>{f}</f><v>{_fmt(somme_ligne(n))}</v></c>'
            else:
                v = valeurs.get((n, k - 1))
                nouvelles[cc] = (f'<c r="{ref}"{s}><v>{_fmt(v)}</v></c>' if v is not None
                                 else f'<c r="{ref}"{s}/>')

        # Fusion : cellules existantes hors K..R + nouvelles, triées par colonne
        conservees = [(mm.group(1), mm.group(0)) for mm in _RE_CELLULE.finditer(m.group(2))
                      if mm.group(1) not in cols_cible]
        toutes = conservees + list(nouvelles.items())
        toutes.sort(key=lambda x: _col_idx(x[0]))
        attrs_ligne = re.sub(r'\sspans="[^"]*"', "", m.group(1))
        morceaux.append(xml_onglet[pos:m.start()])
        morceaux.append(f'<row r="{n}"{attrs_ligne}>' + "".join(x[1] for x in toutes) + "</row>")
        pos = m.end()
    morceaux.append(xml_onglet[pos:])
    xml = "".join(morceaux)

    # Fusion du titre (ex. K58:R58)
    fusion = f"{cols_cible[0]}{ligne_titre}:{cols_cible[-1]}{ligne_titre}"
    if f'<mergeCell ref="{fusion}"/>' not in xml:
        if "<mergeCells" in xml:
            xml = re.sub(r'<mergeCells count="(\d+)">',
                         lambda mm: f'<mergeCells count="{int(mm.group(1)) + 1}"><mergeCell ref="{fusion}"/>',
                         xml, count=1)
        else:
            xml = xml.replace("</sheetData>",
                              f'</sheetData><mergeCells count="1"><mergeCell ref="{fusion}"/></mergeCells>', 1)
    return xml


def modifier_classeur(contenu_xlsx, jour, valeur=None, valeurs_classeurs=None):
    """Retourne les octets du .xlsx avec la valeur du jour inscrite.
    `jour` peut aussi être un dict {date: valeur} pour inscrire plusieurs jours.
    `valeurs_classeurs` ({date: valeur}) va dans le tableau CLASSEURS CDE."""
    valeurs = jour if isinstance(jour, dict) else {jour: valeur}
    with zipfile.ZipFile(io.BytesIO(contenu_xlsx)) as zin:
        chemin = _chemin_onglet(zin, ONGLET)
        xml = zin.read(chemin).decode("utf-8")
        disposition = _disposition(xml, _textes_partages(zin))
        for j, v in sorted(valeurs.items()):
            xml = inscrire_valeur(xml, disposition, j.isocalendar()[1], j.weekday(), v)
        for j, v in sorted((valeurs_classeurs or {}).items()):
            xml = inscrire_valeur(xml, disposition, j.isocalendar()[1], j.weekday(), v,
                                  COLS_CIBLE_CLASSEURS, TITRE_TABLEAU_CLASSEURS)
        sortie = io.BytesIO()
        with zipfile.ZipFile(sortie, "w") as zout:
            for info in zin.infolist():
                data = xml.encode("utf-8") if info.filename == chemin else zin.read(info.filename)
                zout.writestr(info, data, compress_type=info.compress_type)
    return sortie.getvalue()


# ─────────────────────────────────────────────────────────────────
# Drive
# ─────────────────────────────────────────────────────────────────

def _trouver_classeur(svc, annee):
    fichier = f"CA DRIVE {annee}.xlsx"
    res = svc.files().list(
        q=f"name='{fichier}' and trashed=false",
        fields="files(id,name,modifiedTime)", orderBy="modifiedTime desc",
        supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute()
    files = res.get("files", [])
    if not files:
        raise FileNotFoundError(f"« {fichier} » introuvable sur Drive.")
    return files[0]["id"], fichier


def inscrire_dans_ca_drive(jour, valeur=None, valeurs_classeurs=None):
    """Inscrit `valeur` pour `jour` (ou un dict {date: valeur}) et, s'il est
    fourni, `valeurs_classeurs` ({date: valeur}, tableau CLASSEURS CDE) dans
    « CA DRIVE <année ISO>.xlsx », en un seul aller-retour par classeur."""
    from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
    valeurs = dict(jour) if isinstance(jour, dict) else {jour: valeur}
    valeurs_classeurs = dict(valeurs_classeurs or {})
    for j in sorted({j for j in list(valeurs) + list(valeurs_classeurs) if j.weekday() == 6}):
        print(f"  {j.strftime('%d/%m/%Y')} (dimanche) : pas de colonne, rien inscrit.")
        valeurs.pop(j, None)
        valeurs_classeurs.pop(j, None)
    if not valeurs and not valeurs_classeurs:
        return
    svc = cs._get_drive_service()
    if not svc:
        raise RuntimeError("Drive inaccessible.")
    par_annee = {}
    for k, d in ((0, valeurs), (1, valeurs_classeurs)):
        for j, v in d.items():
            par_annee.setdefault(j.isocalendar()[0], ({}, {}))[k][j] = v
    for annee, (vals, vals_cl) in sorted(par_annee.items()):
        file_id, fichier = _trouver_classeur(svc, annee)
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=file_id))
        done = False
        while not done:
            _, done = dl.next_chunk()
        nouveau = modifier_classeur(buf.getvalue(), vals, valeurs_classeurs=vals_cl)
        media = MediaIoBaseUpload(io.BytesIO(nouveau), mimetype=_MIME_XLSX, resumable=False)
        svc.files().update(fileId=file_id, media_body=media, supportsAllDrives=True).execute()
        for titre, d in ((TITRE_TABLEAU, vals), (TITRE_TABLEAU_CLASSEURS, vals_cl)):
            for j, v in sorted(d.items()):
                print(f"  {fichier} / {titre} : S {j.isocalendar()[1]}, "
                      f"{_JOURS[j.weekday()]} {j.strftime('%d/%m')} = {v:.2f} €")


_JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


# Seul le prix sert : en rattrapage, on prend l'export archivé le plus proche,
# quel que soit l'écart (borné à 3 jours si la liste des archives est indisponible,
# pour ne pas multiplier les essais de téléchargement).
FENETRE_SECOURS_JOURS = 366
FENETRE_SECOURS_SANS_LISTE = 3
_SUFFIXES = ("matin", "j", "soir", "j1")


def _candidats_stock(jour, secours=False, disponibles=None):
    """Noms d'archive du stock donnant les prix du jour, par ordre de préférence :
    stock du matin (stock_JJ_MM_AAAA_matin.xlsx, ou _j.xlsx avant le 12/09/2026).
    En secours (rattrapage) : l'export archivé le plus proche, la veille passant
    avant le lendemain (seul le prix sert, pas le stock).
    `disponibles` (noms présents dans Archives/stocks) évite les essais inutiles."""
    from datetime import timedelta

    def noms(j, suffixes):
        return [f"stock_{j.strftime('%d_%m_%Y')}_{x}.xlsx" for x in suffixes]

    liste = noms(jour, ("matin", "j"))
    if secours:
        liste += noms(jour - timedelta(days=1), ("soir", "j1"))
        fenetre = FENETRE_SECOURS_JOURS if disponibles is not None else FENETRE_SECOURS_SANS_LISTE
        for d in range(1, fenetre + 1):
            liste += noms(jour - timedelta(days=d), _SUFFIXES)
            liste += noms(jour + timedelta(days=d), _SUFFIXES)
            if d == 1:
                liste += noms(jour, ("soir", "j1"))
    vus, ordre = set(), []
    for n in liste:
        if n not in vus and (disponibles is None or n in disponibles):
            vus.add(n)
            ordre.append(n)
    return ordre


def _lister_archives_stocks():
    """Noms des fichiers de Archives/stocks (None si Drive indisponible)."""
    try:
        svc = cs._get_drive_service()
        archives = cs._trouver_dossier_drive(svc, cs.DRIVE_CONFIG_FOLDER_ID, "Archives")
        stocks = cs._trouver_dossier_drive(svc, archives, "stocks")
        noms, token = set(), None
        while True:
            res = svc.files().list(q=f"'{stocks}' in parents and trashed=false",
                                   fields="nextPageToken, files(name)", pageSize=1000,
                                   pageToken=token).execute()
            noms.update(f["name"] for f in res.get("files", []))
            token = res.get("nextPageToken")
            if not token:
                return noms
    except Exception as e:
        print(f"  Liste Archives/stocks indisponible ({e}) : essais un par un.")
        return None


def _telecharger_stock(nom_stock):
    return cs.telecharger_fichier_archive(
        "stocks", nom_stock, os.path.join(cs.WORK_DIR, nom_stock),
        root_id=cs.DRIVE_CONFIG_FOLDER_ID)


def _classeurs_du_jour(jour, chemin, nom_stock, disponibles=None):
    """({gencod: classeur}, nom de l'export lu) : classeurs de l'export des
    prix ; s'il n'a pas de colonne « Classeur » (certains exports de l'été
    2026), ceux de l'export archivé le plus proche qui en a une.
    ({}, None) si aucun n'en a."""
    classeurs = cs.lire_stock(chemin, classeur_requis=False)[2]
    if classeurs:
        return classeurs, nom_stock
    for autre in _candidats_stock(jour, True, disponibles):
        if autre == nom_stock:
            continue
        chemin_autre = _telecharger_stock(autre)
        if chemin_autre:
            classeurs = cs.lire_stock(chemin_autre, classeur_requis=False)[2]
            if classeurs:
                return classeurs, autre
    return {}, None


def _valeur_du_jour(jour, ventes, secours=False, disponibles=None):
    """(valeur vendue, valeur vendue classeurs CDE — None si aucun export
    archivé ne donne les classeurs)."""
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    chemin = nom_stock = None
    for nom_stock in _candidats_stock(jour, secours, disponibles):
        chemin = _telecharger_stock(nom_stock)
        if chemin:
            break
    if not chemin:
        raise FileNotFoundError(f"Archives/stocks/{cs.nom_archive_stock(jour, 'matin')} "
                                f"introuvable sur Drive.")
    prix = lire_prix(chemin)
    valeur, sans_prix = calculer_valeur_vendue(ventes, prix)
    print(f"\nValeur vendue au Drive du {jour.strftime('%d/%m/%Y')} : {valeur:.2f} € "
          f"({len(ventes)} gencods, prix de {nom_stock})")
    if sans_prix:
        print(f"  {len(sans_prix)} gencod(s) vendu(s) sans prix dans {nom_stock} "
              f"(non valorisés) : {', '.join(sans_prix[:20])}{' …' if len(sans_prix) > 20 else ''}")
    classeurs, source = _classeurs_du_jour(jour, chemin, nom_stock, disponibles)
    if not classeurs:
        print("  Classeurs CDE : aucun export archivé avec une colonne « Classeur ».")
        return valeur, None
    ventes_cde = filtrer_classeurs_cde(ventes, classeurs)
    valeur_cde, _ = calculer_valeur_vendue(ventes_cde, prix)
    print(f"  Dont classeurs CDE : {valeur_cde:.2f} € ({len(ventes_cde)} gencods, "
          f"classeurs de {source})")
    return valeur, valeur_cde


def traiter(jour, ventes):
    """Calcule la valeur vendue du jour (totale et classeurs CDE) et
    l'inscrit dans CA DRIVE. Retourne la valeur totale. Lève une exception
    en cas d'échec (après avoir inscrit la valeur totale si seuls les
    classeurs manquent)."""
    valeur, valeur_cde = _valeur_du_jour(jour, ventes)
    inscrire_dans_ca_drive(jour, valeur,
                           valeurs_classeurs={jour: valeur_cde} if valeur_cde is not None else None)
    if valeur_cde is None:
        raise RuntimeError("valeur vendue classeurs CDE non calculée : aucun export de "
                           "stock archivé avec une colonne « Classeur ».")
    return valeur


def rattraper(du, au, classeurs_seulement=False):
    """Rattrapage du..au (inclus, lundi–samedi) depuis les ventes archivées
    (Archives/ventes/ventes_JJ_MM.csv, filtrées sur les gencods R1 comme la
    routine) : aucun recalcul depuis les BDC. Avec `classeurs_seulement`,
    seul le tableau CLASSEURS CDE est réécrit.
    Retourne la liste des jours non traités."""
    from datetime import timedelta
    valeurs, valeurs_cde, manquants = {}, {}, []
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    # Les ventes archivées les plus anciennes (mai 2026) couvrent tous les
    # produits : même filtre R1 que la routine, pour des valeurs comparables.
    gencods_r1 = cs.charger_gencods_r1()
    disponibles = _lister_archives_stocks()
    j = du
    while j <= au:
        if j.weekday() != 6:
            nom_csv = f"ventes_{j.strftime('%d_%m')}.csv"
            chemin = cs.telecharger_fichier_archive(
                "ventes", nom_csv, os.path.join(cs.WORK_DIR, nom_csv),
                root_id=cs.DRIVE_CONFIG_FOLDER_ID)
            try:
                if not chemin:
                    raise FileNotFoundError(f"Archives/ventes/{nom_csv} introuvable.")
                ventes, _ = cs._charger_ventes_csv(chemin)
                if gencods_r1:
                    ventes = {g: q for g, q in ventes.items() if g in gencods_r1}
                v, v_cde = _valeur_du_jour(j, ventes, secours=True, disponibles=disponibles)
                if not classeurs_seulement:
                    valeurs[j] = v
                if v_cde is not None:
                    valeurs_cde[j] = v_cde
                else:
                    manquants.append(j)
            except Exception as e:
                print(f"  {j.strftime('%d/%m/%Y')} non traité : {e}")
                manquants.append(j)
        j += timedelta(days=1)
    print(f"\n{len(valeurs)} valeur(s) totale(s) et {len(valeurs_cde)} valeur(s) classeurs CDE "
          f"à inscrire, {len(manquants)} jour(s) non traité(s) ou incomplet(s).")
    inscrire_dans_ca_drive(valeurs, valeurs_classeurs=valeurs_cde)
    return manquants


def _parse_date(texte):
    jj, mm, aaaa = texte.split("/")
    return date(int(aaaa), int(mm), int(jj))


def main():
    import argparse
    p = argparse.ArgumentParser(description="Rattrapage de la valeur vendue au Drive.")
    p.add_argument("--du", required=True, help="JJ/MM/AAAA")
    p.add_argument("--au", required=True, help="JJ/MM/AAAA")
    p.add_argument("--classeurs-seulement", action="store_true",
                   help="Ne réécrire que le tableau VALEUR VENDUE DRIVE CLASSEURS CDE.")
    a = p.parse_args()
    cs._charger_config()
    manquants = rattraper(_parse_date(a.du), _parse_date(a.au), a.classeurs_seulement)
    if manquants:
        print("Jours non traités : " + ", ".join(j.strftime("%d/%m/%Y") for j in manquants))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
