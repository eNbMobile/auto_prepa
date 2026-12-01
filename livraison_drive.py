#!/usr/bin/env python3
"""
Enregistrement des commandes en LIVRAISON dans le classeur Google Sheets
"LIVRAISON DRIVE 2026" : un onglet par mois (N° cde, Date, Nom, Prénom,
Montant, Distance, Frais — Frais est une formule du classeur, jamais écrite
par ce script) plus un onglet "EN ATTENTE" (Nom, Prénom, Jour, N° commande,
Montant, km) pour les commandes trop en avance pour être renseignées tout de
suite. Montant est le montant de la commande (extrait du PDF par
auto_prepa.py), jamais recalculé ici.

Règle (demande utilisateur) :
- commande du jour même                    -> renseignée directement (onglet
                                               du mois, date du jour)
- commande pour le lendemain ouvré (le
  lendemain, sauf si on est samedi -> alors
  le lundi, le dimanche étant fermé), s'il
  est déjà 15h ou plus le jour même         -> renseignée directement (onglet
                                               du mois, date du lendemain ouvré)
- tous les autres cas                       -> onglet "EN ATTENTE" (nom
                                               prénom en CAPS, jour au format
                                               JJ/MM, n° de commande, km —
                                               le km est recupere sur
                                               Shopopop des ce moment-la,
                                               pas lors de la promotion)

Le nom/prénom est toujours inscrit en CAPS. Dans EN ATTENTE, le n° de
commande permet d'identifier sans ambiguïté la ligne à annuler (nom+jour
peut correspondre à plusieurs commandes du même client le même jour).

Le km (distance magasin -> client) est récupéré sur Shopopop dès
l'inscription de la commande. Quand il manque (commande pas encore
synchronisée côté Shopopop), la commande est notée dans un fichier d'attente
sur Drive (noter_km_en_attente) : sa présence relance le workflow "aut_prep"
même sans nouvel email, ce qui fait retenter la récupération à chaque
exécution (retenter_km_manquants). Si la distance manque toujours au bout de
_DELAI_SIGNALEMENT_KM_MINUTES, un email demande de la saisir à la main et la
cellule km passe en orange (signaler_km_manquants). Une distance qui finit
malgré tout par arriver après cet email lève l'alerte : l'orange est retiré
et un second email annonce qu'il n'y a plus rien à saisir.

auto_prepa.py appelle traiter_commande_livraison() pour chaque commande en
LIVRAISON détectée (présence de ',Livraison,' sur la 2e ligne de
bon_prepa.txt), et, a chaque execution une fois 15h passees, verifie via
promotion_en_attente_necessaire() s'il reste des commandes EN ATTENTE
prevues pour le lendemain et appelle traiter_en_attente() si besoin (plus
de workflow dedie : un ancien workflow "Livraison Drive - En attente",
declenche par cron a 15h, remplissait ce role, mais son declenchement
'schedule' GitHub Actions etait trop souvent retarde de plusieurs heures
par GitHub en cas de forte charge — supprime, aut_prepa.py tournant de
toute facon tres frequemment).
"""
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import confidentiel
import controle_stocks as cs
import shopopop

_TZ = ZoneInfo("Europe/Paris")

# Heure a partir de laquelle les commandes LIVRAISON du lendemain ouvre sont
# renseignees dans l'onglet du mois (avant : onglet EN ATTENTE, promu a cette
# heure-la par auto_prepa.py, cf. promotion_en_attente_necessaire).
HEURE_PROMOTION = 15

# L'ID du classeur "LIVRAISON DRIVE 2026" est lu dans config.json (clé
# "livraison_spreadsheet_id", à mettre à jour les années suivantes) : plus
# aucun identifiant en dur dans ce dépôt public.

MOIS_FR = ["JANVIER", "FEVRIER", "MARS", "AVRIL", "MAI", "JUIN", "JUILLET",
           "AOUT", "SEPTEMBRE", "OCTOBRE", "NOVEMBRE", "DECEMBRE"]

ONGLET_EN_ATTENTE = "EN ATTENTE"

# Vert #00FF00 (meme couleur que le nom/prenom des livraisons deja
# confirmees en debut de fichier) : applique par marquer_livree() quand le
# workflow "Verif LAD" confirme la livraison cote Shopopop.
_VERT_LIVREE = {"red": 0.0, "green": 1.0, "blue": 0.0}

_MAX_LIGNES = 500  # profondeur de recherche de ligne libre / lecture EN ATTENTE

# Delai avant une 2e tentative de recuperation du km dans le meme run, pour
# laisser le temps a Shopopop de synchroniser une commande tres recente
# (cf. traiter_commande_livraison).
_DELAI_RETRY_KM_SECONDES = 30

# Delai d'attente avant de signaler par email un km toujours absent. Les
# premieres minutes servent a laisser Shopopop synchroniser une commande tout
# juste passee (les retentatives la recuperent alors toute seule, cf.
# retenter_km_manquants) ; passe ce delai, la distance est probablement
# introuvable et il faut prevenir assez tot pour qu'elle soit saisie a la main
# le jour meme. 5 minutes se sont revelees trop courtes (commande 55282166 du
# 22/09/2026 signalee a tort, le km etant arrive ensuite tout seul) : la
# livraison etant au plus tot le lendemain, laisser plus de temps a Shopopop
# ne retarde rien d'utile.
_DELAI_SIGNALEMENT_KM_MINUTES = 20

# Au-dela de ce nombre de jours, une commande toujours sans km sort du fichier
# d'attente : elle a ete signalee depuis longtemps, inutile de continuer a la
# suivre.
_RETENTION_KM_EN_ATTENTE_JOURS = 3

# Fichier d'etat (dossier Drive de config) listant les commandes inscrites
# sans km, avec l'heure a laquelle l'attente a commence :
#   {"54924251": {"depuis": "2026-09-13T20:02:11+02:00", "signale": false}}
# Il sert a deux choses : mesurer le delai avant signalement, et reveiller le
# workflow "aut_prep" tant qu'il reste une commande en attente non signalee
# (sans quoi rien ne tournerait entre deux nouvelles commandes, le workflow ne
# lancant auto_prepa.py que sur nouvel email ou bon depose).
FICHIER_KM_EN_ATTENTE = "km_en_attente.json"

# Fond orange (#FFCC66) pose sur la cellule km d'une commande signalee par
# email : repere visuellement dans le classeur la cellule a completer a la
# main. Composantes exactement representables sur 8 bits (255/204/102).
_ORANGE_KM_A_COMPLETER = {"red": 1.0, "green": 0.8, "blue": 0.4}


def _lendemain_ouvre(aujourdhui):
    """Jour ouvré suivant `aujourdhui` : le lendemain, sauf si `aujourdhui`
    est un samedi (dimanche fermé), auquel cas c'est le lundi suivant."""
    if aujourdhui.weekday() == 5:  # samedi
        return aujourdhui + timedelta(days=2)
    return aujourdhui + timedelta(days=1)


def _normaliser(texte):
    """Majuscules sans accents, pour comparer les titres d'onglets insensiblement a la casse/accents."""
    d = unicodedata.normalize('NFD', (texte or '').strip().upper())
    return ''.join(c for c in d if unicodedata.category(c) != 'Mn')


def _tokens_personne(nom, prenom):
    """Ensemble des mots (normalises, trait d'union traite comme un espace)
    de nom+prenom, pour comparer deux personnes sans dependre de la
    frontiere nom/prenom ni d'un trait d'union absent d'un cote — ex. un
    prenom compose ('JEAN-PIERRE') que le client a saisi sans tiret ('JEAN
    PIERRE'), auquel cas extraire_client_creneau_pdf (qui prend toujours le
    dernier mot comme prenom) le repartit en nom='... JEAN', prenom='PIERRE'
    au lieu de nom='...', prenom='JEAN PIERRE'."""
    texte = f"{nom} {prenom}".replace('-', ' ')
    return frozenset(_normaliser(texte).split())


