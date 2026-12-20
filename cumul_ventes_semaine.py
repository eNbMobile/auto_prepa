#!/usr/bin/env python3
"""
Cumule les ventes de la semaine en cours (lundi → dernier jour de vente, samedi
par défaut : le dimanche n'a jamais de ventes, comme dans controle_stocks.py).
Sauvegarde ventes_SXX.csv (XX = numéro de semaine sur 2 chiffres) et l'archive
sur Drive dans MobuDrive_Config_archives > Archives > VMS.

Dépose ensuite vms.xlsx dans MobUDrive_Bons : VMS (moyenne des ventes de la
semaine qui vient d'être cumulée et des deux précédentes, soit 3 semaines) de
tous les produits du dernier export de stock (j.xlsx). C'est le seul endroit
où vms.xlsx est mis à jour (pas à chaque lancement du contrôle de stocks).
"""
import csv
import os
import sys
from datetime import date, timedelta

import controle_stocks as cs


def main():
    args = sys.argv[1:]
    date_fin = date.today()
    if "--date" in args:
        i = args.index("--date")
        if i + 1 < len(args):
            try:
                j, m, a = args[i + 1].split("/")
                date_fin = date(int(a), int(m), int(j))
            except Exception:
                print(f"Format de date invalide : {args[i + 1]} (attendu JJ/MM/AAAA)")
                sys.exit(1)

    cs._charger_config()

    # Le dimanche n'a jamais de ventes (magasin fermé) : si la date de fin
    # tombe un dimanche, on s'arrête au samedi (J-1), comme dans controle_stocks.py.
    dernier_jour_vente = date_fin - timedelta(days=1) if date_fin.weekday() == 6 else date_fin

    lundi = date_fin - timedelta(days=date_fin.weekday())
    jours = [lundi + timedelta(days=i) for i in range(7)
             if lundi + timedelta(days=i) <= dernier_jour_vente]

    numero_semaine = date_fin.isocalendar()[1]
    print(f"\nCumul des ventes semaine {numero_semaine:02d} "
          f"({jours[0].strftime('%d/%m/%Y')} → {jours[-1].strftime('%d/%m/%Y')}) …")

    os.makedirs(cs.WORK_DIR, exist_ok=True)

    ventes = {}
    libelles = {}
    for jour in jours:
        print(f"  {jour.strftime('%d/%m/%Y')} :")
        # Le CSV du jour est déjà généré et archivé sur Drive par generer_ventes.py :
        # on le récupère tel quel pour éviter de retélécharger et reparser tous les
        # BonDeCommande PDF du jour (generer_ventes() ne regarde que le WORK_DIR local,
        # vide sur un runner fraîchement démarré).
        nom_csv = f"ventes_{jour.strftime('%d_%m')}.csv"
        chemin_local = os.path.join(cs.WORK_DIR, nom_csv)
        if not os.path.exists(chemin_local):
            cs.telecharger_fichier_archive("ventes", nom_csv, chemin_local,
                                            root_id=cs.DRIVE_CONFIG_FOLDER_ID)
        v_jour, l_jour = cs.generer_ventes(jour)
        for gencod, qty in v_jour.items():
            ventes[gencod] = ventes.get(gencod, 0) + qty
            if gencod not in libelles and gencod in l_jour:
                libelles[gencod] = l_jour[gencod]

    if not ventes:
        print("Aucune vente trouvée sur la semaine — aucun fichier généré.")
        sys.exit(1)

    chemin_ventes = os.path.join(cs.WORK_DIR, f"ventes_S{numero_semaine:02d}.csv")

    with open(chemin_ventes, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["gencod", "qty", "libelle"])
        for gencod, qty in sorted(ventes.items()):
            writer.writerow([gencod, qty, libelles.get(gencod, "")])

    print(f"\nCumul semaine {numero_semaine:02d} sauvegardé : {chemin_ventes} "
          f"({len(ventes)} gencods, {sum(ventes.values())} produits)")
    cs.upload_to_archive(chemin_ventes, "VMS", root_id=cs.DRIVE_CONFIG_FOLDER_ID)

    publier_vms(lundi)


def publier_vms(lundi):
    """VMS de tous les produits du dernier export de stock (j.xlsx),
    moyenne des ventes de la semaine qui vient d'être cumulée (lundi =
    son lundi) et des deux précédentes (3 semaines). Dépose vms.xlsx dans
    MobUDrive_Bons. N'écrit rien si l'export est introuvable."""
    print("\nCalcul VMS (tous les produits de l'export) pour vms.xlsx MobUDrive …")
    chemin_export = cs.telecharger_fichier_controle(
        "j.xlsx", dest=os.path.join(cs.WORK_DIR, "j_vms.xlsx"))
    if not chemin_export:
        print("  j.xlsx introuvable — vms.xlsx non mis à jour.")
        return
    stock_export, _, _ = cs.lire_stock(chemin_export, classeur_requis=False)
    gencods = sorted(stock_export)
    # La semaine cumulée (celle de `lundi`) est incluse dans la moyenne : on
    # se place à son lundi suivant, dont les 3 semaines précédentes (au sens
    # de calculer_vms) sont alors cette semaine et les deux d'avant.
    vms = cs.calculer_vms(gencods, lundi + timedelta(weeks=1), nb_semaines=3)
    cs.publier_vms_mobudrive(gencods, vms)


if __name__ == "__main__":
    main()
