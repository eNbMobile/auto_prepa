#!/usr/bin/env python3
"""Relève les EAN de tous les bons de commande archivés (Drive BDC/MM_AAAA/JJ_MM/)
dans data/visuels_ean.json (dossier Drive de config). data/fichiers_traites.json
retient les bons déjà lus : seuls les nouveaux sont téléchargés.

data/produits_commandes.json compte les bons où figure chaque produit, avec son
libellé (premier passage : bons des 14 derniers jours). La liste des produits,
du plus commandé au moins commandé, est envoyée au worker gmailpush
(URL_LISTE_VISUELS), qui garde ceux sans visuel pour la carte « Visuels
manquants » du tableau de bord.

Logs publics sur GitHub : ni numéro de commande, ni identifiant Drive.
"""
import datetime
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

from googleapiclient.http import MediaIoBaseUpload

import controle_stocks as cs
import envoi_morceaux

DOSSIER = "application/vnd.google-apps.folder"
ECART_SAUVEGARDES_S = 5 * 60   # rien n'est à refaire si le premier passage est long
JOURS_INITIAUX = 14
FRAIS_PREPARATION = "3368958467793"


def lister(svc, q):
    fichiers, page = [], None
    while True:
        r = svc.files().list(q=f"{q} and trashed=false", fields="nextPageToken,files(id,name)",
                             pageSize=1000, pageToken=page).execute(num_retries=3)
        fichiers += r.get("files", [])
        page = r.get("nextPageToken")
        if not page:
            return fichiers


def telecharger(svc, fichier_id):
    return svc.files().get_media(fileId=fichier_id).execute(num_retries=3)


def valider_ean13(code):
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(code[:12]))
    return (10 - total % 10) % 10 == int(code[12])


def extraire_eans(texte):
    candidats = re.findall(r"\b\d{13}\b", texte)
    candidats += [re.sub(r"[\s\-]", "", c)
                  for c in re.findall(r"\b\d{3}[\s\-]\d{4}[\s\-]\d{6}\b", texte)]
    return [c for c in candidats if valider_ean13(c)]