def _get_sheets_service():
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        import os
        if not os.path.exists(cs.TOKEN_FILE):
            return None
        creds = Credentials.from_authorized_user_file(cs.TOKEN_FILE, cs.SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        return build("sheets", "v4", credentials=creds)
    except Exception as e:
        print(f"  Sheets inaccessible : {e}")
        return None


def _charger_config_dict(drive_svc):
    """Télécharge et parse config.json depuis le dossier Drive de config."""
    import io
    import json
    from googleapiclient.http import MediaIoBaseDownload
    res = drive_svc.files().list(
        q=f"name='config.json' and '{cs.DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
        fields="files(id)",
    ).execute()
    files = res.get("files", [])
    if not files:
        print("ERREUR : config.json introuvable dans le dossier Drive config.")
        sys.exit(1)
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=files[0]["id"]))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return confidentiel.masquer_config(json.loads(buf.getvalue().decode()))


def connecter_shopopop(drive_svc):
    """Se connecte à Shopopop Pro avec les identifiants de config.json (clés
    "ID_Shopopop", "MDP_Shopopop") et retourne (access_token, drive_id).
    access_token est None si les identifiants sont absents ou la connexion a
    échoué — la colonne km est alors laissée vide (comme actuellement)."""
    cfg = _charger_config_dict(drive_svc)
    email = cfg.get("ID_Shopopop", "").strip()
    mdp = cfg.get("MDP_Shopopop", "").strip()
    drive_id = confidentiel.cle_obligatoire(cfg, "shopopop_drive_id")
    if not email or not mdp:
        print("    ID_Shopopop/MDP_Shopopop absents de config.json, km Shopopop ignoré.")
        return None, drive_id
    token = shopopop.login(email, mdp)
    if not token:
        print("    Connexion Shopopop échouée, km Shopopop ignoré.")
    return token, drive_id


def _lister_onglets(sheets_svc, spreadsheet_id):
    res = sheets_svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets.properties(title)").execute()
    return [s["properties"]["title"] for s in res.get("sheets", [])]


def _trouver_onglet(sheets_svc, spreadsheet_id, nom_normalise):
    for titre in _lister_onglets(sheets_svc, spreadsheet_id):
        if _normaliser(titre) == nom_normalise:
            return titre
    return None


def _creer_onglet_en_attente(sheets_svc, spreadsheet_id):
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"addSheet": {"properties": {"title": ONGLET_EN_ATTENTE}}}]},
    ).execute()
    sheets_svc.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id, range=f"'{ONGLET_EN_ATTENTE}'!A1:F1",
        valueInputOption="USER_ENTERED",
        body={"values": [["Nom", "Prénom", "Jour", "N° commande", "Montant", "km"]]},
    ).execute()
    print(f"    Onglet '{ONGLET_EN_ATTENTE}' créé dans LIVRAISON DRIVE 2026.")
    return ONGLET_EN_ATTENTE


def _creer_onglet_mois(sheets_svc, spreadsheet_id, cible):
    """Cree l'onglet du mois de `cible` quand il n'existe pas encore (le
    02/10/2026, l'onglet OCTOBRE manquait : chaque commande du mois etait
    perdue sur "onglet introuvable", et les commandes EN ATTENTE promues a
    15h aussi). L'onglet est une copie du mois precedent le plus recent
    (en-tete, formule Frais, encadre de facture), place juste apres lui,
    dont les donnees des colonnes A:F (N° cde, Date, Nom, Prenom, Montant,
    Distance) et leur surlignage (vert livree, orange km) sont effaces. Sans mois
    precedent, un onglet vierge avec le seul en-tete est cree.
    Retourne le titre de l'onglet cree."""
    mois = MOIS_FR[cible.month - 1]
    res = sheets_svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties(sheetId,title,index,gridProperties.rowCount)").execute()
    proprietes = {_normaliser(s["properties"]["title"]): s["properties"]
                  for s in res.get("sheets", [])}
    source = None
    for recul in range(1, 12):
        source = proprietes.get(MOIS_FR[(cible.month - 1 - recul) % 12])
        if source:
            break

    if not source:
        sheets_svc.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": [{"addSheet": {"properties": {"title": mois}}}]},
        ).execute()
        sheets_svc.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id, range=f"'{mois}'!A1:G1",
            valueInputOption="USER_ENTERED",
            body={"values": [["N° cde", "Date", "Nom", "Prénom", "Montant", "Distance", "Frais"]]},
        ).execute()
        print(f"    Onglet '{mois}' cree (vierge) dans LIVRAISON DRIVE 2026.")
        return mois

    rep = sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"duplicateSheet": {
            "sourceSheetId": source["sheetId"],
            "insertSheetIndex": source.get("index", 0) + 1,
            "newSheetName": mois,
        }}]},
    ).execute()
    nouveau_id = rep["replies"][0]["duplicateSheet"]["properties"]["sheetId"]
    nb_lignes = source.get("gridProperties", {}).get("rowCount") or (1 + _MAX_LIGNES)
    sheets_svc.spreadsheets().values().clear(
        spreadsheetId=spreadsheet_id, range=f"'{mois}'!A2:F{nb_lignes}", body={}).execute()
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"repeatCell": {
            "range": {"sheetId": nouveau_id, "startRowIndex": 1, "endRowIndex": nb_lignes,
                      "startColumnIndex": 0, "endColumnIndex": 6},
            "cell": {"userEnteredFormat": {}},
            "fields": "userEnteredFormat.backgroundColor",
        }}]},
    ).execute()
    print(f"    Onglet '{mois}' cree dans LIVRAISON DRIVE 2026 (copie de "
          f"'{source['title']}', donnees effacees).")
    return mois


def _premiere_ligne_libre(sheets_svc, spreadsheet_id, titre_onglet, colonne):
    """Premiere ligne (>= 2) ou `colonne` est vide dans l'onglet, dans les
    _MAX_LIGNES lignes suivant l'en-tete."""
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{titre_onglet}'!{colonne}2:{colonne}{1 + _MAX_LIGNES}").execute()
    valeurs = res.get("values", [])
    for i in range(_MAX_LIGNES):
        v = valeurs[i][0] if i < len(valeurs) and valeurs[i] else ""
        if not v.strip():
            return 2 + i
    return 2 + _MAX_LIGNES


