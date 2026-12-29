#!/usr/bin/env python3

import sys
import os
import csv
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import confidentiel
import jours_fermes

_TZ = ZoneInfo("Europe/Paris")

_BASE    = os.path.dirname(os.path.abspath(__file__))
WORK_DIR = os.environ.get("WORK_DIR", os.path.join(_BASE, "v 4.0.0"))
BDC_DIR  = os.environ.get("BDC_DIR",  os.path.join(_BASE, "BDC"))

TEMP_FILES = [
    "bon_prepa.txt", "bon_anticipation.txt", "bon_prepa_NEW.txt", "bon_prepa_dlc.txt",
    "bon_encaissement.pdf", "bon_encaissement.csv", "bon_encaissement_NEW.csv",
    "base_client.txt", "tri_cde.txt", "tri_heures.txt",
    "tmp", "tmp2", "tmp_NEW", "temp", "gentemp.txt", "temp_lib.txt",
]
_SORTIE_CANDIDATS = [
    ("bon_encaissement.csv", 1, 4),  # gencod;libellé;prix;remise;qty
    ("bon_prepa.txt",        1, 4),  # gencod;libellé;prix;remise;qty (toujours généré)
]

SEUIL_STOCK_BAS = 2  # stock J moins ventes du jour et du lendemain <= ce seuil → alerte "stock insuffisant Drive"

CLASSEUR_DELOTAGE   = "DRIVE DELOTAGE"          # comparé normalisé (majuscules, sans accents)
CLASSEUR_LGV        = "DRIVE LGV"               # idem, pour l'alerte "LGV à commander"
CLASSEUR_STOCK_MAG  = "DRIVE STOCK MAGASIN"     # idem, produits en réserve avec LGV
CLASSEURS_RESERVE   = (CLASSEUR_LGV, CLASSEUR_STOCK_MAG)  # PDF stocks insuffisants « réserve »
CLASSEUR_A_ENLEVER  = "** DRIVE PRODUIT A ENLEVER **"  # idem, exclu des stocks insuffisants
# Produits « en classeur » (réapprovisionnés par classeur de commande) : avec
# les produits en réserve (CLASSEURS_RESERVE), seuls retenus dans les stocks
# insuffisants (les produits des autres classeurs sont exclus). Comparés normalisés, plus tous les
# classeurs de semaine « DRIVE S<n°> … » et « DRIVE CARTE U <mois> ».
CLASSEURS_CDE = ("DRIVE EPICERIE", "DRIVE DPH", "DRIVE LIQUIDES",
                 "DRIVE ANIMAUX", "DRIVE PALETTE COMPLETE")
_RE_CLASSEUR_SEMAINE = re.compile(r"^DRIVE (S\d+|CARTE U)\b")
# Produits en réserve (DRIVE LGV / DRIVE STOCK MAGASIN) : stock insuffisant
# dès que le stock restant est sous COEFF_VMS_RESERVE × VMS.
COEFF_VMS_RESERVE = 0.8
# Produits toujours ignorés dans les stocks insuffisants (quel que soit leur
# classeur) ; ils restent dans le contrôle des écarts.
GENCODS_IGNORES_STOCK_INSUFFISANT = {
    "3274080001005",  # Eau de source Cristaline 6×1,5L
}

# Fichier promo (Drive : GITHUB/PROMOS/PROMOS.xlsx) : un bloc de gencods par
# semaine de promo, la 1re ligne du bloc portant le thème "SXX ..." après les
# colonnes nommées. Un produit LGV en promo la semaine en cours ou la suivante
# se commande à 3×VMS au lieu de 2×VMS.
DOSSIER_GITHUB      = "GITHUB"
DOSSIER_PROMOS      = "PROMOS"
FICHIER_PROMOS      = "PROMOS.xlsx"
COEFF_VMS_LGV       = 2
COEFF_VMS_LGV_PROMO = 3


def _normaliser_classeur(texte):
    """Majuscules sans accents ni astérisques, pour comparer un classeur
    insensiblement à la casse/accents (les classeurs sensibles sont notés
    "**DRIVE XXX**" dans l'export)."""
    import unicodedata
    d = unicodedata.normalize('NFD', (texte or '').strip().upper())
    sans_accents = ''.join(c for c in d if unicodedata.category(c) != 'Mn')
    return sans_accents.replace('*', '').strip()


def est_classeur_cde(classeur):
    """Vrai pour un produit « en classeur » : DRIVE EPICERIE / DPH / LIQUIDES /
    ANIMAUX / PALETTE COMPLETE et les classeurs « DRIVE Snn … » et
    « DRIVE CARTE U … »."""
    n = _normaliser_classeur(classeur)
    return n in CLASSEURS_CDE or bool(_RE_CLASSEUR_SEMAINE.match(n))


def est_classeur_reserve(classeur):
    """Vrai pour les classeurs DRIVE LGV et DRIVE STOCK MAGASIN."""
    return _normaliser_classeur(classeur) in {_normaliser_classeur(c) for c in CLASSEURS_RESERVE}


def est_stock_insuffisant(restant, classeur, vms=0.0, gencod=None):
    """Stock restant insuffisant : <= SEUIL_STOCK_BAS, ou, pour un produit en
    réserve (DRIVE LGV / DRIVE STOCK MAGASIN), < COEFF_VMS_RESERVE × VMS.
    Les gencods de GENCODS_IGNORES_STOCK_INSUFFISANT ne le sont jamais."""
    if gencod in GENCODS_IGNORES_STOCK_INSUFFISANT:
        return False
    if restant <= SEUIL_STOCK_BAS:
        return True
    return est_classeur_reserve(classeur) and restant < COEFF_VMS_RESERVE * (vms or 0.0)


def separer_reserve(rows, classeurs):
    """Sépare les lignes (gencod en 1re position) en deux listes, ordre
    conservé : (produits à aller chercher en réserve = classeurs DRIVE LGV
    et DRIVE STOCK MAGASIN, reste)."""
    res = {_normaliser_classeur(c) for c in CLASSEURS_RESERVE}
    reserve, reste = [], []
    for r in rows:
        (reserve if _normaliser_classeur(classeurs.get(r[0], '')) in res else reste).append(r)
    return reserve, reste

DRIVE_CONFIG_FOLDER_ID = os.environ.get("DRIVE_CONFIG_FOLDER_ID", "")

DRIVE_CONTROLE_FOLDER_ID = ""
DRIVE_BDC_FOLDER_ID      = ""
DRIVE_BONS_FOLDER_ID     = ""  # MobUDrive_Bons : stock consultable dans l'app

_config_drive_index = None   # {nom: file_id}
_config_drive_cache = {}     # {nom: contenu texte}

TOKEN_FILE         = os.path.expanduser("~/.auto_prepa_token.json")
SCOPES             = ["https://www.googleapis.com/auth/drive"]
EMAIL_DESTINATAIRE = ""  # chargé depuis config.json
EMAIL_COPIE_STOCK  = ""  # chargé depuis config.json (email_destinataire_2)
EMAIL_TECHNIQUE    = ""  # alertes techniques : email_technique, sinon email_destinataire

def _col_index(ref):
    """Convertit une référence Excel type 'AB' en index 0-based."""
    idx = 0
    for ch in ref:
        idx = idx * 26 + (ord(ch.upper()) - ord('A') + 1)
    return idx - 1

def _rows_depuis_xlsx(chemin):
    """
    Lit un .xlsx via zipfile + xml.etree (aucune dépendance externe).
    Itère les lignes de la première feuille sous forme de listes de strings.
    """
    NS  = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    RNS = 'http://schemas.openxmlformats.org/package/2006/relationships'
    ONS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'

    with zipfile.ZipFile(chemin) as zf:
        names = zf.namelist()

        shared = []
        if 'xl/sharedStrings.xml' in names:
            with zf.open('xl/sharedStrings.xml') as f:
                for si in ET.parse(f).findall(f'.//{{{NS}}}si'):
                    shared.append(''.join(e.text or '' for e in si.iter(f'{{{NS}}}t')))

        sheet_path = 'xl/worksheets/sheet1.xml'
        if 'xl/workbook.xml' in names and 'xl/_rels/workbook.xml.rels' in names:
            with zf.open('xl/workbook.xml') as f:
                wb_tree = ET.parse(f)
            first_sheet = wb_tree.find(f'.//{{{NS}}}sheet')
            if first_sheet is not None:
                rid = first_sheet.get(f'{{{ONS}}}id')
                with zf.open('xl/_rels/workbook.xml.rels') as f:
                    for rel in ET.parse(f).findall(f'{{{RNS}}}Relationship'):
                        if rel.get('Id') == rid:
                            target = rel.get('Target', '').lstrip('/')
                            sheet_path = target if target.startswith('xl/') else f'xl/{target}'
                            break

        with zf.open(sheet_path) as f:
            ws_tree = ET.parse(f)

        for row_el in ws_tree.findall(f'.//{{{NS}}}row'):
            row = []
            for c in row_el.findall(f'{{{NS}}}c'):
                ref = ''.join(ch for ch in c.get('r', '') if ch.isalpha())
                col = _col_index(ref) if ref else len(row)
                while len(row) < col:
                    row.append('')
                t    = c.get('t', '')
                v_el = c.find(f'{{{NS}}}v')
                val  = ''
                if t == 'inlineStr':
                    # Texte en ligne (<is><t>), sans élément <v>.
                    val = ''.join(e.text or '' for e in c.iter(f'{{{NS}}}t'))
                elif v_el is not None and v_el.text:
                    if t == 's':
                        idx = int(v_el.text)
                        val = shared[idx] if idx < len(shared) else ''
                    else:
                        val = v_el.text
                row.append(str(val).strip())
            yield row

def _rows_depuis_csv(chemin):
    """Itère les lignes d'un fichier CSV (détection auto du séparateur)."""
    with open(chemin, newline='', encoding='utf-8-sig') as f:
        sample = f.read(2048)
    sep = ';' if sample.count(';') >= sample.count(',') else ','
    with open(chemin, newline='', encoding='utf-8-sig') as f:
        yield from csv.reader(f, delimiter=sep)

def lire_stock(chemin, classeur_requis=True):
    """
    Lit un export stock multi-colonnes (.xlsx ou .csv).
    Cherche les colonnes "Gencod", "Stock UC", "Classeur" (classement du
    produit, ex. "DRIVE DÉLOTAGE") et optionnellement "Libellé".
    Si classeur_requis est False, l'absence de la colonne "Classeur" est
    tolérée (le dict des classeurs retourné sera alors vide).
    Retourne ({gencod: stock_uc}, {gencod: libelle}, {gencod: classeur}).
    """
    ext = os.path.splitext(chemin)[1].lower()
    rows = _rows_depuis_xlsx(chemin) if ext in ('.xlsx', '.xls') else _rows_depuis_csv(chemin)

    data      = {}
    libelles  = {}
    classeurs = {}
    idx_gencod = idx_stock = idx_libelle = idx_classeur = None

    # L'en-tête n'est pas forcément en 1re ligne (fichier trié à la main dans
    # Excel : il peut se retrouver en bas) : on le cherche d'abord partout,
    # puis on lit toutes les autres lignes.
    rows = list(rows)
    num_entete = next((n for n, r in enumerate(rows)
                       if 'gencod' in [c.strip().lower() for c in r]), None)
    if num_entete is not None:
        rows = [rows[num_entete]] + rows[:num_entete] + rows[num_entete + 1:]

    for row in rows:
        if idx_gencod is None:
            row_norm = [c.strip().lower() for c in row]
            if 'gencod' in row_norm:
                idx_gencod = row_norm.index('gencod')
                for i, h in enumerate(row_norm):
                    if re.match(r'stock\s*uc', h):
                        idx_stock = i
                    if re.match(r'lib', h):
                        idx_libelle = i
                    if h == 'classeur':
                        idx_classeur = i
                if idx_stock is None:
                    raise ValueError(
                        f"Colonne 'Stock UC' introuvable dans {chemin}.\n"
                        f"En-têtes trouvées : {[c.strip() for c in row]}")
                if idx_classeur is None and classeur_requis:
                    raise ValueError(
                        f"Colonne 'Classeur' introuvable dans {chemin}.\n"
                        f"En-têtes trouvées : {[c.strip() for c in row]}")
            continue

        max_idx = max(idx_gencod, idx_stock)
        if len(row) <= max_idx:
            continue
        gencod = row[idx_gencod].strip().lstrip('0').zfill(13) if row[idx_gencod].strip().isdigit() else row[idx_gencod].strip()
        if not re.match(r'^\d{5,}$', gencod):
            continue
        val_str = row[idx_stock].strip().replace(',', '.').replace(' ', '')
        if not val_str:
            data[gencod] = 0.0
        else:
            try:
                data[gencod] = float(val_str)
            except ValueError:
                pass
        if idx_libelle is not None and len(row) > idx_libelle:
            lib = row[idx_libelle].strip()
            if lib:
                libelles[gencod] = lib
        if idx_classeur is not None and len(row) > idx_classeur:
            classeur = row[idx_classeur].strip()
            if classeur:
                classeurs[gencod] = classeur

    if idx_gencod is None:
        raise ValueError(f"Colonne 'Gencod' introuvable dans {chemin}.")
    return data, libelles, classeurs