def lire_pdf(contenu):
    r = subprocess.run(["pdftotext", "-layout", "-", "-"], input=contenu,
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("PDF illisible")
    return r.stdout.decode("utf-8", errors="replace")


def au_poids(ean):
    """La fin de ces codes varie avec le prix : pas de visuel possible."""
    return ean.startswith(("2", "02"))


def recent(jour, mois):
    """Dossier JJ_MM de MM_AAAA dans les JOURS_INITIAUX derniers jours ?"""
    try:
        d = datetime.date(int(mois[3:]), int(jour[3:]), int(jour[:2]))
    except ValueError:
        return False
    return (datetime.date.today() - d).days <= JOURS_INITIAUX


class Etat:
    """Les fichiers JSON du dossier data/ et leur sauvegarde."""

    def __init__(self, svc):
        self.svc = svc
        q = f"name='data' and '{cs.DRIVE_CONFIG_FOLDER_ID}' in parents and mimeType='{DOSSIER}'"
        dossiers = lister(svc, q)
        self.dossier = dossiers[0]["id"] if dossiers else svc.files().create(
            body={"name": "data", "mimeType": DOSSIER, "parents": [cs.DRIVE_CONFIG_FOLDER_ID]},
            fields="id").execute()["id"]
        self.ids = {}
        self.visuels = self._charger("visuels_ean.json")
        self.traites = self._charger("fichiers_traites.json")
        # {ean: [libellé, nombre de bons]}
        self.produits = self._charger("produits_commandes.json") or {}
        self.premier_comptage = not self.produits
        self.eans = {e["ean"] for e in self.visuels}
        self.deja_lus = set(self.traites)
        self.sauves = len(self.visuels), len(self.traites)
        self.quand = time.time()

    def _charger(self, nom):
        # Une erreur de lecture arrête tout : l'état ne doit pas repartir de zéro.
        fichiers = lister(self.svc, f"name='{nom}' and '{self.dossier}' in parents")
        if not fichiers:
            return []
        self.ids[nom] = fichiers[0]["id"]
        return json.loads(telecharger(self.svc, fichiers[0]["id"]))

    def _ecrire(self, fichier, contenu):
        media = MediaIoBaseUpload(io.BytesIO(contenu.encode()), mimetype="application/json",
                                  chunksize=envoi_morceaux.TAILLE_MORCEAU, resumable=True)
        if fichier in self.ids:
            requete = self.svc.files().update(fileId=self.ids[fichier], media_body=media)
        else:
            requete = self.svc.files().create(body={"name": fichier, "parents": [self.dossier]},
                                              media_body=media, fields="id")
        self.ids.setdefault(fichier, envoi_morceaux.envoyer(requete)["id"])
        print(f"  {fichier} mis à jour sur Drive")

    def ajouter(self, pdf, jour, mois, eans):
        m = re.search(r"BonDeCommande_(\w+)\.pdf", pdf["name"], re.IGNORECASE)
        for ean in eans:
            if ean not in self.eans:
                self.eans.add(ean)
                self.visuels.append({"ean": ean, "bdc_numero": m.group(1) if m else pdf["name"],
                                     "date_bdc": f"{jour}/{mois}", "drive_file_id": pdf["id"]})
        self.deja_lus.add(pdf["id"])
        self.traites.append(pdf["id"])

    def compter(self, texte, eans):
        # La liste est affichée sur une page ouverte : seulement les codes lus
        # sur une ligne produit et les libellés suivis de « dont TVA », jamais
        # l'en-tête du bon (client, téléphone).
        lignes = [ligne for ligne in texte.splitlines()
                  if "dont tva" in ligne.lower() or not re.match(r"\s{0,20}\d{1,3}\s{10,}", ligne)]
        ventes, libelles = cs.extraire_ventes_pdf("\n".join(lignes), None)
        # Dans l'ordre du bon : à égalité de commandes, la liste garde un ordre stable.
        for ean in dict.fromkeys(eans):
            if ean not in ventes:
                continue
            produit = self.produits.setdefault(ean, ["", 0])
            produit[0] = libelles.get(ean) or produit[0]
            produit[1] += 1

    def a_illustrer(self):
        """[[ean, libellé]] du plus commandé au moins commandé, puis les
        produits plus anciens, sans libellé."""
        tries = sorted(self.produits, key=lambda e: -self.produits[e][1])
        # Anciens codes lus n'importe où dans le bon : 00… pourrait être un téléphone.
        anciens = [e["ean"] for e in reversed(self.visuels)
                   if e["ean"] not in self.produits and not e["ean"].startswith("00")]
        return [[e, self.produits.get(e, [""])[0]] for e in tries + anciens
                if not au_poids(e) and e != FRAIS_PREPARATION]

    def sauvegarder(self):
        # Les EAN d'abord : un bon n'est noté lu qu'une fois les siens enregistrés.
        visuels, traites = self.sauves
        if len(self.visuels) > visuels:
            self._ecrire("visuels_ean.json", json.dumps(self.visuels, ensure_ascii=False, indent=2))
        if len(self.traites) > traites:
            self._ecrire("fichiers_traites.json", json.dumps(self.traites))
        self.sauves = len(self.visuels), len(self.traites)
        self.quand = time.time()


def publier_liste(produits):
    """Un échec ne concerne que la carte du tableau de bord : liste de la veille."""
    url = os.environ.get("URL_LISTE_VISUELS")
    if not url:
        return
    try:
        req = urllib.request.Request(url, data=json.dumps(produits, ensure_ascii=False).encode(),
                                     method="PUT", headers={"Content-Type": "application/json",
                                                            "User-Agent": "enbmobile-auto-prepa"})
        with urllib.request.urlopen(req, timeout=120) as rep:
            print(f"Visuels manquants : {json.load(rep)['manquants']} produit(s) sur {len(produits)}")
    except Exception as e:   # sans le message : l'URL porte le jeton
        print(f"Liste des visuels manquants non envoyée ({type(e).__name__} {getattr(e, 'code', '')})")


def main():
    cs._charger_config()
    svc = cs._get_drive_service()
    if not svc:
        sys.exit(1)
    etat = Etat(svc)
    avant, lus, erreurs = len(etat.visuels), 0, 0
    print(f"État Drive : {avant} EAN, {len(etat.traites)} bons déjà lus")
    try:
        for mois in lister(svc, f"'{cs.DRIVE_BDC_FOLDER_ID}' in parents and mimeType='{DOSSIER}'"):
            for jour in lister(svc, f"'{mois['id']}' in parents and mimeType='{DOSSIER}'"):
                for pdf in lister(svc, f"'{jour['id']}' in parents and mimeType='application/pdf'"
                                       " and name contains 'BonDeCommande'"):
                    nouveau = pdf["id"] not in etat.deja_lus
                    if not nouveau and not (etat.premier_comptage and recent(jour["name"], mois["name"])):
                        continue
                    try:
                        texte = lire_pdf(telecharger(svc, pdf["id"]))
                        eans = extraire_eans(texte)
                        etat.compter(texte, eans)
                    except Exception as e:   # non noté lu : repris au prochain passage
                        erreurs += 1
                        print(f"  bon non lu ({type(e).__name__})")
                        continue
                    if not nouveau:
                        continue
                    etat.ajouter(pdf, jour["name"], mois["name"], eans)
                    lus += 1
                    if time.time() - etat.quand > ECART_SAUVEGARDES_S:
                        etat.sauvegarder()
    finally:
        etat.sauvegarder()
    if lus or etat.premier_comptage:
        etat._ecrire("produits_commandes.json", json.dumps(etat.produits, ensure_ascii=False))
    publier_liste(etat.a_illustrer())
    print(f"{lus} nouveau(x) bon(s) lu(s), {erreurs} en erreur, "
          f"{len(etat.visuels) - avant} nouvel(s) EAN")
    if erreurs and not lus:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:   # jamais le message : il contient l'URL Drive
        print(f"ERREUR : {type(e).__name__} {getattr(getattr(e, 'resp', None), 'status', '')}")
        sys.exit(1)