def _assurer_ligne(sheets_svc, spreadsheet_id, titre_onglet, ligne):
    """Agrandit l'onglet si la ligne `ligne` depasse sa grille (onglet plein :
    l'API Sheets refuse d'ecrire au-dela de la derniere ligne, "exceeds grid
    limits"). Les lignes ajoutees reprennent la mise en forme de la derniere
    ligne existante, ainsi que ses formules (ex. colonne Frais de l'onglet du
    mois), recopiees avec leurs references relatives ajustees."""
    res = sheets_svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties(sheetId,title,gridProperties.rowCount)").execute()
    props = next((s["properties"] for s in res.get("sheets", [])
                  if s["properties"].get("title") == titre_onglet), None)
    nb_lignes = (props or {}).get("gridProperties", {}).get("rowCount")
    if nb_lignes is None or ligne <= nb_lignes:
        return
    sheet_id = props["sheetId"]
    requetes = [{"appendDimension": {"sheetId": sheet_id, "dimension": "ROWS",
                                     "length": ligne - nb_lignes}}]
    if nb_lignes >= 2:  # derniere ligne = une ligne de donnees, pas l'en-tete
        source = {"sheetId": sheet_id, "startRowIndex": nb_lignes - 1, "endRowIndex": nb_lignes}
        destination = {"sheetId": sheet_id, "startRowIndex": nb_lignes, "endRowIndex": ligne}
        requetes.append({"copyPaste": {"source": source, "destination": destination,
                                       "pasteType": "PASTE_FORMAT"}})
        derniere = sheets_svc.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{titre_onglet}'!{nb_lignes}:{nb_lignes}",
            valueRenderOption="FORMULA").execute().get("values", [[]])
        for j, v in enumerate(derniere[0] if derniere else []):
            if isinstance(v, str) and v.startswith("="):
                colonnes = {"startColumnIndex": j, "endColumnIndex": j + 1}
                requetes.append({"copyPaste": {
                    "source": {**source, **colonnes},
                    "destination": {**destination, **colonnes},
                    "pasteType": "PASTE_FORMULA"}})
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id, body={"requests": requetes}).execute()
    print(f"    Onglet '{titre_onglet}' plein : {ligne - nb_lignes} ligne(s) ajoutee(s).")


# Plage A1 d'une formule, ex. E2:E134, E1:E134, $E$2:$E$134 ou F10:F176 dans
# les formules de la facture du mois (=COUNTIFS(E1:E166;"<5"),
# =COUNTIFS(F10:F176;">0")*9). Groupe 1 = tout jusqu'a la colonne de fin,
# groupe 2 = ligne de fin. Les references vers un autre onglet
# ('AOUT'!E2:E134) sont ignorees.
_PLAGE_DONNEES = re.compile(r"(?<![A-Za-z0-9$!_])(\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?)(\d+)(?![0-9A-Za-z_(])")


def _colonne_a1(j):
    """Lettre(s) de colonne A1 de l'index 0-based `j` (0 -> A, 26 -> AA)."""
    lettres = ""
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        lettres = chr(65 + r) + lettres
    return lettres


def _etendre_plages(sheets_svc, spreadsheet_id, titre_onglet, ligne):
    """Etend jusqu'a `ligne` les plages des formules de l'onglet qui
    descendent sous la cellule de la formule et s'arretent avant `ligne`
    (ex. la facture du mois : =COUNTIFS(E2:E134,"<5") ou
    =COUNTIFS(E1:E134,...) en I6:I9, =COUNTIFS(F10:F176,">0")*9 en I15),
    pour qu'elles comptent aussi les lignes ajoutees par _assurer_ligne —
    Sheets n'agrandit pas une plage quand des lignes sont ajoutees apres sa
    derniere ligne. Les totaux d'un bloc situe au-dessus de la formule
    (=SUM(I6:I9) en H11) ne sont pas touches. Rattrape aussi les plages
    restees trop courtes lors d'un ajout precedent."""
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{titre_onglet}'",
        valueRenderOption="FORMULA").execute()
    maj = []
    for i, row in enumerate(res.get("values", [])):
        for j, v in enumerate(row):
            if not (isinstance(v, str) and v.startswith("=")):
                continue
            nouvelle = _PLAGE_DONNEES.sub(
                lambda m: m.group(1) + str(ligne)
                if i + 1 < int(m.group(2)) < ligne else m.group(0), v)
            if nouvelle != v:
                maj.append({"range": f"'{titre_onglet}'!{_colonne_a1(j)}{i + 1}",
                            "values": [[nouvelle]]})
    if not maj:
        return
    sheets_svc.spreadsheets().values().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": maj}).execute()
    print(f"    Onglet '{titre_onglet}' : plages de {len(maj)} formule(s) etendues "
          f"jusqu'a la ligne {ligne} ({', '.join(d['range'].split('!')[1] for d in maj)}).")


def _inscrire_commande(sheets_svc, spreadsheet_id, cible, nom, prenom, numero_commande=None,
                       montant=None, km=None):
    """Renseigne (N° cde, Date, Nom, Prénom, Montant, Distance) sur la premiere
    ligne libre de l'onglet du mois de `cible` (colonne C = nom, sert de
    reference pour trouver la ligne libre). `montant` (montant de la commande,
    extrait du PDF) et `km` (distance magasin -> client, recuperee sur
    Shopopop) sont laisses vides si absents/introuvables, a completer a la
    main. La colonne Frais n'est jamais ecrite ici : c'est une formule du
    classeur. L'onglet du mois est cree s'il n'existe pas encore (cf.
    _creer_onglet_mois). Retourne le numero de la ligne ecrite."""
    mois = MOIS_FR[cible.month - 1]
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, mois)
    if not onglet:
        onglet = _creer_onglet_mois(sheets_svc, spreadsheet_id, cible)
    ligne = _premiere_ligne_libre(sheets_svc, spreadsheet_id, onglet, "C")
    _assurer_ligne(sheets_svc, spreadsheet_id, onglet, ligne)
    sheets_svc.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id, range=f"'{onglet}'!A{ligne}:F{ligne}",
        valueInputOption="USER_ENTERED",
        body={"values": [[numero_commande or "", cible.strftime("%d/%m"), nom, prenom,
                           montant if montant is not None else "",
                           km if km is not None else ""]]},
    ).execute()
    print(f"    LIVRAISON DRIVE 2026 / {onglet} L{ligne} : {numero_commande or ''} | "
          f"{cible.strftime('%d/%m')}"
          + (f" | {montant} €" if montant is not None else "")
          + (f" | {km} km" if km is not None else " | km non trouve"))
    _etendre_plages(sheets_svc, spreadsheet_id, onglet, ligne)
    return ligne


def _inscrire_en_attente(sheets_svc, spreadsheet_id, cible, nom, prenom, numero_commande=None,
                         montant=None, km=None):
    """Ajoute une ligne (Nom, Prénom, Jour, N° commande, Montant, km) dans EN
    ATTENTE. Le n° de commande sert d'identifiant fiable pour l'annulation, le
    nom seul ne suffisant pas quand deux commandes partagent le même nom et
    jour. `montant` et `km` sont recuperes des le traitement de la commande
    (meme si la livraison n'est renseignee que plus tard dans l'onglet du
    mois), pour ne pas avoir a interroger Shopopop une seconde fois lors de la
    promotion."""
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, ONGLET_EN_ATTENTE)
    if not onglet:
        onglet = _creer_onglet_en_attente(sheets_svc, spreadsheet_id)
    ligne = _premiere_ligne_libre(sheets_svc, spreadsheet_id, onglet, "A")
    _assurer_ligne(sheets_svc, spreadsheet_id, onglet, ligne)
    sheets_svc.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id, range=f"'{onglet}'!A{ligne}:F{ligne}",
        valueInputOption="USER_ENTERED",
        body={"values": [[nom, prenom, cible.strftime("%d/%m"), numero_commande or "",
                           montant if montant is not None else "",
                           km if km is not None else ""]]},
    ).execute()
    print(f"    LIVRAISON DRIVE 2026 / {ONGLET_EN_ATTENTE} L{ligne} : "
          f"{cible.strftime('%d/%m')} | {numero_commande or ''}"
          + (f" | {montant} €" if montant is not None else "")
          + (f" | {km} km" if km is not None else " | km non trouve"))


def _sheet_id(sheets_svc, spreadsheet_id, titre_onglet):
    res = sheets_svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets.properties(sheetId,title)").execute()
    for s in res.get("sheets", []):
        if s["properties"]["title"] == titre_onglet:
            return s["properties"]["sheetId"]
    return None