def lire_adresses_export(chemin):
    """{gencod: adresse} (« Adresse » de l'export de stock, '' si vide), ou None
    si l'export n'a pas cette colonne ou n'y donne aucune adresse R1."""
    ext = os.path.splitext(chemin)[1].lower()
    rows = list(_rows_depuis_xlsx(chemin) if ext in ('.xlsx', '.xls') else _rows_depuis_csv(chemin))
    entete = next((r for r in rows if 'gencod' in [c.strip().lower() for c in r]), None)
    noms = [c.strip().lower() for c in entete or []]
    if 'adresse' not in noms:
        return None
    i_gencod, i_adresse = noms.index('gencod'), noms.index('adresse')
    adresses = {}
    for r in rows:
        gencod = r[i_gencod].strip() if len(r) > i_gencod else ''
        if r is not entete and re.match(r'^\d{5,}$', gencod):
            adresses[gencod.lstrip('0').zfill(13)] = (
                r[i_adresse].replace(' ', '').upper() if len(r) > i_adresse else '')
    return adresses if any(a.startswith('R1') for a in adresses.values()) else None


# Produits R1 d'après les exports de stock : None = pas encore cherché,
# False = aucun export avec adresses (→ gencod_adresses.csv).
_R1_EXPORT = None


def utiliser_adresses_exports(*chemins):
    """Fixe la liste R1 (charger_gencods_r1) d'après la colonne « Adresse » des
    exports donnés, le plus récent en premier. L'export est à jour, contrairement
    à gencod_adresses.csv. Il ne contient que le stock Drive : un produit sans
    adresse y est gardé, seul un produit adressé ailleurs qu'en R1 est écarté."""
    global _R1_EXPORT
    adresses = {}
    for chemin in chemins:
        try:
            lues = lire_adresses_export(chemin) if chemin and os.path.exists(chemin) else None
        except Exception as e:
            print(f"  Adresses de l'export illisibles : {type(e).__name__}")
            lues = None
        for gencod, adresse in (lues or {}).items():
            adresses[gencod] = adresses.get(gencod) or adresse
    _R1_EXPORT = {g for g, a in adresses.items() if not a or a.startswith('R1')} or False
    if _R1_EXPORT:
        sans = sum(1 for a in adresses.values() if not a)
        print(f"  {len(_R1_EXPORT)} produits R1 d'après l'export de stock (dont {sans} sans adresse)")
    else:
        print("  Pas de colonne « Adresse » dans l'export : produits R1 lus dans gencod_adresses.csv")


def _chercher_adresses_exports():
    """Pour les scripts qui ne lisent pas eux-mêmes un export : j.xlsx et
    j1.xlsx du dossier du contrôle de stocks."""
    if not DRIVE_CONTROLE_FOLDER_ID:
        return
    with tempfile.TemporaryDirectory() as tmp:
        utiliser_adresses_exports(*[
            telecharger_fichier_controle(nom, dest=os.path.join(tmp, nom))
            for nom in ("j.xlsx", "j1.xlsx")])


def _lire_config_drive(nom):
    """Retourne le contenu texte d'un fichier config Drive (cache mémoire par session)."""
    global _config_drive_index
    if nom in _config_drive_cache:
        return _config_drive_cache[nom]
    if not DRIVE_CONFIG_FOLDER_ID:
        return None
    try:
        from googleapiclient.http import MediaIoBaseDownload
        svc = _get_drive_service()
        if not svc:
            return None
        if _config_drive_index is None:
            res = svc.files().list(
                q=f"'{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
                fields="files(id,name)",
            ).execute()
            _config_drive_index = {f["name"]: f["id"] for f in res.get("files", [])}
        if nom not in _config_drive_index:
            print(f"  {nom} absent du dossier config Drive.")
            return None
        req = svc.files().get_media(fileId=_config_drive_index[nom])
        buf = io.BytesIO()
        dl  = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
        contenu = buf.getvalue().decode("utf-8-sig")
        _config_drive_cache[nom] = contenu
        return contenu
    except Exception as e:
        print(f"  _lire_config_drive({nom}) échoué : {e}")
        return None

def ajouter_lignes_config_drive(nom, lignes):
    """Ajoute des lignes à la fin d'un fichier config Drive existant (par
    exemple gencod_nomenclatures.csv) et met à jour le cache mémoire. Une
    seule écriture Drive pour tout `lignes`. Ne lève jamais — retourne False
    en cas d'échec (fichier introuvable, Drive inaccessible, etc.)."""
    if not lignes:
        return True
    contenu = _lire_config_drive(nom)
    if contenu is None:
        return False   # sinon le fichier serait remplacé par les seules lignes
    if contenu and not contenu.endswith("\n"):
        contenu += "\n"
    return ecrire_config_drive(nom, contenu + "\n".join(lignes) + "\n")

def ecrire_config_drive(nom, contenu):
    """Remplace le contenu d'un fichier config Drive existant par `contenu`
    et met à jour le cache mémoire. Ne lève jamais — retourne False en cas
    d'échec (fichier introuvable, Drive inaccessible, etc.)."""
    try:
        from googleapiclient.http import MediaIoBaseUpload

        import envoi_morceaux
        svc = _get_drive_service()
        if not svc or not DRIVE_CONFIG_FOLDER_ID:
            return False
        if _config_drive_index is None or nom not in _config_drive_index:
            res = svc.files().list(
                q=f"name='{nom}' and '{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
                fields="files(id)",
            ).execute()
            files = res.get("files", [])
            if not files:
                print(f"  {nom} introuvable sur Drive — écriture impossible.")
                return False
            file_id = files[0]["id"]
        else:
            file_id = _config_drive_index[nom]
        # Par morceaux (gencod_nomenclatures.csv fait 16 Mo) : Drive ne remplace
        # le fichier qu'une fois l'envoi complet.
        media = MediaIoBaseUpload(io.BytesIO(contenu.encode("utf-8")), mimetype="text/csv",
                                  chunksize=envoi_morceaux.TAILLE_MORCEAU, resumable=bool(contenu))
        requete = svc.files().update(fileId=file_id, media_body=media)
        envoi_morceaux.envoyer(requete) if contenu else requete.execute()
        _config_drive_cache[nom] = contenu
        return True
    except Exception as e:
        # Erreur HTTP : le code seul, le message contient l'URL Drive du fichier.
        resp = getattr(e, "resp", None)
        print(f"  ecrire_config_drive({nom}) échoué : {f'HTTP {resp.status}' if resp else e}")
        return False

def charger_libelles_dict():
    """Charge libelles_dict.csv depuis Drive (mémoire) ou disque. Retourne {gencod: libelle}."""
    contenu = _lire_config_drive("libelles_dict.csv")
    if contenu is None:
        chemin = os.path.join(WORK_DIR, "libelles_dict.csv")
        if not os.path.exists(chemin):
            return {}
        with open(chemin, encoding='utf-8-sig') as f:
            contenu = f.read()
    d = {}
    for row in csv.reader(io.StringIO(contenu), delimiter=';'):
        if len(row) >= 2 and row[1].strip():
            g = row[0].strip()
            if g.isdigit():
                g = g.lstrip('0').zfill(13)
            d[g] = row[1].strip()
    print(f"  {len(d)} libellés chargés depuis libelles_dict.csv")
    return d

def charger_gencods_r1():
    """
    Ensemble des gencods rangés en R1 : colonne « Adresse » de l'export de
    stock (utiliser_adresses_exports) ; à défaut, adresses commençant par 'R1'
    de gencod_adresses.csv, lu depuis Drive (mémoire) ou disque.
    """
    if _R1_EXPORT is None:
        _chercher_adresses_exports()
    if _R1_EXPORT:
        return set(_R1_EXPORT)
    contenu = _lire_config_drive("gencod_adresses.csv")
    if contenu is None:
        chemin = os.path.join(WORK_DIR, "gencod_adresses.csv")
        if not os.path.exists(chemin):
            print("  AVERTISSEMENT : gencod_adresses.csv introuvable — aucun filtre R1 appliqué.")
            return None
        with open(chemin, encoding='utf-8-sig', errors='replace') as f:
            contenu = f.read()
    gencods = set()
    for line in contenu.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(';', 1)
        if len(parts) < 2:
            continue
        gencod, adresse = parts[0].strip(), parts[1].strip()
        if gencod.isdigit():
            gencod = gencod.lstrip('0').zfill(13)
        if adresse.startswith('R1'):
            gencods.add(gencod)
    print(f"  {len(gencods)} gencods R1 chargés depuis gencod_adresses.csv")
    return gencods


def _charger_mapping_gencod_csv(nom_fichier):
    """Lit un fichier config Drive au format 'gencod;valeur' (une ligne par
    gencod, cf. gencod_adresses.csv et gencod_nomenclatures.csv). Retourne
    {gencod: valeur} (valeur brute, non filtrée)."""
    contenu = _lire_config_drive(nom_fichier)
    if contenu is None:
        chemin = os.path.join(WORK_DIR, nom_fichier)
        if not os.path.exists(chemin):
            print(f"  AVERTISSEMENT : {nom_fichier} introuvable.")
            return {}
        with open(chemin, encoding='utf-8-sig', errors='replace') as f:
            contenu = f.read()
    mapping = {}
    for line in contenu.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(';', 1)
        if len(parts) < 2:
            continue
        gencod, valeur = parts[0].strip(), parts[1].strip()
        if gencod.isdigit():
            gencod = gencod.lstrip('0').zfill(13)
        if valeur:
            mapping[gencod] = valeur
    return mapping


def charger_adresses_magasin():
    """Charge gencod_adresses.csv. Retourne {gencod: adresse} en ne retenant
    que les adresses du magasin (préfixe 'M1' ou 'M2') — la réserve ('R1') et
    les autres emplacements ne font pas partie du chemin de préparation."""
    mapping = _charger_mapping_gencod_csv("gencod_adresses.csv")
    adresses = {g: a for g, a in mapping.items() if a.startswith(('M1', 'M2'))}
    print(f"  {len(adresses)} adresses magasin (M1/M2) chargées depuis gencod_adresses.csv")
    return adresses


def charger_gencod_nomenclatures():
    """Charge gencod_nomenclatures.csv. Retourne {gencod: code_nomenclature}
    (code hiérarchique à 18 chiffres rattaché au produit — PAS un gencod : ses
    zéros de tête sont significatifs et ne doivent pas être retirés)."""
    nomenclatures = _charger_mapping_gencod_csv("gencod_nomenclatures.csv")
    print(f"  {len(nomenclatures)} nomenclatures chargées depuis gencod_nomenclatures.csv")
    return nomenclatures


def charger_ordre_chemin_prepa():
    """Charge chemin_prepa_ramasse.csv (config Drive) : une clé par ligne
    (adresse magasin M1/M2, adresse réserve R1, ou code de nomenclature —
    'clé;libellé_rayon;lettre'), dans l'ordre du chemin de préparation.
    Retourne {clé: index}."""
    contenu = _lire_config_drive("chemin_prepa_ramasse.csv")
    if contenu is None:
        chemin = os.path.join(WORK_DIR, "chemin_prepa_ramasse.csv")
        if not os.path.exists(chemin):
            print("  chemin_prepa_ramasse.csv introuvable — tri par chemin de prépa ignoré.")
            return {}
        with open(chemin, encoding='utf-8-sig', errors='replace') as f:
            contenu = f.read()
    ordre = {}
    for i, ligne in enumerate(contenu.splitlines()):
        cle = ligne.split(';', 1)[0].strip()
        if cle and cle not in ordre:
            ordre[cle] = i
    print(f"  {len(ordre)} clés chargées depuis chemin_prepa_ramasse.csv")
    return ordre


