#!/usr/bin/env python3
"""Met à jour gencod_nomenclatures.csv et gencod_adresses.csv (Drive) à partir
d'un export complet de la base de stock (ex. export_tout_ulis_JJ_MM_AAAA.xlsx,
~400k lignes), colonnes 'Gencod', 'Code Nomenclature' et 'Adresse'.

Ajoute uniquement les gencods absents des fichiers existants (nouveaux
gencods sortis depuis le dernier export, ou produits ayant reçu une adresse
depuis) : ne modifie ni ne supprime jamais une ligne déjà présente, même si
l'export contient une valeur différente pour un gencod déjà connu - les
informations qui ne sont que dans l'ancien fichier (absentes de l'export)
sont conservées telles quelles.

Usage : python3 bootstrap.py mettre_a_jour_config_csv.py [fichier_ou_id]
Si fichier_ou_id est omis, le fichier le plus récent nommé "export_tout_ulis*"
accessible sur Drive (y compris "Partagé avec moi") est utilisé.
"""
import os
import re
import sys
import tempfile

import controle_stocks as cs

RE_NOMENCLATURE = re.compile(r'^\d{18}$')


def _cle(gencod):
    gencod = gencod.strip()
    return gencod.lstrip('0').zfill(13) if gencod.isdigit() else gencod


def _cles_existantes(contenu):
    """Ensemble des clés normalisées déjà présentes dans un fichier config
    'gencod;valeur' (une ligne par gencod)."""
    cles = set()
    for ligne in (contenu or "").splitlines():
        gencod = ligne.strip().split(';', 1)[0].strip()
        if gencod:
            cles.add(_cle(gencod))
    return cles


def _localiser_fichier(drive_svc, fichier_ou_id):
    """Retourne (file_id, name) : fichier_ou_id peut être un ID Drive, un nom
    exact, ou vide (le plus récent 'export_tout_ulis*' est alors utilisé)."""
    if fichier_ou_id:
        try:
            meta = drive_svc.files().get(
                fileId=fichier_ou_id, fields="id,name",
                supportsAllDrives=True).execute()
            return meta["id"], meta["name"]
        except Exception:
            q = f"name = '{fichier_ou_id}' and trashed=false"
    else:
        q = "name contains 'export_tout_ulis' and trashed=false"
    res = drive_svc.files().list(
        q=q, fields="files(id,name,createdTime)",
        orderBy="createdTime desc", pageSize=5,
        includeItemsFromAllDrives=True, supportsAllDrives=True,
    ).execute()
    fichiers = res.get("files", [])
    if not fichiers:
        raise SystemExit(
            f"ERREUR : aucun fichier correspondant à "
            f"{fichier_ou_id or 'export_tout_ulis*'} trouvé sur Drive.")
    f = fichiers[0]
    return f["id"], f["name"]