def marquer_livree(sheets_svc, spreadsheet_id, aujourdhui, ligne):
    """Met en vert le FOND (backgroundColor _VERT_LIVREE, comme le nom/prenom
    des livraisons deja confirmees en debut de fichier) des cellules Nom et
    Prenom (colonnes C:D) de la ligne `ligne` de l'onglet du mois de
    `aujourdhui`, pour signaler qu'une livraison a ete confirmee cote
    Shopopop (workflow "Verif LAD"). Retourne True si applique, False si
    l'onglet est introuvable."""
    mois = MOIS_FR[aujourdhui.month - 1]
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, mois)
    if not onglet:
        print(f"    ERREUR : onglet '{mois}' introuvable dans LIVRAISON DRIVE 2026.")
        return False
    sheet_id = _sheet_id(sheets_svc, spreadsheet_id, onglet)
    if sheet_id is None:
        return False
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": ligne - 1, "endRowIndex": ligne,
                    "startColumnIndex": 2, "endColumnIndex": 4,
                },
                "cell": {"userEnteredFormat": {"backgroundColor": _VERT_LIVREE}},
                "fields": "userEnteredFormat.backgroundColor",
            },
        }]}).execute()
    return True


def _supprimer_ligne(sheets_svc, spreadsheet_id, titre_onglet, ligne):
    """Supprime la ligne `ligne` (les lignes suivantes remontent d'un cran)."""
    sheet_id = _sheet_id(sheets_svc, spreadsheet_id, titre_onglet)
    if sheet_id is None:
        return False
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "deleteDimension": {
                "range": {
                    "sheetId": sheet_id, "dimension": "ROWS",
                    "startIndex": ligne - 1, "endIndex": ligne,
                },
            },
        }]}).execute()
    return True


def _chercher_et_supprimer(sheets_svc, spreadsheet_id, titre_onglet,
                            idx_nom, idx_date, nb_colonnes, tokens_cible, jour_str,
                            idx_prenom=None, idx_numero=None, numero_cible=None):
    """Cherche, dans les nb_colonnes premieres colonnes de `titre_onglet`, une
    ligne dont le nom (colonne idx_nom, complete de idx_prenom si fourni)
    correspond a `tokens_cible` (ensemble de mots, cf. _tokens_personne —
    insensible a la frontiere nom/prenom et a un trait d'union absent d'un
    cote) et la colonne idx_date = jour_str (JJ/MM) ; si trouvee, supprime la
    ligne. Si `idx_numero` et `numero_cible` sont fournis, une ligne portant
    un AUTRE n° de commande n'est jamais supprimee : c'est une autre commande
    du meme client le meme jour (typiquement la commande de remplacement,
    deja inscrite, d'une commande modifiee).
    Retourne True si une ligne a ete trouvee et supprimee."""
    derniere_colonne = chr(ord('A') + nb_colonnes - 1)
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{titre_onglet}'!A2:{derniere_colonne}{1 + _MAX_LIGNES}").execute()
    lignes = res.get("values", [])
    for i, row in enumerate(lignes):
        if idx_numero is not None and numero_cible:
            numero_val = row[idx_numero].strip() if idx_numero < len(row) and row[idx_numero] else ""
            if numero_val.isdigit() and numero_val != numero_cible:
                continue
        nom_val = row[idx_nom].strip() if idx_nom < len(row) and row[idx_nom] else ""
        prenom_val = (row[idx_prenom].strip()
                      if idx_prenom is not None and idx_prenom < len(row) and row[idx_prenom] else "")
        date_val = row[idx_date].strip() if idx_date < len(row) and row[idx_date] else ""
        if not nom_val or not date_val:
            continue
        if _tokens_personne(nom_val, prenom_val) != tokens_cible or date_val != jour_str:
            continue
        ligne = 2 + i
        if not _supprimer_ligne(sheets_svc, spreadsheet_id, titre_onglet, ligne):
            return False
        print(f"    LIVRAISON DRIVE 2026 / {titre_onglet} L{ligne} : "
              f"commande annulee -> ligne supprimee.")
        return True
    return False


def _chercher_et_supprimer_numero(sheets_svc, spreadsheet_id, titre_onglet,
                                   idx_numero, nb_colonnes, numero_cible):
    """Cherche, dans les nb_colonnes premieres colonnes de `titre_onglet`, une
    ligne dont la colonne idx_numero = numero_cible (n° de commande) ; si
    trouvee, supprime la ligne. Le n° de commande identifie sans ambiguite la
    ligne, contrairement au nom+jour qui peut correspondre a plusieurs
    commandes du meme client le meme jour.
    Retourne True si une ligne a ete trouvee et supprimee."""
    derniere_colonne = chr(ord('A') + nb_colonnes - 1)
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{titre_onglet}'!A2:{derniere_colonne}{1 + _MAX_LIGNES}").execute()
    lignes = res.get("values", [])
    for i, row in enumerate(lignes):
        numero_val = row[idx_numero].strip() if idx_numero < len(row) and row[idx_numero] else ""
        if not numero_val or numero_val != numero_cible:
            continue
        ligne = 2 + i
        if not _supprimer_ligne(sheets_svc, spreadsheet_id, titre_onglet, ligne):
            return False
        print(f"    LIVRAISON DRIVE 2026 / {titre_onglet} L{ligne} : "
              f"commande {numero_cible} annulee -> ligne supprimee.")
        return True
    return False


def annuler_commande_livraison(sheets_svc, spreadsheet_id, nom, prenom, date_cde_str, numero_commande=None):
    """A appeler pour une commande en LIVRAISON annulee ou remplacee par une
    nouvelle commande, afin que l'ancienne ligne ne reste pas (ou ne soit pas
    dupliquee) dans LIVRAISON DRIVE 2026.
    Localise la ligne correspondante dans LIVRAISON DRIVE 2026 — d'abord
    l'onglet du mois de la commande, puis EN ATTENTE si absente du mois — et
    la supprime.
    Dans chaque onglet, le matching se fait en priorite sur `numero_commande`
    (identifiant fiable, contrairement au nom+jour qui peut correspondre a
    plusieurs commandes du meme client le meme jour), avec repli sur
    nom+jour si le numero est absent ou introuvable — repli qui epargne
    toute ligne portant un autre numero.
    Retourne True si une ligne a ete trouvee et supprimee, False sinon (rien
    a supprimer, ou Sheets/donnees indisponibles) — permet a l'appelant de
    savoir si la commande etait bien une LIVRAISON, notamment pour la
    reinscrire sous un nouveau numero en cas de remplacement."""
    if not sheets_svc or not spreadsheet_id:
        print("    Sheets/LIVRAISON DRIVE 2026 indisponible, annulation livraison ignoree.")
        return False
    if not (nom or prenom) or not date_cde_str:
        print("    Nom/prenom/date introuvables, annulation livraison Drive ignoree.")
        return False
    try:
        date_cde = datetime.strptime(date_cde_str, "%d/%m/%Y").date()
    except ValueError:
        print(f"    Date de commande illisible ({date_cde_str}), annulation livraison Drive ignoree.")
        return False

    tokens_cible = _tokens_personne(nom, prenom)
    jour_str = date_cde.strftime("%d/%m")

    numero_str = str(numero_commande).strip() if numero_commande else ""
    try:
        mois = MOIS_FR[date_cde.month - 1]
        onglet_mois = _trouver_onglet(sheets_svc, spreadsheet_id, mois)
        if onglet_mois and numero_str and _chercher_et_supprimer_numero(
                sheets_svc, spreadsheet_id, onglet_mois,
                idx_numero=0, nb_colonnes=5, numero_cible=numero_str):
            return True
        if onglet_mois and _chercher_et_supprimer(
                sheets_svc, spreadsheet_id, onglet_mois,
                idx_nom=2, idx_prenom=3, idx_date=1, nb_colonnes=5,
                tokens_cible=tokens_cible, jour_str=jour_str,
                idx_numero=0, numero_cible=numero_str):
            return True

        onglet_attente = _trouver_onglet(sheets_svc, spreadsheet_id, ONGLET_EN_ATTENTE)
        if onglet_attente:
            if numero_str and _chercher_et_supprimer_numero(
                    sheets_svc, spreadsheet_id, onglet_attente,
                    idx_numero=3, nb_colonnes=5, numero_cible=numero_str):
                return True
            if _chercher_et_supprimer(
                    sheets_svc, spreadsheet_id, onglet_attente,
                    idx_nom=0, idx_prenom=1, idx_date=2, nb_colonnes=5,
                    tokens_cible=tokens_cible, jour_str=jour_str,
                    idx_numero=3, numero_cible=numero_str):
                return True

        print(f"    Aucune ligne LIVRAISON DRIVE 2026 trouvee pour la commande {numero_commande} "
              f"({date_cde_str}), rien a supprimer.")
        return False
    except Exception as e:
        print(f"    Annulation LIVRAISON DRIVE 2026 echouee (commande {numero_commande}) : {e}")
        return False