def _longueur_prefixe_commun(a, b):
    """Nombre de caractères identiques en tête de a et b."""
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def cle_tri_chemin_prepa(adresses_magasin, nomenclatures, ordre_chemin):
    """Construit la clé de tri (index chemin de prépa, gencod) pour une ligne
    de résultat (gencod, ...).

    L'adresse magasin (M1/M2) du gencod est cherchée en priorité dans le
    chemin ; si le produit n'en a pas, on retombe sur sa nomenclature
    (gencod_nomenclatures.csv, code hiérarchique à 18 chiffres). Cette
    nomenclature est rarement une clé exacte de chemin_prepa_ramasse.csv :
    on y cherche alors, parmi ses clés numériques (les codes de
    nomenclature/rayon, par opposition aux adresses M1/M2/R1), celle qui
    partage le plus long préfixe avec elle — même correspondance
    hiérarchique (rayon parent le plus proche) que le binaire
    prepa_drive_degrade. Un produit sans adresse ni nomenclature apparentée
    est placé en fin de liste (départagé par gencod)."""
    fin_chemin = len(ordre_chemin)
    cles_nomenclature = [(cle, idx) for cle, idx in ordre_chemin.items() if cle.isdigit()]

    def idx_nomenclature_proche(code_nomenclature):
        meilleur_idx, meilleure_longueur = None, 0
        for cle, idx in cles_nomenclature:
            n = _longueur_prefixe_commun(code_nomenclature, cle)
            if n > meilleure_longueur:
                meilleur_idx, meilleure_longueur = idx, n
        return meilleur_idx

    def cle(row):
        gencod  = row[0]
        adresse = adresses_magasin.get(gencod)
        if adresse in ordre_chemin:
            idx = ordre_chemin[adresse]
        else:
            code_nomenclature = nomenclatures.get(gencod)
            idx = None
            if code_nomenclature:
                idx = idx_nomenclature_proche(code_nomenclature)
            if idx is None:
                idx = fin_chemin
        return (idx, gencod)

    return cle


def charger_rayons_chemin_prepa():
    """Charge chemin_prepa_ramasse.csv (config Drive) : {clé: lettre de
    rayon} (3e champ de chaque ligne — 'clé;libellé_rayon;lettre'), pour
    toutes les clés (adresses M1/M2/R1 et codes de nomenclature)."""
    contenu = _lire_config_drive("chemin_prepa_ramasse.csv")
    if contenu is None:
        chemin = os.path.join(WORK_DIR, "chemin_prepa_ramasse.csv")
        if not os.path.exists(chemin):
            print("  chemin_prepa_ramasse.csv introuvable — rayon par nomenclature ignoré.")
            return {}
        with open(chemin, encoding='utf-8-sig', errors='replace') as f:
            contenu = f.read()
    rayons = {}
    for ligne in contenu.splitlines():
        champs = ligne.split(';')
        if len(champs) < 3:
            continue
        cle, lettre = champs[0].strip(), champs[2].strip()
        if cle and lettre and cle not in rayons:
            rayons[cle] = lettre
    print(f"  {len(rayons)} rayons chargés depuis chemin_prepa_ramasse.csv")
    return rayons


def rayon_gencod(gencod, nomenclatures, rayons_chemin):
    """Lettre de rayon (chemin_prepa_ramasse.csv) d'un gencod sans adresse
    magasin, déduite de sa nomenclature (gencod_nomenclatures.csv) par plus
    long préfixe commun avec les clés numériques de rayons_chemin — même
    rayon parent que cle_tri_chemin_prepa. None si nomenclature ou rayon
    apparenté introuvable."""
    code_nomenclature = nomenclatures.get(gencod)
    if not code_nomenclature:
        return None
    meilleure_lettre, meilleure_longueur = None, 0
    for cle, lettre in rayons_chemin.items():
        if not cle.isdigit():
            continue
        n = _longueur_prefixe_commun(code_nomenclature, cle)
        if n > meilleure_longueur:
            meilleure_lettre, meilleure_longueur = lettre, n
    return meilleure_lettre


# Quantité en tête de ligne : son indentation varie d'un bon à l'autre selon
# la largeur de la page (8 espaces d'habitude, 9 sur certains bons). Sans
# confusion possible avec le gencod (au moins 8 chiffres).
_RE_QTY    = re.compile(r'^\s{0,20}(\d{1,3})\s{10,}(.+)')
_RE_GENCOD = re.compile(r'^\s{8,}(\d{8,13})(?!\d)')


def extraire_ventes_pdf(texte, gencods_r1):
    """Parse le texte pdftotext d'un bon d'encaissement. Retourne ({gencod: qty}, {gencod: libelle})."""
    ventes   = {}
    libelles = {}
    pending_qty   = None
    pending_label = None
    for line in texte.splitlines():
        m_g = _RE_GENCOD.match(line)
        if m_g:
            gencod = m_g.group(1).zfill(13)
            if gencods_r1 is None or gencod in gencods_r1:
                ventes[gencod] = ventes.get(gencod, 0) + (pending_qty or 1)
                if pending_label and gencod not in libelles:
                    libelles[gencod] = pending_label
            pending_qty = pending_label = None
            continue
        m_q = _RE_QTY.match(line)
        if m_q:
            pending_qty   = int(m_q.group(1))
            label = m_q.group(2).strip()
            idx = label.lower().find('dont tva')
            pending_label = label[:idx].strip() if idx != -1 else label
    return ventes, libelles


# ── Mémoire des bons déjà lus ────────────────────────────────────────────────
# Sur le téléphone (VENTES_BONS_DIR, relais_telephone.env_isole), les ventes de
# chaque bon lu sont gardées dans un petit fichier au nom de l'empreinte du PDF
# (md5Checksum de Drive) : un bon inchangé n'est ni retéléchargé ni relu. La
# liste des bons du jour vient toujours de Drive, donc annulations et
# déplacements sont suivis sans rien effacer ici. Aucun nom de client.
VENTES_BONS_DIR = os.environ.get("VENTES_BONS_DIR", "")
VENTES_BONS_JOURS = 30
_VENTES_EN_MEMOIRE = {}   # chemin local du PDF non téléchargé → (ventes, libellés)


def _fichier_ventes_bon(empreinte):
    """Fichier mémoire d'un bon. Son nom change avec le code de lecture : une
    correction de extraire_ventes_pdf fait relire tous les bons."""
    import hashlib
    import inspect
    lecture = inspect.getsource(extraire_ventes_pdf) + _RE_QTY.pattern + _RE_GENCOD.pattern
    version = hashlib.md5(lecture.encode()).hexdigest()[:8]
    return os.path.join(VENTES_BONS_DIR, f"{empreinte}-{version}.json")


def _lire_ventes_bon(empreinte):
    """(ventes, libellés) d'un bon déjà lu, ou None."""
    if not VENTES_BONS_DIR or not empreinte:
        return None
    try:
        with open(_fichier_ventes_bon(empreinte), encoding="utf-8") as f:
            memoire = json.load(f)
        return ({g: int(q) for g, q in memoire["ventes"].items()}, dict(memoire["libelles"])) \
            if memoire["ventes"] else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _garder_ventes_bon(pdf_path, ventes, libelles):
    """Garde les ventes d'un bon qui vient d'être lu. Jamais bloquant."""
    if not VENTES_BONS_DIR or not ventes:
        return
    import hashlib
    try:
        with open(pdf_path, "rb") as f:
            chemin = _fichier_ventes_bon(hashlib.md5(f.read()).hexdigest())
        os.makedirs(VENTES_BONS_DIR, exist_ok=True)
        # Écrit à part puis renommé : deux tâches peuvent lire le même bon.
        provisoire = f"{chemin}.{os.getpid()}.tmp"
        with open(provisoire, "w", encoding="utf-8") as f:
            json.dump({"ventes": ventes, "libelles": libelles}, f, ensure_ascii=False)
        os.replace(provisoire, chemin)
    except OSError:
        pass


def _purger_ventes_bons():
    """Efface les bons lus il y a plus de VENTES_BONS_JOURS jours."""
    if not VENTES_BONS_DIR:
        return
    limite = datetime.now().timestamp() - VENTES_BONS_JOURS * 86400
    try:
        for f in os.scandir(VENTES_BONS_DIR):
            if f.stat().st_mtime < limite:
                os.remove(f.path)
    except OSError:
        pass


def _charger_ventes_csv(chemin):
    """Charge un ventes_JJ_MM.csv pré-calculé. Retourne ({gencod: qty}, {gencod: libelle})."""
    ventes = {}
    libelles = {}
    with open(chemin, newline='', encoding='utf-8-sig') as f:
        for row in csv.reader(f, delimiter=';'):
            if len(row) >= 2 and row[0] not in ('gencod', ''):
                try:
                    ventes[row[0]] = int(float(row[1]))
                    if len(row) >= 3 and row[2].strip():
                        libelles[row[0]] = row[2].strip()
                except ValueError:
                    pass
    print(f"  → {len(ventes)} gencods, {sum(ventes.values())} produits total")
    return ventes, libelles




def numeros_annules_registre():
    """Numéros des commandes annulées / remplacées, lus dans le registre Drive
    partagé avec auto_prepa (GITHUB/Annulations/commandes_annulees.txt).

    Filet de sécurité pour les ventes : le BonDeCommande d'une commande annulée
    est normalement supprimé du dossier Drive BDC au traitement du mail
    d'annulation, mais s'il y survit (suppression échouée, ou BDC archivé APRÈS
    l'annulation parce que l'email de confirmation n'avait pas encore été
    traité), il est repris tel quel par generer_ventes et gonfle les ventes du
    jour — en double avec la commande de remplacement, qui contient les mêmes
    produits.

    Set vide si Drive ou le registre est indisponible : on retombe alors sur le
    comportement d'avant, sans filtrage.
    """
    svc = _get_drive_service()
    if not svc:
        return set()
    try:
        # Import tardif : auto_prepa importe livraison_drive, qui importe ce
        # module — un import au niveau du module créerait un cycle.
        import auto_prepa as ap
        return ap.commandes_annulees(svc)
    except Exception as e:
        print(f"  Registre des annulations illisible ({e}) — aucun filtrage.")
        return set()


def generer_ventes(date_j1):
    """
    Extrait les ventes du jour date_j1 via pdftotext sur les BonDeCommande.
    Si ventes_JJ_MM.csv existe déjà dans WORK_DIR, le charge directement.
    Les BonDeCommande des commandes annulées / remplacées sont écartés.
    Retourne ({gencod: qty}, {gencod: libelle}).
    """
    dossier    = date_j1.strftime("%d_%m")

    # Charger les ventes pré-calculées si disponibles (générées par generer_ventes.py)
    chemin_precompute = os.path.join(WORK_DIR, f"ventes_{dossier}.csv")
    if os.path.exists(chemin_precompute):
        print(f"  Ventes pré-calculées : {chemin_precompute}")
        return _charger_ventes_csv(chemin_precompute)

    bdc_subdir = os.path.join(BDC_DIR, dossier)

    synced = telecharger_bdc_depuis_drive(date_j1)
    if synced:
        bdc_subdir = synced

    if not os.path.isdir(bdc_subdir):
        print("  Impossible de récupérer les BDC — ventes = 0 pour tous.")
        return {}, {}

    deja_lus = {os.path.basename(c) for c in _VENTES_EN_MEMOIRE if os.path.dirname(c) == bdc_subdir}
    pdfs = sorted(f for f in {*os.listdir(bdc_subdir), *deja_lus}
                  if f.startswith("BonDeCommande_") and f.endswith(".pdf"))
    if not pdfs:
        print(f"  Aucun BonDeCommande trouvé dans {bdc_subdir}.")
        return {}, {}

    annulees = numeros_annules_registre()
    if annulees:
        retenus = []
        for pdf in pdfs:
            numero = pdf.removeprefix("BonDeCommande_").removesuffix(".pdf")
            if numero in annulees:
                print(f"  Commande {numero} annulée/remplacée : exclue des ventes "
                      f"(registre des annulations).")
                continue
            retenus.append(pdf)
        pdfs = retenus
        if not pdfs:
            print(f"  Aucun BonDeCommande retenu dans {bdc_subdir}.")
            return {}, {}

    print(f"  {len(pdfs)} BonDeCommande(s) …")
    gencods_r1 = charger_gencods_r1()

    ventes_totales   = {}
    libelles_totales = {}

    for pdf in pdfs:
        pdf_path = os.path.join(bdc_subdir, pdf)
        if pdf_path in _VENTES_EN_MEMOIRE:
            v, l = _VENTES_EN_MEMOIRE[pdf_path]
        else:
            pt = subprocess.run(["pdftotext", "-layout", pdf_path, "-"],
                                capture_output=True, text=True)
            if not pt.stdout.strip():
                continue
            # Tous les gencods : la liste R1 peut changer d'ici la prochaine lecture.
            v, l = extraire_ventes_pdf(pt.stdout, None)
            if pt.returncode == 0:
                _garder_ventes_bon(pdf_path, v, l)
        for gencod, qty in v.items():
            if gencods_r1 is not None and gencod not in gencods_r1:
                continue
            ventes_totales[gencod] = ventes_totales.get(gencod, 0) + qty
            if gencod not in libelles_totales and gencod in l:
                libelles_totales[gencod] = l[gencod]

    _purger_ventes_bons()
    print(f"  → {len(ventes_totales)} gencods vendus, {sum(ventes_totales.values())} produits total")
    return ventes_totales, libelles_totales


