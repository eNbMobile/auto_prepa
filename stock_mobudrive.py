#!/usr/bin/env python3
"""
Stock consultable depuis l'application MobUDrive.

Dépose dans le dossier Drive des bons (MobUDrive_Bons, clé
« drive_bons_folder_id » de config.json) le fichier stock.xlsx, toujours
sous ce nom (le précédent est mis à la corbeille Drive, donc restaurable),
puis notifie l'appli par push (notifier_appli_stock) pour qu'elle le
retélécharge sans attendre que l'utilisateur force la mise à jour depuis les
paramètres :

  - contrôle de stocks : export du matin (j.xlsx) ;
  - routine du soir (Générer Ventes) : stock J1 (j1.xlsx du dossier
    Contrôle de Stocks, DRIVE_CONTROLE_FOLDER_ID) dont la colonne
    « Stock UC » est diminuée des ventes du jour, même format que
    l'export.

Tous les produits de l'export sont conservés (pas de sélection par
classeur ici : c'est le rôle du contrôle de stocks, qui ne retient qu'une
partie des produits selon leurs classeurs).

stock.xlsx : une ligne d'en-tête "Gencod;Stock UC", puis une ligne par
gencod, texte "gencod;stock_uc" (même esprit que vms.xlsx).
"""
import os

import controle_stocks as cs

NOM_FICHIER = "stock.xlsx"
_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def ecrire_stock(chemin_src, chemin_sortie, ventes=None):
    """stock.xlsx (tous les produits de l'export) : une ligne par gencod,
    texte "gencod;stock_uc", avec en-tête "Gencod;Stock UC". « Stock UC »
    est diminué des ventes si `ventes` est fourni."""
    import openpyxl
    stock, _, _ = cs.lire_stock(chemin_src, classeur_requis=False)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Gencod;Stock UC"])
    for gencod in sorted(stock):
        nouveau = round(stock[gencod] - (ventes or {}).get(gencod, 0), 3)
        valeur = int(nouveau) if float(nouveau).is_integer() else nouveau
        ws.append([f"{gencod};{valeur}"])
    wb.save(chemin_sortie)
    return chemin_sortie


def ecrire_stock_soir(chemin_matin, ventes, chemin_sortie):
    """Stock du matin (tous les produits) diminué des ventes du jour."""
    return ecrire_stock(chemin_matin, chemin_sortie, ventes)


def publier(chemin_local, dossier=None, ventes=None):
    """Dépose chemin_local (export brut : Gencod, Stock UC, Classeur…) sous
    le nom stock.xlsx dans MobUDrive_Bons, après avoir mis l'ancien à la
    corbeille. Retourne True si le dépôt a réussi.

    `dossier` : identifiant de MobUDrive_Bons. À fournir quand l'appelant est
    controle_stocks.py lancé en script : sa config est chargée dans
    __main__, pas dans le module controle_stocks importé ici.
    `ventes` : si fourni, le « Stock UC » déposé est diminué des ventes du
    jour (routine du soir)."""
    from googleapiclient.http import MediaFileUpload

    dossier = dossier or cs.DRIVE_BONS_FOLDER_ID
    if not dossier:
        print("  Stock MobUDrive : clé « drive_bons_folder_id » absente de config.json.")
        return False
    # Filtré avant toute opération Drive : en cas d'erreur, l'ancien
    # stock.xlsx reste en place.
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    filtre = ecrire_stock(chemin_local, os.path.join(cs.WORK_DIR, "stock_mobudrive.xlsx"), ventes)
    svc = cs._get_drive_service()
    if not svc:
        print("  Stock MobUDrive : Drive inaccessible.")
        return False
    res = svc.files().list(
        q=f"name='{NOM_FICHIER}' and '{dossier}' in parents and trashed=false",
        fields="files(id)",
    ).execute()
    existants = res.get("files", [])
    media = MediaFileUpload(filtre, mimetype=_MIME_XLSX, resumable=False)
    svc.files().create(body={"name": NOM_FICHIER, "parents": [dossier]},
                       media_body=media, fields="id").execute()
    # L'ancien stock.xlsx va à la corbeille Drive (restaurable), pas écrasé, et
    # seulement une fois le nouveau déposé : l'appli n'est jamais sans stock.
    for f in existants:
        svc.files().update(fileId=f["id"], body={"trashed": True}).execute()
    print(f"  {NOM_FICHIER} → Drive MobUDrive_Bons OK")
    try:
        import auto_prepa as ap
        ap.notifier_appli_stock()
    except Exception as e:
        print(f"  Notification stock (push) impossible : {type(e).__name__}")
    return True


def publier_soir(ventes):
    """Routine du soir : stock J1 (dossier Contrôle de Stocks) moins les ventes du jour."""
    os.makedirs(cs.WORK_DIR, exist_ok=True)
    chemin = cs.telecharger_fichier_controle(
        "j1.xlsx", dest=os.path.join(cs.WORK_DIR, "j1_mobudrive.xlsx"))
    if not chemin:
        raise FileNotFoundError("j1.xlsx introuvable dans le dossier Contrôle de Stocks.")
    return publier(chemin, ventes=ventes)