def traiter_commande_livraison(sheets_svc, spreadsheet_id, nom, prenom, date_cde_str,
                                numero_commande=None, montant=None, maintenant=None,
                                shopopop_token=None, shopopop_drive_id=None):
    """A appeler pour chaque commande en LIVRAISON (detectee via ',Livraison,'
    sur la 2e ligne de bon_prepa.txt). `date_cde_str` est au format
    JJ/MM/AAAA (extrait du PDF par extraire_client_creneau_pdf). `numero_commande`
    est reporte dans la colonne N° cde/N° commande (onglet du mois ou EN
    ATTENTE selon le cas), pour identifier la ligne sans ambiguite en cas
    d'annulation. `montant` (montant de la commande, extrait du PDF par
    auto_prepa.py) est reporte dans la colonne Montant, laissee vide si absent.
    `shopopop_token`/
    `shopopop_drive_id` (obtenus via connecter_shopopop) servent a recuperer
    la distance (colonne km), y compris quand la commande part en EN ATTENTE
    (la livraison est deja visible sur Shopopop des la commande, meme si sa
    date est trop lointaine pour etre renseignee tout de suite dans l'onglet
    du mois).
    Retourne True si la commande a ete inscrite mais sans km : a l'appelant
    d'ouvrir alors le compte a rebours du signalement (noter_km_en_attente).
    Un km absent n'est PAS signale par email a ce stade — une commande tout
    juste passee n'est souvent pas encore synchronisee cote Shopopop, et son
    km est recupere tout seul par les retentatives des minutes qui suivent."""
    if not sheets_svc or not spreadsheet_id:
        print("    Sheets/LIVRAISON DRIVE 2026 indisponible, commande ignoree.")
        return False
    if not (nom or prenom) or not date_cde_str:
        print("    Nom/prenom/date introuvables dans le PDF, livraison Drive ignoree.")
        return False
    try:
        date_cde = datetime.strptime(date_cde_str, "%d/%m/%Y").date()
    except ValueError:
        print(f"    Date de commande illisible ({date_cde_str}), livraison Drive ignoree.")
        return False

    maintenant = maintenant or datetime.now(_TZ)
    aujourdhui = maintenant.date()
    nom_complet = f"{nom} {prenom}".strip().upper()

    try:
        km = None
        if shopopop_token:
            km = shopopop.distance_km(shopopop_token, shopopop_drive_id, date_cde, nom_complet)
            if km is None:
                print(f"    km Shopopop introuvable pour la commande {numero_commande}, nouvelle tentative dans "
                      f"{_DELAI_RETRY_KM_SECONDES}s (commande tres recente, pas encore synchronisee ?)...")
                time.sleep(_DELAI_RETRY_KM_SECONDES)
                km = shopopop.distance_km(shopopop_token, shopopop_drive_id, date_cde, nom_complet)
                if km is None:
                    print(f"    km Shopopop toujours introuvable pour la commande {numero_commande} apres nouvelle "
                          f"tentative (sera retente lors des prochaines executions, et signale "
                          f"par email s'il manque encore dans {_DELAI_SIGNALEMENT_KM_MINUTES} min).")
        else:
            print(f"    Pas de token Shopopop, km non recherche pour la commande {numero_commande}.")
        nom_maj, prenom_maj = nom.strip().upper(), prenom.strip().upper()
        if date_cde == aujourdhui or (
                date_cde == _lendemain_ouvre(aujourdhui) and maintenant.hour >= HEURE_PROMOTION):
            _inscrire_commande(sheets_svc, spreadsheet_id, date_cde, nom_maj, prenom_maj,
                                numero_commande, montant, km)
        else:
            _inscrire_en_attente(sheets_svc, spreadsheet_id, date_cde, nom_maj, prenom_maj,
                                  numero_commande, montant, km)
        return km is None
    except Exception as e:
        print(f"    Ecriture LIVRAISON DRIVE 2026 echouee (commande {numero_commande}) : {e}")
        return False


def _lignes_livraison(sheets_svc, spreadsheet_id, maintenant):
    """Lignes LIVRAISON susceptibles de porter une commande recente : onglets
    du mois courant, du mois du lendemain ouvre et du mois d'il y a
    _RETENTION_KM_EN_ATTENTE_JOURS jours (au cas ou la date de livraison soit
    a cheval sur un changement de mois), plus l'onglet EN ATTENTE — dont les
    colonnes sont dans un autre ordre (Nom, Prenom, Jour, N° commande, km).
    Retourne [(onglet, ligne, nom, prenom, date_cible, numero, km), ...], km
    etant la cellule telle quelle (chaine vide si la distance manque)."""
    aujourdhui = maintenant.date()
    lignes = []

    mois_cibles = {
        MOIS_FR[aujourdhui.month - 1],
        MOIS_FR[_lendemain_ouvre(aujourdhui).month - 1],
        MOIS_FR[(aujourdhui - timedelta(days=_RETENTION_KM_EN_ATTENTE_JOURS)).month - 1],
    }
    for mois in mois_cibles:
        onglet = _trouver_onglet(sheets_svc, spreadsheet_id, mois)
        if not onglet:
            continue
        res = sheets_svc.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range=f"'{onglet}'!A2:F{1 + _MAX_LIGNES}").execute()
        for i, row in enumerate(res.get("values", [])):
            numero = row[0].strip() if len(row) > 0 and row[0] else ""
            date_val = row[1].strip() if len(row) > 1 and row[1] else ""
            nom = row[2].strip() if len(row) > 2 and row[2] else ""
            prenom = row[3].strip() if len(row) > 3 and row[3] else ""
            km_val = row[5].strip() if len(row) > 5 and row[5] else ""
            if not date_val or not nom:
                continue
            cible = _parser_jour(date_val, aujourdhui)
            if cible is None:
                continue
            lignes.append((onglet, 2 + i, nom, prenom, cible, numero, km_val))

    onglet_attente = _trouver_onglet(sheets_svc, spreadsheet_id, ONGLET_EN_ATTENTE)
    if onglet_attente:
        res = sheets_svc.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range=f"'{onglet_attente}'!A2:F{1 + _MAX_LIGNES}").execute()
        for i, row in enumerate(res.get("values", [])):
            nom = row[0].strip() if len(row) > 0 and row[0] else ""
            prenom = row[1].strip() if len(row) > 1 and row[1] else ""
            jour = row[2].strip() if len(row) > 2 and row[2] else ""
            numero = row[3].strip() if len(row) > 3 and row[3] else ""
            km_val = row[5].strip() if len(row) > 5 and row[5] else ""
            if not nom or not jour:
                continue
            cible = _parser_jour(jour, aujourdhui)
            if cible is None:
                continue
            lignes.append((onglet_attente, 2 + i, nom, prenom, cible, numero, km_val))

    return lignes