def calculer_vms(gencods, date_reference, nb_semaines=5):
    """Calcule la Vente Moyenne Semaine (VMS) pour les gencods fournis.

    Cumule les cumuls hebdomadaires (ventes_SXX.csv, générés par
    cumul_ventes_semaine.py et archivés dans Drive MobuDrive_Config_archives
    (DRIVE_CONFIG_FOLDER_ID) / Archives/VMS/) des nb_semaines dernières
    semaines complètes précédant la semaine de date_reference, puis divise
    par nb_semaines. Retourne {gencod: vms}.

    Une semaine dont le fichier n'est pas trouvé (pas encore généré, Drive
    inaccessible, …) est ignorée dans le cumul.
    """
    lundi_courant = date_reference - timedelta(days=date_reference.weekday())

    numeros_semaine = [(lundi_courant - timedelta(weeks=i)).isocalendar()[1]
                       for i in range(1, nb_semaines + 1)]
    print(f"\nCalcul VMS ({nb_semaines} dernières semaines : "
          f"{', '.join(f'S{n:02d}' for n in reversed(numeros_semaine))}) …")

    cumul = {}
    for numero in numeros_semaine:
        nom_csv = f"ventes_S{numero:02d}.csv"
        chemin_local = os.path.join(WORK_DIR, nom_csv)
        if not os.path.exists(chemin_local):
            telecharger_fichier_archive("VMS", nom_csv, chemin_local, root_id=DRIVE_CONFIG_FOLDER_ID)
        if not os.path.exists(chemin_local):
            print(f"  {nom_csv} introuvable — semaine ignorée dans le calcul VMS.")
            continue
        v_semaine, _ = _charger_ventes_csv(chemin_local)
        for gencod, qty in v_semaine.items():
            cumul[gencod] = cumul.get(gencod, 0) + qty

    return {g: cumul.get(g, 0) / nb_semaines for g in gencods}


def publier_vms_mobudrive(gencods, vms_map):
    """Dépose vms.xlsx (en-tête "Gencod;VMS", puis une ligne par gencod,
    texte "gencod;vms") dans MobUDrive_Bons (DRIVE_BONS_FOLDER_ID), après
    avoir mis l'ancien à la corbeille Drive, puis notifie l'appli par push
    (notifier_appli_stock). Retourne True si le dépôt a réussi."""
    import openpyxl
    from googleapiclient.http import MediaFileUpload

    nom_fichier = "vms.xlsx"
    if not DRIVE_BONS_FOLDER_ID:
        print("  VMS MobUDrive : clé « drive_bons_folder_id » absente de config.json.")
        return False
    svc = _get_drive_service()
    if not svc:
        print("  VMS MobUDrive : Drive inaccessible.")
        return False

    os.makedirs(WORK_DIR, exist_ok=True)
    chemin_local = os.path.join(WORK_DIR, nom_fichier)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Gencod;VMS"])
    for gencod in sorted(gencods):
        ws.append([f"{gencod};{vms_map.get(gencod, 0.0):.1f}"])
    wb.save(chemin_local)

    res = svc.files().list(
        q=f"name='{nom_fichier}' and '{DRIVE_BONS_FOLDER_ID}' in parents and trashed=false",
        fields="files(id)",
    ).execute()
    media = MediaFileUpload(
        chemin_local,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        resumable=False)
    svc.files().create(body={"name": nom_fichier, "parents": [DRIVE_BONS_FOLDER_ID]},
                       media_body=media, fields="id").execute()
    # L'ancien vms.xlsx va à la corbeille Drive (restaurable), pas écrasé, et
    # seulement une fois le nouveau déposé.
    for f in res.get("files", []):
        svc.files().update(fileId=f["id"], body={"trashed": True}).execute()
    print(f"  {nom_fichier} → Drive MobUDrive_Bons OK")
    try:
        import auto_prepa as ap
        ap.notifier_appli_stock()
    except Exception as e:
        print(f"  Notification stock (push) impossible : {type(e).__name__}")
    return True


# ─────────────────────────────────────────────────────────────────
# Téléchargement BDC depuis Drive (fallback)
# ─────────────────────────────────────────────────────────────────

def _normaliser_gencod(valeur):
    """Gencod sur 13 chiffres (comme lire_stock), y compris quand le tableur
    l'a stocké en nombre ("8.410076610737E12"). None si ce n'est pas un gencod."""
    v = (valeur or '').strip()
    if re.match(r'^\d+(\.\d+)?E\+?\d+$', v, re.IGNORECASE) or re.match(r'^\d+\.0+$', v):
        try:
            v = str(int(float(v)))
        except ValueError:
            return None
    if not re.match(r'^\d{5,}$', v):
        return None
    return v.lstrip('0').zfill(13)


def _semaines_theme_promo(texte):
    """Semaines couvertes par un thème promo : "S43 TRAFIC HALLOWEEN" -> {43},
    "S12 TRAFIC S12/13" ou "S33 TRAFIC S33/S34" -> {12, 13} / {33, 34}.
    Ensemble vide si la cellule n'est pas un thème."""
    m = re.match(r'^\s*S(\d{1,2})\b', texte or '', re.IGNORECASE)
    if not m:
        return set()
    semaines = {int(m.group(1))}
    semaines.update(int(n) for n in re.findall(r'/\s*S?(\d{1,2})\b', texte, re.IGNORECASE))
    return semaines


def lire_gencods_promo(chemin, semaines):
    """Gencods du fichier promo en promo l'une des semaines (numéros ISO)
    données. Chaque thème "SXX ..." ouvre un bloc qui court jusqu'au thème
    suivant ; le thème est cherché après les colonnes nommées de l'en-tête."""
    gencods = set()
    idx_gencod = debut_themes = None
    semaines_bloc = set()
    for row in _rows_depuis_xlsx(chemin):
        if idx_gencod is None:
            row_norm = [c.strip().lower() for c in row]
            if 'gencod' in row_norm:
                idx_gencod = row_norm.index('gencod')
                debut_themes = max(i for i, h in enumerate(row_norm) if h) + 1
            continue
        for cellule in row[debut_themes:]:
            semaines_cellule = _semaines_theme_promo(cellule)
            if semaines_cellule:
                semaines_bloc = semaines_cellule
                break
        if semaines_bloc & set(semaines) and len(row) > idx_gencod:
            gencod = _normaliser_gencod(row[idx_gencod])
            if gencod:
                gencods.add(gencod)
    return gencods


def charger_gencods_promo(semaines):
    """Télécharge GITHUB/PROMOS/PROMOS.xlsx et retourne les gencods en promo
    les semaines données. Ensemble vide si le fichier est inaccessible (les
    produits LGV restent alors à 2×VMS)."""
    try:
        from googleapiclient.http import MediaIoBaseDownload
        svc = _get_drive_service()
        if not svc:
            return set()
        github_id = _trouver_dossier_drive(svc, "root", DOSSIER_GITHUB)
        promos_id = _trouver_dossier_drive(svc, github_id, DOSSIER_PROMOS) if github_id else None
        if not promos_id:
            print(f"  Dossier {DOSSIER_GITHUB}/{DOSSIER_PROMOS} introuvable — promos ignorées.")
            return set()
        res = svc.files().list(
            q=f"name='{FICHIER_PROMOS}' and '{promos_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            print(f"  {FICHIER_PROMOS} introuvable — promos ignorées.")
            return set()
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=files[0]["id"]))
        done = False
        while not done:
            _, done = dl.next_chunk()
        with open(FICHIER_PROMOS, "wb") as f:
            f.write(buf.getvalue())
        gencods = lire_gencods_promo(FICHIER_PROMOS, semaines)
        print(f"  {len(gencods)} gencod(s) en promo "
              f"{'/'.join(f'S{s:02d}' for s in sorted(semaines))} dans {FICHIER_PROMOS}.")
        return gencods
    except Exception as e:
        print(f"  Lecture de {FICHIER_PROMOS} échouée : {e} — promos ignorées.")
        return set()


def _get_drive_service():
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        if not os.path.exists(TOKEN_FILE):
            return None
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        return build("drive", "v3", credentials=creds)
    except Exception as e:
        print(f"  Drive inaccessible : {type(e).__name__}")
        return None


# Requêtes simultanées vers Drive (assez peu pour ses quotas).
REQUETES_PARALLELES = 8