def _telecharger(drive_svc, file_id, chemin):
    from googleapiclient.http import MediaIoBaseDownload
    request = drive_svc.files().get_media(fileId=file_id, supportsAllDrives=True)
    with open(chemin, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def _lire_export(chemin):
    """Retourne (nomenclatures, adresses, n_lignes) :
    - nomenclatures : {gencod_brut: code_nomenclature} (1re valeur rencontrée)
    - adresses      : {gencod_brut: {adresse, ...}}
    """
    ext = os.path.splitext(chemin)[1].lower()
    rows = cs._rows_depuis_xlsx(chemin) if ext in ('.xlsx', '.xls') else cs._rows_depuis_csv(chemin)

    idx = {}
    nomenclatures = {}
    adresses = {}
    n_lignes = 0
    for row in rows:
        if not idx:
            row_norm = [c.strip().lower() for c in row]
            if 'gencod' not in row_norm:
                continue
            for cle_hdr, nom in (('gencod', 'gencod'), ('code nomenclature', 'code'), ('adresse', 'adresse')):
                if cle_hdr in row_norm:
                    idx[nom] = row_norm.index(cle_hdr)
            manquantes = [c for c in ('gencod', 'code', 'adresse') if c not in idx]
            if manquantes:
                raise ValueError(
                    f"Colonne(s) introuvable(s) dans l'export : {manquantes}. "
                    f"En-têtes trouvées : {[c.strip() for c in row]}")
            continue

        n_lignes += 1
        max_idx = max(idx.values())
        if len(row) <= max_idx:
            continue
        gencod = row[idx['gencod']].strip()
        if not gencod.isdigit():
            continue
        code = row[idx['code']].strip()
        if RE_NOMENCLATURE.match(code) and gencod not in nomenclatures:
            nomenclatures[gencod] = code
        adresse = row[idx['adresse']].strip()
        if adresse and adresse != '-':
            adresses.setdefault(gencod, set()).add(adresse)
        if n_lignes % 50000 == 0:
            print(f"  ... {n_lignes} lignes lues")
    return nomenclatures, adresses, n_lignes


def _nouvelles_lignes_nomenclature(nomenclatures_export, contenu_actuel):
    dejapresent = _cles_existantes(contenu_actuel)
    nouvelles, cles_ajoutees, conflits = [], set(), 0
    for gencod, code in nomenclatures_export.items():
        cle = _cle(gencod)
        if cle in dejapresent:
            continue
        if cle in cles_ajoutees:
            conflits += 1
            continue
        nouvelles.append(f"{gencod};{code}")
        cles_ajoutees.add(cle)
    return nouvelles, conflits


def _nouvelles_lignes_adresses(adresses_export, contenu_actuel):
    dejapresent = _cles_existantes(contenu_actuel)
    nouvelles, cles_ajoutees = [], set()
    for gencod, adrs in adresses_export.items():
        cle = _cle(gencod)
        if cle in dejapresent or cle in cles_ajoutees:
            continue
        for adresse in sorted(adrs):
            nouvelles.append(f"{gencod};{adresse}")
        cles_ajoutees.add(cle)
    return nouvelles


def _ajouter_lignes_crlf(nom, lignes):
    """Comme cs.ajouter_lignes_config_drive, mais en conservant les fins de
    ligne CRLF de gencod_adresses.csv (prepa_drive_degrade tronque le dernier
    caractère de chaque ligne en supposant un '\\r' - cf. reparer_config_csv.py)."""
    if not lignes:
        return True
    contenu = cs._lire_config_drive(nom) or ""
    if contenu and not contenu.endswith("\r\n"):
        contenu += "\r\n"
    return cs.ecrire_config_drive(nom, contenu + "\r\n".join(lignes) + "\r\n")


def main():
    fichier_ou_id = sys.argv[1].strip() if len(sys.argv) > 1 else ""

    cs._charger_config()
    drive_svc = cs._get_drive_service()
    if not drive_svc:
        print("ERREUR : Drive inaccessible (GOOGLE_TOKEN_JSON manquant ou invalide).")
        sys.exit(1)

    file_id, name = _localiser_fichier(drive_svc, fichier_ou_id)
    print(f"Export utilisé : {name} (id {file_id})")

    with tempfile.TemporaryDirectory() as tmp:
        chemin = os.path.join(tmp, name)
        print("Téléchargement...")
        _telecharger(drive_svc, file_id, chemin)
        print(f"  {os.path.getsize(chemin)} octets téléchargés.")

        print("Lecture de l'export...")
        nomenclatures_export, adresses_export, n_lignes = _lire_export(chemin)
    print(f"  {n_lignes} lignes lues, {len(nomenclatures_export)} gencods avec "
          f"nomenclature, {len(adresses_export)} gencods avec adresse.")

    contenu_nomenclatures = cs._lire_config_drive("gencod_nomenclatures.csv")
    if contenu_nomenclatures is None:
        print("ERREUR : gencod_nomenclatures.csv introuvable sur Drive.")
        sys.exit(1)
    contenu_adresses = cs._lire_config_drive("gencod_adresses.csv")
    if contenu_adresses is None:
        print("ERREUR : gencod_adresses.csv introuvable sur Drive.")
        sys.exit(1)

    nouvelles_nomenc, conflits = _nouvelles_lignes_nomenclature(
        nomenclatures_export, contenu_nomenclatures)
    nouvelles_adr = _nouvelles_lignes_adresses(adresses_export, contenu_adresses)

    if conflits:
        print(f"  AVERTISSEMENT : {conflits} gencod(s) nouveau(x) avec plusieurs "
              f"codes de nomenclature différents dans l'export (1er conservé).")

    if nouvelles_nomenc:
        if not cs.ajouter_lignes_config_drive("gencod_nomenclatures.csv", nouvelles_nomenc):
            print("ERREUR : ajout à gencod_nomenclatures.csv échoué.")
            sys.exit(1)
        print(f"{len(nouvelles_nomenc)} ligne(s) ajoutée(s) à gencod_nomenclatures.csv.")
    else:
        print("Aucune nouvelle nomenclature à ajouter.")

    if nouvelles_adr:
        if not _ajouter_lignes_crlf("gencod_adresses.csv", nouvelles_adr):
            print("ERREUR : ajout à gencod_adresses.csv échoué.")
            sys.exit(1)
        print(f"{len(nouvelles_adr)} ligne(s) ajoutée(s) à gencod_adresses.csv.")
    else:
        print("Aucune nouvelle adresse à ajouter.")


if __name__ == "__main__":
    main()