def lister_km_manquants(sheets_svc, spreadsheet_id, maintenant=None):
    """Repere, sans appeler Shopopop, les lignes LIVRAISON dont la colonne km
    est encore vide (onglets parcourus : cf. _lignes_livraison). Retourne
    [(onglet, ligne, nom, prenom, date_cible, numero), ...], toutes dates
    confondues : c'est a l'appelant de garder celles qui l'interessent
    (livraison a venir ou du jour pour une retentative, livraison passee pour
    un signalement). Le resultat peut etre passe tel quel a
    km_manquants_en_attente / retenter_km_manquants / signaler_km_manquants
    (parametre `manquants`), pour ne relire le classeur qu'une fois par
    execution."""
    maintenant = maintenant or datetime.now(_TZ)
    return [ligne[:6]
            for ligne in _lignes_livraison(sheets_svc, spreadsheet_id, maintenant)
            if not ligne[6]]


def _km_a_retenter(manquants, maintenant=None):
    """Parmi `manquants` (cf. lister_km_manquants), les lignes dont la
    livraison est encore a venir (ou est celle du jour) : les seules pour
    lesquelles une nouvelle interrogation de Shopopop a un sens, l'API
    back-office ne repondant que sur les livraisons "Programmees" (une fois la
    livraison faite, la commande en sort et sa distance n'est plus
    recuperable — cf. shopopop.distance_km)."""
    aujourdhui = (maintenant or datetime.now(_TZ)).date()
    return [m for m in manquants if m[4] >= aujourdhui]


def km_manquants_en_attente(sheets_svc, spreadsheet_id, maintenant=None, manquants=None):
    """True s'il existe au moins une ligne LIVRAISON avec un km encore vide a
    retenter (cf. _km_a_retenter). Ne fait que lire le classeur (aucun
    appel Shopopop) : sert a decider, dans auto_prepa.py, s'il vaut la peine
    de se connecter a Shopopop meme quand aucune nouvelle commande LIVRAISON
    n'a ete rencontree lors du run en cours."""
    if manquants is None:
        manquants = lister_km_manquants(sheets_svc, spreadsheet_id, maintenant)
    return bool(_km_a_retenter(manquants, maintenant))


def retenter_km_manquants(sheets_svc, spreadsheet_id, shopopop_token, shopopop_drive_id,
                          maintenant=None, manquants=None, rattrapees=None):
    """Reparcourt les lignes LIVRAISON dont le km est reste vide (voir
    _km_a_retenter) et retente leur recuperation aupres de Shopopop —
    la livraison a pu ne pas etre encore synchronisee cote Shopopop lors du
    ou des essais precedents (recherche initiale + retentative dans
    traiter_commande_livraison). Appelee a chaque execution du workflow
    (auto_prepa.py), elle complete ainsi progressivement les km manques d'une
    execution a l'autre, jusqu'au jour de la livraison inclus. Met a jour la
    cellule km (colonne E) des que trouve.

    Retourne `manquants` prive des lignes rattrapees, a passer tel quel a
    signaler_km_manquants : sans cela, une distance recuperee a l'instant
    serait quand meme signalee comme manquante. `rattrapees`, si un dict est
    fourni, recoit {numero: (onglet, ligne, nom, prenom, km)} pour chaque
    distance recuperee a l'instant : signaler_km_manquants s'en sert pour
    lever les alertes correspondantes sans relire le classeur, et pour ne pas
    confondre ces rattrapages avec un km saisi a la main."""
    if manquants is None:
        manquants = lister_km_manquants(sheets_svc, spreadsheet_id, maintenant)
    a_retenter = _km_a_retenter(manquants, maintenant)
    if not shopopop_token or not a_retenter:
        return manquants

    print(f"    {len(a_retenter)} livraison(s) en attente de km, nouvelle tentative...")
    lignes_rattrapees = set()
    for onglet, ligne, nom, prenom, cible, numero in a_retenter:
        nom_complet = f"{nom} {prenom}".strip()
        km = shopopop.distance_km(shopopop_token, shopopop_drive_id, cible, nom_complet)
        if km is None:
            continue
        sheets_svc.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id, range=f"'{onglet}'!F{ligne}",
            valueInputOption="USER_ENTERED", body={"values": [[km]]}).execute()
        print(f"    LIVRAISON DRIVE 2026 / {onglet} L{ligne} : km recupere en retentative "
              f"-> {km} km.")
        lignes_rattrapees.add((onglet, ligne))
        if rattrapees is not None and numero:
            rattrapees[str(numero)] = (onglet, ligne, nom, prenom, km)
    return [m for m in manquants if (m[0], m[1]) not in lignes_rattrapees]


def _fond_cellule_km(sheets_svc, spreadsheet_id, titre_onglet, ligne, couleur):
    """Applique `couleur` au fond de la cellule km (colonne F) de `ligne`, ou
    le remet au fond par defaut du classeur quand `couleur` vaut None."""
    sheet_id = _sheet_id(sheets_svc, spreadsheet_id, titre_onglet)
    if sheet_id is None:
        return False
    sheets_svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": ligne - 1, "endRowIndex": ligne,
                    "startColumnIndex": 5, "endColumnIndex": 6,
                },
                "cell": {"userEnteredFormat":
                         {"backgroundColor": couleur} if couleur else {}},
                "fields": "userEnteredFormat.backgroundColor",
            },
        }]}).execute()
    return True


def _marquer_km_a_completer(sheets_svc, spreadsheet_id, titre_onglet, ligne):
    """Met la cellule km (colonne E) de `ligne` en orange
    (_ORANGE_KM_A_COMPLETER) : signale visuellement la distance a saisir a la
    main dans le classeur, en meme temps que l'email."""
    return _fond_cellule_km(sheets_svc, spreadsheet_id, titre_onglet, ligne,
                            _ORANGE_KM_A_COMPLETER)


def _effacer_marquage_km(sheets_svc, spreadsheet_id, titre_onglet, ligne):
    """Retire l'orange de la cellule km : la distance est finalement arrivee,
    il n'y a plus rien a saisir a la main (cf. _lever_signalement_km). Sans
    cela le classeur garderait une cellule surlignee alors que l'email
    demandait justement d'effacer ce surlignage une fois le km renseigne."""
    return _fond_cellule_km(sheets_svc, spreadsheet_id, titre_onglet, ligne, None)


def _id_fichier_km_en_attente(drive_svc):
    res = drive_svc.files().list(
        q=f"name='{FICHIER_KM_EN_ATTENTE}' and '{cs.DRIVE_CONFIG_FOLDER_ID}' in parents "
          f"and trashed=false",
        fields="files(id)").execute()
    files = res.get("files", [])
    return files[0]["id"] if files else None


def charger_km_en_attente(drive_svc):
    """Contenu du fichier d'attente (cf. FICHIER_KM_EN_ATTENTE) sous la forme
    {numero_commande: {"depuis": iso8601, "signale": bool}}, ou {} s'il
    n'existe pas encore."""
    import io
    import json
    from googleapiclient.http import MediaIoBaseDownload
    try:
        fid = _id_fichier_km_en_attente(drive_svc)
        if not fid:
            return {}
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=fid))
        done = False
        while not done:
            _, done = dl.next_chunk()
        etat = json.loads(buf.getvalue().decode())
        return etat if isinstance(etat, dict) else {}
    except Exception as e:
        print(f"    Lecture de {FICHIER_KM_EN_ATTENTE} echouee : {e}")
        return {}