def _en_parallele(svc, fonction, elements):
    """[fonction(element, http)] dans l'ordre des éléments, plusieurs à la fois.
    http : connexion propre à chaque fil (httplib2 ne se partage pas entre
    fils), à passer à execute() ; None si svc n'en a pas. La première erreur
    est relancée et les éléments pas encore commencés sont abandonnés."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    creds = getattr(getattr(svc, "_http", None), "credentials", None)
    local = threading.local()

    def executer(element):
        if creds is not None and not hasattr(local, "http"):
            from google_auth_httplib2 import AuthorizedHttp
            from googleapiclient.http import build_http
            local.http = AuthorizedHttp(creds, http=build_http())
        return fonction(element, getattr(local, "http", None))

    with ThreadPoolExecutor(max_workers=REQUETES_PARALLELES) as pool:
        futurs = [pool.submit(executer, e) for e in elements]
        try:
            return [f.result() for f in futurs]
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise


def _j_importe_aujourdhui(date_reference):
    """Vrai si j.xlsx (dossier Drive DRIVE_CONTROLE_FOLDER_ID) a ete importe
    (derniere modification Drive) le jour de date_reference — condition pour
    l'alerte LGV a commander, qui ne doit se baser que sur un stock J
    reellement a jour (et non sur le jour de la semaine du lancement)."""
    if not DRIVE_CONTROLE_FOLDER_ID:
        return False
    svc = _get_drive_service()
    if not svc:
        return False
    try:
        res = svc.files().list(
            q=f"name='j.xlsx' and '{DRIVE_CONTROLE_FOLDER_ID}' in parents and trashed=false",
            fields="files(modifiedTime)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return False
        modifie = datetime.fromisoformat(
            files[0]["modifiedTime"].replace("Z", "+00:00")).astimezone(_TZ)
        return modifie.date() == date_reference
    except Exception as e:
        print(f"  Verification de la date d'import de j.xlsx echouee : {e}")
        return False


def _get_gmail_service():
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        if not os.path.exists(TOKEN_FILE):
            return None
        creds = Credentials.from_authorized_user_file(
            TOKEN_FILE, ["https://www.googleapis.com/auth/gmail.modify"])
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        return build("gmail", "v1", credentials=creds)
    except Exception as e:
        print(f"  Gmail inaccessible : {e}")
        return None


def telecharger_bdc_depuis_drive(date_j1):
    """Télécharge les PDFs BDC depuis Drive : BDC/MM_AAAA/JJ_MM, sauf ceux déjà
    lus (VENTES_BONS_DIR), dont les ventes sont mises dans _VENTES_EN_MEMOIRE."""
    if not DRIVE_BDC_FOLDER_ID:
        return None
    svc = _get_drive_service()
    if not svc:
        return None
    try:
        import io
        from googleapiclient.http import MediaIoBaseDownload

        dossier_mm_aaaa = date_j1.strftime("%m_%Y")  # ex. "06_2026"
        dossier_jj_mm   = date_j1.strftime("%d_%m")  # ex. "09_06"

        # Trouver le sous-dossier MM_AAAA dans Drive BDC
        res = svc.files().list(
            q=(f"name='{dossier_mm_aaaa}' and '{DRIVE_BDC_FOLDER_ID}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        mois_folders = res.get("files", [])
        if not mois_folders:
            print(f"  Sous-dossier {dossier_mm_aaaa} introuvable dans Drive BDC.")
            return None
        mois_id = mois_folders[0]["id"]

        # Trouver le sous-dossier JJ_MM dans MM_AAAA
        res = svc.files().list(
            q=(f"name='{dossier_jj_mm}' and '{mois_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        folders = res.get("files", [])
        if not folders:
            print(f"  Sous-dossier {dossier_jj_mm} introuvable dans Drive BDC/{dossier_mm_aaaa}/.")
            return None
        subfolder_id = folders[0]["id"]

        # Lister les PDFs (pagination pour dépasser la limite de 100)
        files = []
        page_token = None
        while True:
            params = {
                'q': f"'{subfolder_id}' in parents and name contains 'BonDeCommande' and trashed=false",
                'fields': 'nextPageToken, files(id,name,md5Checksum)',
                'pageSize': 1000,
            }
            if page_token:
                params['pageToken'] = page_token
            res = svc.files().list(**params).execute()
            files.extend(res.get('files', []))
            page_token = res.get('nextPageToken')
            if not page_token:
                break
        if not files:
            return None

        local_dir = os.path.join(BDC_DIR, dossier_jj_mm)
        os.makedirs(local_dir, exist_ok=True)

        def telecharger(f, http):
            req = svc.files().get_media(fileId=f["id"])
            if http is not None:
                req.http = http
            buf = io.BytesIO()
            dl = MediaIoBaseDownload(buf, req)
            done = False
            while not done:
                _, done = dl.next_chunk(num_retries=3)
            with open(os.path.join(local_dir, f["name"]), "wb") as out:
                out.write(buf.getvalue())

        # Par nom : deux fichiers homonymes ne s'écrivent pas en même temps
        # (le premier de la liste est gardé).
        a_prendre = {}
        for f in files:
            if not os.path.exists(os.path.join(local_dir, f["name"])):
                a_prendre.setdefault(f["name"], f)
        deja_lus = 0
        for nom, f in list(a_prendre.items()):
            ventes = _lire_ventes_bon(f.get("md5Checksum"))
            if ventes:
                _VENTES_EN_MEMOIRE[os.path.join(local_dir, nom)] = ventes
                del a_prendre[nom]
                deja_lus += 1
        print(f"  Téléchargement {len(a_prendre)} PDF(s) depuis Drive BDC/{dossier_mm_aaaa}/{dossier_jj_mm}/"
              + (f" ({deja_lus} bon(s) déjà lu(s))" if deja_lus else "") + " …")
        _en_parallele(svc, telecharger, list(a_prendre.values()))
        return local_dir
    except Exception as e:
        print(f"  Erreur téléchargement Drive BDC : {type(e).__name__} {getattr(e, 'status_code', '')}".rstrip())
        return None


def telecharger_fichier_controle(nom, dest=None):
    """Télécharge le fichier 'nom' depuis DRIVE_CONTROLE_FOLDER_ID. Retourne le chemin local ou None."""
    try:
        import io
        from googleapiclient.http import MediaIoBaseDownload
        svc = _get_drive_service()
        if not svc:
            return None
        res = svc.files().list(
            q=f"name='{nom}' and '{DRIVE_CONTROLE_FOLDER_ID}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            print(f"  {nom} introuvable dans Drive contrôle.")
            return None
        req = svc.files().get_media(fileId=files[0]["id"])
        buf = io.BytesIO()
        dl  = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
        chemin = dest or nom
        with open(chemin, "wb") as f:
            f.write(buf.getvalue())
        print(f"  → {chemin} téléchargé ({os.path.getsize(chemin):,} octets)")
        return chemin
    except Exception as e:
        print(f"  telecharger_fichier_controle({nom}) échoué : {type(e).__name__}")
        return None


def telecharger_fichier_archive(subfolder, nom, dest=None, root_id=None):
    """Télécharge 'nom' depuis {root_id}/Archives/{subfolder}/.

    root_id  : dossier Drive racine (défaut : DRIVE_CONTROLE_FOLDER_ID).
    Retourne le chemin local ou None (dossier/fichier absent, Drive inaccessible).
    """
    root_id = root_id or DRIVE_CONTROLE_FOLDER_ID
    if not root_id:
        return None
    try:
        import io
        from googleapiclient.http import MediaIoBaseDownload
        svc = _get_drive_service()
        if not svc:
            return None
        archives_id = _trouver_dossier_drive(svc, root_id, "Archives")
        if not archives_id:
            return None
        sub_id = _trouver_dossier_drive(svc, archives_id, subfolder)
        if not sub_id:
            return None
        res = svc.files().list(
            q=f"name='{nom}' and '{sub_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return None
        req = svc.files().get_media(fileId=files[0]["id"])
        buf = io.BytesIO()
        dl  = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
        chemin = dest or nom
        with open(chemin, "wb") as f:
            f.write(buf.getvalue())
        print(f"  → {chemin} téléchargé depuis Archives/{subfolder}/ ({os.path.getsize(chemin):,} octets)")
        return chemin
    except Exception as e:
        print(f"  telecharger_fichier_archive({subfolder}/{nom}) échoué : {e}")
        return None


def charger_substitutions(jours):
    """Produits donnés en substitution les jours indiqués : {gencod: quantité}.

    Lus dans les manquants archivés chaque soir par manquants.py
    (Archives/manquants/pdf/MM_AAAA/manquants_JJ_MM.csv ou .xlsx). Le logiciel
    déduit le substituant du stock R1 même s'il a été pris en magasin : c'est la
    cause la plus fréquente des écarts négatifs. Simple indication : un fichier
    absent ou illisible n'empêche jamais le contrôle."""
    substitutions = {}
    try:
        import manquants
        from googleapiclient.http import MediaIoBaseDownload
        svc = _get_drive_service()
        dossier = svc and DRIVE_CONFIG_FOLDER_ID
        for nom in ("Archives", manquants.DOSSIER_ARCHIVE, manquants.SOUS_DOSSIER_PDF):
            dossier = dossier and _trouver_dossier_drive(svc, dossier, nom)
    except Exception as e:
        print(f"  Manquants inaccessibles : {type(e).__name__}")
        return substitutions
    for jour in jours:
        try:
            mois = dossier and _trouver_dossier_drive(svc, dossier, jour.strftime("%m_%Y"))
            base = f"manquants_{jour.strftime('%d_%m')}"
            noms = " or ".join(f"name='{base}{ext}'" for ext in (".csv", ".xlsx", ".xlsm"))
            fichiers = svc.files().list(
                q=f"({noms}) and '{mois}' in parents and trashed=false",
                orderBy="modifiedTime desc", fields="files(id,name)",
            ).execute().get("files", []) if mois else []
            if not fichiers:
                print(f"  Pas de manquants du {jour.strftime('%d/%m/%Y')} : substitutions inconnues.")
                continue
            with tempfile.TemporaryDirectory() as tmp:
                chemin = os.path.join(tmp, fichiers[0]["name"])
                with open(chemin, "wb") as f:
                    dl = MediaIoBaseDownload(f, svc.files().get_media(fileId=fichiers[0]["id"]))
                    fini = False
                    while not fini:
                        _, fini = dl.next_chunk()
                lignes = manquants.lire_manquants(chemin)
            du_jour = manquants.quantites_substituees(lignes)
            for gencod, qte in du_jour.items():
                substitutions[gencod] = substitutions.get(gencod, 0) + qte
            print(f"  Manquants du {jour.strftime('%d/%m/%Y')} : {len(du_jour)} produit(s) substituant(s).")
        except Exception as e:
            print(f"  Manquants du {jour.strftime('%d/%m/%Y')} illisibles : {type(e).__name__}")
    return substitutions


# ─────────────────────────────────────────────────────────────────
# Upload Drive (optionnel)
# ─────────────────────────────────────────────────────────────────

