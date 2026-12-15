#!/usr/bin/env python3
"""
Ruptures avant mise en rayon d'une livraison.

Stock du matin archivé (stock_JJ_MM_AAAA_matin.xlsx) d'un jour donné, diminué
des ventes Drive (BonDeCommande) de ce jour jusqu'au jour de fin inclus.
Liste, dans un PDF envoyé au premier destinataire (email_destinataire), les
produits vendus sur la période dont le stock restant est ≤ au seuil (1 par
défaut, négatif possible) : ceux-là ont probablement été pris en magasin
avant la mise en rayon de la livraison, d'où un écart de stock à venir.

Usage : python3 ruptures_avant_livraison.py [--date JJ/MM/AAAA] [--au JJ/MM/AAAA] [--seuil N]
  --date  : jour du stock du matin (défaut : dernier jour ouvré avant aujourd'hui).
  --au    : dernier jour de ventes inclus (défaut : aujourd'hui, heure de Paris).
  --seuil : stock restant maximal affiché (défaut : 1).
"""
import base64
import os
import sys
from datetime import datetime, timedelta
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import controle_stocks as cs
import jours_fermes


def calculer_restants(stock_matin, ventes, seuil=1):
    """{gencod: (stock, ventes, restant)} des gencods vendus dont le stock
    restant (stock du matin − ventes) est ≤ seuil, trié par restant croissant."""
    res = []
    for g, v in ventes.items():
        if v <= 0:
            continue
        stock = stock_matin.get(g, 0.0)
        restant = stock - v
        if restant <= seuil:
            res.append((g, stock, v, restant))
    res.sort(key=lambda r: (r[3], r[0]))
    return res


def _date_arg(args, option, defaut):
    if option not in args:
        return defaut
    i = args.index(option)
    try:
        return datetime.strptime(args[i + 1], "%d/%m/%Y").date()
    except (IndexError, ValueError):
        print(f"Format de date invalide pour {option} (attendu JJ/MM/AAAA).")
        sys.exit(1)


def envoyer_email(pdf, debut, fin, nb):
    svc = cs._get_gmail_service()
    if not svc or not cs.EMAIL_DESTINATAIRE:
        print("  Email non envoyé (Gmail/destinataire indisponible).")
        return
    periode = (f"du {debut.strftime('%d/%m')} au {fin.strftime('%d/%m/%Y')}"
               if fin > debut else f"du {debut.strftime('%d/%m/%Y')}")
    msg = MIMEMultipart()
    msg['To'] = cs.EMAIL_DESTINATAIRE
    msg['Subject'] = (f"Ruptures avant mise en rayon — stock du {debut.strftime('%d/%m')} "
                      f"matin − ventes {periode} — {nb} produit{'s' if nb > 1 else ''}")
    msg.attach(MIMEText(
        f"Stock du {debut.strftime('%d/%m/%Y')} matin diminué des ventes Drive {periode} : "
        f"{nb} produit{'s' if nb > 1 else ''} vendu{'s' if nb > 1 else ''} avec un stock "
        "restant de 1 ou moins (négatif possible).\n\nDétail en pièce jointe.",
        'plain', 'utf-8'))
    with open(pdf, 'rb') as f:
        part = MIMEApplication(f.read(), 'pdf')
    part.add_header('Content-Disposition', 'attachment', filename=os.path.basename(pdf))
    msg.attach(part)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    svc.users().messages().send(userId='me', body={'raw': raw}).execute()
    print("  Email envoyé.")


def main():
    args = sys.argv[1:]
    aujourdhui = datetime.now(cs._TZ).date()
    debut = _date_arg(args, "--date", jours_fermes.dernier_jour_ventes(aujourdhui))
    fin = _date_arg(args, "--au", aujourdhui)
    seuil = 1
    if "--seuil" in args:
        try:
            seuil = int(args[args.index("--seuil") + 1])
        except (IndexError, ValueError):
            print("Seuil invalide (entier attendu).")
            sys.exit(1)
    if fin < debut:
        print("La date de fin précède la date du stock.")
        sys.exit(1)

    cs._charger_config()

    nom_matin = cs.nom_archive_stock(debut, "matin")
    print(f"Téléchargement {nom_matin} (Archives/stocks) …")
    f_matin = cs.telecharger_fichier_archive("stocks", nom_matin, dest="stock_matin.xlsx",
                                             root_id=cs.DRIVE_CONFIG_FOLDER_ID)
    if not f_matin:
        print(f"ERREUR : {nom_matin} introuvable.")
        sys.exit(1)
    stock_matin, lib_stock, _ = cs.lire_stock(f_matin, classeur_requis=False)
    print(f"  → {len(stock_matin)} gencods")

    ventes, libelles = {}, dict(lib_stock)
    jour = debut
    while jour <= fin:
        if jours_fermes.est_ferme(jour):
            print(f"{jour.strftime('%d/%m/%Y')} : fermé, ignoré.")
        else:
            print(f"Ventes du {jour.strftime('%d/%m/%Y')} …")
            v, l = cs.generer_ventes(jour)
            for g, q in v.items():
                ventes[g] = ventes.get(g, 0) + q
            for g, t in l.items():
                libelles.setdefault(g, t)
        jour += timedelta(days=1)
    libelles.update(cs.charger_libelles_dict())

    lignes = calculer_restants(stock_matin, ventes, seuil)
    print(f"\n{len(lignes)} produit(s) avec un stock restant ≤ {seuil}.")
    if not lignes:
        print("Aucun produit : pas d'email.")
        return

    rows = [(g, 0, 0, 0, s, r, "", libelles.get(g, '')) for g, s, v, r in lignes]
    prevision = {g: (v, r) for g, s, v, r in lignes}
    nom_pdf = f"ruptures_avant_livraison_{debut.strftime('%Y%m%d')}_{fin.strftime('%Y%m%d')}.pdf"
    periode = (f"{debut.strftime('%d/%m')} → {fin.strftime('%d/%m/%Y')}"
               if fin > debut else debut.strftime('%d/%m/%Y'))
    titre = (f"<b>Ruptures avant mise en rayon — ventes {periode}</b>"
             f"&nbsp;&nbsp;({len(lignes)} produit{'s' if len(lignes) > 1 else ''})")
    pdf = cs._construire_pdf_tableau(
        rows, titre, nom_pdf, complet=False, prevision_map=prevision,
        entetes=['Code-barres', 'Libellé', f"Stock {debut.strftime('%d/%m')} matin",
                 'Ventes', 'Stock restant'])
    if pdf:
        envoyer_email(pdf, debut, fin, len(lignes))


if __name__ == "__main__":
    main()