def _enregistrer_km_en_attente(drive_svc, etat):
    """Ecrit le fichier d'attente, ou le supprime quand `etat` est vide — son
    absence est ce qui arrete les reveils du workflow (cf.
    km_en_attente_actif)."""
    import io
    import json
    from googleapiclient.http import MediaIoBaseUpload
    try:
        fid = _id_fichier_km_en_attente(drive_svc)
        if not etat:
            if fid:
                drive_svc.files().delete(fileId=fid).execute()
            return True
        media = MediaIoBaseUpload(
            io.BytesIO(json.dumps(etat, ensure_ascii=False, indent=2).encode()),
            mimetype="application/json", resumable=False)
        if fid:
            drive_svc.files().update(fileId=fid, media_body=media).execute()
        else:
            drive_svc.files().create(
                body={"name": FICHIER_KM_EN_ATTENTE,
                      "parents": [cs.DRIVE_CONFIG_FOLDER_ID]},
                media_body=media, fields="id").execute()
        return True
    except Exception as e:
        print(f"    Ecriture de {FICHIER_KM_EN_ATTENTE} echouee : {e}")
        return False


def km_en_attente_actif(etat):
    """True s'il reste une commande sans km pas encore signalee, donc a
    retenter rapidement : c'est ce que teste le workflow "aut_prep" pour
    relancer auto_prepa.py meme sans nouvel email a traiter."""
    return any(not info.get("signale") for info in etat.values())


def noter_km_en_attente(drive_svc, numero, maintenant=None):
    """Demarre le compte a rebours pour une commande qui vient d'etre inscrite
    sans km : sans cette trace, ni le delai avant signalement ni le reveil du
    workflow ne seraient possibles. Sans effet si la commande y figure deja
    (l'attente court depuis sa premiere detection, pas depuis la derniere
    tentative)."""
    if not numero or not cs.DRIVE_CONFIG_FOLDER_ID:
        return False
    etat = charger_km_en_attente(drive_svc)
    if str(numero) in etat:
        return False
    etat[str(numero)] = {
        "depuis": (maintenant or datetime.now(_TZ)).isoformat(timespec="seconds"),
        "signale": False,
    }
    print(f"    Commande {numero} inscrite sans km : signalement par email dans "
          f"{_DELAI_SIGNALEMENT_KM_MINUTES} min si Shopopop ne le fournit pas d'ici la.")
    return _enregistrer_km_en_attente(drive_svc, etat)


def _minutes_ecoulees(depuis_iso, maintenant):
    """Minutes entre l'horodatage ISO `depuis_iso` et `maintenant`, ou None si
    l'horodatage est illisible."""
    try:
        depuis = datetime.fromisoformat(depuis_iso)
    except (TypeError, ValueError):
        return None
    if depuis.tzinfo is None:
        depuis = depuis.replace(tzinfo=_TZ)
    return (maintenant - depuis).total_seconds() / 60


def _lever_signalement_km(sheets_svc, spreadsheet_id, numero, cellule, envoyer_levee,
                          recupere_par_shopopop):
    """Clot une alerte "km non renseigne" : la distance figure desormais dans
    le classeur. La cellule retrouve son fond normal — le surlignage orange
    n'a plus lieu d'etre, que le km ait ete saisi a la main (l'email demandait
    justement d'effacer le surlignage) ou recupere tout seul.

    Dans ce dernier cas seulement (`recupere_par_shopopop`), un second email
    previent que la saisie manuelle demandee est sans objet : sans lui, la
    demande resterait sans suite visible. Inutile en revanche d'annoncer une
    distance a qui vient de la saisir.

    `cellule` est (onglet, ligne, nom, prenom, km) pour la commande, ou None
    si sa ligne a disparu du classeur : la commande a alors ete annulee, il
    n'y a ni cellule a nettoyer ni alerte a lever."""
    if cellule is None or cellule[4] in (None, ""):
        return False
    onglet, no_ligne, nom, prenom, km = cellule
    _effacer_marquage_km(sheets_svc, spreadsheet_id, onglet, no_ligne)
    print(f"    LIVRAISON DRIVE 2026 / {onglet} L{no_ligne} : km desormais renseigne "
          f"({km}) pour la commande {numero}, surlignage retire.")
    if recupere_par_shopopop and envoyer_levee:
        envoyer_levee(numero, nom, prenom, km)
    return True


def signaler_km_manquants(sheets_svc, drive_svc, spreadsheet_id, envoyer_email,
                          maintenant=None, manquants=None, envoyer_levee=None,
                          rattrapees=None):
    """Envoie l'email "km non renseigne" pour les commandes inscrites sans km
    depuis plus de _DELAI_SIGNALEMENT_KM_MINUTES, et entretient le fichier
    d'attente (cf. FICHIER_KM_EN_ATTENTE).

    Le signalement n'est volontairement pas fait des le premier echec : une
    commande tout juste passee n'est souvent pas encore synchronisee cote
    Shopopop, et son km est alors recupere tout seul par les retentatives des
    minutes suivantes. Passe ce delai en revanche, la distance ne viendra
    probablement plus et il faut la saisir a la main le jour meme, d'ou
    l'email et la cellule km passee en orange.

    Une commande quitte le fichier d'attente des que son km est renseigne (ou
    que sa ligne disparait du classeur, commande annulee), et au plus tard
    apres _RETENTION_KM_EN_ATTENTE_JOURS jours.

    `envoyer_email(numero, nom, prenom, date_str)` doit retourner True si
    l'email est bien parti : la commande n'est marquee comme signalee que dans
    ce cas, sinon elle le sera au run suivant. `envoyer_levee(numero, nom,
    prenom, km)`, facultatif, previent a l'inverse qu'une commande deja
    signalee a finalement recupere son km sur Shopopop — `rattrapees` (cf.
    retenter_km_manquants) dit lesquelles, et ou (voir
    _lever_signalement_km). Retourne le nombre de commandes signalees."""
    maintenant = maintenant or datetime.now(_TZ)
    etat = charger_km_en_attente(drive_svc)
    if not etat:
        return 0
    if manquants is None:
        manquants = lister_km_manquants(sheets_svc, spreadsheet_id, maintenant)
    sans_km = {str(m[5]): m for m in manquants if m[5]}

    # Commandes deja signalees dont la ligne n'est plus sans km : leur
    # distance est arrivee entre-temps (ou la commande a ete annulee), leur
    # alerte est donc a clore. Celles que la retentative vient de rattraper
    # sont deja localisees ; le classeur n'est relu que pour les autres, dont
    # le km a ete saisi a la main entre deux executions.
    rattrapees = rattrapees or {}
    a_lever = [numero for numero, info in etat.items()
               if info.get("signale") and str(numero) not in sans_km]
    cellules = {}
    if any(str(numero) not in rattrapees for numero in a_lever):
        cellules = {str(l[5]): (l[0], l[1], l[2], l[3], l[6])
                    for l in _lignes_livraison(sheets_svc, spreadsheet_id, maintenant) if l[5]}

    signalees = 0
    nouvel_etat = {}
    for numero, info in etat.items():
        ligne_sans_km = sans_km.get(str(numero))
        if ligne_sans_km is None:
            # km recupere entre-temps (ou commande annulee) : plus rien a suivre.
            if info.get("signale"):
                _lever_signalement_km(
                    sheets_svc, spreadsheet_id, numero,
                    rattrapees.get(str(numero)) or cellules.get(str(numero)),
                    envoyer_levee, str(numero) in rattrapees)
            continue
        attente = _minutes_ecoulees(info.get("depuis"), maintenant)
        if attente is None or attente > _RETENTION_KM_EN_ATTENTE_JOURS * 24 * 60:
            continue
        if not info.get("signale") and attente >= _DELAI_SIGNALEMENT_KM_MINUTES:
            onglet, ligne, nom, prenom, cible, _num = ligne_sans_km
            print(f"    LIVRAISON DRIVE 2026 / {onglet} L{ligne} : km toujours absent "
                  f"{int(attente)} min apres l'inscription de la commande {numero}, "
                  f"signalement par email.")
            if envoyer_email(numero, nom, prenom, cible.strftime("%d/%m/%Y")):
                _marquer_km_a_completer(sheets_svc, spreadsheet_id, onglet, ligne)
                info = dict(info, signale=True)
                signalees += 1
        nouvel_etat[numero] = info

    if nouvel_etat != etat:
        _enregistrer_km_en_attente(drive_svc, nouvel_etat)
    return signalees