def _get_or_create_subfolder_drive(svc, parent_id, name):
    """Retourne l'ID d'un sous-dossier Drive, le crée si absent."""
    try:
        res = svc.files().list(
            q=(f"name='{name}' and '{parent_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if files:
            return files[0]["id"]
        folder = svc.files().create(
            body={"name": name,
                  "mimeType": "application/vnd.google-apps.folder",
                  "parents": [parent_id]},
            fields="id",
        ).execute()
        return folder["id"]
    except Exception as e:
        print(f"  Création dossier Drive '{name}' échouée : {e}")
        return None


def nom_archive_stock(jour, moment):
    """Nom d'archive d'un export de stocks Drive : stock_JJ_MM_AAAA_{matin,soir}.xlsx.

    Deux exports par jour sont conservés : 'matin' (j.xlsx, stocks du jour) et
    'soir' (j1.xlsx, stocks de fin de journée qui servent de base au contrôle
    du lendemain).
    """
    return f"stock_{jour.strftime('%d_%m_%Y')}_{moment}.xlsx"


def upload_to_archive(local_path, subfolder, filename=None, root_id=None):
    """Upload dans {root_id}/Archives/{subfolder}/ (écrase si existant).

    root_id  : dossier Drive racine (défaut : DRIVE_CONTROLE_FOLDER_ID).
    filename : nom cible sur Drive (défaut : basename de local_path).
    """
    root_id = root_id or DRIVE_CONTROLE_FOLDER_ID
    if not root_id:
        return False
    try:
        from googleapiclient.http import MediaFileUpload
        svc = _get_drive_service()
        if not svc:
            return False
        archives_id = _get_or_create_subfolder_drive(svc, root_id, "Archives")
        if not archives_id:
            return False
        sub_id = _get_or_create_subfolder_drive(svc, archives_id, subfolder)
        if not sub_id:
            return False
        if filename is None:
            filename = os.path.basename(local_path)
        ext = os.path.splitext(local_path)[1].lower()
        if ext in (".xlsx", ".xls"):
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            mime = "text/plain"
        res = svc.files().list(
            q=f"name='{filename}' and '{sub_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existing = res.get("files", [])
        media = MediaFileUpload(local_path, mimetype=mime, resumable=False)
        if existing:
            svc.files().update(fileId=existing[0]["id"], media_body=media).execute()
        else:
            svc.files().create(
                body={"name": filename, "parents": [sub_id]},
                media_body=media, fields="id",
            ).execute()
        print(f"  {filename} → Drive Archives/{subfolder}/ OK")
        return True
    except Exception as e:
        print(f"  Upload Archives/{subfolder}/ échoué : {e}")
        return False


# ─────────────────────────────────────────────────────────────────
# PDF des écarts + envoi email
# ─────────────────────────────────────────────────────────────────

def _construire_pdf_tableau(rows, titre_html, nom_pdf, complet=True, vms_map=None, diff=False,
                            prevision_map=None, entetes=None, causes=None):
    """Génère un PDF tableau pour la liste de lignes fournie. Retourne le chemin ou None.

    complet=True  : code-barres, libellé, J-1, ventes, théo, J, écart.
    complet=False : code-barres, libellé, stock du jour (+ ventes prévisionnelles et
                    stock restant si prevision_map fourni, + VMS si vms_map fourni).
    diff=True     : code-barres, libellé, J-1, J, différence (prioritaire sur complet).
    entetes       : intitulés de colonnes remplaçant ceux par défaut (même nombre).
    causes        : {gencod: cause de l'écart} → colonne « Cause » (complet=True).
    """
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib import colors
        from reportlab.platypus import (SimpleDocTemplate, Table, TableStyle,
                                        Paragraph, Spacer)
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.graphics.barcode import createBarcodeDrawing
    except Exception as e:
        print(f"  PDF ignoré : {e}")
        return None

    def make_barcode(code):
        try:
            return createBarcodeDrawing('EAN13', value=code,
                                        width=100, height=30,
                                        humanReadable=False)
        except Exception:
            return None

    if not rows:
        return None

    doc = SimpleDocTemplate(nom_pdf, pagesize=A4,
                            topMargin=8*mm, bottomMargin=8*mm,
                            leftMargin=3*mm, rightMargin=3*mm)

    styles  = getSampleStyleSheet()
    small   = ParagraphStyle('small', fontSize=8, leading=10)
    header_s = ParagraphStyle('hdr', fontSize=8, leading=10, textColor=colors.white)

    elements = []
    elements.append(Paragraph(titre_html, styles['Title']))
    elements.append(Spacer(1, 5*mm))

    if diff:
        col_widths = [108, 246, 55, 50, 68]  # ≈ 527 pt
        hdr_txts = ['Code-barres', 'Libellé', 'Stock J-1', 'Stock J', 'Différence']
    elif complet:
        col_widths = [108, 246, 33, 40, 33, 33, 34]  # ≈ 527 pt (marges 3mm, sans colonne gencod)
        hdr_txts = ['Code-barres', 'Libellé', 'J-1', 'Ventes', 'Théo', 'J', 'Écart']
        if causes:
            col_widths[1] -= 72
            col_widths.append(72)
            hdr_txts.append('Cause')
    elif prevision_map is not None and vms_map is not None:
        col_widths = [108, 170, 60, 75, 60, 54]  # ≈ 527 pt
        hdr_txts = ['Code-barres', 'Libellé', 'Stock du jour',
                    'Ventes prévisionnelles', 'Stock restant', 'VMS']
    elif prevision_map is not None:
        col_widths = [108, 219, 70, 80, 50]  # ≈ 527 pt
        hdr_txts = ['Code-barres', 'Libellé', 'Stock du jour',
                    'Ventes prévisionnelles', 'Stock restant']
    elif vms_map is not None:
        col_widths = [108, 296, 53, 70]  # ≈ 527 pt
        hdr_txts = ['Code-barres', 'Libellé', 'Stock du jour', 'VMS']
    else:
        col_widths = [108, 366, 53]  # ≈ 527 pt
        hdr_txts = ['Code-barres', 'Libellé', 'Stock du jour']
    if entetes:
        hdr_txts = list(entetes)
    header_c = ParagraphStyle('hdr_c', parent=header_s, alignment=1)
    hdr = [Paragraph(t, header_s if i < 2 or not diff else header_c)
           for i, t in enumerate(hdr_txts)]
    data = [hdr]

    tiny_c  = ParagraphStyle('tiny_c', fontSize=7, leading=8, alignment=1)
    small_c = ParagraphStyle('small_c', fontSize=8, leading=10, alignment=1)

    for r in rows:
        gencod, s_j1, v, s_theo, s_j, ecart, _, lib = r
        bc = make_barcode(gencod) if len(gencod) == 13 else None
        if bc:
            bc_cell = Table(
                [[bc], [Paragraph(gencod, tiny_c)]],
                colWidths=[108],
                style=TableStyle([
                    ('ALIGN',         (0, 0), (-1, -1), 'CENTER'),
                    ('TOPPADDING',    (0, 0), (-1, -1), 0),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                    ('LEFTPADDING',   (0, 0), (-1, -1), 0),
                    ('RIGHTPADDING',  (0, 0), (-1, -1), 0),
                ]),
            )
        else:
            bc_cell = Paragraph(gencod, small)
        if diff:
            data.append([
                bc_cell,
                Paragraph(lib, small),
                Paragraph(str(int(s_j1)), small_c),
                Paragraph(str(int(s_j)),  small_c),
                Paragraph(f"{int(ecart):+d}", small_c),
            ])
        elif complet:
            data.append([
                bc_cell,
                Paragraph(lib, small),
                Paragraph(str(int(s_j1)), small),
                Paragraph(str(int(v)),    small),
                Paragraph(str(int(s_theo)), small),
                Paragraph(str(int(s_j)),  small),
                Paragraph(f"{int(ecart):+d}", small),
            ] + ([Paragraph(causes.get(gencod, ''), small)] if causes else []))
        else:
            ligne = [bc_cell, Paragraph(lib, small), Paragraph(str(int(s_j)), small)]
            if prevision_map is not None:
                ventes_prev, restant = prevision_map.get(gencod, (0, s_j))
                ligne.append(Paragraph(str(int(ventes_prev)), small))
                ligne.append(Paragraph(str(int(restant)), small))
            if vms_map is not None:
                vms_txt = f"{vms_map.get(gencod, 0.0):.1f}".replace('.', ',')
                ligne.append(Paragraph(vms_txt, small))
            data.append(ligne)

    BLEU = colors.HexColor('#006797')
    style = TableStyle([
        ('BACKGROUND',     (0, 0), (-1, 0), BLEU),
        ('FONTNAME',       (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE',       (0, 0), (-1, 0), 8),
        ('ALIGN',          (0, 0), (-1, 0), 'CENTER'),
        ('FONTSIZE',       (0, 1), (-1, -1), 8),
        ('ALIGN',          (2, 1), (-1, -1), 'CENTER'),
        ('VALIGN',         (0, 0), (-1, -1), 'MIDDLE'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#EEF6FB')]),
        ('GRID',           (0, 0), (-1, -1), 0.3, colors.lightgrey),
        ('TOPPADDING',     (0, 0), (-1, -1), 12),
        ('BOTTOMPADDING',  (0, 0), (-1, -1), 12),
    ])
    if complet or diff:
        col_ecart = 4 if diff else 6
        for i, r in enumerate(rows, 1):
            c = colors.HexColor('#D32F2F') if float(r[5]) < 0 else colors.HexColor('#E65100')
            style.add('TEXTCOLOR', (col_ecart, i), (col_ecart, i), c)
            style.add('FONTNAME',  (col_ecart, i), (col_ecart, i), 'Helvetica-Bold')

    table = Table(data, colWidths=col_widths, repeatRows=1)
    table.setStyle(style)
    elements.append(table)
    from pied_de_page_pdf import canvas_pied_de_page
    doc.build(elements, canvasmaker=canvas_pied_de_page(marge_gauche=3*mm, marge_droite=3*mm))
    print(f"  → {nom_pdf} ({len(rows)} ligne(s))")
    return nom_pdf


def generer_pdf_ecarts(compares, date_j1, date_debut=None, substitutions=None):
    """Génère un PDF des lignes ECART (trié |écart| desc). Retourne le chemin ou None.
    substitutions : {gencod: quantité} (charger_substitutions), affichée en face
    des écarts négatifs."""
    ecarts = [r for r in compares if r[6] == "ECART"]
    if not ecarts:
        return None

    nom_pdf = f"ecarts_{date_j1.strftime('%Y%m%d')}.pdf"
    label_dates = (f"{date_debut.strftime('%d/%m/%Y')} &amp; {date_j1.strftime('%d/%m/%Y')}"
                   if date_debut and date_debut < date_j1
                   else date_j1.strftime('%d/%m/%Y'))
    titre_html = (f"<b>Contrôle de stocks — {label_dates}</b>"
                  f"&nbsp;&nbsp;({len(ecarts)} écarts)")
    causes = {r[0]: f"Substitution : {substitutions[r[0]]:g}" for r in ecarts
              if r[5] < 0 and r[0] in (substitutions or {})}
    return _construire_pdf_tableau(ecarts, titre_html, nom_pdf, causes=causes)


def generer_pdf_stock_insuffisant(stock_bas, date_courante, vms_map=None, prevision_map=None,
                                  reserve=False):
    """Génère un PDF listant tous les produits dont le stock J, une fois les
    ventes du jour et du lendemain déduites, est <= SEUIL_STOCK_BAS.
    reserve=True : PDF des produits à aller chercher en réserve (classeurs
    DRIVE LGV et DRIVE STOCK MAGASIN). Retourne le chemin ou None."""
    if not stock_bas:
        return None

    prefixe = "stock_insuffisant_reserve" if reserve else "stock_insuffisant"
    libelle = "Stocks insuffisant Drive - Réserve" if reserve else "Stocks insuffisant Drive"
    nom_pdf = f"{prefixe}_{date_courante.strftime('%Y%m%d')}.pdf"
    titre_html = (f"<b>{libelle} - {date_courante.strftime('%d/%m/%Y')}</b>"
                  f"&nbsp;&nbsp;({len(stock_bas)} produit{'s' if len(stock_bas) > 1 else ''})")
    return _construire_pdf_tableau(stock_bas, titre_html, nom_pdf, complet=False, vms_map=vms_map,
                                   prevision_map=prevision_map)


def generer_pdf_a_deloter(a_deloter, date_courante, vms_map=None):
    """Génère un PDF listant les produits en stock insuffisant (cf.
    generer_pdf_stock_insuffisant) mais rattachés au classeur "DRIVE
    DÉLOTAGE" — exclus du PDF stock insuffisant, à traiter via le délotage
    plutôt qu'un réapprovisionnement. Retourne le chemin ou None."""
    if not a_deloter:
        return None

    nom_pdf = f"articles_a_deloter_{date_courante.strftime('%Y%m%d')}.pdf"
    titre_html = (f"<b>Articles à deloter - {date_courante.strftime('%d/%m/%Y')}</b>"
                  f"&nbsp;&nbsp;({len(a_deloter)} produit{'s' if len(a_deloter) > 1 else ''})")
    return _construire_pdf_tableau(a_deloter, titre_html, nom_pdf, complet=False, vms_map=vms_map)


def generer_pdf_lgv(a_commander, date_courante, vms_map, semaine_suivante):
    """Génère un PDF listant les produits du classeur DRIVE LGV dont le stock
    est insuffisant au regard de leurs ventes (Stock UC < 2×VMS, 3×VMS pour
    ceux en promo) ou en rupture (Stock UC <= 0). Retourne le
    chemin ou None."""
    if not a_commander:
        return None

    nom_pdf = f"lgv_a_commander_{date_courante.strftime('%Y%m%d')}.pdf"
    titre_html = (f"<b>LGV à commander S{semaine_suivante:02d}</b>"
                  f"&nbsp;&nbsp;({len(a_commander)} produit{'s' if len(a_commander) > 1 else ''})")
    return _construire_pdf_tableau(a_commander, titre_html, nom_pdf, complet=False, vms_map=vms_map)


def envoyer_email_pdf(pdf_ecarts, pdf_stock_bas, pdf_a_deloter, date_j1, nb_ecart, manquant, surplus,
                      nb_stock_bas, nb_a_deloter, date_debut=None, date_courante=None,
                      pdf_reserve=None, nb_reserve=0):
    """Envoie par email les PDF d'écarts, de stocks insuffisants (réserve
    LGV + stock magasin et reste, séparés) et/ou d'articles à déloter (Gmail API)."""
    try:
        import base64
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.application import MIMEApplication

        svc = _get_gmail_service()
        if not svc:
            return

        msg = MIMEMultipart()
        msg['To']      = EMAIL_DESTINATAIRE
        msg['Cc']      = EMAIL_COPIE_STOCK
        label_dates = (f"{date_debut.strftime('%d/%m/%Y')} & {date_j1.strftime('%d/%m/%Y')}"
                       if date_debut and date_debut < date_j1
                       else date_j1.strftime('%d/%m/%Y'))

        parties_sujet = []
        if nb_ecart > 0:
            parties_sujet.append(f"{nb_ecart} écart{'s' if nb_ecart > 1 else ''}")
        if nb_stock_bas > 0:
            parties_sujet.append(f"{nb_stock_bas} stock{'s' if nb_stock_bas > 1 else ''} bas")
        if nb_reserve > 0:
            parties_sujet.append(f"{nb_reserve} en réserve")
        if nb_a_deloter > 0:
            parties_sujet.append(f"{nb_a_deloter} à déloter")
        msg['Subject'] = f"Contrôle stocks {label_dates}"
        if parties_sujet:
            msg['Subject'] += " — " + ", ".join(parties_sujet)

        corps = f"Contrôle de stocks du {label_dates}\n\n"
        if pdf_ecarts:
            corps += (f"  Écarts   : {nb_ecart}\n"
                      f"  Manquant : {manquant:.0f} unités\n"
                      f"  Surplus  : +{surplus:.0f} unités\n\n")
        if pdf_stock_bas:
            date_label = (date_courante or date_j1).strftime('%d/%m/%Y')
            corps += (f"  Stocks insuffisant Drive - {date_label} "
                      f"(stock J ≤ {SEUIL_STOCK_BAS} après ventes du jour et du lendemain) : "
                      f"{nb_stock_bas} produit{'s' if nb_stock_bas > 1 else ''}\n\n")
        if pdf_reserve:
            date_label = (date_courante or date_j1).strftime('%d/%m/%Y')
            corps += (f"  Stocks insuffisant Drive - Réserve - {date_label} "
                      f"(classeurs {' et '.join(CLASSEURS_RESERVE)}, à aller chercher en réserve, "
                      f"stock J ≤ {SEUIL_STOCK_BAS} ou < {COEFF_VMS_RESERVE}×VMS) : "
                      f"{nb_reserve} produit{'s' if nb_reserve > 1 else ''}\n\n")
        if pdf_a_deloter:
            date_label = (date_courante or date_j1).strftime('%d/%m/%Y')
            corps += (f"  Articles à deloter - {date_label} : {nb_a_deloter} produit"
                      f"{'s' if nb_a_deloter > 1 else ''}\n\n")
        corps += "Détail en pièce(s) jointe(s)."
        msg.attach(MIMEText(corps, 'plain', 'utf-8'))

        for pdf_path in (pdf_ecarts, pdf_reserve, pdf_stock_bas, pdf_a_deloter):
            if not pdf_path:
                continue
            with open(pdf_path, 'rb') as f:
                part = MIMEApplication(f.read(), 'pdf')
                part.add_header('Content-Disposition', 'attachment',
                                filename=os.path.basename(pdf_path))
                msg.attach(part)

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        svc.users().messages().send(userId='me', body={'raw': raw}).execute()
        print("  Email envoyé.")
    except Exception as e:
        print(f"  Email échoué : {e}")


def envoyer_email_lgv(pdf_lgv, nb, semaine_suivante, nb_promo=0, semaines_promo=()):
    """Envoie par email (au destinataire principal uniquement, sans copie) le
    PDF des produits du classeur DRIVE LGV à commander (Stock UC < 2×VMS,
    3×VMS pour ceux en promo, ou rupture)."""
    try:
        import base64
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.application import MIMEApplication

        svc = _get_gmail_service()
        if not svc:
            return

        msg = MIMEMultipart()
        msg['To']      = EMAIL_DESTINATAIRE
        msg['Subject'] = f"LGV à commander S{semaine_suivante:02d}"

        corps = (f"LGV à commander pour la semaine S{semaine_suivante:02d}\n\n"
                 f"  {nb} produit{'s' if nb > 1 else ''} (classeur {CLASSEUR_LGV}, "
                 f"Stock UC < {COEFF_VMS_LGV}×VMS, {COEFF_VMS_LGV_PROMO}×VMS en promo "
                 f"{'/'.join(f'S{s:02d}' for s in semaines_promo)}, ou rupture)\n"
                 f"  dont {nb_promo} en promo (repérés « PROMO » dans le libellé)\n\n"
                 f"Détail en pièce jointe.")
        msg.attach(MIMEText(corps, 'plain', 'utf-8'))

        with open(pdf_lgv, 'rb') as f:
            part = MIMEApplication(f.read(), 'pdf')
        part.add_header('Content-Disposition', 'attachment', filename=os.path.basename(pdf_lgv))
        msg.attach(part)

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        svc.users().messages().send(userId='me', body={'raw': raw}).execute()
        print("  Email LGV à commander envoyé.")
    except Exception as e:
        print(f"  Email LGV échoué : {e}")


# ─────────────────────────────────────────────────────────────────
# Config Drive
# ─────────────────────────────────────────────────────────────────

def _charger_config():
    """Charge config.json depuis DRIVE_CONFIG_FOLDER_ID et initialise les globals."""
    global DRIVE_CONTROLE_FOLDER_ID, DRIVE_BDC_FOLDER_ID, EMAIL_DESTINATAIRE, EMAIL_COPIE_STOCK
    global DRIVE_BONS_FOLDER_ID, EMAIL_TECHNIQUE
    if not DRIVE_CONFIG_FOLDER_ID:
        print("ERREUR : secret DRIVE_CONFIG_FOLDER_ID manquant.")
        sys.exit(1)
    import io as _io
    from googleapiclient.http import MediaIoBaseDownload
    svc = _get_drive_service()
    if not svc:
        print("ERREUR : Drive inaccessible pour charger la config.")
        sys.exit(1)
    try:
        res = svc.files().list(
            q=f"name='config.json' and '{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            print("ERREUR : config.json introuvable dans le dossier Drive config.")
            sys.exit(1)
        buf = _io.BytesIO()
        dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=files[0]["id"]))
        done = False
        while not done:
            _, done = dl.next_chunk()
        cfg = confidentiel.masquer_config(json.loads(buf.getvalue().decode()))
        DRIVE_CONTROLE_FOLDER_ID = cfg["drive_controle_folder_id"]
        DRIVE_BDC_FOLDER_ID      = cfg["drive_bdc_folder_id"]
        EMAIL_DESTINATAIRE       = cfg["email_destinataire"]
        EMAIL_COPIE_STOCK        = cfg["email_destinataire_2"]
        EMAIL_TECHNIQUE          = str(cfg.get("email_technique", "") or "").strip() or EMAIL_DESTINATAIRE
        DRIVE_BONS_FOLDER_ID     = str(cfg.get("drive_bons_folder_id", "") or "").strip()
    except Exception as e:
        print(f"ERREUR chargement config Drive : {type(e).__name__}")
        sys.exit(1)


# ─────────────────────────────────────────────────────────────────
# Pipeline principal
# ─────────────────────────────────────────────────────────────────

def main():
    args = sys.argv[1:]
    args = [a for a in args if a != "--upload"]  # flag ignoré, upload toujours actif

    # --date JJ/MM/AAAA (dernier jour de ventes) ; par défaut, dernier jour
    # ouvré avant aujourd'hui (cf. jours_fermes.txt)
    date_j1 = jours_fermes.dernier_jour_ventes()
    if "--date" in args:
        i = args.index("--date")
        if i + 1 < len(args):
            try:
                j, m, a = args[i + 1].split("/")
                date_j1 = date(int(a), int(m), int(j))
            except Exception:
                print(f"Format de date invalide : {args[i+1]} (attendu JJ/MM/AAAA)")
                sys.exit(1)
            args.pop(i + 1)
            args.pop(i)

    # --jours N (nombre de jours de ventes à cumuler, défaut 1)
    nb_jours = 1
    if "--jours" in args:
        i = args.index("--jours")
        if i + 1 < len(args):
            try:
                nb_jours = max(1, int(args[i + 1]))
            except ValueError:
                print(f"Valeur invalide pour --jours : {args[i + 1]}")
                sys.exit(1)
            args.pop(i + 1)
            args.pop(i)

    if len(args) not in (1, 2):
        print(__doc__)
        sys.exit(1)

    if len(args) == 2:
        fichier_j1, fichier_j = args
    else:
        fichier_j1, fichier_j = None, args[0]

    _charger_config()

    # 1. Lire les stocks
    if fichier_j1 and os.path.exists(fichier_j1):
        print(f"Lecture stock J-{nb_jours} : {fichier_j1}")
        stock_j1, libelles_stock, classeurs_stock = lire_stock(fichier_j1, classeur_requis=False)
        print(f"  → {len(stock_j1)} gencods, {len(libelles_stock)} libellés xlsx")
        upload_to_archive(fichier_j1, "stocks", nom_archive_stock(date_j1, "soir"),
                          root_id=DRIVE_CONFIG_FOLDER_ID)
    else:
        if fichier_j1:
            print(f"  {fichier_j1} absent — stock de départ vide.")
        stock_j1, libelles_stock, classeurs_stock = {}, {}, {}

    print(f"Lecture stock J   : {fichier_j}")
    stock_j, libelles_stock_j, classeurs_stock_j = lire_stock(fichier_j)
    print(f"  → {len(stock_j)} gencods")
    upload_to_archive(fichier_j, "stocks", nom_archive_stock(date.today(), "matin"),
                      root_id=DRIVE_CONFIG_FOLDER_ID)
    # Stock du matin consultable dans l'app MobUDrive (dossier des bons)
    try:
        import stock_mobudrive
        stock_mobudrive.publier(fichier_j, DRIVE_BONS_FOLDER_ID)
    except Exception as e:
        print(f"  Stock MobUDrive (matin) non déposé : {type(e).__name__}")
    utiliser_adresses_exports(fichier_j, fichier_j1)
    for g, l in libelles_stock_j.items():
        if g not in libelles_stock:
            libelles_stock[g] = l
    for g, c in classeurs_stock_j.items():
        classeurs_stock[g] = c  # classeur du jour prioritaire (le plus à jour)

    # Charger le dictionnaire complet coursesu.com (priorité sur xlsx tronqué)
    print("\nChargement libellés coursesu ...")
    libelles_dict = charger_libelles_dict()

    # 2. Ventes de la période pour calculer le stock théorique (stock_j1 - cumul ventes)
    date_debut = date_j1 - timedelta(days=nb_jours - 1)
    if nb_jours > 1:
        print(f"\nChargement ventes du {date_debut.strftime('%d/%m/%Y')} au {date_j1.strftime('%d/%m/%Y')} ({nb_jours} jours) …")
    else:
        print(f"\nChargement ventes du {date_j1.strftime('%d/%m/%Y')} …")

    ventes = {}
    libelles_extra = {}
    for i in range(nb_jours):
        d = date_debut + timedelta(days=i)
        v_day, l_day = generer_ventes(d)
        for gencod, qty in v_day.items():
            ventes[gencod] = ventes.get(gencod, 0) + qty
            if gencod not in libelles_extra and gencod in l_day:
                libelles_extra[gencod] = l_day[gencod]

    # Ventes prévisionnelles (aujourd'hui + demain) à déduire du stock du
    # jour avant de juger un produit en stock insuffisant : un stock encore
    # correct ce matin mais déjà entièrement vendu par les BDC du jour et du
    # lendemain doit être signalé, pas seulement un stock déjà <= 2.
    print("\nChargement ventes prévisionnelles (aujourd'hui + demain) …")
    ventes_prevision = []
    for d in (date.today(), date.today() + timedelta(days=1)):
        v_prev, _ = generer_ventes(d)
        ventes_prevision.append(v_prev)

    print("\nLecture des substitutions …")
    substitutions = charger_substitutions([date_debut + timedelta(days=i) for i in range(nb_jours)])

    # 3. Comparaison — uniquement les gencods R1
    gencods_r1 = charger_gencods_r1()
    tous = gencods_r1 if gencods_r1 is not None else (set(stock_j1) | set(stock_j))

    compares   = []
    orphelins  = []
    stock_bas  = []
    a_deloter  = []
    prevision_stock_bas = {}  # gencod -> (ventes prévisionnelles, stock restant après ventes)

    # VMS des produits en réserve (DRIVE LGV / DRIVE STOCK MAGASIN) : leur
    # stock restant doit couvrir au moins COEFF_VMS_RESERVE × VMS.
    gencods_reserve = [g for g in sorted(tous) if g in stock_j
                       and est_classeur_reserve(classeurs_stock.get(g, ''))]
    vms_reserve = calculer_vms(gencods_reserve, date.today()) if gencods_reserve else {}

    sans_classeur = 0
    for gencod in sorted(tous):
        # Articles sans classeur (colonne « Classeur » vide dans le stock J,
        # à défaut J-1) : exclus du contrôle (écarts et stocks insuffisants),
        # sauf si une substitution y a créé un écart négatif.
        if (not classeurs_stock.get(gencod, '').strip()
                and not (gencod in substitutions and gencod in stock_j1 and gencod in stock_j
                         and stock_j[gencod] < max(0.0, stock_j1[gencod] - ventes.get(gencod, 0.0)))):
            sans_classeur += 1
            continue
        present_j1 = gencod in stock_j1
        s_j1   = stock_j1.get(gencod, 0.0)
        v      = ventes.get(gencod, 0.0)
        # Le stock Drive ne descend jamais sous 0 : un théorique négatif
        # (ventes > stock J-1) est normal et ne doit pas générer un faux écart.
        s_theo = max(0.0, s_j1 - v)
        present_j  = gencod in stock_j

        s_j   = stock_j.get(gencod, 0.0)

        ecart = s_j - s_theo
        # Priorité : dict coursesu > xlsx > théo/pdftotext
        lib = (libelles_dict.get(gencod)
               or libelles_stock.get(gencod)
               or libelles_extra.get(gencod, ''))

        absents = []
        if not present_j1: absents.append("J-1")
        if not present_j:  absents.append("J")

        if absents:
            statut = f"ABSENT_{'+'.join(absents)}"
        else:
            statut = "OK" if abs(ecart) < 0.001 else "ECART"
        # tuple : gencod, s_j1, v, s_theo, s_j, ecart, statut, libelle
        row = (gencod, s_j1, v, s_theo, s_j, ecart, statut, lib)

        ventes_prev_gencod = sum(vp.get(gencod, 0) for vp in ventes_prevision)
        restant_prevision = s_j - ventes_prev_gencod
        classeur = classeurs_stock.get(gencod, '')
        if present_j and est_stock_insuffisant(restant_prevision, classeur,
                                               vms_reserve.get(gencod, 0.0), gencod):
            if _normaliser_classeur(classeur) == _normaliser_classeur(CLASSEUR_A_ENLEVER):
                pass  # produit à enlever du catalogue, exclu des stocks insuffisants
            elif _normaliser_classeur(classeur) == _normaliser_classeur(CLASSEUR_DELOTAGE):
                a_deloter.append(row)
            elif not (est_classeur_cde(classeur) or est_classeur_reserve(classeur)):
                pass  # produit pas en classeur de commande ni en réserve, exclu
            else:
                stock_bas.append(row)
                prevision_stock_bas[gencod] = (ventes_prev_gencod, restant_prevision)

        # Stock à 0 deux jours de suite : écart non significatif, on ne le
        # remonte pas dans le rapport d'écarts (mais il reste dans stock_bas
        # ci-dessus, car c'est justement le cas de rupture le plus critique).
        if s_j1 == 0 and s_j == 0:
            continue

        (orphelins if absents else compares).append(row)

    compares.sort(key=lambda r: abs(r[5]), reverse=True)
    orphelins.sort(key=lambda r: r[0])

    # 4. Résumé
    nb_ok     = sum(1 for r in compares if r[6] == "OK")
    nb_ecart  = sum(1 for r in compares if r[6] == "ECART")
    manquant  = sum(r[5] for r in compares if r[5] < 0)
    surplus   = sum(r[5] for r in compares if r[5] > 0)

    if stock_bas or a_deloter:
        print("\nChargement chemin de préparation (adresses/nomenclatures) …")
        adresses_magasin = charger_adresses_magasin()
        nomenclatures     = charger_gencod_nomenclatures()
        ordre_chemin      = charger_ordre_chemin_prepa()
        cle_chemin        = cle_tri_chemin_prepa(adresses_magasin, nomenclatures, ordre_chemin)
        stock_bas.sort(key=cle_chemin)
        a_deloter.sort(key=cle_chemin)

    print(f"\n── Résultats ──────────────────────────────────────")
    print(f"  Sans classeur     : {sans_classeur} (exclus)")
    print(f"  Gencods appairés  : {len(compares)}")
    print(f"    Sans écart (OK) : {nb_ok}")
    print(f"    Avec écart      : {nb_ecart}")
    if orphelins:
        print(f"  Gencods orphelins : {len(orphelins)}")
    print(f"  Total manquant    : {manquant:.0f} unités")
    print(f"  Total surplus     : {+surplus:.0f} unités")
    print(f"  Stocks ≤ {SEUIL_STOCK_BAS}       : {len(stock_bas)} produit(s)")
    print(f"  Dont à déloter    : {len(a_deloter)} produit(s)")

    if nb_ecart > 0:
        print(f"\n  Top 10 écarts (|écart| décroissant) :")
        for r in compares[:10]:
            if abs(r[5]) < 0.001:
                break
            sens = "surplus" if r[5] > 0 else "manquant"
            print(f"    {r[0]}  théo={r[3]:.0f}  réel={r[4]:.0f}  écart={r[5]:+.0f}  ({sens})")

    nom_pdf_ecarts = None
    if nb_ecart > 0:
        print("\nGénération PDF écarts …")
        nom_pdf_ecarts = generer_pdf_ecarts(compares, date_j1, date_debut, substitutions)

    date_courante = date.today()
    nom_pdf_stock_bas = None
    nom_pdf_reserve = None
    nom_pdf_a_deloter = None
    # Stocks insuffisants séparés : produits à aller chercher en réserve
    # (classeurs DRIVE LGV et DRIVE STOCK MAGASIN) d'un côté, le reste de l'autre.
    stock_bas_reserve, stock_bas_reste = separer_reserve(stock_bas, classeurs_stock)
    if stock_bas or a_deloter:
        vms_map = calculer_vms([r[0] for r in stock_bas if r[0] not in vms_reserve]
                               + [r[0] for r in a_deloter], date_courante)
        vms_map.update(vms_reserve)
        if stock_bas_reserve:
            print("\nGénération PDF stocks insuffisants (réserve) …")
            nom_pdf_reserve = generer_pdf_stock_insuffisant(stock_bas_reserve, date_courante, vms_map,
                                                            prevision_stock_bas, reserve=True)
        if stock_bas_reste:
            print("\nGénération PDF stocks insuffisants …")
            nom_pdf_stock_bas = generer_pdf_stock_insuffisant(stock_bas_reste, date_courante, vms_map,
                                                              prevision_stock_bas)
        if a_deloter:
            print("\nGénération PDF articles à déloter …")
            nom_pdf_a_deloter = generer_pdf_a_deloter(a_deloter, date_courante, vms_map)

    # LGV à commander : tous les produits du classeur DRIVE LGV (pas
    # seulement ceux sous SEUIL_STOCK_BAS) dont le Stock UC est inférieur à
    # 2× leur VMS (moyenne des 3 dernières semaines de ventes cumulées), ou
    # en rupture (Stock UC <= 0) même sans vente : un produit jamais
    # réapprovisionné ne se vend plus et sa VMS tombe à 0.
    # Les produits en promo (fichier PROMOS.xlsx) la semaine en cours ou la
    # suivante — celle de la commande — sont commandés à 3× leur VMS.
    # Email séparé, au destinataire principal uniquement. Ne se declenche que
    # le samedi, et seulement si j.xlsx a bien ete importe aujourd'hui (un
    # stock J perime rendrait l'alerte non fiable) — pas de garde-fou sur le
    # nombre de lancements dans la journee, un renvoi eventuel est accepte.
    if date_courante.weekday() != 5:
        print("\nLGV à commander : hors samedi, alerte ignorée.")
    elif not _j_importe_aujourdhui(date_courante):
        print("\nLGV à commander : j.xlsx n'a pas été importé aujourd'hui, alerte ignorée.")
    else:
        gencods_lgv = sorted(g for g, c in classeurs_stock.items()
                            if g in stock_j and _normaliser_classeur(c) == _normaliser_classeur(CLASSEUR_LGV))
        if gencods_lgv:
            semaine_courante = date_courante.isocalendar()[1]
            lundi_prochain = (date_courante - timedelta(days=date_courante.weekday())
                              + timedelta(weeks=1))
            semaine_suivante = lundi_prochain.isocalendar()[1]
            semaines_promo = (semaine_courante, semaine_suivante)
            vms_lgv = calculer_vms(gencods_lgv, date_courante, nb_semaines=3)
            print("\nLecture des promos …")
            promos = charger_gencods_promo(semaines_promo)
            a_commander_lgv = []
            nb_promo = 0
            for gencod in gencods_lgv:
                stock_uc = stock_j.get(gencod, 0.0)
                en_promo = gencod in promos
                coeff = COEFF_VMS_LGV_PROMO if en_promo else COEFF_VMS_LGV
                if stock_uc <= 0 or stock_uc < coeff * vms_lgv.get(gencod, 0.0):
                    lib = (libelles_dict.get(gencod)
                          or libelles_stock.get(gencod)
                          or libelles_extra.get(gencod, ''))
                    if en_promo:
                        lib = f"{lib} — PROMO" if lib else "PROMO"
                        nb_promo += 1
                    a_commander_lgv.append((gencod, 0, 0, 0, stock_uc, 0, '', lib))
            a_commander_lgv.sort(key=lambda r: r[0])
            if a_commander_lgv:
                print(f"\nLGV à commander : {len(a_commander_lgv)} produit(s) dont {nb_promo} en promo "
                      f"(classeur {CLASSEUR_LGV}, Stock UC < {COEFF_VMS_LGV}×VMS, "
                      f"{COEFF_VMS_LGV_PROMO}×VMS en promo, ou rupture)")
                nom_pdf_lgv = generer_pdf_lgv(a_commander_lgv, date_courante, vms_lgv, semaine_suivante)
                if nom_pdf_lgv:
                    print("Envoi email LGV …")
                    envoyer_email_lgv(nom_pdf_lgv, len(a_commander_lgv), semaine_suivante,
                                      nb_promo, semaines_promo)

    if nom_pdf_ecarts or nom_pdf_stock_bas or nom_pdf_reserve or nom_pdf_a_deloter:
        print("\nEnvoi email …")
        envoyer_email_pdf(nom_pdf_ecarts, nom_pdf_stock_bas, nom_pdf_a_deloter, date_j1, nb_ecart,
                          manquant, surplus, len(stock_bas_reste), len(a_deloter), date_debut,
                          date_courante, pdf_reserve=nom_pdf_reserve,
                          nb_reserve=len(stock_bas_reserve))


# ─────────────────────────────────────────────────────────────────
# Correction des anomalies de point-virgules dans les bons de prépa
# ─────────────────────────────────────────────────────────────────

def corriger_bon_prepa(chemin, nb_sep=4):
    """Corrige les lignes avec trop de point-virgules dans un bon de préparation.

    Format attendu : gencod;libellé;prix;remise;qty  (nb_sep=4 séparateurs).
    Quand une ligne contient plus de séparateurs, les champs excédentaires
    (issus du libellé) sont refusionnés.  Les lignes trop courtes sont
    conservées telles quelles (on ne peut pas les corriger automatiquement).

    Retourne (nb_corrections, [messages]).
    """
    try:
        try:
            with open(chemin, encoding='utf-8') as f:
                lignes = f.readlines()
        except UnicodeDecodeError:
            with open(chemin, encoding='latin-1') as f:
                lignes = f.readlines()
    except Exception as e:
        print(f"  Impossible de lire {chemin} : {e}")
        return 0, []

    lignes_corrigees = []
    corrections = []

    for i, ligne in enumerate(lignes, 1):
        stripped = ligne.rstrip('\n\r')
        if not stripped.strip():
            lignes_corrigees.append(ligne)
            continue
        parts = stripped.split(';')
        if len(parts) == nb_sep + 1:
            lignes_corrigees.append(ligne)
        elif len(parts) > nb_sep + 1:
            gencod  = parts[0]
            qty     = parts[-1]
            remise  = parts[-2]
            prix    = parts[-3]
            libelle = ';'.join(parts[1:-3])
            eol = '\n' if ligne.endswith('\n') else ''
            lignes_corrigees.append(f"{gencod};{libelle};{prix};{remise};{qty}{eol}")
            avant = ';'.join(parts[1:-3]) if len(parts) > 4 else parts[1]
            corrections.append(
                f"L{i}: {len(parts)-1}→{nb_sep} sep  "
                f"gencod={gencod}  libellé={avant!r}"
            )
        else:
            lignes_corrigees.append(ligne)

    if corrections:
        try:
            with open(chemin, 'w', encoding='utf-8') as f:
                f.writelines(lignes_corrigees)
            print(f"  {os.path.basename(chemin)} : {len(corrections)} ligne(s) corrigée(s)")
        except Exception as e:
            print(f"  Impossible d'écrire {chemin} : {e}")
            return 0, []

    return len(corrections), corrections


_DOSSIERS_DRIVE = {}   # (parent, nom) → ID des dossiers trouvés par ce processus


def _trouver_dossier_drive(svc, parent_id, name):
    """Retourne l'ID d'un sous-dossier Drive (None si absent, sans créer)."""
    if (parent_id, name) in _DOSSIERS_DRIVE:
        return _DOSSIERS_DRIVE[parent_id, name]
    try:
        res = svc.files().list(
            q=(f"name='{name}' and '{parent_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return None
        _DOSSIERS_DRIVE[parent_id, name] = files[0]["id"]
        return files[0]["id"]
    except Exception as e:
        print(f"  Recherche du dossier Drive {name} échouée : {type(e).__name__}")
        return None


def corriger_bons_prepa_drive():
    """Cherche les bon_prepa*.txt sur Drive, corrige les anomalies et re-uploade.

    Cherche dans DRIVE_CONTROLE_FOLDER_ID (racine) et dans le sous-dossier
    Archives/bons/ s'il existe.

    Retourne [(nom_fichier, nb_corrections, [messages]), ...] pour les
    fichiers effectivement modifiés.
    """
    resultats = []
    if not DRIVE_CONTROLE_FOLDER_ID:
        print("  DRIVE_CONTROLE_FOLDER_ID non configuré — correction Drive ignorée.")
        return resultats

    svc = _get_drive_service()
    if not svc:
        print("  Drive inaccessible — correction ignorée.")
        return resultats

    try:
        import io as _io
        from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload

        def _lister(folder_id):
            res = svc.files().list(
                q=(f"'{folder_id}' in parents and trashed=false "
                   f"and name contains 'bon_prepa'"),
                fields="files(id,name,mimeType)",
            ).execute()
            return [(f, folder_id) for f in res.get("files", [])
                    if not f.get("mimeType", "").endswith(".folder")]

        def _telecharger(file_id, dest):
            req = svc.files().get_media(fileId=file_id)
            buf = _io.BytesIO()
            dl  = MediaIoBaseDownload(buf, req)
            done = False
            while not done:
                _, done = dl.next_chunk()
            with open(dest, "wb") as f:
                f.write(buf.getvalue())

        def _uploader(file_id, local_path, folder_id, filename):
            media = MediaFileUpload(local_path, mimetype="text/plain", resumable=False)
            if file_id:
                svc.files().update(fileId=file_id, media_body=media).execute()
            else:
                svc.files().create(
                    body={"name": filename, "parents": [folder_id]},
                    media_body=media, fields="id",
                ).execute()
            print(f"  {filename} re-uploadé → Drive OK")

        # Racine + Archives/bons/ (si existant)
        entrees = _lister(DRIVE_CONTROLE_FOLDER_ID)
        archives_id = _trouver_dossier_drive(svc, DRIVE_CONTROLE_FOLDER_ID, "Archives")
        if archives_id:
            bons_id = _trouver_dossier_drive(svc, archives_id, "bons")
            if bons_id:
                entrees += _lister(bons_id)

        if not entrees:
            print("  Aucun fichier bon_prepa trouvé sur Drive.")
            return resultats

        for fichier, folder_id in entrees:
            nom   = fichier["name"]
            fid   = fichier["id"]
            local = f"_tmp_{nom}"
            print(f"\nAnalyse {nom} …")
            try:
                _telecharger(fid, local)
                nb, corrections = corriger_bon_prepa(local)
                if nb > 0:
                    _uploader(fid, local, folder_id, nom)
                    resultats.append((nom, nb, corrections))
                else:
                    print(f"  {nom} : aucune anomalie de point-virgule.")
            except Exception as e:
                print(f"  Erreur traitement {nom} : {e}")
            finally:
                if os.path.exists(local):
                    os.remove(local)

    except Exception as e:
        print(f"  corriger_bons_prepa_drive échoué : {e}")

    return resultats


def envoyer_email_corrections_bon_prepa(resultats, date_str=None):
    """Envoie un email récapitulatif des corrections de point-virgules appliquées."""
    if not resultats:
        return
    try:
        import base64
        from datetime import date as _date
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        svc = _get_gmail_service()
        if not svc:
            return

        date_label = date_str or _date.today().strftime('%d/%m/%Y')
        nb_total   = sum(r[1] for r in resultats)

        msg = MIMEMultipart()
        msg['To']      = EMAIL_DESTINATAIRE
        msg['Subject'] = (
            f"[Auto-correction] Bons de prépa — "
            f"{nb_total} point-virgule(s) corrigé(s) — {date_label}"
        )

        corps  = f"Correction automatique des bons de préparation — {date_label}\n"
        corps += "=" * 60 + "\n\n"
        for nom, nb, corrections in resultats:
            corps += f"Fichier : {nom}  ({nb} correction(s))\n"
            for c in corrections:
                corps += f"  {c}\n"
            corps += "\n"
        corps += "Les fichiers ont été corrigés et re-sauvegardés sur Drive.\n"

        msg.attach(MIMEText(corps, 'plain', 'utf-8'))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        svc.users().messages().send(userId='me', body={'raw': raw}).execute()
        print("  Email de correction envoyé.")
    except Exception as e:
        print(f"  Email de correction échoué : {e}")


if __name__ == "__main__":
    main()