def lire_commandes_jour(sheets_svc, spreadsheet_id, aujourdhui):
    """Retourne [(ligne, nom_complet, km), ...] des commandes en LIVRAISON
    inscrites pour `aujourdhui` dans l'onglet du mois de `aujourdhui` de
    LIVRAISON DRIVE 2026 (colonne B = Date au format JJ/MM, colonne C = Nom,
    colonne D = Prénom, colonne F = km ; nom_complet = "Nom Prénom", pour la
    recherche cote Shopopop). `ligne` (numero de ligne dans l'onglet) sert a
    cibler la cellule a colorer via marquer_livree(). Utilisé par le
    workflow "Vérif LAD" pour vérifier chaque soir que ces commandes ont
    bien été livrées côté Shopopop."""
    mois = MOIS_FR[aujourdhui.month - 1]
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, mois)
    if not onglet:
        print(f"    Onglet '{mois}' introuvable dans LIVRAISON DRIVE 2026.")
        return []
    jour_str = aujourdhui.strftime("%d/%m")
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{onglet}'!A2:F{1 + _MAX_LIGNES}").execute()
    commandes = []
    for i, row in enumerate(res.get("values", [])):
        date_val = row[1].strip() if len(row) > 1 and row[1] else ""
        nom = row[2].strip() if len(row) > 2 and row[2] else ""
        prenom = row[3].strip() if len(row) > 3 and row[3] else ""
        km = row[5].strip() if len(row) > 5 and row[5] else ""
        if date_val == jour_str and nom:
            commandes.append((2 + i, f"{nom} {prenom}".strip(), km))
    return commandes


def _parser_jour(jour_str, aujourdhui):
    """Parse 'JJ/MM' en date, en choisissant l'annee la plus proche de
    aujourdhui (gere le cas d'une commande de fin decembre encore en
    attente en janvier)."""
    try:
        jj, mm = (int(p) for p in jour_str.split('/'))
    except ValueError:
        return None
    meilleure = None
    for annee in (aujourdhui.year - 1, aujourdhui.year, aujourdhui.year + 1):
        try:
            d = date(annee, mm, jj)
        except ValueError:
            continue
        if meilleure is None or abs((d - aujourdhui).days) < abs((meilleure - aujourdhui).days):
            meilleure = d
    return meilleure


def promotion_en_attente_necessaire(sheets_svc, spreadsheet_id, maintenant=None):
    """True s'il existe au moins une ligne dans EN ATTENTE dont la date cible
    est le lendemain ouvre (par rapport a `maintenant`), c'est-a-dire une
    ligne que traiter_en_attente() devrait promouvoir dans l'onglet du mois.
    Ne fait qu'une lecture (aucune ecriture) : appelee a chaque execution
    d'auto_prepa.py une fois 15h passees pour declencher traiter_en_attente()
    si besoin — c'est le seul declencheur de cette promotion (plus de
    workflow dedie, cf. docstring du module)."""
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, ONGLET_EN_ATTENTE)
    if not onglet:
        return False

    maintenant = maintenant or datetime.now(_TZ)
    aujourdhui = maintenant.date()
    lendemain = _lendemain_ouvre(aujourdhui)

    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{onglet}'!C2:C{1 + _MAX_LIGNES}").execute()
    for row in res.get("values", []):
        jour = row[0].strip() if row and row[0] else ""
        if jour and _parser_jour(jour, aujourdhui) == lendemain:
            return True
    return False


def traiter_en_attente(sheets_svc, spreadsheet_id, maintenant=None):
    """Renseigne dans l'onglet du mois les commandes de EN ATTENTE prevues
    pour le lendemain ouvre (par rapport a `maintenant` ; le lendemain, sauf
    le samedi ou c'est le lundi, le dimanche etant ferme), et les retire de
    EN ATTENTE. Appelee par auto_prepa.py une fois 15h passees, quand
    promotion_en_attente_necessaire() detecte qu'il y a quelque chose a
    promouvoir. Le montant et le km, deja recuperes au moment ou la commande a
    ete mise en EN ATTENTE (colonnes E et F), sont simplement reportes tels
    quels — pas de nouvel appel Shopopop ici."""
    onglet = _trouver_onglet(sheets_svc, spreadsheet_id, ONGLET_EN_ATTENTE)
    if not onglet:
        print(f"  Onglet '{ONGLET_EN_ATTENTE}' introuvable, rien a traiter.")
        return

    maintenant = maintenant or datetime.now(_TZ)
    aujourdhui = maintenant.date()
    lendemain = _lendemain_ouvre(aujourdhui)

    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{onglet}'!A2:F{1 + _MAX_LIGNES}").execute()
    lignes = res.get("values", [])

    a_traiter, a_garder = [], []
    for row in lignes:
        nom = row[0].strip() if len(row) > 0 and row[0] else ""
        prenom = row[1].strip() if len(row) > 1 and row[1] else ""
        jour = row[2].strip() if len(row) > 2 and row[2] else ""
        numero_commande = row[3].strip() if len(row) > 3 and row[3] else ""
        montant = row[4].strip() if len(row) > 4 and row[4] else ""
        km = row[5].strip() if len(row) > 5 and row[5] else ""
        if not nom and not jour:
            continue
        cible = _parser_jour(jour, aujourdhui) if jour else None
        if cible == lendemain:
            a_traiter.append((cible, nom, prenom, numero_commande, montant, km))
        else:
            a_garder.append((nom, prenom, jour, numero_commande, montant, km))

    print(f"  EN ATTENTE : {len(a_traiter)} commande(s) pour le {lendemain.strftime('%d/%m')}, "
          f"{len(a_garder)} conservee(s).")

    # Une commande qui n'a pas pu etre inscrite reste dans EN ATTENTE (sinon
    # l'effacement ci-dessous la perdrait) : elle sera retentee au prochain
    # passage, le garde-fou d'auto_prepa.py la voyant toujours a promouvoir.
    for cible, nom, prenom, numero_commande, montant, km in a_traiter:
        if not _inscrire_commande(sheets_svc, spreadsheet_id, cible, nom, prenom,
                                   numero_commande or None, montant or None, km or None):
            a_garder.append((nom, prenom, cible.strftime("%d/%m"), numero_commande, montant, km))

    sheets_svc.spreadsheets().values().clear(
        spreadsheetId=spreadsheet_id, range=f"'{onglet}'!A2:F{1 + _MAX_LIGNES}", body={}).execute()
    if a_garder:
        sheets_svc.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id, range=f"'{onglet}'!A2",
            valueInputOption="USER_ENTERED",
            body={"values": [list(r) for r in a_garder]}).execute()
