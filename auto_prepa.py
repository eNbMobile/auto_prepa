#!/usr/bin/env python3

import os
import sys
import json
import re
import shutil
import subprocess
import contextlib
import traceback
import io
import base64
import csv
import tempfile
import time
import fcntl
import hashlib
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
_TZ = ZoneInfo("Europe/Paris")

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload

import adresses_inconnues
import arbitrage_fruits_legumes
import confidentiel
import livraison_drive
import moteur_ombre
import prepa_drive_degrade
import verif_avoirs

_BASE = os.path.dirname(os.path.abspath(__file__))
WORK_DIR  = os.environ.get("WORK_DIR",  os.path.join(_BASE, "v 4.0.0"))
CACHE_DIR = os.environ.get("CACHE_DIR", os.path.join(_BASE, "pdf_cache"))
BDC_DIR   = os.environ.get("BDC_DIR",   os.path.join(_BASE, "BDC"))
DEBUG_RAW_DIR = os.environ.get("DEBUG_RAW_DIR")  # si defini, dump diagnostic de la sortie brute de prepa_drive_degrade
TOKEN_FILE = os.path.expanduser("~/.auto_prepa_token.json")
CREDS_FILE = os.path.expanduser("~/.auto_prepa_credentials.json")
LOG_CONTROLE_FILENAME = "controle_articles.log"


SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.modify",
]

GMAIL_CONF_FROM      = ""
GMAIL_CONF_SUBJECT   = ""
GMAIL_LABEL_CONF     = ""
GMAIL_MODIF_SUBJECTS = []
GMAIL_LABEL_NOM      = ""

DRIVE_CONFIG_FOLDER_ID = os.environ.get("DRIVE_CONFIG_FOLDER_ID", "")

DRIVE_BONS_FOLDER_ID = ""
# Copie des bon_prepa_NUMERO.txt pour consultation sur PC (facultatif, cle
# "drive_pc_bons_folder_id" absente de config.json tant que non configure).
DRIVE_PC_BONS_FOLDER_ID = ""
DRIVE_BDC_FOLDER_ID  = ""
EMAIL_ANTICIPATION   = ""
EMAIL_ANTICIPATION_2 = ""
LIVRAISON_SPREADSHEET_ID = ""
AVOIR_SPREADSHEET_ID = ""

# Heure (Paris) de reception de l'email de confirmation de chaque commande
# telechargee pendant ce run, {numero: datetime} (cf. telecharger_bons_email) :
# sert a l'alerte "commande arrivee pendant l'envoi de l'anticipation du matin".
RECEPTION_EMAIL_COMMANDE = {}

CONFIG_FILES = [
    "chemin_prepa_mono.csv",
    "chemin_prepa_ramasse.csv",
    "gencod_adresses.csv",
    "gencod_nomenclatures.csv",
]

def get_credentials():
    token_json = os.environ.get("GOOGLE_TOKEN_JSON", "").strip()
    if token_json:
        try:
            json.loads(token_json)
        except json.JSONDecodeError as e:
            print(f"ERREUR : GOOGLE_TOKEN_JSON n'est pas un JSON valide ({e})")
            raise
        with open(TOKEN_FILE, "w") as f:
            f.write(token_json)

    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDS_FILE):
                print(f"Fichier credentials manquant : {CREDS_FILE}")
                print("Voir README_SETUP.txt pour la procedure.")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return creds


def _get_or_create_gmail_label(gmail_svc, nom):
    try:
        labels = gmail_svc.users().labels().list(userId='me').execute().get('labels', [])
        for label in labels:
            if label['name'] == nom:
                return label['id']
        new_label = gmail_svc.users().labels().create(
            userId='me',
            body={'name': nom, 'labelListVisibility': 'labelShow',
                  'messageListVisibility': 'show'},
        ).execute()
        return new_label['id']
    except Exception as e:
        print(f"    Label Gmail '{nom}' : {e}")
        return None


def _iter_parts(payload):
    """Parcourt recursivement les parties MIME d'un message Gmail."""
    if 'parts' in payload:
        for part in payload['parts']:
            yield from _iter_parts(part)
    else:
        yield payload


def _marquer_email(gmail_svc, msg_id, label_id):
    """Ajoute un label et retire UNREAD/INBOX."""
    try:
        body = {'removeLabelIds': ['UNREAD', 'INBOX']}
        if label_id:
            body['addLabelIds'] = [label_id]
        gmail_svc.users().messages().modify(userId='me', id=msg_id, body=body).execute()
    except Exception as e:
        print(f"    Marquage email echoue : {e}")

def telecharger_bons_email(gmail_svc, cache_dir, a_marquer=None):
    """
    Lit les emails de confirmation (no-reply@systeme-u.fr),
    telecharge bon_encaissement.pdf => BonDeCommande_XXX.pdf dans cache_dir.
    Retourne {filename: (dossier_jj_mm, dossier_mm_aaaa)} pour les nouveaux PDFs telecharges.

    Aucun filtrage des commandes deja preparees ici : un email non libellise
    est toujours a traiter. Un bon n'est depose a la main que lorsque l'email
    de confirmation n'est jamais arrive — il n'arrive donc pas davantage
    ensuite — et une commande reprise volontairement (email replace en boite
    de reception apres une mise a jour des gencod) ne duplique plus ses lignes
    de suivi, traiter_commande_pdf les nettoyant avant de les reecrire.

    a_marquer (liste) : les emails ne sont pas libellises ici, leurs ids y
    sont ajoutes (libellisation faite hors du chemin du bon, cf. _main).
    """
    q = f'from:{GMAIL_CONF_FROM} subject:"{GMAIL_CONF_SUBJECT}" -label:{GMAIL_LABEL_CONF}'

    try:
        res = gmail_svc.users().messages().list(userId='me', q=q, maxResults=50).execute()
        messages = res.get('messages', [])
    except Exception as e:
        print(f"  Gmail inaccessible pour les confirmations ({e})")
        return {}

    if not messages:
        return {}

    print(f"  {len(messages)} email(s) de confirmation a traiter.")
    label_id = (_get_or_create_gmail_label(gmail_svc, GMAIL_LABEL_CONF)
                if a_marquer is None else None)
    nouveaux = {}  # {filename: (dossier_jj_mm, dossier_mm_aaaa)}

    for m in messages:
        try:
            msg = gmail_svc.users().messages().get(
                userId='me', id=m['id'], format='full'
            ).execute()

            headers = {h['name']: h['value']
                       for h in msg['payload'].get('headers', [])}
            subject = headers.get('Subject', '')

            match_num = re.search(r'N°\s*cde\s*[:\s]+(\d+)', subject)
            if not match_num:
                print(f"    Sujet non reconnu : {subject[:80]}")
                continue
            numero = match_num.group(1)
            filename = f"BonDeCommande_{numero}.pdf"

            match_date = re.search(r'(\d{2}/\d{2}/\d{4})', subject)
            dossier_jj_mm = ""
            dossier_mm_aaaa = ""
            if match_date:
                dossier_jj_mm   = match_date.group(1)[:5].replace('/', '_')   # DD_MM
                dossier_mm_aaaa = match_date.group(1)[3:].replace('/', '_')   # MM_AAAA

            attachment_id = None
            for part in _iter_parts(msg['payload']):
                if part.get('filename', '').lower() == 'bon_encaissement.pdf':
                    attachment_id = part['body'].get('attachmentId')
                    break

            if not attachment_id:
                print(f"    Aucun bon_encaissement.pdf dans l'email pour cde {numero}")
                continue

            cache_path = os.path.join(cache_dir, filename)
            if not os.path.exists(cache_path):
                att = gmail_svc.users().messages().attachments().get(
                    userId='me', messageId=m['id'], id=attachment_id
                ).execute()
                pdf_bytes = base64.urlsafe_b64decode(att['data'] + '==')
                with open(cache_path, 'wb') as f:
                    f.write(pdf_bytes)
                print(f"    => {filename} OK")

            nouveaux[filename] = (dossier_jj_mm, dossier_mm_aaaa)
            if msg.get('internalDate'):
                RECEPTION_EMAIL_COMMANDE[numero] = datetime.fromtimestamp(
                    int(msg['internalDate']) / 1000, tz=_TZ)
            if a_marquer is None:
                _marquer_email(gmail_svc, m['id'], label_id)
            else:
                a_marquer.append(m['id'])

        except Exception as e:
            print(f"    Erreur traitement email : {e}")

    return nouveaux

# ---------------------------------------------------------------------------
# Bons de commande deposes manuellement sur Drive
# ---------------------------------------------------------------------------
# Il arrive, tres rarement, qu'aucun email de confirmation ne soit recu pour
# une commande : sans email, telecharger_bons_email ne la voit jamais et elle
# n'est donc jamais preparee. Filet de secours : deposer a la main le bon
# d'encaissement PDF dans le dossier Drive GITHUB/BDC/Traitement manuel (ou
# GITHUB/MobUDrive_Bons/Traitement manuel). Chaque run le recupere et le
# traite exactement comme une piece jointe d'email : numero de commande et
# date de livraison sont alors lus dans le PDF lui-meme, a defaut de sujet
# d'email. Une fois la commande traitee, le depot est mis a la corbeille pour
# ne pas etre repris au run suivant (le PDF reste archive par
# archiver_pdf_drive dans BDC/MM_AAAA/JJ_MM).
DOSSIER_TRAITEMENT_MANUEL = "Traitement manuel"

# Entete du bon d'encaissement : "Commande : 54868421 - H9 ... LIVRAISON ..."
_RE_NUMERO_PDF = re.compile(r'Commande\s*:\s*(\d{6,})')
_RE_NUMERO_NOM = re.compile(r'BonDeCommande[_\- ]*(\d{6,})', re.IGNORECASE)


def _dossier_traitement_manuel(drive_svc):
    """Retourne l'ID du sous-dossier de depot manuel, cherche dans le dossier
    Drive BDC puis dans le dossier des bons. Comparaison insensible a la casse
    ('Traitement manuel' / 'traitement manuel'). None s'il n'existe pas."""
    for parent_id in (DRIVE_BDC_FOLDER_ID, DRIVE_BONS_FOLDER_ID):
        if not parent_id:
            continue
        try:
            res = drive_svc.files().list(
                q=(f"'{parent_id}' in parents "
                   f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
                fields="files(id,name)",
            ).execute()
        except Exception as e:
            print(f"  Dossier '{DOSSIER_TRAITEMENT_MANUEL}' inaccessible : {e}")
            continue
        for f in res.get("files", []):
            if f.get("name", "").strip().casefold() == DOSSIER_TRAITEMENT_MANUEL.casefold():
                return f["id"]
    return None


def _numero_bon_depose(nom_fichier, texte_pdf):
    """Numero de commande d'un bon depose manuellement : lu dans le nom du
    fichier (BonDeCommande_NUMERO.pdf), sinon dans l'entete du PDF
    ("Commande : 54868421 - ..."), sinon dans tout nombre assez long du nom
    (le fichier peut avoir ete renomme a la main)."""
    m = _RE_NUMERO_NOM.search(nom_fichier)
    if m:
        return m.group(1)
    m = _RE_NUMERO_PDF.search(texte_pdf)
    if m:
        return m.group(1)
    m = re.search(r'(\d{6,})', nom_fichier)
    return m.group(1) if m else ""


def _commande_deja_traitee(drive_svc, numero, ignorer_parents=()):
    """Vrai si la commande a deja ete preparee : elle est alors regeneree
    (bon redepose a la main, ou email de confirmation remis a traiter) et
    traiter_commande_pdf nettoie ses lignes de suivi avant de les reecrire et
    remplace son bloc dans l'anticipation du jour, pour qu'elle ne ressorte
    pas en double dans l'anticipation et la livraison.

    Critere : son BonDeCommande_NUMERO.pdf est archive sur Drive ailleurs que
    dans `ignorer_parents` (le dossier de depot manuel) ET porte la propriete
    Drive BON_GENERE_PROP, posee par archiver_pdf_drive quand le bon de
    preparation a bien ete genere. Un PDF archive sans elle (generation
    echouee) n'est pas tenu pour traite : la commande doit au contraire etre
    retentee au run suivant."""
    if not drive_svc or not numero:
        return False
    nom = f"BonDeCommande_{numero}.pdf"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and trashed=false",
            fields="files(id,parents,appProperties)",
        ).execute()
    except Exception as e:
        print(f"    Recherche de {nom} sur Drive echouee : {e}")
        return False
    for f in res.get("files", []):
        parents = f.get("parents") or []
        if any(p in ignorer_parents for p in parents):
            continue
        if (f.get("appProperties") or {}).get(BON_GENERE_PROP) == "1":
            return True
    return False


def _archiver_depot_manuel(drive_svc, file_id, nom_fichier, motif):
    """Met a la corbeille un bon depose manuellement (restaurable depuis Drive,
    et de toute facon archive dans BDC/MM_AAAA/JJ_MM), pour qu'il ne soit pas
    repris a chaque run."""
    try:
        drive_svc.files().update(fileId=file_id, body={"trashed": True}).execute()
        print(f"    {nom_fichier} : depot manuel mis a la corbeille ({motif}).")
    except Exception as e:
        print(f"    Mise a la corbeille du depot manuel {nom_fichier} echouee : {e}")


def telecharger_bons_traitement_manuel(drive_svc, cache_dir):
    """Recupere les bons de commande deposes a la main dans le dossier Drive de
    traitement manuel et les prepare comme ceux recus par email.

    Retourne ({filename: (dossier_jj_mm, dossier_mm_aaaa)}, {filename: file_id})
    ou file_id est l'identifiant Drive du depot, a mettre a la corbeille via
    _archiver_depot_manuel une fois la commande effectivement traitee."""
    dossier_id = _dossier_traitement_manuel(drive_svc)
    if not dossier_id:
        return {}, {}

    try:
        res = drive_svc.files().list(
            q=(f"'{dossier_id}' in parents and mimeType='application/pdf' "
               f"and trashed=false"),
            fields="files(id,name)",
        ).execute()
        fichiers = res.get("files", [])
    except Exception as e:
        print(f"  Dossier '{DOSSIER_TRAITEMENT_MANUEL}' illisible ({e})")
        return {}, {}

    if not fichiers:
        return {}, {}

    print(f"  {len(fichiers)} bon(s) a traiter dans '{DOSSIER_TRAITEMENT_MANUEL}'.")
    nouveaux = {}   # {filename: (dossier_jj_mm, dossier_mm_aaaa)}
    depots = {}     # {filename: file_id du depot Drive}

    for f in fichiers:
        nom_depot = f.get("name", "")
        tmp_path = os.path.join(cache_dir, f"depot_manuel_{f['id']}.pdf")
        try:
            download_pdf(drive_svc, f["id"], tmp_path)
            texte = subprocess.run(["pdftotext", "-layout", tmp_path, "-"],
                                   capture_output=True, text=True).stdout
            if not texte.strip():
                print(f"    {nom_depot} : PDF vide ou illisible, ignore.")
                continue

            numero = _numero_bon_depose(nom_depot, texte)
            if not numero:
                print(f"    {nom_depot} : numero de commande introuvable "
                      f"(ni dans le nom du fichier, ni dans le PDF), ignore.")
                continue

            # Une commande deja preparee qu'on redepose est regeneree (bon de
            # prepa refait apres une mise a jour de config) : traiter_commande_pdf
            # nettoie alors ses suivis et remplace son anticipation.
            if _commande_deja_traitee(drive_svc, numero, ignorer_parents=(dossier_id,)):
                print(f"    {nom_depot} : commande {numero} deja traitee, regeneree.")

            _, _, _, date_cde, _ = extraire_client_creneau_pdf(texte)
            if not date_cde:
                print(f"    {nom_depot} : date de retrait/livraison introuvable "
                      f"dans le PDF, ignore.")
                continue

            filename = f"BonDeCommande_{numero}.pdf"
            os.replace(tmp_path, os.path.join(cache_dir, filename))
            nouveaux[filename] = (date_cde[:5].replace('/', '_'),    # JJ_MM
                                  date_cde[3:].replace('/', '_'))    # MM_AAAA
            depots[filename] = f["id"]
            print(f"    => {filename} OK (depot manuel, livraison {date_cde})")

        except Exception as e:
            print(f"    Erreur traitement du depot manuel {nom_depot} : {e}")
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    return nouveaux, depots


def _telecharger_bdc_archive_drive(drive_svc, numero):
    """Telecharge le BonDeCommande_NUMERO.pdf archive dans Drive BDC (avant sa
    suppression par _supprimer_bdc_drive), pour en extraire nom/prenom/date.
    Retourne le chemin local ou None si introuvable."""
    nom = f"BonDeCommande_{numero}.pdf"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return None
        dest = os.path.join(tempfile.gettempdir(), nom)
        download_pdf(drive_svc, files[0]["id"], dest)
        return dest
    except Exception as e:
        print(f"    Telechargement archive BDC {nom} echoue : {e}")
        return None


def _livraison_passee(date_cde, aujourdhui=None):
    """True si `date_cde` (JJ/MM/AAAA) est anterieure a aujourd'hui."""
    try:
        jour = datetime.strptime(date_cde or "", "%d/%m/%Y").date()
    except ValueError:
        return False
    return jour < (aujourdhui or datetime.now(_TZ).date())


def _traiter_annulation_livraison(drive_svc, sheets_svc, numero):
    """Si la commande annulee ou remplacee etait une LIVRAISON, supprime sa
    ligne dans LIVRAISON DRIVE 2026. Nom/prenom/date sont extraits de
    l'archive BDC Drive, seule source encore disponible a ce stade (le mail
    d'annulation/remplacement ne contient que le numero de commande).
    Retourne (nom, prenom, date_cde) si une ligne a effectivement ete
    supprimee (la commande etait bien une LIVRAISON), None sinon (commande
    non-LIVRAISON, ou archive introuvable/illisible)."""
    pdf_path = _telecharger_bdc_archive_drive(drive_svc, numero)
    if not pdf_path:
        return None
    try:
        pt = subprocess.run(["pdftotext", "-layout", pdf_path, "-"],
                            capture_output=True, text=True)
        if not pt.stdout.strip():
            print(f"    ECHEC pdftotext sur l'archive BDC {numero}, annulation livraison ignoree.")
            return None
        civilite, nom, prenom, date_cde, creneau = extraire_client_creneau_pdf(pt.stdout)
        if _livraison_passee(date_cde):
            # Une livraison passee a eu lieu : sa ligne doit rester (facture
            # du mois). Le 03/10/2026, la cliente de la cde 55256662 (livree
            # le 22/09) a utilise "modifier ma commande" pour en passer une
            # nouvelle (55792220) : sa ligne de septembre avait ete supprimee.
            print(f"    Cde {numero} livree le {date_cde} (date passee) : "
                  f"ligne LIVRAISON DRIVE 2026 conservee.")
            return None
        if livraison_drive.annuler_commande_livraison(
                sheets_svc, LIVRAISON_SPREADSHEET_ID, nom, prenom, date_cde, numero_commande=numero):
            return nom, prenom, date_cde
        return None
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)


def _traiter_commande_potentiellement_anticipee(drive_svc, gmail_svc, numero, numero_remplacement=None):
    """Si la commande annulee (numero, remplacee par numero_remplacement le cas
    echeant) a pu etre anticipee, la retire de l'anticipation de sa VRAIE date
    de livraison (extraite du sujet de son email de confirmation original via
    _infos_email_original — et non de la date du jour ou l'annulation est
    traitee, qui peut differer de plusieurs jours quand la commande a ete
    passee a l'avance ; c'etait le bug de la version precedente, laissant des
    commandes annulees/remplacees en double dans l'anticipation d'un jour
    different de celui ou l'annulation etait traitee) : renvoie par email son
    bon d'anticipation individuel s'il existe encore sur Drive, alerte si elle
    etait deja marquee comme anticipee ce jour-la, et retire retroactivement
    son anticipation du brouillon du jour si elle y a deja ete integree
    (marqueur Drive + dispatch async, cf. declencher_retrait_anticipation) —
    pour qu'une commande annulee ne soit plus jamais preparee ni visible dans
    l'anticipation, meme quand l'assemblage a eu lieu avant l'annulation.
    L'inscription au registre des annulations (enregistrer_commande_annulee)
    est faite en premier et sans condition : c'est la seule protection qui ne
    depend pas de la date de livraison, et donc la seule qui couvre le cas ou
    l'annulation arrive avant meme que la commande n'ait ete traitee.
    Sans date de livraison exploitable (email de confirmation introuvable —
    typiquement pas encore traite — et aucun bon d'anticipation deja archive),
    le nettoyage du brouillon du jour est impossible faute de savoir quel
    dossier viser : le registre prend alors le relais, cote assemblage."""
    enregistrer_commande_annulee(drive_svc, numero)

    _, dossier_jj_mm, dossier_mm_aaaa = _infos_email_original(gmail_svc, numero)
    if not dossier_jj_mm or not dossier_mm_aaaa:
        dossier_jj_mm, dossier_mm_aaaa = _dossier_jour_anticipation_du_numero(drive_svc, numero)
    if not dossier_jj_mm or not dossier_mm_aaaa:
        print(f"    Date de livraison de {numero} inconnue : nettoyage du brouillon "
              f"d'anticipation reporte (registre des annulations pris en compte "
              f"a l'assemblage).")
        return

    contenu_antici = _telecharger_anticipation_drive(drive_svc, numero)
    commandes_envoyees = _telecharger_commandes_anticipation_envoyee(
        drive_svc, dossier_mm_aaaa, dossier_jj_mm)
    if contenu_antici and numero in commandes_envoyees:
        _envoyer_email_anticipation(gmail_svc, numero, contenu_antici)
    elif contenu_antici:
        print(f"    Anticipation du {dossier_jj_mm} pas encore envoyee : le bon "
              f"d'anticipation de la cde {numero} n'est pas renvoye par mail "
              f"(rien n'a ete sorti en rayon).")

    _alerter_si_commande_anticipee_annulee(
        drive_svc, gmail_svc, numero, dossier_jj_mm, dossier_mm_aaaa, numero_remplacement,
        contenu_ancien=contenu_antici, commandes_envoyees=commandes_envoyees)

    _marquer_retrait_anticipation_drive(drive_svc, numero, dossier_mm_aaaa, dossier_jj_mm)
    declencher_retrait_anticipation(numero, dossier_jj_mm, dossier_mm_aaaa)


def _etape_annexe_annulation(numero, etape, *args):
    """Execute une etape annexe du traitement d'une commande annulee/remplacee
    (anticipation, livraison) sans laisser son echec bloquer la suite : le
    retrait des bons de MobUDrive_Bons et le depot de annuler_NUMERO.txt, qui
    font disparaitre la commande de l'app, doivent toujours avoir lieu. Sans
    ce garde-fou, une exception dans l'anticipation (28/09/2026, cde 55527498
    remplacee par 55548605) interrompait tout le traitement du mail, qui
    replantait a chaque run : les deux commandes restaient sur l'app.
    Retourne le resultat de l'etape, None si elle a echoue."""
    try:
        return etape(*args)
    except Exception as e:
        print(f"    Erreur {etape.__name__} (cde {numero}) : {e} "
              f"- suite du traitement de l'annulation.")
        return None


def annuler_commande(drive_svc, gmail_svc, sheets_svc, numero):
    """Traitement complet d'une commande annulee (sans remplacement) : retrait
    de l'anticipation et de LIVRAISON DRIVE, des bons de MobUDrive_Bons, des
    archives, et depot de annuler_NUMERO.txt pour l'app. Appele a
    la reception du mail d'annulation, et par annuler_commande.py quand ce
    mail n'est jamais arrive (cde 56623475, 24/10/2026)."""
    _etape_annexe_annulation(
        numero, _traiter_commande_potentiellement_anticipee,
        drive_svc, gmail_svc, numero)
    _etape_annexe_annulation(
        numero, _traiter_annulation_livraison, drive_svc, sheets_svc, numero)
    _supprimer_bons_drive(drive_svc, numero)
    _supprimer_anticipation_archive_drive(drive_svc, numero)
    _supprimer_bdc_drive(drive_svc, numero)
    _uploader_annulation_drive(drive_svc, numero)


def _lister_modifications(gmail_svc):
    """Mails de modification/annulation pas encore traites ([] si Gmail est
    inaccessible)."""
    try:
        messages = []
        for subj in GMAIL_MODIF_SUBJECTS:
            q = f'subject:"{subj}" -label:{GMAIL_LABEL_NOM}'
            res = gmail_svc.users().messages().list(
                userId='me', q=q, maxResults=50).execute()
            messages += res.get('messages', [])
        return messages
    except Exception as e:
        print(f"  Gmail inaccessible ({e}) - modifications/annulations ignorees.")
        return []


def traiter_modifications_clients(drive_svc, gmail_svc, sheets_svc,
                                   shopopop_token=None, shopopop_drive_id=None, shopopop_connecte=False,
                                   messages=None):
    """Lit les mails de modification de commande, supprime les anciens bons, archive les mails.
    Retourne (shopopop_token, shopopop_drive_id, shopopop_connecte) tels que
    recus : aucune connexion Shopopop n'est plus ouverte ici (la commande de
    remplacement est inscrite par le traitement de son propre email).

    messages : liste deja lue par _lister_modifications (en parallele des
    confirmations) ; None = la lire ici."""
    if messages is None:
        messages = _lister_modifications(gmail_svc)
    if not messages:
        return shopopop_token, shopopop_drive_id, shopopop_connecte
    label_id = _get_or_create_gmail_label(gmail_svc, GMAIL_LABEL_NOM)

    print(f"  {len(messages)} mail(s) de modification/annulation a traiter.")
    for m in messages:
        try:
            msg = gmail_svc.users().messages().get(
                userId='me', id=m['id'],
                format='metadata', metadataHeaders=['Subject'],
            ).execute()
            subject = next(
                (h['value'] for h in msg['payload']['headers'] if h['name'] == 'Subject'), '')

            match_modif = re.search(r'N°\s*cde:(\d+).*?N°\s*cde:(\d+)', subject)
            match_annul = re.search(r'N°\s*:\s*(\d+)', subject)

            if match_modif:
                num_ancien, num_nouveau = match_modif.group(1), match_modif.group(2)
                print(f"  Modification : cde {num_ancien} => remplacee par {num_nouveau}")
                _etape_annexe_annulation(
                    num_ancien, _traiter_commande_potentiellement_anticipee,
                    drive_svc, gmail_svc, num_ancien, num_nouveau)
                # La ligne LIVRAISON de l'ancienne commande est seulement
                # retiree : la nouvelle est inscrite par le traitement de son
                # propre email de confirmation, avec SA date de livraison. La
                # reinscrire ici, sous la date de l'ancienne commande, la
                # dupliquait (55440584 deux fois le 26/09/2026) et, quand le
                # client avait change de jour, l'inscrivait au mauvais jour
                # (55792220 notee au 22/09 au lieu du 03/10/2026).
                _etape_annexe_annulation(
                    num_ancien, _traiter_annulation_livraison, drive_svc, sheets_svc, num_ancien)
                _supprimer_bons_drive(drive_svc, num_ancien)
                _supprimer_anticipation_archive_drive(drive_svc, num_ancien)
                _supprimer_bdc_drive(drive_svc, num_ancien)
                _uploader_annulation_drive(drive_svc, num_ancien)
            elif match_annul:
                num_annule = match_annul.group(1)
                print(f"  Annulation : cde {num_annule} supprimee")
                annuler_commande(drive_svc, gmail_svc, sheets_svc, num_annule)
            else:
                print(f"    Sujet non reconnu : {subject[:80]}")
                continue

            modify_body = {'removeLabelIds': ['UNREAD', 'INBOX']}
            if label_id:
                modify_body['addLabelIds'] = [label_id]
            gmail_svc.users().messages().modify(
                userId='me', id=m['id'], body=modify_body).execute()
        except Exception as e:
            print(f"    Erreur traitement mail : {e}")

    return shopopop_token, shopopop_drive_id, shopopop_connecte

def download_pdf(drive_svc, file_id, dest_path):
    req = drive_svc.files().get_media(
        fileId=file_id,
        supportsAllDrives=True,
    )
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = dl.next_chunk()
    with open(dest_path, "wb") as f:
        f.write(buf.getvalue())


def notifier_appli_prepa(numero):
    """Push immediat vers l'appli de preparation (worker Cloudflare « notif »,
    Firebase) des que bon_prepa_NUMERO.txt est sur Drive : elle le recupere
    sans attendre sa synchronisation periodique, qui reste le filet de secours.
    Facultatif (PUSH_RELAY_URL + PUSH_RELAY_SECRET) ; un echec ne bloque rien."""
    url = (os.environ.get("PUSH_RELAY_URL") or os.environ.get("PUSH_DELAY_URL") or "").strip()
    secret = (os.environ.get("PUSH_RELAY_SECRET") or os.environ.get("PUSH_DELAY_SECRET") or "").strip()
    if not url or not secret:
        return
    if "://" not in url:
        url = "https://" + url
    if urllib.parse.urlsplit(url).path in ("", "/"):
        url = url.rstrip("/") + "/notify"
    req = urllib.request.Request(
        url, data=json.dumps({"numero": str(numero)}).encode(), method="POST",
        headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json",
                 "User-Agent": "enbmobile-auto-prepa"})
    try:
        with urllib.request.urlopen(req, timeout=5) as rep:
            print(f"    Appli de prepa notifiee (HTTP {rep.status})")
    except urllib.error.HTTPError as e:
        print(f"    Notification appli de prepa refusee (HTTP {e.code})")
    except Exception as e:
        print(f"    Notification appli de prepa impossible ({type(e).__name__})")


def upload_bon(drive_svc, local_path, folder_id=None):
    """Depose un fichier dans folder_id (DRIVE_BONS_FOLDER_ID par defaut),
    ecrase s'il existe deja."""
    folder_id = folder_id or DRIVE_BONS_FOLDER_ID
    if not folder_id:
        return False
    filename = os.path.basename(local_path)

    if _CREDS is not None:
        return _upload_bon_parallele(drive_svc, local_path, folder_id, filename)

    # Pas de lecture prealable du dossier (≈ 0,5 s sur le chemin du bon) : un
    # dossier inaccessible fait echouer la creation ci-dessous, signalee.
    try:
        res = drive_svc.files().list(
            q=f"name='{filename}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existing = res.get("files", [])
    except Exception:
        existing = []

    mimetype = "application/pdf" if filename.lower().endswith(".pdf") else "text/plain"
    media = MediaFileUpload(local_path, mimetype=mimetype, resumable=False)
    try:
        if existing:
            drive_svc.files().update(
                fileId=existing[0]["id"],
                media_body=media,
            ).execute()
        else:
            drive_svc.files().create(
                body={"name": filename, "parents": [folder_id]},
                media_body=media,
                fields="id",
            ).execute()
        print(f"    {filename} => Drive OK")
        return True
    except Exception as e:
        statut = getattr(getattr(e, "resp", None), "status", None)
        print(f"    {filename} => Drive ECHEC ({type(e).__name__}"
              f"{f' HTTP {statut}' if statut else ''})")
        return False


def _upload_bon_parallele(drive_svc, local_path, folder_id, filename):
    """upload_bon en une requete Drive au lieu de deux enchainees (≈ 0,8 s de
    moins avant la notification de l'appli) : le fichier est cree pendant que
    l'on cherche, dans un autre thread, un fichier du meme nom deja present
    (commande regeneree, rare). Les anciens sont mis a la corbeille avant de
    rendre la main, donc avant la notification : l'appli ne trouve que le
    nouveau."""
    def chercher():
        svc = _service_parallele("drive", "v3", drive_svc)
        res = svc.files().list(
            q=f"name='{filename}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        return [f["id"] for f in res.get("files", [])]

    mimetype = "application/pdf" if filename.lower().endswith(".pdf") else "text/plain"
    with ThreadPoolExecutor(max_workers=1) as pool:
        recherche = pool.submit(chercher)
        try:
            nouveau = drive_svc.files().create(
                body={"name": filename, "parents": [folder_id]},
                media_body=MediaFileUpload(local_path, mimetype=mimetype, resumable=False),
                fields="id",
            ).execute()["id"]
        except Exception as e:
            statut = getattr(getattr(e, "resp", None), "status", None)
            print(f"    {filename} => Drive ECHEC ({type(e).__name__}"
                  f"{f' HTTP {statut}' if statut else ''})")
            return False
        try:
            anciens = [i for i in recherche.result() if i != nouveau]
        except Exception as e:  # noqa: BLE001
            print(f"    {filename} : recherche d'un ancien depot impossible ({type(e).__name__})")
            anciens = []
    for ancien in anciens:
        try:
            drive_svc.files().update(fileId=ancien, body={"trashed": True}).execute()
        except Exception as e:  # noqa: BLE001
            print(f"    {filename} : ancien depot non retire ({type(e).__name__})")
    print(f"    {filename} => Drive OK" + (" (ancien depot remplace)" if anciens else ""))
    return True


# Fichiers sans lesquels aucun bon ne peut etre genere : s'il en manque un, les
# commandes ne sont meme pas recuperees (emails laisses tels quels), pour etre
# reprises au run suivant au lieu d'etre perdues.
# Moteur de generation des bons : binaire C (defaut) ou son portage Python
# prepa_drive_degrade.py (variable de depot MOTEUR_PREPA=python), qui n'a
# pas besoin du binaire.
MOTEUR_PREPA = os.environ.get("MOTEUR_PREPA", "").strip().lower() or "c"
CONFIG_REQUISE = (["gencod_adresses.csv", "gencod_nomenclatures.csv"]
                  + ([] if MOTEUR_PREPA == "python" else ["prepa_drive_degrade"]))
CONFIG_TENTATIVES = 3


def _md5_fichier(chemin):
    h = hashlib.md5()
    with open(chemin, "rb") as fh:
        for bloc in iter(lambda: fh.read(1 << 20), b""):
            h.update(bloc)
    return h.hexdigest()


# Liste du dossier de config lue une seule fois par run (meme service Drive) :
# config.json, gmail_filters.json et la config d'adressage s'en servent tous.
_EMPREINTES_MEMO = (None, None)


def _empreintes_config_drive(drive_svc, noms, memo=True):
    """{nom: md5Checksum} des fichiers de config sur Drive, en une requete
    (partagee par tout le run ; memo=False : lecture fraiche, sans toucher au
    memo du run, pour un thread)."""
    global _EMPREINTES_MEMO
    if not memo:
        res = drive_svc.files().list(
            q=f"'{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
            fields="files(name,md5Checksum)", pageSize=200,
        ).execute()
        return {f["name"]: f["md5Checksum"] for f in res.get("files", [])
                if f.get("md5Checksum") and f["name"] in noms}
    if _EMPREINTES_MEMO[0] is not drive_svc:
        try:
            res = drive_svc.files().list(
                q=f"'{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
                fields="files(name,md5Checksum)", pageSize=200,
            ).execute()
            _EMPREINTES_MEMO = (drive_svc, {f["name"]: f.get("md5Checksum")
                                            for f in res.get("files", [])
                                            if f.get("md5Checksum")})
        except Exception as e:
            print(f"  Empreintes de la config Drive indisponibles ({e}) : tout est retelecharge.")
            return {}
    return {n: m for n, m in _EMPREINTES_MEMO[1].items() if n in noms}


def _signaler_cache_config_maj():
    sortie = os.environ.get("GITHUB_OUTPUT")
    if sortie:
        with open(sortie, "a") as fh:
            fh.write("config_maj=true\n")


def _lire_config_drive(drive_svc, nom):
    """Contenu (octets) d'un fichier du dossier de config Drive ; None s'il
    est introuvable. Avec CONFIG_CACHE_DIR, la copie en cache est reprise
    telle quelle si son empreinte md5 est celle du fichier sur Drive (une
    seule requete Drive pour toute la config, cf. _empreintes_config_drive) ;
    toute modification faite sur Drive est donc reprise au run suivant."""
    cache = os.environ.get("CONFIG_CACHE_DIR", "").strip()
    copie = os.path.join(cache, nom) if cache else ""
    if copie:
        os.makedirs(cache, exist_ok=True)
        md5 = _empreintes_config_drive(drive_svc, [nom]).get(nom)
        if md5 and os.path.exists(copie) and _md5_fichier(copie) == md5:
            with open(copie, "rb") as fh:
                return fh.read()
    res = drive_svc.files().list(
        q=f"name='{nom}' and '{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
        fields="files(id)",
    ).execute()
    files = res.get("files", [])
    if not files:
        return None
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=files[0]["id"]))
    done = False
    while not done:
        _, done = dl.next_chunk()
    contenu = buf.getvalue()
    if copie and contenu:
        with open(copie, "wb") as fh:
            fh.write(contenu)
        _signaler_cache_config_maj()
    return contenu


def telecharger_config_drive(drive_svc, attente=2):
    """Telecharge les CSV de config et le binaire depuis Drive vers WORK_DIR.

    Une erreur Drive (500 passager, coupure reseau) est retentee jusqu'a
    CONFIG_TENTATIVES fois, avec une attente croissante entre deux essais.

    Avec CONFIG_CACHE_DIR (workflow aut_prep, cache GitHub entre les runs) :
    un fichier dont la copie en cache a la meme empreinte md5 que sur Drive
    n'est pas retelecharge. Une mise a jour faite sur Drive (ex. le chemin de
    ramasse, mensuel) change l'empreinte et est donc reprise au run suivant.
    Si au moins un fichier a ete retelecharge, config_maj=true est ecrit dans
    GITHUB_OUTPUT pour que le workflow enregistre le nouveau cache."""
    noms = CONFIG_FILES + ["prepa_drive_degrade"]
    cache = os.environ.get("CONFIG_CACHE_DIR", "").strip()
    empreintes = {}
    if cache:
        os.makedirs(cache, exist_ok=True)
        empreintes = _empreintes_config_drive(drive_svc, noms)
    maj = False
    for filename in noms:
        dest = os.path.join(WORK_DIR, filename)
        copie = os.path.join(cache, filename) if cache else ""
        if (copie and empreintes.get(filename) and os.path.exists(copie)
                and _md5_fichier(copie) == empreintes[filename]):
            shutil.copy2(copie, dest)
            if filename == "prepa_drive_degrade":
                os.chmod(dest, 0o755)
            continue
        for tentative in range(1, CONFIG_TENTATIVES + 1):
            try:
                res = drive_svc.files().list(
                    q=f"name='{filename}' and '{DRIVE_CONFIG_FOLDER_ID}' in parents and trashed=false",
                    fields="files(id)",
                ).execute()
                files = res.get("files", [])
                if not files:
                    print(f"  ERREUR config : {filename} introuvable sur Drive")
                    break
                download_pdf(drive_svc, files[0]["id"], dest)
                if filename == "prepa_drive_degrade":
                    os.chmod(dest, 0o755)
                if copie and os.path.getsize(dest) > 0:
                    shutil.copy2(dest, copie)
                    maj = True
                break
            except Exception as e:
                print(f"  ERREUR config {filename} (essai {tentative}/{CONFIG_TENTATIVES}) : {e}")
                if tentative < CONFIG_TENTATIVES:
                    time.sleep(attente * tentative)
    if maj:
        print("  Config d'adressage mise a jour dans le cache.")
        _signaler_cache_config_maj()


def config_manquante():
    """Fichiers de CONFIG_REQUISE absents ou vides dans WORK_DIR."""
    return [f for f in CONFIG_REQUISE
            if not os.path.exists(os.path.join(WORK_DIR, f))
            or os.path.getsize(os.path.join(WORK_DIR, f)) == 0]

def _get_or_create_subfolder(drive_svc, parent_id, name):
    """Retourne l'ID d'un sous-dossier, le cree si necessaire."""
    try:
        res = drive_svc.files().list(
            q=(f"name='{name}' and '{parent_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if files:
            return files[0]["id"]
        folder = drive_svc.files().create(
            body={"name": name,
                  "mimeType": "application/vnd.google-apps.folder",
                  "parents": [parent_id]},
            fields="id",
        ).execute()
        return folder["id"]
    except Exception as e:
        print(f"    Creation dossier Drive '{name}' echouee : {e}")
        return None

ARCHIVAGE_BDC_TENTATIVES = 5
ARCHIVAGE_BDC_ATTENTE = 5  # secondes, multipliees par le numero de l'essai


# Propriete Drive (invisible) posee sur le BonDeCommande archive une fois son
# bon de preparation genere : trace qu'une commande a ete preparee (cf.
# _commande_deja_traitee).
BON_GENERE_PROP = "bon_genere"

# BonDeCommande_*.pdf dont le bon de preparation a ete genere pendant ce run.
_BONS_GENERES = set()

def archiver_pdf_drive(drive_svc, pdf_path, dossier_jj_mm, dossier_mm_aaaa="",
                       bon_genere=False):
    """Archive un PDF dans DRIVE_BDC_FOLDER_ID/MM_AAAA/JJ_MM/ sur Drive.

    Plusieurs essais : le calcul des ventes du soir (generer_ventes) ne lit
    que ce dossier, un PDF non archive y est donc une commande dont les
    ventes sont perdues (03/11/2026, cde 57069955 : un seul 502 de Drive et
    la commande manquait aux ventes du 04/11). En dernier recours,
    controle_stocks.rattraper_bdc_manquants_gmail l'archive le soir depuis
    l'email de confirmation. bon_genere : poser BON_GENERE_PROP sur le PDF
    archive (bon de preparation genere). Retourne True si le PDF est (deja)
    archive."""
    if not DRIVE_BDC_FOLDER_ID:
        return False
    filename = os.path.basename(pdf_path)
    path = f"BDC/{dossier_mm_aaaa}/{dossier_jj_mm}" if dossier_mm_aaaa else f"BDC/{dossier_jj_mm}"
    for tentative in range(1, ARCHIVAGE_BDC_TENTATIVES + 1):
        try:
            if dossier_mm_aaaa:
                mois_id = _get_or_create_subfolder(drive_svc, DRIVE_BDC_FOLDER_ID, dossier_mm_aaaa)
                subfolder_id = (_get_or_create_subfolder(drive_svc, mois_id, dossier_jj_mm)
                                if mois_id else None)
            else:
                subfolder_id = _get_or_create_subfolder(drive_svc, DRIVE_BDC_FOLDER_ID, dossier_jj_mm)
            if not subfolder_id:
                raise RuntimeError("dossier Drive introuvable ou non cree")
            res = drive_svc.files().list(
                q=f"name='{filename}' and '{subfolder_id}' in parents and trashed=false",
                fields="files(id,appProperties)",
            ).execute()
            if res.get("files"):
                existant = res["files"][0]
                if (bon_genere and (existant.get("appProperties") or {}).get(BON_GENERE_PROP) != "1"):
                    drive_svc.files().update(
                        fileId=existant["id"],
                        body={"appProperties": {BON_GENERE_PROP: "1"}}).execute()
                return True
            media = MediaFileUpload(pdf_path, mimetype="application/pdf", resumable=False)
            corps = {"name": filename, "parents": [subfolder_id]}
            if bon_genere:
                corps["appProperties"] = {BON_GENERE_PROP: "1"}
            drive_svc.files().create(
                body=corps,
                media_body=media,
                fields="id",
            ).execute()
            print(f"    {filename} => Drive {path}/ OK")
            return True
        except Exception as e:
            print(f"    Archivage Drive {path}/ echoue (essai {tentative}/"
                  f"{ARCHIVAGE_BDC_TENTATIVES}) : {str(e)[:200]}")
            if tentative < ARCHIVAGE_BDC_TENTATIVES:
                time.sleep(ARCHIVAGE_BDC_ATTENTE * tentative)
    print(f"    {filename} non archive : rattrapage prevu le soir depuis Gmail "
          f"avant le calcul des ventes.")
    return False

def _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, archives=False, creer=True):
    """Retourne l'ID du dossier Drive GITHUB/Anticipation/[archives/]MM_AAAA/JJ_MM,
    en le creant si necessaire (creer=True) ou en le recherchant seulement
    (creer=False, retourne None si un niveau du chemin n'existe pas encore)."""
    def _sous_dossier(parent_id, nom):
        if not parent_id:
            return None
        if creer:
            return _get_or_create_subfolder(drive_svc, parent_id, nom)
        res = drive_svc.files().list(
            q=(f"name='{nom}' and '{parent_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        return files[0]["id"] if files else None

    github_id = _sous_dossier("root", "GITHUB")
    anticipation_id = _sous_dossier(github_id, "Anticipation")
    base_id = anticipation_id
    if archives:
        base_id = _sous_dossier(anticipation_id, "archives")
    mois_id = _sous_dossier(base_id, dossier_mm_aaaa)
    return _sous_dossier(mois_id, dossier_jj_mm)


def archiver_anticipation_drive(drive_svc, anticipation_path, dossier_jj_mm, dossier_mm_aaaa,
                                ecraser=False):
    """Copie bon_anticipation_NUMERO.txt dans Drive GITHUB/Anticipation/MM_AAAA/JJ_MM/.

    Le fichier deja archive est conserve tel quel, sauf `ecraser` : c'est le cas
    d'une commande regeneree apres mise a jour des gencod, dont l'anticipation
    archivee porte encore les anciennes adresses."""
    if not dossier_jj_mm or not dossier_mm_aaaa:
        return
    filename = os.path.basename(anticipation_path)
    path = f"GITHUB/Anticipation/{dossier_mm_aaaa}/{dossier_jj_mm}"
    try:
        subfolder_id = _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm)
        if not subfolder_id:
            return
        res = drive_svc.files().list(
            q=f"name='{filename}' and '{subfolder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existant = res.get("files", [])
        if existant and not ecraser:
            return
        media = MediaFileUpload(anticipation_path, mimetype="text/plain", resumable=False)
        if existant:
            drive_svc.files().update(fileId=existant[0]["id"], media_body=media).execute()
            print(f"    {filename} => Drive {path}/ mis a jour")
            return
        drive_svc.files().create(
            body={"name": filename, "parents": [subfolder_id]},
            media_body=media,
            fields="id",
        ).execute()
        print(f"    {filename} => Drive {path}/ OK")
    except Exception as e:
        print(f"    Archivage Drive {path}/ echoue : {e}")

def archiver_resultat_anticipation_drive(drive_svc, local_path, dossier_mm_aaaa, dossier_jj_mm):
    """Depose le resultat final de l'anticipation du jour (anticipation_JJ_MM.txt/.pdf)
    dans Drive GITHUB/Anticipation/archives/MM_AAAA/JJ_MM/, ecrase s'il existe deja."""
    filename = os.path.basename(local_path)
    path = f"GITHUB/Anticipation/archives/{dossier_mm_aaaa}/{dossier_jj_mm}"
    try:
        subfolder_id = _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, archives=True)
        if not subfolder_id:
            return False

        res = drive_svc.files().list(
            q=f"name='{filename}' and '{subfolder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existing = res.get("files", [])

        mimetype = "application/pdf" if filename.lower().endswith(".pdf") else "text/plain"
        media = MediaFileUpload(local_path, mimetype=mimetype, resumable=False)
        if existing:
            drive_svc.files().update(fileId=existing[0]["id"], media_body=media).execute()
        else:
            drive_svc.files().create(
                body={"name": filename, "parents": [subfolder_id]},
                media_body=media,
                fields="id",
            ).execute()
        print(f"    {filename} => Drive {path}/ OK")
        return True
    except Exception as e:
        print(f"    Archivage Drive {path}/ echoue : {e}")
        return False

def deposer_fichier_jour_anticipation(drive_svc, local_path, dossier_mm_aaaa, dossier_jj_mm):
    """Depose/ecrase, dans Drive GITHUB/Anticipation/MM_AAAA/JJ_MM/, un fichier
    'brouillon' tenu a jour au fil des commandes (bon_anticipation_JJ_MM.txt
    assemble, ou son PDF anticipation_JJ_MM.pdf) — a distinguer du resultat
    final depose par archiver_resultat_anticipation_drive dans archives/."""
    filename = os.path.basename(local_path)
    path = f"GITHUB/Anticipation/{dossier_mm_aaaa}/{dossier_jj_mm}"
    try:
        subfolder_id = _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm)
        if not subfolder_id:
            return False

        res = drive_svc.files().list(
            q=f"name='{filename}' and '{subfolder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existing = res.get("files", [])

        mimetype = "application/pdf" if filename.lower().endswith(".pdf") else "text/plain"
        media = MediaFileUpload(local_path, mimetype=mimetype, resumable=False)
        if existing:
            drive_svc.files().update(fileId=existing[0]["id"], media_body=media).execute()
        else:
            drive_svc.files().create(
                body={"name": filename, "parents": [subfolder_id]},
                media_body=media,
                fields="id",
            ).execute()
        print(f"    {filename} => Drive {path}/ OK")
        return True
    except Exception as e:
        print(f"    Depot Drive {path}/ echoue : {e}")
        return False

def _declencher_anticipation(event_type, libelle, payload):
    """Fait executer anticipation_assemble / anticipation_retirer hors du run.

    Sur le telephone (ANTICIPATION_LOCALE = dossier de file d'attente, pose par
    relais_telephone.py) : la demande est deposee dans ce dossier et le relais
    l'execute aussitot, une a la fois (comme le groupe de concurrence GitHub),
    en repassant par GitHub s'il echoue. Ailleurs : repository_dispatch GitHub."""
    numero = payload.get("numero")
    file_locale = os.environ.get("ANTICIPATION_LOCALE", "").strip()
    if file_locale:
        try:
            os.makedirs(file_locale, exist_ok=True)
            nom = f"{time.time_ns()}_{event_type}"
            tmp = os.path.join(file_locale, f".{nom}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"event_type": event_type, "client_payload": payload}, f)
            os.replace(tmp, os.path.join(file_locale, f"{nom}.json"))
            print(f"    {libelle} anticipation confie au telephone (cde {numero})")
            return
        except Exception as e:
            print(f"    {libelle} anticipation non confiable au telephone ({e}) : passage par GitHub")
    token = os.environ.get("GITHUB_TOKEN", "").strip() or os.environ.get("GH_PAT", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        print(f"    {libelle} anticipation non declenche (GITHUB_TOKEN/GH_PAT/GITHUB_REPOSITORY manquant).")
        return
    url = f"https://api.github.com/repos/{repo}/dispatches"
    body = json.dumps({"event_type": event_type, "client_payload": payload}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    })
    try:
        urllib.request.urlopen(req, timeout=15)
        print(f"    {libelle} anticipation declenche (cde {numero})")
    except Exception as e:
        print(f"    Declenchement {libelle.lower()} anticipation {numero} echoue : {e}")

def declencher_assemblage_anticipation(numero, dossier_jj_mm, dossier_mm_aaaa, regenerer=False):
    """Declenche en fire-and-forget (repository_dispatch) le workflow GitHub
    anticipation_assemble.yml, qui integre bon_anticipation_{numero}.txt dans
    le fichier du jour bon_anticipation_JJ_MM.txt et regenere son PDF
    brouillon. Fait dans un workflow separe (et non ici) car l'assemblage —
    telechargement/reupload Drive, generation PDF avec photos et
    codes-barres — prend du temps, et aut_prep tourne toutes les minutes :
    le faire ici bloquerait le run suivant.

    `regenerer` : la commande est regeneree, son bloc deja assemble dans le
    fichier du jour est remplace (ou retire si elle n'anticipe plus rien)."""
    if not dossier_jj_mm or not dossier_mm_aaaa:
        return
    _declencher_anticipation("anticipation_assemble", "Assemblage", {
        "numero": numero,
        "dossier_jj_mm": dossier_jj_mm,
        "dossier_mm_aaaa": dossier_mm_aaaa,
        "regenerer": regenerer,
    })

def supprimer_anticipation_commande_drive(drive_svc, numero, dossier_jj_mm, dossier_mm_aaaa):
    """Met a la corbeille bon_anticipation_NUMERO.txt de
    GITHUB/Anticipation/MM_AAAA/JJ_MM/ : commande regeneree qui n'anticipe
    plus rien, dont l'ancien bon serait sinon reintegre par l'assembleur."""
    if not dossier_jj_mm or not dossier_mm_aaaa:
        return
    filename = f"bon_anticipation_{numero}.txt"
    try:
        folder_id = _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, creer=False)
        if not folder_id:
            return
        res = drive_svc.files().list(
            q=f"name='{filename}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        for f in res.get("files", []):
            drive_svc.files().update(fileId=f["id"], body={"trashed": True}).execute()
            print(f"    {filename} => Drive mis a la corbeille (plus rien a anticiper)")
    except Exception as e:
        print(f"    Suppression de {filename} sur Drive echouee : {e}")

def _marquer_retrait_anticipation_drive(drive_svc, numero, dossier_mm_aaaa, dossier_jj_mm):
    """Depose un marqueur annuler_anticipation_NUMERO.txt dans Drive
    GITHUB/Anticipation/MM_AAAA/JJ_MM/ (cree si besoin), pour que
    retirer_anticipation.py retire retroactivement cette commande du
    brouillon d'anticipation du jour (bon_anticipation_JJ_MM.txt) si elle y a
    deja ete integree. Marqueur persistant plutot qu'un simple appel direct :
    resiste a un dispatch perdu (meme concurrency group que anticipation_assemble,
    cf. son commentaire sur les runs qui peuvent sauter) puisque le prochain
    retrait declenche, meme pour une autre commande, le retrouvera et le
    traitera."""
    folder_id = _dossier_anticipation_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm)
    if not folder_id:
        return
    nom_fichier = f"annuler_anticipation_{numero}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom_fichier}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        if res.get("files"):
            return
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt",
                                         delete=False, encoding="utf-8") as f:
            f.write(numero)
            tmp = f.name
        try:
            media = MediaFileUpload(tmp, mimetype="text/plain", resumable=False)
            drive_svc.files().create(
                body={"name": nom_fichier, "parents": [folder_id]},
                media_body=media, fields="id",
            ).execute()
            print(f"    Retrait anticipation marque sur Drive : {nom_fichier}")
        finally:
            os.remove(tmp)
    except Exception as e:
        print(f"    Marquage retrait anticipation {numero} echoue : {e}")

def declencher_retrait_anticipation(numero, dossier_jj_mm, dossier_mm_aaaa):
    """Declenche en fire-and-forget (repository_dispatch) le workflow GitHub
    anticipation_retirer.yml, qui retire du brouillon d'anticipation du jour
    (bon_anticipation_JJ_MM.txt + PDF) toute commande marquee par
    _marquer_retrait_anticipation_drive (celle-ci comprise) : meme
    architecture (et meme concurrency group, pour ne jamais tourner en
    parallele d'un assemblage sur le meme fichier) que
    declencher_assemblage_anticipation, cf. son docstring."""
    if not dossier_jj_mm or not dossier_mm_aaaa:
        return
    _declencher_anticipation("anticipation_retirer", "Retrait", {
        "numero": numero,
        "dossier_jj_mm": dossier_jj_mm,
        "dossier_mm_aaaa": dossier_mm_aaaa,
    })

def _supprimer_anticipation_archive_drive(drive_svc, numero):
    """Met a la corbeille la copie de bon_anticipation_NUMERO.txt archivee sous
    GITHUB/Anticipation/ (trashed=True plutot que suppression definitive, pour
    rester restaurable depuis Drive)."""
    nom = f"bon_anticipation_{numero}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and trashed=false",
            fields="files(id,parents)",
        ).execute()
        for f in res.get("files", []):
            if DRIVE_BONS_FOLDER_ID and DRIVE_BONS_FOLDER_ID in (f.get("parents") or []):
                continue
            drive_svc.files().update(fileId=f["id"], body={"trashed": True}).execute()
            print(f"    Mis a la corbeille Drive GITHUB/Anticipation : {nom}")
    except Exception as e:
        print(f"    Suppression archive GITHUB/Anticipation {nom} echouee : {e}")

def _supprimer_bdc_drive(drive_svc, numero):
    """Supprime BonDeCommande_NUMERO.pdf du dossier Drive BDC (tous sous-dossiers)."""
    if not DRIVE_BDC_FOLDER_ID or not drive_svc:
        return
    nom = f"BonDeCommande_{numero}.pdf"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and trashed=false",
            fields="files(id,name)",
        ).execute()
        for f in res.get("files", []):
            drive_svc.files().delete(fileId=f["id"]).execute()
            print(f"    Supprime Drive BDC : {nom}")
    except Exception as e:
        print(f"    Suppression Drive BDC {nom} echouee : {e}")

def _supprimer_bons_drive(drive_svc, numero):
    """Supprime bon_prepa_ et bon_anticipation_ d'un numero donne dans
    DRIVE_BONS_FOLDER_ID, et la copie de bon_prepa_ dans DRIVE_PC_BONS_FOLDER_ID."""
    for nom_fichier, folder_id in [
        (f"bon_prepa_{numero}.txt", DRIVE_BONS_FOLDER_ID),
        (f"bon_anticipation_{numero}.txt", DRIVE_BONS_FOLDER_ID),
        (f"bon_prepa_{numero}.txt", DRIVE_PC_BONS_FOLDER_ID),
    ]:
        if not folder_id:
            continue
        try:
            res = drive_svc.files().list(
                q=f"name='{nom_fichier}' and '{folder_id}' in parents and trashed=false",
                fields="files(id)",
            ).execute()
            for f in res.get("files", []):
                drive_svc.files().delete(fileId=f["id"]).execute()
                print(f"    Supprime Drive : {nom_fichier}")
        except Exception as e:
            print(f"    Suppression {nom_fichier} echouee : {e}")

def _uploader_annulation_drive(drive_svc, numero):
    """Depose annuler_NUMERO.txt dans DRIVE_BONS_FOLDER_ID pour declencher la suppression sur le telephone."""
    nom_fichier = f"annuler_{numero}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom_fichier}' and '{DRIVE_BONS_FOLDER_ID}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        if res.get("files"):
            print(f"    Annulation deja presente sur Drive : {nom_fichier}")
            return
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt",
                                         delete=False, encoding="utf-8") as f:
            f.write(numero)
            tmp = f.name
        try:
            media = MediaFileUpload(tmp, mimetype="text/plain", resumable=False)
            drive_svc.files().create(
                body={"name": nom_fichier, "parents": [DRIVE_BONS_FOLDER_ID]},
                media_body=media, fields="id",
            ).execute()
            print(f"    Annulation deposee sur Drive : {nom_fichier}")
        finally:
            os.remove(tmp)
    except Exception as e:
        print(f"    Upload annulation {nom_fichier} echoue : {e}")
        raise


# ---------------------------------------------------------------------------
# Registre persistant des commandes annulees / remplacees
# ---------------------------------------------------------------------------
# Fichier Drive GITHUB/Annulations/commandes_annulees.txt : une ligne
# "NUMERO;AAAA-MM-JJ" par commande annulee ou remplacee, purgee au-dela de
# _RETENTION_ANNULATIONS_JOURS.
#
# Pourquoi ce registre, en plus des marqueurs annuler_anticipation_NUMERO.txt
# deposes dans le dossier du jour : ces marqueurs supposent qu'on connaisse la
# DATE DE LIVRAISON de la commande annulee, lue dans le sujet de son email de
# confirmation d'origine (_infos_email_original). Or cet email n'est pas
# toujours deja traite quand l'annulation arrive : un client qui modifie sa
# commande dans la foulee genere le mail de modification AVANT que
# telecharger_bons_email n'ait traite la confirmation initiale — et
# traiter_modifications_clients tourne avant telecharger_bons_email dans
# main(). Dans ce cas l'ancienne version n'a aucun marqueur possible, puis
# elle est traitee normalement quelques lignes plus bas : son bon
# d'anticipation est genere et assemble APRES son annulation, ce qui la fait
# apparaitre en double (ancien + nouveau numero) dans l'anticipation du jour.
# Le registre, lui, ne depend d'aucune date : il est consulte avant tout
# traitement de commande (main) et a chaque etape de l'anticipation
# (assemblage, retrait, envoi), quel que soit l'ordre d'arrivee des emails.
_RETENTION_ANNULATIONS_JOURS = 60
_FICHIER_ANNULATIONS = "commandes_annulees.txt"


def _dossier_annulations(drive_svc, creer=True):
    """Retourne l'ID du dossier Drive GITHUB/Annulations (cree si besoin)."""
    try:
        if creer:
            github_id = _get_or_create_subfolder(drive_svc, "root", "GITHUB")
            if not github_id:
                return None
            return _get_or_create_subfolder(drive_svc, github_id, "Annulations")
        parent = "root"
        for nom in ("GITHUB", "Annulations"):
            res = drive_svc.files().list(
                q=(f"name='{nom}' and '{parent}' in parents "
                   f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
                fields="files(id)",
            ).execute()
            files = res.get("files", [])
            if not files:
                return None
            parent = files[0]["id"]
        return parent
    except Exception as e:
        print(f"    Dossier Drive GITHUB/Annulations introuvable : {e}")
        return None


# Identifiant Drive du registre, retenu pour le processus : un aut_prep
# prechauffe le trouve avant la commande, puis ne fait plus qu'un
# telechargement (≈ 1 s de moins sur le chemin du bon).
_ID_REGISTRE_ANNULATIONS = None


def _telecharger_texte(drive_svc, file_id):
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=file_id))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue().decode("utf-8", errors="replace")


def _lire_registre_annulations(drive_svc, creer=False):
    """Retourne ({numero: 'AAAA-MM-JJ'}, file_id ou None) du registre Drive."""
    global _ID_REGISTRE_ANNULATIONS
    contenu = None
    file_id = _ID_REGISTRE_ANNULATIONS
    if file_id:
        try:
            contenu = _telecharger_texte(drive_svc, file_id)
        except Exception:  # noqa: BLE001 - supprime/deplace : recherche complete
            _ID_REGISTRE_ANNULATIONS = file_id = None
    if contenu is None:
        folder_id = _dossier_annulations(drive_svc, creer=creer)
        if not folder_id:
            return {}, None
    try:
        if contenu is None:
            res = drive_svc.files().list(
                q=(f"name='{_FICHIER_ANNULATIONS}' and '{folder_id}' in parents "
                   f"and trashed=false"),
                fields="files(id)",
            ).execute()
            files = res.get("files", [])
            if not files:
                return {}, None
            file_id = files[0]["id"]
            contenu = _telecharger_texte(drive_svc, file_id)
            _ID_REGISTRE_ANNULATIONS = file_id
        registre = {}
        for ligne in contenu.splitlines():
            ligne = ligne.strip()
            if not ligne:
                continue
            numero, _, jour = ligne.partition(";")
            numero = numero.strip()
            if numero:
                registre[numero] = jour.strip()
        return registre, file_id
    except Exception as e:
        print(f"    Lecture {_FICHIER_ANNULATIONS} echouee ({type(e).__name__})")
        return {}, None


def _ecrire_registre_annulations(drive_svc, registre, file_id):
    """(Re)ecrit le registre Drive, purge des entrees trop anciennes."""
    limite = (datetime.now(_TZ).date() - timedelta(days=_RETENTION_ANNULATIONS_JOURS)).isoformat()
    lignes = [f"{num};{jour}" for num, jour in sorted(registre.items())
              if not jour or jour >= limite]
    contenu = "\n".join(lignes) + "\n"

    folder_id = _dossier_annulations(drive_svc, creer=True)
    if not folder_id:
        return False
    os.makedirs(WORK_DIR, exist_ok=True)
    chemin = os.path.join(WORK_DIR, _FICHIER_ANNULATIONS)
    with open(chemin, "w", encoding="utf-8") as f:
        f.write(contenu)
    try:
        media = MediaFileUpload(chemin, mimetype="text/plain", resumable=False)
        if file_id:
            drive_svc.files().update(fileId=file_id, media_body=media).execute()
        else:
            drive_svc.files().create(
                body={"name": _FICHIER_ANNULATIONS, "parents": [folder_id]},
                media_body=media, fields="id",
            ).execute()
        return True
    except Exception as e:
        print(f"    Ecriture {_FICHIER_ANNULATIONS} echouee : {e}")
        return False
    finally:
        if os.path.exists(chemin):
            os.remove(chemin)


def enregistrer_commande_annulee(drive_svc, numero):
    """Inscrit definitivement (fenetre de retention) la commande annulee ou
    remplacee dans le registre Drive, pour qu'elle ne soit plus jamais
    traitee ni anticipee, meme si son email de confirmation n'a pas encore
    ete traite au moment de l'annulation."""
    try:
        registre, file_id = _lire_registre_annulations(drive_svc, creer=True)
        if numero in registre:
            return
        registre[numero] = datetime.now(_TZ).date().isoformat()
        if _ecrire_registre_annulations(drive_svc, registre, file_id):
            print(f"    Commande {numero} inscrite au registre des annulations.")
    except Exception as e:
        print(f"    Inscription de {numero} au registre des annulations echouee : {e}")


def retirer_commande_annulee(drive_svc, numero):
    """Retire du registre Drive une commande inscrite a tort comme annulee
    (ex. mail de modification alors que la commande a bien ete livree) : ses
    ventes sont de nouveau comptees, et son BDC est remis dans le Drive par le
    rattrapage Gmail de generer_ventes. Retourne True si elle y figurait."""
    registre, file_id = _lire_registre_annulations(drive_svc)
    if numero not in registre:
        print(f"    Commande {numero} absente du registre des annulations.")
        return False
    del registre[numero]
    if not _ecrire_registre_annulations(drive_svc, registre, file_id):
        raise RuntimeError(f"Ecriture du registre des annulations echouee ({numero})")
    print(f"    Commande {numero} retiree du registre des annulations.")
    return True


def commandes_annulees(drive_svc):
    """Numeros des commandes annulees/remplacees encore dans la fenetre de
    retention. Set vide si le registre est illisible (on retombe alors sur le
    comportement d'avant : aucun filtrage)."""
    registre, _ = _lire_registre_annulations(drive_svc)
    limite = (datetime.now(_TZ).date() - timedelta(days=_RETENTION_ANNULATIONS_JOURS)).isoformat()
    return {num for num, jour in registre.items() if not jour or jour >= limite}


def _ecarter_commandes_annulees(drive_svc, nouveaux, annulees=None):
    """Retire des commandes a traiter celles deja annulees/remplacees (leur
    email de confirmation etait encore non traite quand l'annulation est
    arrivee). Sans ce filtre, la commande annulee serait preparee et anticipee
    apres coup — c'est ce qui laissait ancien et nouveau numero en double dans
    l'anticipation apres une modification de commande."""
    if not nouveaux:
        return nouveaux
    if annulees is None:
        annulees = commandes_annulees(drive_svc)
    if not annulees:
        return nouveaux
    retenus = {}
    for pdf, infos in nouveaux.items():
        numero = pdf.removeprefix("BonDeCommande_").removesuffix(".pdf")
        if numero in annulees:
            print(f"  Commande {numero} annulee/remplacee : traitement ignore "
                  f"(registre des annulations).")
            cache_path = os.path.join(CACHE_DIR, pdf)
            if os.path.exists(cache_path):
                os.remove(cache_path)
            continue
        retenus[pdf] = infos
    return retenus


def _dossier_jour_anticipation_du_numero(drive_svc, numero):
    """Retrouve (dossier_jj_mm, dossier_mm_aaaa) a partir de l'emplacement du
    bon_anticipation_NUMERO.txt archive sous GITHUB/Anticipation/MM_AAAA/JJ_MM/.
    Filet quand l'email de confirmation d'origine est introuvable (donc sa
    date de livraison inconnue) : sans lui, une commande annulee restait dans
    le brouillon d'anticipation, faute de savoir quel dossier nettoyer."""
    nom = f"bon_anticipation_{numero}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and trashed=false",
            fields="files(id,parents)",
        ).execute()
        for f in res.get("files", []):
            for parent_id in (f.get("parents") or []):
                if DRIVE_BONS_FOLDER_ID and parent_id == DRIVE_BONS_FOLDER_ID:
                    continue
                jour = drive_svc.files().get(fileId=parent_id, fields="name,parents").execute()
                if not re.fullmatch(r"\d{2}_\d{2}", jour.get("name", "")):
                    continue
                for grand_parent_id in (jour.get("parents") or []):
                    mois = drive_svc.files().get(fileId=grand_parent_id, fields="name").execute()
                    if re.fullmatch(r"\d{2}_\d{4}", mois.get("name", "")):
                        return jour["name"], mois["name"]
    except Exception as e:
        print(f"    Recherche du dossier d'anticipation de {numero} echouee : {e}")
    return "", ""


def _infos_email_original(gmail_svc, numero):
    """Retourne (dt_reception, dossier_jj_mm, dossier_mm_aaaa) de l'email de
    confirmation original de cette commande : dt_reception est le datetime
    (Paris) de reception de cet email, dossier_jj_mm/dossier_mm_aaaa la date
    de livraison/anticipation extraite de son sujet (meme regex que dans
    chercher_nouvelles_commandes) — a ne pas confondre avec dt_reception, qui
    peut preceder cette date de plusieurs jours si la commande a ete passee
    a l'avance. Retourne (None, "", "") si l'email ou une date exploitable
    dans son sujet sont introuvables."""
    q = f'label:{GMAIL_LABEL_CONF} "{numero}"'
    try:
        res = gmail_svc.users().messages().list(userId='me', q=q, maxResults=1).execute()
        messages = res.get('messages', [])
        if not messages:
            return None, "", ""
        msg = gmail_svc.users().messages().get(
            userId='me', id=messages[0]['id'],
            format='metadata', metadataHeaders=['Subject']).execute()
        dt_reception = datetime.fromtimestamp(int(msg['internalDate']) / 1000, tz=_TZ)
        subject = next(
            (h['value'] for h in msg['payload'].get('headers', []) if h['name'] == 'Subject'), '')
        match_date = re.search(r'(\d{2}/\d{2}/\d{4})', subject)
        if not match_date:
            return dt_reception, "", ""
        dossier_jj_mm   = match_date.group(1)[:5].replace('/', '_')
        dossier_mm_aaaa = match_date.group(1)[3:].replace('/', '_')
        return dt_reception, dossier_jj_mm, dossier_mm_aaaa
    except Exception as e:
        print(f"    Horodatage/date email original {numero} introuvable : {e}")
        return None, "", ""

def _telecharger_anticipation_drive(drive_svc, numero):
    """Telecharge et retourne le contenu de bon_anticipation_NUMERO.txt depuis Drive."""
    if not DRIVE_BONS_FOLDER_ID:
        return ""
    nom = f"bon_anticipation_{numero}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom}' and '{DRIVE_BONS_FOLDER_ID}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return ""
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=files[0]["id"]))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue().decode("utf-8", errors="replace")
    except Exception as e:
        print(f"    Telechargement anticipation {numero} echoue : {e}")
        return ""

# ---------------------------------------------------------------------------
# Comparaison des produits anticipes entre l'ancienne et la nouvelle commande
# ---------------------------------------------------------------------------
# Meme format de ligne que celui lu par anticipation_commandes.py (champs
# separes par ';') : 0 gencod, 1 libelle, 4 quantite. Une ligne brute peut
# encore porter son prefixe de sequence '-N;' devant le gencod.
_RE_SEQ_ANTICIPATION = re.compile(r'^(?:-\d+)?;(\d{13};)')
_IDX_ANTICIPATION_GENCOD = 0
_IDX_ANTICIPATION_LIBELLE = 1
_IDX_ANTICIPATION_QTE = 4


def _quantites_anticipation(contenu):
    """{cle_produit: (libelle, quantite)} d'un bon_anticipation_NUMERO.txt.

    La cle est le gencod quand il est renseigne (un meme produit peut porter
    un libelle legerement different d'une commande a l'autre), le libelle en
    majuscules sinon. Les lignes d'un meme produit sont cumulees."""
    produits = {}
    for ligne in (contenu or "").splitlines():
        if not ligne.strip():
            continue
        champs = _RE_SEQ_ANTICIPATION.sub(r'\1', ligne.rstrip('\n')).split(';')
        if len(champs) <= _IDX_ANTICIPATION_QTE:
            continue
        gencod = champs[_IDX_ANTICIPATION_GENCOD].strip()
        libelle = champs[_IDX_ANTICIPATION_LIBELLE].strip()
        if not gencod and not libelle:
            continue
        try:
            qte = float(champs[_IDX_ANTICIPATION_QTE].strip().replace(',', '.') or 1)
        except ValueError:
            qte = 1.0
        cle = gencod or libelle.upper()
        libelle_connu, qte_cumulee = produits.get(cle, ("", 0.0))
        produits[cle] = (libelle_connu or libelle, qte_cumulee + qte)
    return produits


def _formater_qte(qte):
    """'2' plutot que '2.0', virgule decimale pour les quantites au poids."""
    return str(int(qte)) if float(qte).is_integer() else f"{qte:g}".replace('.', ',')


def _enumerer(libelles):
    """'X', 'X et Y', 'X, Y et Z'."""
    if len(libelles) == 1:
        return libelles[0]
    return ", ".join(libelles[:-1]) + " et " + libelles[-1]


def _comparer_produits_anticipation(contenu_ancien, contenu_nouveau):
    """(retires, reduits, ajoutes, augmentes) : libelles des produits anticipes
    que la nouvelle commande ne reprend pas du tout, de ceux dont elle baisse
    la quantite (avec ce qu'il y a a retourner), de ceux qu'elle ajoute, et de
    ceux dont elle augmente la quantite (avec le supplement). Quatre listes
    vides = anticipation strictement identique, rien a signaler aux rayons."""
    anciens = _quantites_anticipation(contenu_ancien)
    nouveaux = _quantites_anticipation(contenu_nouveau)
    retires, reduits, ajoutes, augmentes = [], [], [], []
    for cle in list(anciens) + [c for c in nouveaux if c not in anciens]:
        libelle_ancien, qte_ancienne = anciens.get(cle, ("", 0.0))
        libelle_nouveau, qte_nouvelle = nouveaux.get(cle, ("", 0.0))
        libelle = libelle_ancien or libelle_nouveau
        if qte_nouvelle < qte_ancienne:
            if qte_nouvelle:
                reduits.append(f"{libelle} ({_formater_qte(qte_ancienne - qte_nouvelle)} "
                               f"sur {_formater_qte(qte_ancienne)})")
            else:
                retires.append(libelle + (f" (x{_formater_qte(qte_ancienne)})"
                                          if qte_ancienne > 1 else ""))
        elif qte_nouvelle > qte_ancienne:
            if qte_ancienne:
                augmentes.append(f"{libelle} (+{_formater_qte(qte_nouvelle - qte_ancienne)})")
            else:
                ajoutes.append(libelle + (f" (x{_formater_qte(qte_nouvelle)})"
                                          if qte_nouvelle > 1 else ""))
    return retires, reduits, ajoutes, augmentes


def _phrases_comparaison_anticipation(contenu_ancien, contenu_nouveau):
    """Paragraphes a ajouter a l'alerte quand l'anticipation de la nouvelle
    commande differe de celle de l'ancienne : ce que les rayons doivent
    ranger, ce qu'ils doivent sortir en plus. Liste vide quand les deux
    commandes anticipent exactement les memes produits aux memes quantites.

    Une quantite simplement revue a la baisse (ou a la hausse) a sa propre
    phrase : dire d'un produit encore commande, en moins grand nombre, que le
    client ne l'a pas commande enverrait tout le rayon en retour."""
    if not (contenu_ancien or "").strip():
        # Anticipation de l'ancienne commande introuvable (bon deja consomme et
        # archive absente) : sans elle, tous les produits de la nouvelle
        # passeraient pour des ajouts du client. Rien n'est affirme, mais le
        # mail le dit : sans cette phrase, l'absence de detail se lisait comme
        # "rien ne change".
        return ["Le détail des produits anticipés de l'ancienne commande est "
                "introuvable : vérifier à la main ce qui avait été sorti en rayon "
                "pour elle."]
    retires, reduits, ajoutes, augmentes = _comparer_produits_anticipation(
        contenu_ancien, contenu_nouveau)
    if not (retires or reduits or ajoutes or augmentes):
        return ["La nouvelle commande reprend exactement les mêmes produits "
                "anticipés."]
    phrases = []
    if retires:
        phrases.append(
            f"Le produit {_enumerer(retires)} n'est plus anticipé : le client ne l'a "
            f"pas repris dans la nouvelle commande, il est à retourner en rayon."
            if len(retires) == 1 else
            f"Les produits {_enumerer(retires)} ne sont plus anticipés : le client ne "
            f"les a pas repris dans la nouvelle commande, ils sont à retourner en rayon.")
    if reduits:
        phrases.append(
            f"Le client a réduit sa quantité de {_enumerer(reduits)} : "
            f"ce qui est en trop est à retourner en rayon.")
    if ajoutes:
        phrases.append(
            f"Attention, le client a ajouté le produit {_enumerer(ajoutes)} dans la "
            f"nouvelle commande : prévenir les rayons de l'anticipation supplémentaire."
            if len(ajoutes) == 1 else
            f"Attention, le client a ajouté les produits {_enumerer(ajoutes)} dans la "
            f"nouvelle commande : prévenir les rayons de l'anticipation supplémentaire.")
    if augmentes:
        phrases.append(
            f"Attention, le client a augmenté sa quantité de {_enumerer(augmentes)} dans la "
            f"nouvelle commande : prévenir les rayons de l'anticipation supplémentaire.")
    return phrases


_CIVILITES_LONGUES = {"M.": "Monsieur", "Mme": "Madame"}


def _telecharger_texte_archive_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, nom_fichier):
    """Contenu texte d'un fichier de GITHUB/Anticipation/archives/MM_AAAA/JJ_MM/
    (ecrit par anticipation_commandes.py), '' si le fichier ou un dossier
    parent n'existe pas encore."""
    def _sous_dossier(parent_id, nom):
        if not parent_id:
            return None
        res = drive_svc.files().list(
            q=(f"name='{nom}' and '{parent_id}' in parents "
               f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        return files[0]["id"] if files else None

    try:
        github_id = _sous_dossier("root", "GITHUB")
        anticipation_id = _sous_dossier(github_id, "Anticipation")
        archives_id = _sous_dossier(anticipation_id, "archives")
        mois_id = _sous_dossier(archives_id, dossier_mm_aaaa)
        subfolder_id = _sous_dossier(mois_id, dossier_jj_mm)
        if not subfolder_id:
            return ""

        res = drive_svc.files().list(
            q=f"name='{nom_fichier}' and '{subfolder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return ""
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=files[0]["id"]))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue().decode("utf-8", errors="replace")
    except Exception as e:
        print(f"    Lecture {nom_fichier} echouee : {e}")
        return ""


def _telecharger_numeros_archive_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, nom_fichier):
    """Ensemble des numeros d'un fichier de numeros separes par des virgules
    de GITHUB/Anticipation/archives/MM_AAAA/JJ_MM/ (vide s'il n'existe pas)."""
    contenu = _telecharger_texte_archive_jour(drive_svc, dossier_mm_aaaa, dossier_jj_mm, nom_fichier)
    return {c.strip() for c in contenu.strip().split(',') if c.strip()}


def _anticipation_envoyee_commande(drive_svc, numero, dossier_mm_aaaa, dossier_jj_mm):
    """Lignes anticipees de la commande telles qu'elles sont PARTIES dans
    l'anticipation du jour : bloc '#CDE:NUMERO' de
    bon_anticipation_envoye_JJ_MM.txt (archive par anticipation_commandes.py
    a chaque envoi). C'est la seule copie sure une fois l'anticipation
    envoyee : le bon individuel bon_anticipation_NUMERO.txt est alors mis a
    la corbeille (cf. _reinitialiser_dossier_jour_anticipation), ce qui
    laissait l'alerte "anticipee et annulee" sans aucun detail des produits
    (commande 55502542 du 28/09/2026, dont le filet mignon n'etait plus
    anticipe dans la commande de remplacement 55517264). '' si absent."""
    if not (numero and dossier_mm_aaaa and dossier_jj_mm):
        return ""
    contenu = _telecharger_texte_archive_jour(
        drive_svc, dossier_mm_aaaa, dossier_jj_mm,
        f"bon_anticipation_envoye_{dossier_jj_mm}.txt")
    lignes, dans_bloc = [], False
    for ligne in contenu.splitlines():
        if ligne.startswith("#CDE:"):
            dans_bloc = ligne[len("#CDE:"):].strip() == numero
            continue
        if dans_bloc and ligne.strip():
            lignes.append(ligne)
    return "\n".join(lignes) + "\n" if lignes else ""


def _telecharger_commandes_anticipation_envoyee(drive_svc, dossier_mm_aaaa, dossier_jj_mm):
    """Numeros reellement PARTIS par mail a l'equipe dans l'anticipation du jour
    (commandes_envoyées_JJ_MM.txt, ecrit par anticipation_commandes.py juste
    apres l'envoi du PDF). C'est la seule liste qui justifie une alerte en cas
    d'annulation : tant que l'anticipation n'a pas ete envoyee, personne n'a
    sorti les produits de la commande."""
    return _telecharger_numeros_archive_jour(
        drive_svc, dossier_mm_aaaa, dossier_jj_mm,
        f"commandes_envoyées_{dossier_jj_mm}.txt")


_JOURS_SEMAINE = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def _date_dossier(dossier_jj_mm, dossier_mm_aaaa):
    """'JJ/MM/AAAA' a partir des dossiers JJ_MM et MM_AAAA, '' si incomplet."""
    if not (dossier_jj_mm and dossier_mm_aaaa):
        return ""
    return f"{dossier_jj_mm[:2]}/{dossier_mm_aaaa.replace('_', '/')}"


def _date_livraison_commande(gmail_svc, numero):
    """Date de livraison/retrait 'JJ/MM/AAAA' de la commande, lue dans le sujet
    de son email de confirmation ('' si introuvable)."""
    if not numero:
        return ""
    _, dossier_jj_mm, dossier_mm_aaaa = _infos_email_original(gmail_svc, numero)
    return _date_dossier(dossier_jj_mm, dossier_mm_aaaa)


def _date_avec_jour(date_txt):
    """'10/11/2026' -> 'mardi 10/11/2026' (date inchangee si illisible)."""
    try:
        jour = datetime.strptime(date_txt, "%d/%m/%Y")
    except ValueError:
        return date_txt
    return f"{_JOURS_SEMAINE[jour.weekday()]} {date_txt}"


def _phrase_changement_jour(date_ancienne, date_nouvelle):
    """Phrase signalant que la commande de remplacement n'est pas prevue le
    meme jour que la commande anticipee ('' si meme jour ou date inconnue)."""
    if not (date_ancienne and date_nouvelle) or date_ancienne == date_nouvelle:
        return ""
    return (f"Attention, la nouvelle commande n'est pas prévue le même jour : "
            f"elle est prévue le {_date_avec_jour(date_nouvelle)} au lieu du "
            f"{_date_avec_jour(date_ancienne)}.")


def _envoyer_email_anticipation_annulee(gmail_svc, civilite, nom, prenom, num_ancien,
                                        num_nouveau=None, phrases_comparaison=None,
                                        date_ancienne="", date_nouvelle=""):
    """Alerte : la commande annulee (remplacee ou non) faisait partie d'une
    anticipation DEJA ENVOYEE par mail a l'equipe (cf.
    _alerter_si_commande_anticipee_annulee) — ses produits ont donc pu etre
    sortis en rayon avant l'annulation.

    phrases_comparaison : paragraphes issus de
    _phrases_comparaison_anticipation, qui disent aux rayons ce qu'ils doivent
    ranger et ce qu'ils doivent sortir en plus quand la commande de
    remplacement n'anticipe pas exactement les memes produits (ou qui disent
    que rien ne change, ou que le detail est introuvable).

    date_ancienne / date_nouvelle ('JJ/MM/AAAA') : dates prevues de la
    commande annulee et de sa commande de remplacement. Si elles different,
    le mail le signale (les produits sortis ne sont pas pour le meme jour).

    Envoye en HTML, un seul <p> par paragraphe : en text/plain, Gmail replie le
    corps a ~78 colonnes en inserant ses propres <br>, ce qui coupait les
    phrases en plein milieu a l'affichage."""
    from email.mime.text import MIMEText
    from html import escape
    destinataire = EMAIL_ANTICIPATION
    if not destinataire:
        return
    civilite_txt = _CIVILITES_LONGUES.get(civilite, "Monsieur/Madame")
    client = escape(" ".join(p for p in (civilite_txt, nom, prenom) if p))
    motif = (f"a été annulée et remplacée par la commande n°{num_nouveau}"
             if num_nouveau else "a été annulée")
    paragraphes = [
        "Bonjour,",
        (f"La commande de {client}, n°{num_ancien} {motif} et faisait partie de "
         f"l'anticipation déjà envoyée."),
        *[escape(p) for p in (
            [_phrase_changement_jour(date_ancienne, date_nouvelle)] if num_nouveau else [])
          if p],
        *[escape(p) for p in (phrases_comparaison or [])],
        "Merci d'être vigilant sur les produits de cette commande.",
        "Cordialement,<br>Erwan",
    ]
    corps = "<html><body>" + "".join(f"<p>{p}</p>" for p in paragraphes) + "</body></html>"
    try:
        msg = MIMEText(corps, "html", "utf-8")
        msg["to"] = destinataire
        if EMAIL_ANTICIPATION_2:
            msg["cc"] = EMAIL_ANTICIPATION_2
        msg["subject"] = "Attention commande anticipée et annulée"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email alerte anticipation annulee envoye pour cde {num_ancien}")
    except Exception as e:
        print(f"    Envoi email alerte anticipation annulee {num_ancien} echoue : {e}")


def _client_archive_bdc(drive_svc, numero):
    """(civilite, nom, prenom) lus dans l'archive BDC Drive de la commande,
    encore presente a ce stade (avant _supprimer_bdc_drive). ('', '', '') si
    l'archive est introuvable ou illisible."""
    pdf_path = _telecharger_bdc_archive_drive(drive_svc, numero)
    if not pdf_path:
        return "", "", ""
    try:
        pt = subprocess.run(["pdftotext", "-layout", pdf_path, "-"],
                            capture_output=True, text=True)
        if pt.stdout.strip():
            civilite, nom, prenom, _, _ = extraire_client_creneau_pdf(pt.stdout)
            return civilite, nom, prenom
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)
    return "", "", ""


# ---------------------------------------------------------------------------
# Alertes "commande anticipee et annulee" en attente de la commande de remplacement
# ---------------------------------------------------------------------------
# Fichier Drive GITHUB/Annulations/alerte_anticipation_NOUVEAU.txt : entetes
# 'cle=valeur' (dont l'ancien numero et le client), puis le marqueur
# _SEPARATEUR_ALERTE et le bon d'anticipation de la commande ANNULEE, seule
# copie encore disponible (son bon_anticipation_ANCIEN.txt est supprime de
# Drive dans la foulee par _supprimer_bons_drive). Nomme d'apres le NOUVEAU
# numero : c'est le traitement de la commande de remplacement qui le retrouve,
# complete l'alerte du comparatif des produits anticipes et l'envoie.
_PREFIXE_ALERTE_ANTICIPATION = "alerte_anticipation_"
_SEPARATEUR_ALERTE = "#ANTICIPATION"
# Au-dela, la commande de remplacement est consideree comme perdue (email de
# confirmation jamais recu) et l'alerte part sans comparatif : elle signale
# une anticipation deja sortie en rayon, elle ne peut pas rester en attente.
_DELAI_ALERTE_ANTICIPATION_MINUTES = 15


def _deposer_alerte_anticipation_en_attente(drive_svc, num_ancien, num_nouveau,
                                            civilite, nom, prenom, contenu_ancien,
                                            date_ancienne=""):
    """Met l'alerte en attente du traitement de la commande de remplacement.
    Retourne True si elle est bien deposee (ou deja presente), False sinon —
    a l'appelant, alors, d'alerter tout de suite sans comparatif."""
    folder_id = _dossier_annulations(drive_svc, creer=True)
    if not folder_id:
        return False
    nom_fichier = f"{_PREFIXE_ALERTE_ANTICIPATION}{num_nouveau}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom_fichier}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        if res.get("files"):
            print(f"    Alerte anticipation deja en attente pour cde {num_nouveau}.")
            return True
        entetes = {
            "ancien": num_ancien,
            "nouveau": num_nouveau,
            "civilite": civilite,
            "nom": nom,
            "prenom": prenom,
            "date_ancienne": date_ancienne,
            "horodatage": datetime.now(_TZ).isoformat(),
        }
        contenu = ("\n".join(f"{c}={v}" for c, v in entetes.items())
                   + f"\n{_SEPARATEUR_ALERTE}\n" + (contenu_ancien or ""))
        os.makedirs(WORK_DIR, exist_ok=True)
        chemin = os.path.join(WORK_DIR, nom_fichier)
        with open(chemin, "w", encoding="utf-8") as f:
            f.write(contenu)
        try:
            media = MediaFileUpload(chemin, mimetype="text/plain", resumable=False)
            drive_svc.files().create(
                body={"name": nom_fichier, "parents": [folder_id]},
                media_body=media, fields="id",
            ).execute()
        finally:
            if os.path.exists(chemin):
                os.remove(chemin)
        print(f"    Alerte anticipation de la cde {num_ancien} mise en attente du "
              f"traitement de la cde {num_nouveau}.")
        return True
    except Exception as e:
        print(f"    Mise en attente de l'alerte anticipation {num_ancien} echouee : {e}")
        return False


def _lire_alerte_anticipation_en_attente(drive_svc, num_nouveau):
    """(file_id, entetes, contenu_ancien) de l'alerte en attente pour cette
    commande de remplacement, (None, {}, '') s'il n'y en a pas."""
    folder_id = _dossier_annulations(drive_svc, creer=False)
    if not folder_id:
        return None, {}, ""
    nom_fichier = f"{_PREFIXE_ALERTE_ANTICIPATION}{num_nouveau}.txt"
    try:
        res = drive_svc.files().list(
            q=f"name='{nom_fichier}' and '{folder_id}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        if not files:
            return None, {}, ""
        return (files[0]["id"],) + _parser_alerte_anticipation(
            _telecharger_texte_drive(drive_svc, files[0]["id"]))
    except Exception as e:
        print(f"    Lecture de l'alerte anticipation en attente {num_nouveau} echouee : {e}")
        return None, {}, ""


def _parser_alerte_anticipation(contenu):
    """(entetes, contenu_ancien) d'un fichier alerte_anticipation_NOUVEAU.txt."""
    entetes, lignes_anticipation, dans_anticipation = {}, [], False
    for ligne in (contenu or "").splitlines():
        if not dans_anticipation:
            if ligne.strip() == _SEPARATEUR_ALERTE:
                dans_anticipation = True
                continue
            cle, _, valeur = ligne.partition("=")
            if cle.strip():
                entetes[cle.strip()] = valeur.strip()
        else:
            lignes_anticipation.append(ligne)
    return entetes, "\n".join(lignes_anticipation)


def _telecharger_texte_drive(drive_svc, file_id):
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=file_id))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue().decode("utf-8", errors="replace")


def _telecharger_anticipation_archive_drive(drive_svc, numero):
    """Contenu de bon_anticipation_NUMERO.txt archive sous GITHUB/Anticipation/ :
    filet quand la copie du dossier des bons a deja ete consommee (commande
    anticipee il y a plusieurs jours)."""
    nom = f"bon_anticipation_{numero}.txt"
    try:
        # Les copies a la corbeille comptent aussi, en dernier recours : une
        # fois l'anticipation du jour envoyee, le bon individuel y est
        # deplace (cf. _reinitialiser_dossier_jour_anticipation), et c'est
        # souvent la seule trace de ce qui a ete sorti en rayon.
        for trashed in ("false", "true"):
            res = drive_svc.files().list(
                q=f"name='{nom}' and trashed={trashed}",
                fields="files(id,parents)",
                orderBy="modifiedTime desc",
            ).execute()
            for f in res.get("files", []):
                if DRIVE_BONS_FOLDER_ID and DRIVE_BONS_FOLDER_ID in (f.get("parents") or []):
                    continue
                return _telecharger_texte_drive(drive_svc, f["id"])
    except Exception as e:
        print(f"    Lecture de l'anticipation archivee {numero} echouee : {e}")
    return ""


def _anticipation_commande(drive_svc, numero, contenu=""):
    """Bon d'anticipation de la commande, '' si elle n'anticipe rien : la copie
    deja en main si on l'a, sinon le dossier des bons, sinon l'archive."""
    return (contenu
            or _telecharger_anticipation_drive(drive_svc, numero)
            or _telecharger_anticipation_archive_drive(drive_svc, numero))


def _envoyer_alerte_anticipation_en_attente(drive_svc, gmail_svc, file_id, entetes,
                                            contenu_ancien, contenu_nouveau):
    """Envoie l'alerte mise en attente, completee du comparatif des produits
    anticipes, puis supprime le fichier d'attente (une alerte, une fois)."""
    num_ancien = entetes.get("ancien", "")
    num_nouveau = entetes.get("nouveau", "")
    if not num_ancien:
        print("    Alerte anticipation en attente illisible (ancien numero absent), ignoree.")
    else:
        _envoyer_email_anticipation_annulee(
            gmail_svc, entetes.get("civilite", ""), entetes.get("nom", ""),
            entetes.get("prenom", ""), num_ancien, num_nouveau or None,
            _phrases_comparaison_anticipation(contenu_ancien, contenu_nouveau),
            date_ancienne=entetes.get("date_ancienne", ""),
            date_nouvelle=_date_livraison_commande(gmail_svc, num_nouveau))
    try:
        drive_svc.files().update(fileId=file_id, body={"trashed": True}).execute()
    except Exception as e:
        print(f"    Suppression de l'alerte anticipation en attente {num_nouveau} echouee : {e}")


def _traiter_alerte_anticipation_en_attente(drive_svc, gmail_svc, numero, contenu_anticipation):
    """Appele apres la generation du bon d'anticipation de la commande numero :
    si une commande annulee attendait ce remplacement pour que son alerte
    "anticipee et annulee" puisse dire aux rayons ce qui est a retourner et ce
    qui est a sortir en plus, c'est maintenant. contenu_anticipation est vide
    quand la nouvelle commande n'a aucun produit anticipable : tout ce qui
    avait ete sorti pour l'ancienne est alors a retourner en rayon."""
    file_id, entetes, contenu_ancien = _lire_alerte_anticipation_en_attente(drive_svc, numero)
    if not file_id:
        return
    print(f"    Alerte anticipation en attente trouvee pour la cde {numero} "
          f"(remplace {entetes.get('ancien', '?')}) : envoi avec le comparatif.")
    _envoyer_alerte_anticipation_en_attente(
        drive_svc, gmail_svc, file_id, entetes, contenu_ancien, contenu_anticipation)


def _purger_alertes_anticipation_en_attente(drive_svc, gmail_svc, numeros_en_cours=()):
    """Filet : une alerte dont la commande de remplacement n'est toujours pas
    traitee au bout de _DELAI_ALERTE_ANTICIPATION_MINUTES part sans comparatif
    (avec celui qu'on peut encore reconstituer si son bon d'anticipation est
    finalement apparu sur Drive). Sans cela, une confirmation jamais recue
    ferait disparaitre purement et simplement une alerte sur des produits deja
    sortis en rayon.

    numeros_en_cours : commandes sur le point d'etre traitees dans ce run.
    Leur alerte, meme expiree, attend encore quelques secondes : elle partira
    completee depuis traiter_commande_pdf."""
    folder_id = _dossier_annulations(drive_svc, creer=False)
    if not folder_id:
        return
    try:
        res = drive_svc.files().list(
            q=(f"'{folder_id}' in parents and name contains "
               f"'{_PREFIXE_ALERTE_ANTICIPATION}' and trashed=false"),
            fields="files(id,name)",
        ).execute()
        fichiers = res.get("files", [])
    except Exception as e:
        print(f"  Lecture des alertes anticipation en attente echouee : {e}")
        return

    limite = datetime.now(_TZ) - timedelta(minutes=_DELAI_ALERTE_ANTICIPATION_MINUTES)
    for f in fichiers:
        if not f.get("name", "").startswith(_PREFIXE_ALERTE_ANTICIPATION):
            continue
        try:
            entetes, contenu_ancien = _parser_alerte_anticipation(
                _telecharger_texte_drive(drive_svc, f["id"]))
            horodatage = datetime.fromisoformat(entetes.get("horodatage", ""))
            if horodatage.tzinfo is None:
                horodatage = horodatage.replace(tzinfo=_TZ)
        except Exception:
            # Fichier illisible ou sans horodatage exploitable : on l'envoie
            # plutot que de le laisser indefiniment sur Drive.
            horodatage = None
        if horodatage and horodatage > limite:
            continue
        num_nouveau = entetes.get("nouveau", "")
        if num_nouveau and num_nouveau in numeros_en_cours:
            continue
        print(f"  Commande de remplacement {num_nouveau or '?'} toujours pas traitee : "
              f"envoi de l'alerte anticipation restee en attente.")
        contenu_nouveau = (_anticipation_commande(drive_svc, num_nouveau)
                           if num_nouveau else "")
        _envoyer_alerte_anticipation_en_attente(
            drive_svc, gmail_svc, f["id"], entetes, contenu_ancien, contenu_nouveau)


# L'alerte "Attention commande anticipee et annulee" ne concerne que les
# commandes initialement prevues le jour meme, modifiees avant cette heure :
# au-dela (ou pour une commande d'un autre jour), les produits sortis ont deja
# ete traites et le mail n'a plus d'objet (cde 57184414 du 07/11/2026,
# remplacee le 13/11 : alerte recue une semaine apres).
_HEURE_LIMITE_ALERTE_ANTICIPATION = 18


def _maintenant():
    return datetime.now(_TZ)


def _alerte_anticipation_annulee_dans_les_temps(date_prevue):
    """True si la commande annulee etait prevue aujourd'hui ('JJ/MM/AAAA') et
    que la modification a lieu avant _HEURE_LIMITE_ALERTE_ANTICIPATION."""
    maintenant = _maintenant()
    return (date_prevue == maintenant.strftime("%d/%m/%Y")
            and maintenant.hour < _HEURE_LIMITE_ALERTE_ANTICIPATION)


def _alerter_si_commande_anticipee_annulee(drive_svc, gmail_svc, num_ancien, dossier_jj_mm,
                                            dossier_mm_aaaa, num_nouveau=None,
                                            contenu_ancien="", commandes_envoyees=None):
    """Alerte par email, avec le nom du client (extrait de l'archive BDC, encore
    presente sur Drive a ce stade, avant sa suppression par
    _supprimer_bdc_drive), UNIQUEMENT si la commande annulee (remplacee ou non,
    num_ancien) figurait dans l'anticipation du jour dossier_jj_mm/dossier_mm_aaaa
    (sa date de livraison reelle, cf. _infos_email_original — pas
    necessairement aujourd'hui) DEJA ENVOYEE par mail a l'equipe
    (commandes_envoyées_JJ_MM.txt).

    Ce n'est pas la meme chose que de figurer dans le brouillon du jour
    (commandes_anticipées_JJ_MM.txt) : tant que l'anticipation n'est pas
    partie, personne n'a sorti les produits, la commande est simplement
    retiree du brouillon en silence et l'alerte n'aurait aucun objet — c'est
    le mail inutile que recevait l'equipe pour toute commande annulee le jour
    meme de son arrivee, avant l'envoi de l'anticipation.

    commandes_envoyees : liste deja lue par l'appelant (qui s'en sert pour la
    meme decision sur le mail "anticipation renouvelee"), pour ne pas
    retelecharger le fichier ; None = la lire ici."""
    if commandes_envoyees is None:
        commandes_envoyees = _telecharger_commandes_anticipation_envoyee(
            drive_svc, dossier_mm_aaaa, dossier_jj_mm)
    if num_ancien not in commandes_envoyees:
        return
    if not _alerte_anticipation_annulee_dans_les_temps(
            _date_dossier(dossier_jj_mm, dossier_mm_aaaa)):
        print(f"    Cde {num_ancien} (anticipation du {dossier_jj_mm}) : pas prevue "
              f"aujourd'hui ou modification apres {_HEURE_LIMITE_ALERTE_ANTICIPATION}h, "
              f"pas d'alerte anticipation annulee.")
        return

    print(f"    ATTENTION : commande {num_ancien} annulee faisait partie de "
          f"l'anticipation du {dossier_jj_mm} deja envoyee !")

    civilite, nom, prenom = _client_archive_bdc(drive_svc, num_ancien)

    if not num_nouveau:
        _envoyer_email_anticipation_annulee(gmail_svc, civilite, nom, prenom, num_ancien)
        return

    # Commande remplacee : l'equipe a besoin de savoir, produit par produit, ce
    # qui est a remettre en rayon et ce qui est a sortir en plus. Encore
    # faut-il connaitre l'anticipation de la commande de remplacement : elle
    # n'existe que si celle-ci a deja ete traitee — or traiter_modifications_clients
    # tourne AVANT telecharger_bons_email dans main(), donc le plus souvent la
    # nouvelle commande n'est traitee que quelques lignes (ou quelques runs)
    # plus tard. Dans ce cas l'alerte est mise en attente et partira
    # completee, depuis traiter_commande_pdf.
    contenu_ancien = (_anticipation_commande(drive_svc, num_ancien, contenu_ancien)
                      or _anticipation_envoyee_commande(
                          drive_svc, num_ancien, dossier_mm_aaaa, dossier_jj_mm))
    date_ancienne = _date_dossier(dossier_jj_mm, dossier_mm_aaaa)
    contenu_nouveau = _anticipation_commande(drive_svc, num_nouveau)
    if contenu_nouveau or _commande_deja_traitee(drive_svc, num_nouveau):
        _envoyer_email_anticipation_annulee(
            gmail_svc, civilite, nom, prenom, num_ancien, num_nouveau,
            _phrases_comparaison_anticipation(contenu_ancien, contenu_nouveau),
            date_ancienne=date_ancienne,
            date_nouvelle=_date_livraison_commande(gmail_svc, num_nouveau))
        return

    if _deposer_alerte_anticipation_en_attente(
            drive_svc, num_ancien, num_nouveau, civilite, nom, prenom, contenu_ancien,
            date_ancienne=date_ancienne):
        return

    # Mise en attente impossible (Drive indisponible) : l'alerte part quand
    # meme, sans le comparatif — mieux vaut un mail incomplet que pas de mail.
    _envoyer_email_anticipation_annulee(
        gmail_svc, civilite, nom, prenom, num_ancien, num_nouveau,
        date_ancienne=date_ancienne,
        date_nouvelle=_date_livraison_commande(gmail_svc, num_nouveau))


def _envoyer_email_anticipation(gmail_svc, numero, contenu):
    """Envoie le contenu du bon d'anticipation supprime par email, pour que
    l'equipe sache quels produits deja sortis en rayon correspondent a la
    commande annulee/remplacee.

    A n'appeler que si l'anticipation du jour de livraison est DEJA PARTIE par
    mail (cf. _telecharger_commandes_anticipation_envoyee) : sinon personne n'a
    rien sorti et ce mail n'a aucun objet."""
    from email.mime.text import MIMEText
    destinataire = EMAIL_ANTICIPATION
    sujet = f"Commande {numero} - anticipation renouvelee"
    try:
        msg = MIMEText(contenu, "plain", "utf-8")
        msg["to"] = destinataire
        msg["subject"] = sujet
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email anticipation envoye pour cde {numero}")
    except Exception as e:
        print(f"    Envoi email anticipation {numero} echoue : {e}")

def _envoyer_email_anomalie_bon(gmail_svc, numero, lignes_invalides):
    """Alerte par email quand un bon de prepa contient des lignes mal formees."""
    from email.mime.text import MIMEText
    destinataire = EMAIL_ANTICIPATION
    if not destinataire:
        return
    details = '\n'.join(
        f"  ligne {i} ({nb} sep.) : {l[:150]}"
        for i, nb, l in lignes_invalides
    )
    corps = (
        f"Bonjour,\n\n"
        f"Le bon de preparation de la commande {numero} contient "
        f"{len(lignes_invalides)} ligne(s) avec un nombre de separateurs incorrect "
        f"(attendu : 14).\n\n"
        f"Detail :\n{details}\n\n"
        f"Le fichier a quand meme ete uploade mais pourrait faire planter l'appli.\n"
    )
    try:
        msg = MIMEText(corps, "plain", "utf-8")
        msg["to"] = destinataire
        msg["subject"] = f"Commande {numero} - bon de prepa invalide"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email anomalie envoye pour cde {numero}")
    except Exception as e:
        print(f"    Envoi email anomalie {numero} echoue : {e}")

_SUJET_BON_ABSENT = "AUCUN bon de prepa genere"


def _alerte_bon_absent_deja_envoyee(gmail_svc, numero):
    """Vrai si une alerte 'aucun bon de prepa' est deja partie pour cette
    commande (recherche dans les messages envoyes)."""
    try:
        res = gmail_svc.users().messages().list(
            userId='me',
            q=f'in:sent subject:"{_SUJET_BON_ABSENT}" "{numero}"',
            maxResults=1).execute()
        return bool(res.get('messages', []))
    except Exception as e:
        print(f"    Recherche d'une alerte deja envoyee pour {numero} echouee : {e}")
        return False


def _envoyer_email_bon_absent(gmail_svc, numero, motif, detail=""):
    """Alerte par email quand une commande a ete traitee sans qu'aucun bon de
    prepa n'en sorte.

    Sans elle, l'echec est totalement silencieux : le bon de commande est
    archive sur Drive avant la generation et l'email de confirmation est
    libellise des son telechargement, si bien que la commande n'est jamais
    reprise, que le workflow reste vert et que l'absence du bon ne se
    remarque qu'au moment de preparer la commande. C'est ce qui s'est passe
    les 14 et 15/09/2026 : le binaire de generation plantait (SIGSEGV) sur
    certaines commandes apres une mise a jour de gencod_nomenclatures.csv, et
    une vingtaine de commandes du 15/09 ont disparu sans le moindre signal.

    `motif` resume la cause (plantage du binaire, bon vide, PDF illisible,
    config d'adressage indisponible, upload Drive echoue) et `detail` porte la
    sortie technique utile au diagnostic.

    Une seule alerte par commande : un bon depose a la main dont la generation
    echoue reste dans le dossier de depot et est repris a chaque run (toutes
    les minutes en journee), ce qui enverrait sinon une alerte par minute. Le
    garde-fou est la recherche de l'alerte deja envoyee dans les messages
    envoyes — si cette recherche echoue, l'alerte part quand meme (un doublon
    vaut mieux qu'une commande perdue en silence)."""
    from email.mime.text import MIMEText
    destinataire = EMAIL_ANTICIPATION
    if not destinataire:
        return False
    if _alerte_bon_absent_deja_envoyee(gmail_svc, numero):
        print(f"    Alerte bon absent deja envoyee pour cde {numero} : pas de relance.")
        return False
    corps = (
        f"Bonjour,\n\n"
        f"La commande {numero} a ete traitee mais aucun bon de preparation "
        f"n'a ete genere : elle n'apparaitra donc pas dans l'appli de prepa.\n\n"
        f"Cause : {motif}\n"
    )
    if detail:
        corps += f"\nDetail :\n{detail}\n"
    corps += (
        f"\nLe bon de commande reste archive sur Drive dans BDC/<mois>/<jour>/ : "
        f"pour reprendre la commande, deposer une copie de "
        f"BonDeCommande_{numero}.pdf dans le dossier Drive "
        f"'{DOSSIER_TRAITEMENT_MANUEL}' (elle sera retraitee au run suivant).\n"
    )
    try:
        msg = MIMEText(corps, "plain", "utf-8")
        msg["to"] = destinataire
        msg["subject"] = f"Commande {numero} - {_SUJET_BON_ABSENT}"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    ALERTE bon absent envoyee pour cde {numero}")
        return True
    except Exception as e:
        print(f"    Envoi alerte bon absent {numero} echoue : {e}")
        return False

_SUJET_CLE_LIVRAISON = "cle livraison_spreadsheet_id absente de config.json"


def _alerter_cle_livraison_manquante(gmail_svc):
    """Une alerte par jour au plus quand config.json n'a pas l'ID du classeur
    LIVRAISON DRIVE : les bons sont generes, mais aucune livraison n'est
    inscrite (ni km, ni promotion EN ATTENTE) tant que la cle manque."""
    from email.mime.text import MIMEText
    if not EMAIL_ANTICIPATION:
        return
    try:
        deja = gmail_svc.users().messages().list(
            userId="me", q=f'in:sent subject:"{_SUJET_CLE_LIVRAISON}" newer_than:1d',
            maxResults=1).execute().get("messages")
        if deja:
            return
        msg = MIMEText(
            "Bonjour,\n\nLa cle « livraison_spreadsheet_id » est absente de config.json "
            "(dossier Drive de config). Les bons de preparation sont generes normalement, "
            "mais les commandes en LIVRAISON ne sont plus inscrites dans LIVRAISON DRIVE "
            "(ni km Shopopop, ni promotion EN ATTENTE).\n\nAjouter la cle avec l'ID du "
            "classeur, puis relancer les commandes concernees si besoin.\n",
            "plain", "utf-8")
        msg["to"] = EMAIL_ANTICIPATION
        msg["subject"] = f"ALERTE aut_prep - {_SUJET_CLE_LIVRAISON}"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print("    Alerte cle livraison manquante envoyee.")
    except Exception as e:
        print(f"    Alerte cle livraison manquante echouee : {e}")


def _envoyer_email_km_manquant(gmail_svc, numero, nom, prenom, date_cde_str):
    """Alerte par email quand la distance (colonne km) n'a definitivement pas
    pu etre recuperee sur Shopopop pour une commande LIVRAISON (identifiants/
    site Shopopop indisponibles, ou destinataire introuvable dans les
    livraisons programmees) — a completer a la main dans LIVRAISON DRIVE 2026.

    Appelee uniquement par livraison_drive.signaler_km_manquants, quand la
    distance manque encore quelques minutes apres l'inscription de la
    commande : envoyer l'alerte des le premier echec reviendrait a demander
    une saisie manuelle pour un km que les retentatives des minutes suivantes
    recuperent le plus souvent. Retourne True si l'email est parti (l'appelant
    ne marque la commande comme signalee que dans ce cas)."""
    from email.mime.text import MIMEText
    destinataire = EMAIL_ANTICIPATION
    if not destinataire:
        return False
    # Le n° de commande peut manquer sur une vieille ligne du classeur saisie
    # a la main : le nom et la date suffisent alors a retrouver la ligne.
    libelle_cde = numero or "(n° inconnu)"
    corps = (
        f"Bonjour,\n\n"
        f"Le nombre de km n'a pas pu etre recupere sur Shopopop pour la commande "
        f"{libelle_cde} ({nom} {prenom}, livraison du {date_cde_str}).\n\n"
        f"Merci de completer la colonne km a la main dans LIVRAISON DRIVE 2026 : "
        f"la cellule concernee y est surlignee en orange (surlignage a effacer "
        f"une fois la distance saisie).\n"
    )
    try:
        msg = MIMEText(corps, "plain", "utf-8")
        msg["to"] = destinataire
        msg["subject"] = f"Commande {libelle_cde} - km Shopopop non renseigne"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email km manquant envoye pour cde {numero}")
        return True
    except Exception as e:
        print(f"    Envoi email km manquant {numero} echoue : {e}")
        return False

def _envoyer_email_km_recupere(gmail_svc, numero, nom, prenom, km):
    """Leve l'alerte "km Shopopop non renseigne" envoyee pour une commande
    dont la distance a finalement ete recuperee par une retentative : la
    saisie manuelle demandee n'a plus lieu d'etre, et le surlignage orange de
    la cellule a ete retire. Appelee uniquement par
    livraison_drive.signaler_km_manquants."""
    from email.mime.text import MIMEText
    destinataire = EMAIL_ANTICIPATION
    if not destinataire:
        return False
    libelle_cde = numero or "(n° inconnu)"
    corps = (
        f"Bonjour,\n\n"
        f"Finalement, le nombre de km a bien ete recupere sur Shopopop pour la "
        f"commande {libelle_cde} ({nom} {prenom}) : {km} km.\n\n"
        f"Rien a saisir a la main, l'alerte precedente est sans objet : la "
        f"colonne km de LIVRAISON DRIVE 2026 est renseignee et le surlignage "
        f"orange a ete retire.\n"
    )
    try:
        msg = MIMEText(corps, "plain", "utf-8")
        msg["to"] = destinataire
        msg["subject"] = f"Commande {libelle_cde} - km Shopopop finalement recupere"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email km finalement recupere envoye pour cde {numero}")
        return True
    except Exception as e:
        print(f"    Envoi email km recupere {numero} echoue : {e}")
        return False

# Creneaux ou part l'anticipation du matin (heure de Paris, bornes incluses a
# la minute) : du lundi au vendredi 5h59-6h05, le samedi 4h59-5h05. Une
# commande du jour arrivee dans ce creneau peut avoir ete assemblee juste
# apres l'envoi (29/10/2026, cde 56826337 : email a 6h00:02, anticipation
# partie a 6h00:11, bon genere a 6h00:35) et manquer dans le PDF envoye.
_CRENEAUX_ENVOI_MATIN = {
    **{jour: ((5, 59), (6, 5)) for jour in range(5)},   # lundi..vendredi
    5: ((4, 59), (5, 5)),                               # samedi
}


def _dans_creneau_envoi_matin(dt):
    """True si dt (datetime Paris) tombe dans le creneau d'envoi de
    l'anticipation du matin de son jour (cf. _CRENEAUX_ENVOI_MATIN)."""
    creneau = _CRENEAUX_ENVOI_MATIN.get(dt.weekday())
    if not creneau:
        return False
    (h1, m1), (h2, m2) = creneau
    return (h1, m1) <= (dt.hour, dt.minute) <= (h2, m2)


# Heure limite (Paris) de reception d'une commande du jour pour l'ajouter
# encore a l'anticipation : passe cette heure, l'anticipation du matin de ce
# jour est deja partie (ou en passe de l'etre, cf. _CRENEAUX_ENVOI_MATIN) et
# n'est relancee qu'une fois dans la journee - y integrer une commande arrivee
# apres ne servirait donc a rien.
_HEURES_LIMITE_ANTICIPATION_JOUR = {
    **{jour: (6, 15) for jour in range(5)},   # lundi..vendredi
    5: (5, 15),                               # samedi
}


def _trop_tard_pour_anticipation_jour(dossier_jj_mm, dossier_mm_aaaa, dt_reception=None):
    """True si dossier_jj_mm/dossier_mm_aaaa designent le jour meme et que
    dt_reception (reception de la commande, Paris ; maintenant par defaut) est
    posterieure a l'heure limite de ce jour de la semaine (cf.
    _HEURES_LIMITE_ANTICIPATION_JOUR)."""
    dt_reception = dt_reception or datetime.now(_TZ)
    if (dossier_jj_mm, dossier_mm_aaaa) != (dt_reception.strftime("%d_%m"),
                                             dt_reception.strftime("%m_%Y")):
        return False
    limite = _HEURES_LIMITE_ANTICIPATION_JOUR.get(dt_reception.weekday())
    if not limite:
        return False
    return (dt_reception.hour, dt_reception.minute) > limite


# Rayons repris dans le PDF d'anticipation (RAYONS_LETTRE d'anticipation_commandes) :
# lettre = dernier champ d'une ligne de bon_anticipation. Les autres rayons
# (ex. F fromage a la coupe) ne sont pas de l'anticipation.
RAYONS_ANTICIPATION = frozenset("ABCDG")


def _lignes_rayons_anticipation(contenu):
    """Lignes de bon_anticipation dont le rayon est repris dans le PDF."""
    return "".join(l for l in (contenu or "").splitlines(keepends=True)
                   if l.strip() and l.rstrip("\r\n").split(";")[-1].strip().upper()
                   in RAYONS_ANTICIPATION)


def _alerter_si_arrivee_pendant_envoi_matin(gmail_svc, numero, contenu_anticipation,
                                            dossier_jj_mm, dossier_mm_aaaa, dt_reception):
    """Mail de secours : la commande `numero`, a anticiper le jour meme, est
    arrivee pendant le creneau d'envoi de l'anticipation du matin — ses
    produits ne sont peut-etre pas dans l'anticipation envoyee. Rien n'est
    envoye pour une commande d'un autre jour (son anticipation n'est pas
    encore partie) ni sans heure de reception (bon depose a la main). Seuls
    les produits des rayons de l'anticipation comptent (03/11/2026 : mail
    parti pour un cheddar du rayon F, absent du PDF d'anticipation)."""
    contenu_anticipation = _lignes_rayons_anticipation(contenu_anticipation)
    if not dt_reception or not contenu_anticipation.strip() or not EMAIL_ANTICIPATION:
        return False
    if (dossier_jj_mm, dossier_mm_aaaa) != (dt_reception.strftime("%d_%m"),
                                             dt_reception.strftime("%m_%Y")):
        return False
    if not _dans_creneau_envoi_matin(dt_reception):
        return False
    from email.mime.text import MIMEText
    produits = "\n".join(
        f"  - {libelle} x{_formater_qte(qte)}"
        for libelle, qte in _quantites_anticipation(contenu_anticipation).values())
    jour = dossier_jj_mm.replace('_', '/')
    corps = (
        f"Bonjour,\n\n"
        f"La commande {numero} est arrivee a {dt_reception.strftime('%Hh%M:%S')}, "
        f"pendant l'envoi de l'anticipation du {jour} : son anticipation n'est "
        f"peut-etre pas dans l'anticipation envoyee.\n\n"
        f"Produits a anticiper :\n{produits}\n"
    )
    try:
        msg = MIMEText(corps, "plain", "utf-8")
        msg["to"] = EMAIL_ANTICIPATION
        if EMAIL_ANTICIPATION_2:
            msg["cc"] = EMAIL_ANTICIPATION_2
        msg["subject"] = (f"Anticipation {jour} - commande {numero} peut-etre absente")
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"    Email commande arrivee pendant l'envoi du matin envoye (cde {numero})")
        return True
    except Exception as e:
        print(f"    Envoi email commande arrivee pendant l'envoi du matin {numero} echoue : {e}")
        return False


def extraire_articles_produits_pdf(texte):
    """Extrait (nb_articles, nb_produits) depuis les premieres lignes du PDF."""
    articles = produits = None
    for ligne in texte.splitlines()[:40]:
        if articles is None:
            m = re.search(r'(\d+)\s+articles?', ligne, re.IGNORECASE)
            if m:
                articles = int(m.group(1))
        if produits is None:
            m = re.search(r'(\d+)\s+produits?', ligne, re.IGNORECASE)
            if m:
                produits = int(m.group(1))
        if articles is not None and produits is not None:
            break
    return articles, produits

_RE_CLIENT = re.compile(r'\b(M\.|Mme)\s+([A-Za-zÀ-ÿ\'\-]+(?: [A-Za-zÀ-ÿ\'\-]+){0,3})')
_RE_DATE = re.compile(
    r'\b(?:LUNDI|MARDI|MERCREDI|JEUDI|VENDREDI|SAMEDI|DIMANCHE)\s+(\d{2}/\d{2}/\d{4})')
_RE_CRENEAU = re.compile(r'\b(\d{1,2}h\d{2}\s*-\s*\d{1,2}h\d{2})\b')

def extraire_client_creneau_pdf(texte):
    """Extrait (civilite, nom, prenom, date, creneau) depuis le bon d'encaissement
    (pdftotext -layout) : civilite/nom/prenom sur la ligne client (ex. 'M. MARTIN
    PAUL' ou 'Mme DUPONT DURAND MARIE' - dernier mot = prenom, le reste =
    nom) ; date et creneau dans l'encadre jour de retrait/livraison (ex. 'VENDREDI
    14/08/2026' et '10h30 - 11h00'), sur des lignes distinctes du fait de la mise
    en colonnes (recherches independantes)."""
    civilite = nom = prenom = date_cde = creneau = ""
    m_client = _RE_CLIENT.search(texte)
    if m_client:
        civilite = m_client.group(1)
        mots = m_client.group(2).split(' ')
        prenom = mots[-1]
        nom = ' '.join(mots[:-1])
        confidentiel.masquer(nom, prenom)
    m_date = _RE_DATE.search(texte)
    if m_date:
        date_cde = m_date.group(1)
    m_creneau = _RE_CRENEAU.search(texte)
    if m_creneau:
        creneau = re.sub(r'\s+', ' ', m_creneau.group(1))
    return civilite, nom, prenom, date_cde, creneau

def log_ecart_drive(drive_svc, numero, articles_pdf, produits_pdf, articles_gen, produits_gen):
    ligne = (f"{datetime.now(_TZ).strftime('%Y-%m-%d %H:%M')} | cde {numero} | "
             f"PDF : {articles_pdf} art. / {produits_pdf} pdt. | "
             f"genere : {articles_gen} art. / {produits_gen} pdt.\n")
    print(f"  ECART articles/produits : {ligne.strip()}")
    try:
        res = drive_svc.files().list(
            q=f"name='{LOG_CONTROLE_FILENAME}' and '{DRIVE_BONS_FOLDER_ID}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        existing = res.get("files", [])
        contenu = ""
        if existing:
            buf = io.BytesIO()
            dl = MediaIoBaseDownload(buf, drive_svc.files().get_media(fileId=existing[0]["id"]))
            done = False
            while not done:
                _, done = dl.next_chunk()
            contenu = buf.getvalue().decode("utf-8", errors="replace")
        contenu += ligne
        with tempfile.NamedTemporaryFile(mode="w", suffix=".log",
                                         delete=False, encoding="utf-8") as f:
            f.write(contenu)
            tmp = f.name
        try:
            media = MediaFileUpload(tmp, mimetype="text/plain", resumable=False)
            if existing:
                drive_svc.files().update(
                    fileId=existing[0]["id"], media_body=media).execute()
            else:
                drive_svc.files().create(
                    body={"name": LOG_CONTROLE_FILENAME, "parents": [DRIVE_BONS_FOLDER_ID]},
                    media_body=media, fields="id",
                ).execute()
        finally:
            os.remove(tmp)
    except Exception as e:
        print(f"    Log ecart Drive echoue : {e}")

LOCK_FILE = os.path.expanduser("~/.auto_prepa.lock")

def main():
    # Prechauffage (relais du telephone, PREPA_PRECHARGE) : tout ce qui ne
    # depend pas de la commande est fait AVANT son arrivee, hors verrou ; le
    # run attend ensuite le signal de depart sur l'entree standard.
    creds = _prechauffer() if os.environ.get("PREPA_PRECHARGE") else None

    lock_f = open(LOCK_FILE, 'w')
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except IOError:
        print("Une autre instance est deja en cours d'execution.")
        sys.exit(0)

    try:
        _main(creds)
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()

def _charger_config(drive_svc):
    """Charge config.json depuis DRIVE_CONFIG_FOLDER_ID et initialise les globals."""
    global DRIVE_BONS_FOLDER_ID, DRIVE_PC_BONS_FOLDER_ID, DRIVE_BDC_FOLDER_ID, EMAIL_ANTICIPATION, EMAIL_ANTICIPATION_2, LIVRAISON_SPREADSHEET_ID
    global AVOIR_SPREADSHEET_ID
    if not DRIVE_CONFIG_FOLDER_ID:
        print("ERREUR : secret DRIVE_CONFIG_FOLDER_ID manquant.")
        sys.exit(1)
    try:
        contenu = _lire_config_drive(drive_svc, "config.json")
        if contenu is None:
            print("ERREUR : config.json introuvable dans le dossier Drive config.")
            sys.exit(1)
        cfg = confidentiel.masquer_config(json.loads(contenu.decode()))
        DRIVE_BONS_FOLDER_ID = cfg["drive_bons_folder_id"]
        DRIVE_PC_BONS_FOLDER_ID = str(cfg.get("drive_pc_bons_folder_id", "") or "").strip()
        DRIVE_BDC_FOLDER_ID  = cfg["drive_bdc_folder_id"]
        EMAIL_ANTICIPATION   = cfg.get("email_destinataire", "")
        EMAIL_ANTICIPATION_2 = cfg.get("email_destinataire_2", "")
        AVOIR_SPREADSHEET_ID = str(cfg.get("avoir_spreadsheet_id", "") or "").strip()
        # Pas d'arret si la cle manque : la preparation des commandes ne doit
        # pas dependre du classeur LIVRAISON. Les etapes livraison sont alors
        # sautees et une alerte part (une fois par jour, cf. _main).
        LIVRAISON_SPREADSHEET_ID = str(cfg.get("livraison_spreadsheet_id", "") or "").strip()
        if not LIVRAISON_SPREADSHEET_ID:
            print("ERREUR : cle « livraison_spreadsheet_id » absente de config.json : "
                  "LIVRAISON DRIVE non renseigne, les bons sont quand meme generes.")
    except Exception as e:
        print(f"ERREUR chargement config Drive : {e}")
        sys.exit(1)

def traiter_commande_pdf(drive_svc, gmail_svc, sheets_svc, pdf, dossier_jj_mm, dossier_mm_aaaa,
                          heure_cron, shopopop_token, shopopop_drive_id, shopopop_connecte):
    """Traite la commande puis archive son PDF dans Drive BDC/MM_AAAA/JJ_MM.

    L'archivage (≈ 2,5 s) se faisait avant la generation : il ne retardait
    que la mise a disposition du bon. Il a lieu desormais apres, dans tous
    les cas (succes, echec, exception), comme avant."""
    try:
        return _traiter_commande_pdf(
            drive_svc, gmail_svc, sheets_svc, pdf, dossier_jj_mm, dossier_mm_aaaa,
            heure_cron, shopopop_token, shopopop_drive_id, shopopop_connecte)
    finally:
        cache_path = os.path.join(CACHE_DIR, pdf)
        if dossier_jj_mm and os.path.exists(cache_path):
            archiver_pdf_drive(drive_svc, cache_path, dossier_jj_mm, dossier_mm_aaaa,
                               bon_genere=pdf in _BONS_GENERES)


# Fichiers ecrits par le moteur de generation dans WORK_DIR (nettoyes avant
# chaque generation, sauvegardes avant une regeneration apres zonage).
FICHIERS_MOTEUR = [
    "bon_prepa.txt", "bon_anticipation.txt",
    "bon_prepa_NEW.txt", "bon_prepa_dlc.txt",
    "bon_encaissement.pdf", "bon_encaissement.csv", "bon_encaissement_NEW.csv",
    "base_client.txt", "tri_cde.txt", "tri_heures.txt",
    "tmp", "tmp2", "tmp_NEW", "temp", "gentemp.txt", "temp_lib.txt",
]

# Gencods (normalises sur 13 chiffres) de la copie locale de
# gencod_nomenclatures.csv, lus une seule fois par run (cf. _zoner_fruits_legumes).
_NOMENCLATURES_LOCALES = None


def _zoner_fruits_legumes(chemin_bon):
    """Fruits/legumes nouveaux d'un bon (non adresses, sans nomenclature,
    classes avec confiance par arbitrage_fruits_legumes) : ajoute leur code
    de nomenclature fruits (R) ou legumes (S) a la copie LOCALE de
    gencod_nomenclatures.csv (WORK_DIR, rien n'est ecrit sur Drive : la
    routine du soir s'en charge), pour que la regeneration du bon les place
    tout de suite dans leur zone. Retourne [(gencod, libelle, code)] ajoutes.
    Ne leve jamais : un echec laisse simplement le bon tel quel."""
    global _NOMENCLATURES_LOCALES
    afl = arbitrage_fruits_legumes
    try:
        with open(chemin_bon, encoding='utf-8', errors='replace') as f:
            produits = adresses_inconnues.extraire_produits_non_adresses(f.readlines())
        # Filtre rapide avant de lire les 15 Mo de nomenclatures.
        produits = [p for p in produits if afl.classifier_fruit_legume(p[1])[0]]
        if not produits:
            return []
        chemin_nomencl = os.path.join(WORK_DIR, "gencod_nomenclatures.csv")
        with open(chemin_nomencl, 'rb') as f:
            brut = f.read()
        if _NOMENCLATURES_LOCALES is None:
            _NOMENCLATURES_LOCALES = set()
            for ligne in brut.split(b"\n"):
                g = ligne.split(b";", 1)[0].strip().lstrip(b"\xef\xbb\xbf").decode('ascii', 'ignore')
                if g.isdigit():
                    _NOMENCLATURES_LOCALES.add(g.lstrip('0').zfill(13))
        with open(os.path.join(WORK_DIR, "chemin_prepa_ramasse.csv"),
                  encoding='utf-8-sig', errors='replace') as f:
            contenu_chemin = f.read()
        zones = afl.zones_immediates(produits, _NOMENCLATURES_LOCALES, contenu_chemin)
        if not zones:
            return []
        fin = b"\r\n" if b"\r\n" in brut[-200:] else b"\n"
        ajout = b"" if (not brut or brut.endswith(b"\n")) else fin
        ajout += fin.join(f"{g};{c}".encode('ascii') for g, _, c in zones) + fin
        with open(chemin_nomencl, 'ab') as f:
            f.write(ajout)
        for g, _, _ in zones:
            _NOMENCLATURES_LOCALES.add(g.lstrip('0').zfill(13))
        return zones
    except Exception as e:  # noqa: BLE001 - ne doit jamais bloquer le bon
        print(f"  Zonage fruits/legumes impossible ({type(e).__name__}: {e})")
        return []


def _generer_en_memoire():
    """Moteur Python execute dans ce processus avec les tables prechargees
    (_prechauffer) : ni demarrage d'un second Python ni relecture des CSV.
    Meme interface que subprocess.run (returncode, stdout, stderr)."""
    sortie, erreurs = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(sortie), contextlib.redirect_stderr(erreurs):
        try:
            prepa_drive_degrade.Moteur(WORK_DIR).executer(tables=_TABLES_MOTEUR)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        except Exception:  # noqa: BLE001 - meme effet qu'un plantage du moteur
            traceback.print_exc()
            code = 1
    return subprocess.CompletedProcess(["moteur-en-memoire"], code,
                                       sortie.getvalue(), erreurs.getvalue())


def _traiter_commande_pdf(drive_svc, gmail_svc, sheets_svc, pdf, dossier_jj_mm, dossier_mm_aaaa,
                          heure_cron, shopopop_token, shopopop_drive_id, shopopop_connecte):
    """Genere le bon_prepa/bon_anticipation d'un BonDeCommande_NUMERO.pdf deja
    present dans CACHE_DIR, l'archive/upload sur Drive, gere livraison/Shopopop
    et les anomalies.

    Retourne (statut, shopopop_token, shopopop_drive_id, shopopop_connecte) ou
    statut vaut :
      "stop"      : gencod_adresses/nomenclatures indisponibles, l'appelant
                    doit arreter le traitement des commandes suivantes.
      "processed" : le pdf est considere traite (succes ou echec definitif).
      "retry"     : echec du binaire de generation, a retenter plus tard.
    """
    order_num = pdf.removeprefix("BonDeCommande_").removesuffix(".pdf")

    bdc_subdir = os.path.join(BDC_DIR, dossier_jj_mm) if dossier_jj_mm else BDC_DIR
    os.makedirs(bdc_subdir, exist_ok=True)
    bdc_dst = os.path.join(bdc_subdir, pdf)
    cache_path = os.path.join(CACHE_DIR, pdf)
    if not os.path.exists(bdc_dst):
        shutil.copy2(cache_path, bdc_dst)

    for fname in FICHIERS_MOTEUR:
        fpath = os.path.join(WORK_DIR, fname)
        if os.path.exists(fpath):
            os.remove(fpath)

    # prepa_drive_degrade compte les .pdf presents dans WORK_DIR (nb_files_def)
    # pour decider s'il tourne en mode MONO (1 fichier) ou RAMASSE (plusieurs) :
    # un .pdf residuel d'une commande precedente (ex. bon_prepa.txt vide/absent
    # n'entraine pas toujours son nettoyage) le ferait basculer a tort en
    # RAMASSE et fausserait le matching d'adresse de la commande courante.
    for fname in os.listdir(WORK_DIR):
        if fname.lower().endswith(".pdf"):
            os.remove(os.path.join(WORK_DIR, fname))

    shutil.copy2(cache_path, os.path.join(WORK_DIR, pdf))

    for csv_requis in ["gencod_adresses.csv", "gencod_nomenclatures.csv"]:
        fpath = os.path.join(WORK_DIR, csv_requis)
        if not os.path.exists(fpath) or os.path.getsize(fpath) == 0:
            print(f"  ERREUR CRITIQUE : {csv_requis} absent ou vide dans {WORK_DIR}")
            _envoyer_email_bon_absent(
                gmail_svc, order_num,
                "config d'adressage indisponible",
                f"{csv_requis} absent ou vide : le telechargement depuis Drive a "
                f"echoue. Les commandes suivantes du run sont elles aussi "
                f"laissees de cote.")
            return "stop", shopopop_token, shopopop_drive_id, shopopop_connecte

    pdf_path = os.path.join(WORK_DIR, pdf)
    pt = subprocess.run(["pdftotext", "-layout", pdf_path, "-"],
                        capture_output=True, text=True)
    if not pt.stdout.strip():
        print(f"  ECHEC pdftotext - PDF vide ou non lisible : {pdf}")
        if pt.returncode or pt.stderr.strip():
            print(f"    pdftotext code {pt.returncode} : {pt.stderr.strip()[:300]}")
        os.remove(pdf_path)
        _envoyer_email_bon_absent(
            gmail_svc, order_num,
            "bon de commande illisible",
            "pdftotext n'a rien extrait du PDF joint a l'email de confirmation.")
        return "processed", shopopop_token, shopopop_drive_id, shopopop_connecte

    articles_pdf, produits_pdf = extraire_articles_produits_pdf(pt.stdout)

    montant_pdf = ""
    for _ligne in pt.stdout.splitlines():
        if "Montant initial" in _ligne:
            _m = re.search(r'(\d+[.,]\d+)', _ligne)
            if _m:
                montant_pdf = _m.group(1).replace(',', '.')
            break

    heure_pdf = heure_cron
    for _ligne in pt.stdout.splitlines():
        _m = re.search(r'[Gg]énéré le \d{2}/\d{2}/\d{4} à (\d{1,2}):(\d{2})', _ligne)
        if _m:
            heure_pdf = f"{int(_m.group(1)):02d}h{_m.group(2)}"
            break

    print(f"  [{order_num}] Generation...", end="", flush=True)
    commande = (["./prepa_drive_degrade"] if MOTEUR_PREPA != "python" else
                [sys.executable, os.path.join(_BASE, "prepa_drive_degrade.py")])
    ombre = (moteur_ombre.preparer(WORK_DIR, pdf)
             if moteur_ombre.actif(MOTEUR_PREPA) else None)
    t_moteur = time.perf_counter()
    if _TABLES_MOTEUR is not None and MOTEUR_PREPA == "python":
        r = _generer_en_memoire()
    else:
        r = subprocess.run(commande, cwd=WORK_DIR,
                           capture_output=True, text=True, timeout=120)
    duree_moteur = time.perf_counter() - t_moteur

    if DEBUG_RAW_DIR:
        os.makedirs(DEBUG_RAW_DIR, exist_ok=True)
        for src_name in ["bon_prepa.txt", "log_gencod.txt", "bon_encaissement.csv"]:
            src_f = os.path.join(WORK_DIR, src_name)
            if os.path.exists(src_f):
                shutil.copy2(src_f, os.path.join(DEBUG_RAW_DIR, f"{order_num}_{src_name}"))
        with open(os.path.join(DEBUG_RAW_DIR, f"{order_num}_stdout_stderr.txt"), "w", encoding="utf-8") as _f:
            _f.write(f"returncode={r.returncode}\n\n--- stdout ---\n{r.stdout}\n\n--- stderr ---\n{r.stderr}\n")

    if r.returncode != 0:
        print(f" ERREUR (code {r.returncode})")
        if r.stdout: print(f"    stdout : {r.stdout[:300]}")
        if r.stderr: print(f"    stderr : {r.stderr[:300]}")
        p = os.path.join(WORK_DIR, pdf)
        if os.path.exists(p):
            os.remove(p)
        # "retry" ne vaut que pour un bon depose a la main (il reste dans le
        # dossier de depot) : une commande arrivee par email, elle, est deja
        # libellisee et ne repassera plus jamais — d'ou l'alerte.
        _envoyer_email_bon_absent(
            gmail_svc, order_num,
            f"plantage du binaire de generation (code {r.returncode})",
            (f"stdout : {r.stdout[:300]}\nstderr : {r.stderr[:300]}"
             if (r.stdout or r.stderr) else
             "aucune sortie (code negatif = arret par signal, souvent une "
             "donnee de config inattendue : gencod_adresses.csv, "
             "gencod_nomenclatures.csv, chemin_prepa_*.csv)."))
        return "retry", shopopop_token, shopopop_drive_id, shopopop_connecte

    bon_prepa_path = os.path.join(WORK_DIR, "bon_prepa.txt")
    if not os.path.exists(bon_prepa_path) or os.path.getsize(bon_prepa_path) == 0:
        print(f" VIDE - bon_prepa.txt absent ou vide")
        if r.stdout: print(f"    sortie C++ : {r.stdout[:300]}")
        _envoyer_email_bon_absent(
            gmail_svc, order_num,
            "bon de prepa vide",
            f"le binaire s'est termine normalement mais n'a rien ecrit dans "
            f"bon_prepa.txt.\nsortie : {r.stdout[:300]}")
        return "processed", shopopop_token, shopopop_drive_id, shopopop_connecte
    print(f" OK ({duree_moteur:.2f} s)")
    for _ligne in (r.stderr or "").splitlines():
        if _ligne.startswith("chrono "):
            print(f"    {_ligne}")

    # Fruits/legumes nouveaux (sans nomenclature) : zone R/S tout de suite,
    # par ajout a la copie locale de gencod_nomenclatures.csv puis
    # regeneration du bon (cf. _zoner_fruits_legumes).
    zones_fl = _zoner_fruits_legumes(bon_prepa_path)
    if zones_fl:
        print(f"  [{order_num}] {len(zones_fl)} fruit(s)/legume(s) place(s) en zone "
              f"fruits/legumes, regeneration...", end="", flush=True)
        sauvegarde = tempfile.mkdtemp(prefix="zonage_")
        for fname in FICHIERS_MOTEUR:
            fpath = os.path.join(WORK_DIR, fname)
            if os.path.exists(fpath):
                shutil.move(fpath, os.path.join(sauvegarde, fname))
        shutil.copy2(cache_path, os.path.join(WORK_DIR, pdf))
        if ombre:
            shutil.rmtree(ombre, ignore_errors=True)
        ombre = (moteur_ombre.preparer(WORK_DIR, pdf)
                 if moteur_ombre.actif(MOTEUR_PREPA) else None)
        t_moteur = time.perf_counter()
        try:
            r2 = subprocess.run(commande, cwd=WORK_DIR,
                                capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            r2 = None
        duree_moteur += time.perf_counter() - t_moteur
        if (r2 is not None and r2.returncode == 0 and os.path.exists(bon_prepa_path)
                and os.path.getsize(bon_prepa_path) > 0):
            r = r2
            print(f" OK ({duree_moteur:.2f} s)")
        else:
            # Echec : on garde le bon de la premiere generation.
            for fname in FICHIERS_MOTEUR:
                fpath = os.path.join(WORK_DIR, fname)
                if os.path.exists(fpath):
                    os.remove(fpath)
            for fname in os.listdir(sauvegarde):
                shutil.move(os.path.join(sauvegarde, fname), os.path.join(WORK_DIR, fname))
            for fname in os.listdir(WORK_DIR):
                if fname.lower().endswith(".pdf"):
                    os.remove(os.path.join(WORK_DIR, fname))
            if ombre:
                shutil.rmtree(ombre, ignore_errors=True)
            ombre = None
            print(" ECHEC, bon initial conserve")
        shutil.rmtree(sauvegarde, ignore_errors=True)
    # Mode ombre : le portage Python refait le bon à côté et on compare
    # (n'affecte jamais le bon du C ; cf. moteur_ombre.py).
    # Mode ombre : sorties brutes du C mises de cote tout de suite, le
    # portage Python ne tourne qu'apres le depot du bon (cf. moteur_ombre.py).
    ombre_c = moteur_ombre.garder_sorties_c(ombre, WORK_DIR)

    # Bon finalise (montant et heure en entete, prefixe parasite « -N; »
    # retire) et depose AUSSITOT dans le dossier lu par l'appli de prepa : le
    # suivi (Avoir, LIVRAISON DRIVE, Shopopop, anticipation, controles) ne
    # retarde plus sa mise a disposition et se fait juste apres.
    with open(bon_prepa_path, 'r', encoding='utf-8') as f:
        lignes = f.readlines()
    if lignes:
        if montant_pdf:
            lignes[0] = lignes[0].rstrip('\n') + ',' + montant_pdf
        lignes[0] = lignes[0].rstrip('\n') + ',' + heure_pdf + '\n'
        lignes[1:] = [re.sub(r'^(?:-\d+)?;(\d{13};)', r'\1', l) for l in lignes[1:]]
    nom_bon_prepa = f"bon_prepa_{order_num}.txt"
    bon_prepa_path = os.path.join(WORK_DIR, nom_bon_prepa)
    with open(bon_prepa_path, 'w', encoding='utf-8') as f:
        f.writelines(lignes)
    os.remove(os.path.join(WORK_DIR, "bon_prepa.txt"))
    anticipation_src = os.path.join(WORK_DIR, "bon_anticipation.txt")
    anticipation_dst = os.path.join(WORK_DIR, f"bon_anticipation_{order_num}.txt")
    if os.path.exists(anticipation_src):
        os.replace(anticipation_src, anticipation_dst)

    # Seul bon_prepa_ va dans le dossier des bons : bon_anticipation_ n'y sert
    # plus (il est archive sous GITHUB/Anticipation et assemble plus bas).
    bons_deposes = []
    if upload_bon(drive_svc, bon_prepa_path):
        bons_deposes.append(bon_prepa_path)
        notifier_appli_prepa(order_num)
    else:
        # Bon genere correctement mais jamais depose dans le dossier que
        # lit l'appli de prepa : pour elle, la commande n'existe pas.
        _envoyer_email_bon_absent(
            gmail_svc, order_num,
            "depot du bon sur Drive echoue",
            f"{nom_bon_prepa} a bien ete genere mais son upload dans le dossier "
            f"des bons a echoue.")
    if DRIVE_PC_BONS_FOLDER_ID:
        upload_bon(drive_svc, bon_prepa_path, DRIVE_PC_BONS_FOLDER_ID)

    moteur_ombre.executer(drive_svc, _get_or_create_subfolder, order_num,
                          ombre, ombre_c, r.stdout, duree_moteur)

    civilite, nom, prenom, date_cde, creneau = extraire_client_creneau_pdf(pt.stdout)

    # Commande deja preparee que l'on regenere (email de confirmation replace a
    # la main en boite de reception apres une mise a jour de gencod_adresses /
    # gencod_nomenclatures) : ses lignes de suivi existantes sont retirees
    # avant d'etre reecrites plus bas. LIVRAISON DRIVE ne dedoublonne pas :
    # sans ce nettoyage, chaque reprise laisserait la commande deux fois dans
    # l'onglet du mois (ou EN ATTENTE).
    regeneration = _commande_deja_traitee(drive_svc, order_num)
    if regeneration:
        print(f"    Commande {order_num} deja preparee : suivis nettoyes avant regeneration.")
        livraison_drive.annuler_commande_livraison(
            sheets_svc, LIVRAISON_SPREADSHEET_ID, nom, prenom, date_cde,
            numero_commande=order_num)

    _BONS_GENERES.add(pdf)

    # Avoir du au client : verifie tout de suite (mail "Avoir a deduire"),
    # une regeneration ne renvoie pas le mail.
    if not regeneration:
        verif_avoirs.verifier_avoir_commande(
            drive_svc, gmail_svc, AVOIR_SPREADSHEET_ID,
            EMAIL_ANTICIPATION, EMAIL_ANTICIPATION_2,
            civilite, order_num, nom, prenom, date_cde, creneau)

    avertissements_nomenclature = [
        ligne.rstrip('\n')
        for ligne in r.stdout.splitlines()
        if "ne fait pas partie du chemin de" in ligne
    ]
    avertissements_inconnues = [
        ligne.rstrip('\n')
        for ligne in r.stdout.splitlines()
        if "Aucune adresse ni aucune nomenclature" in ligne
    ]
    if avertissements_nomenclature or avertissements_inconnues:
        total = len(avertissements_nomenclature) + len(avertissements_inconnues)
        print(f"    {total} anomalie(s) d'adressage detectee(s) dans chemin_prepa_mono "
              f"({len(avertissements_nomenclature)} replacee(s) via nomenclature, "
              f"{len(avertissements_inconnues)} adresse inconnue)")
        # Plus d'email par commande : les produits restes sans place sont
        # releves dans le fichier du jour (cf. adresses_inconnues.py, plus
        # bas) et envoyes en un seul PDF le soir.

    if len(lignes) > 1 and ',Livraison,' in lignes[1] and LIVRAISON_SPREADSHEET_ID:
        if not shopopop_connecte:
            shopopop_token, shopopop_drive_id = livraison_drive.connecter_shopopop(drive_svc)
            shopopop_connecte = True
        km_manquant = livraison_drive.traiter_commande_livraison(
            sheets_svc, LIVRAISON_SPREADSHEET_ID, nom, prenom, date_cde, numero_commande=order_num,
            montant=float(montant_pdf) if montant_pdf else None,
            shopopop_token=shopopop_token, shopopop_drive_id=shopopop_drive_id)
        # Ouvre le compte a rebours : la commande sera signalee par email si
        # Shopopop ne fournit toujours pas la distance dans les minutes qui
        # suivent, et sa presence dans le fichier d'attente fait relancer le
        # workflow d'ici la, meme sans nouvel email a traiter.
        if km_manquant:
            livraison_drive.noter_km_en_attente(drive_svc, order_num)

    # Les fruits/legumes zones pendant le run restent notes : la routine du
    # soir les ajoute alors a gencod_nomenclatures.csv sur Drive.
    non_adresses = adresses_inconnues.extraire_produits_non_adresses(lignes)
    deja = {g for g, _, _ in non_adresses}
    non_adresses += [(g, lib, "") for g, lib, _ in zones_fl if g not in deja]
    adresses_inconnues.noter_produits_non_adresses(drive_svc, order_num, non_adresses)

    if articles_pdf is not None and produits_pdf is not None:
        with open(bon_prepa_path, 'r', encoding='utf-8') as _f:
            _entete = _f.readline().rstrip('\n')
        _parts = _entete.split(',')
        try:
            articles_gen = int(_parts[2].strip())
            produits_gen = int(_parts[3].strip())
            if articles_gen != articles_pdf or produits_gen != produits_pdf:
                log_ecart_drive(drive_svc, order_num,
                                articles_pdf, produits_pdf,
                                articles_gen, produits_gen)
        except (IndexError, ValueError):
            pass

    lignes_invalides = []
    with open(bon_prepa_path, 'r', encoding='utf-8') as _f:
        for i, ligne in enumerate(_f, start=1):
            if i == 1:
                continue
            if ligne.strip() and ligne.count(';') != 14:
                lignes_invalides.append((i, ligne.count(';'), ligne.strip()))
    if lignes_invalides:
        details = '\n'.join(
            f"  ligne {i} ({nb} separateurs) : {l[:120]}"
            for i, nb, l in lignes_invalides
        )
        print(f" AVERTISSEMENT bon_prepa invalide ({len(lignes_invalides)} ligne(s)) :\n{details}")
        log_ecart_drive(drive_svc, order_num,
                        articles_pdf or 0, produits_pdf or 0,
                        -1, -1)
        _envoyer_email_anomalie_bon(gmail_svc, order_num, lignes_invalides)

    contenu_anticipation = ""
    anticipation_a_traiter = os.path.exists(anticipation_dst) and os.path.getsize(anticipation_dst) > 0
    if anticipation_a_traiter:
        with open(anticipation_dst, encoding="utf-8") as _f:
            contenu_anticipation = _f.read()

    # Garde-fou commun aux deux cas ci-dessous (nouvelle anticipation comme
    # retrait d'une anticipation devenue caduque apres regeneration) : passe
    # l'heure limite du jour, declencher_assemblage_anticipation (donc le
    # workflow anticipation_assemble.yml) ne servirait a rien, dans un sens
    # comme dans l'autre.
    if _trop_tard_pour_anticipation_jour(dossier_jj_mm, dossier_mm_aaaa,
                                         RECEPTION_EMAIL_COMMANDE.get(order_num)):
        print(f"    Anticipation du {dossier_jj_mm} ignoree pour la cde {order_num} : "
              f"arrivee apres l'heure limite du jour (anticipation du matin deja partie).")
    elif anticipation_a_traiter:
        archiver_anticipation_drive(drive_svc, anticipation_dst, dossier_jj_mm, dossier_mm_aaaa,
                                    ecraser=regeneration)
        declencher_assemblage_anticipation(order_num, dossier_jj_mm, dossier_mm_aaaa,
                                           regenerer=regeneration)
        _alerter_si_arrivee_pendant_envoi_matin(
            gmail_svc, order_num, contenu_anticipation, dossier_jj_mm, dossier_mm_aaaa,
            RECEPTION_EMAIL_COMMANDE.get(order_num))
    elif regeneration:
        supprimer_anticipation_commande_drive(drive_svc, order_num, dossier_jj_mm, dossier_mm_aaaa)
        declencher_assemblage_anticipation(order_num, dossier_jj_mm, dossier_mm_aaaa,
                                           regenerer=True)

    # Cette commande remplace peut-etre une commande annulee dont l'alerte
    # "anticipee et annulee" attendait de savoir ce qu'elle anticipe, elle, pour
    # dire aux rayons ce qui est a ranger et ce qui est a sortir en plus.
    # contenu_anticipation vide = elle n'anticipe rien, tout est a retourner.
    _traiter_alerte_anticipation_en_attente(drive_svc, gmail_svc, order_num, contenu_anticipation)

    # Bons deja deposes juste apres la generation : copies locales retirees
    # (celles dont le depot a echoue restent, comme avant).
    for fpath in bons_deposes + [anticipation_dst]:
        if os.path.exists(fpath):
            os.remove(fpath)

    pdf_work = os.path.join(WORK_DIR, pdf)
    if os.path.exists(pdf_work):
        os.remove(pdf_work)

    return "processed", shopopop_token, shopopop_drive_id, shopopop_connecte


def _charger_gmail_filters(drive_svc):
    """Charge gmail_filters.json depuis Drive et initialise les globals Gmail."""
    global GMAIL_CONF_FROM, GMAIL_CONF_SUBJECT, GMAIL_LABEL_CONF
    global GMAIL_MODIF_SUBJECTS, GMAIL_LABEL_NOM
    try:
        contenu = _lire_config_drive(drive_svc, "gmail_filters.json")
        if contenu is None:
            print("ERREUR : gmail_filters.json introuvable dans le dossier Drive config.")
            sys.exit(1)
        cfg = confidentiel.masquer_config(json.loads(contenu.decode("utf-8")))
        GMAIL_CONF_FROM      = cfg["conf_from"]
        GMAIL_CONF_SUBJECT   = cfg["conf_subject"]
        GMAIL_LABEL_CONF     = cfg["conf_label"]
        GMAIL_MODIF_SUBJECTS = cfg["modif_subjects"]
        GMAIL_LABEL_NOM      = cfg["modif_label"]
    except Exception as e:
        print(f"ERREUR chargement gmail_filters.json : {e}")
        sys.exit(1)

def _rattrapages_livraison(drive_svc, gmail_svc, sheets_svc,
                           shopopop_token, shopopop_drive_id, shopopop_connecte):
    """Rattrapages LIVRAISON DRIVE de chaque run : km Shopopop a retenter,
    signalement des km manquants, promotion EN ATTENTE apres 15h.

    Fait APRES les nouvelles commandes (plusieurs lectures Sheets, ≈ 5 s) :
    ils ne retardent plus le bon d'une commande qui vient d'arriver. Le jeton
    Shopopop eventuellement ouvert pour une nouvelle commande LIVRAISON est
    reutilise ici.
    """
    # Retentative des km Shopopop non recuperes lors d'un run precedent (la
    # commande n'etait pas encore synchronisee cote Shopopop au moment du
    # premier essai, cf. livraison_drive.traiter_commande_livraison). Faite a
    # chaque run, meme sans nouvelle commande a traiter ci-dessous : c'est le
    # "run d'apres" qui rattrape le km — et tant qu'une commande attend sa
    # distance, le workflow relance auto_prepa.py sans attendre un nouvel
    # email (fichier livraison_drive.FICHIER_KM_EN_ATTENTE, teste par
    # aut_prep.yml). Une connexion Shopopop dediee n'est ouverte que s'il y a
    # effectivement quelque chose a retenter ; le token obtenu ici est
    # partage avec le traitement des nouvelles commandes du meme run (pas de
    # 2e connexion).
    if not LIVRAISON_SPREADSHEET_ID:
        _alerter_cle_livraison_manquante(gmail_svc)
    else:
        km_manquants = livraison_drive.lister_km_manquants(sheets_svc, LIVRAISON_SPREADSHEET_ID)
        km_rattrapes = {}
        if livraison_drive.km_manquants_en_attente(
                sheets_svc, LIVRAISON_SPREADSHEET_ID, manquants=km_manquants):
            shopopop_token, shopopop_drive_id = livraison_drive.connecter_shopopop(drive_svc)
            shopopop_connecte = True
            km_manquants = livraison_drive.retenter_km_manquants(
                sheets_svc, LIVRAISON_SPREADSHEET_ID, shopopop_token, shopopop_drive_id,
                manquants=km_manquants, rattrapees=km_rattrapes)

        # Signalement des commandes inscrites sans km depuis plus de quelques
        # minutes : passe ce delai, Shopopop ne fournira probablement plus la
        # distance et il faut la saisir a la main le jour meme. Signaler des le
        # premier echec serait premature (une commande tout juste passee n'est
        # souvent pas encore synchronisee cote Shopopop, la retentative ci-dessus
        # la rattrape); la liste utilisee est celle qui reste apres cette
        # retentative. Aucune connexion Shopopop necessaire ici. Le meme passage
        # cloture les alertes devenues caduques : distance finalement arrivee
        # (email de levee) ou saisie a la main (surlignage orange retire).
        livraison_drive.signaler_km_manquants(
            sheets_svc, drive_svc, LIVRAISON_SPREADSHEET_ID,
            lambda numero, nom, prenom, date_str: _envoyer_email_km_manquant(
                gmail_svc, numero, nom, prenom, date_str),
            manquants=km_manquants,
            envoyer_levee=lambda numero, nom, prenom, km: _envoyer_email_km_recupere(
                gmail_svc, numero, nom, prenom, km),
            rattrapees=km_rattrapes)

        # Garde-fou : le workflow dedie "Livraison Drive - En attente" (declenche
        # a 15h pile) peut etre saute par GitHub Actions en cas de forte charge
        # (declenchements 'schedule' a l'heure ronde). Rattrapage ici a chaque
        # execution d'auto_prepa.py une fois 15h passees, tant qu'il reste
        # effectivement quelque chose a promouvoir (lecture seule sinon).
        if (datetime.now(_TZ).hour >= livraison_drive.HEURE_PROMOTION
                and livraison_drive.promotion_en_attente_necessaire(sheets_svc, LIVRAISON_SPREADSHEET_ID)):
            print("  Rattrapage EN ATTENTE (workflow 15h non detecte pour aujourd'hui).")
            livraison_drive.traiter_en_attente(sheets_svc, LIVRAISON_SPREADSHEET_ID)

    return shopopop_token, shopopop_drive_id, shopopop_connecte


# Prechauffage : tables du moteur de generation gardees en memoire, et
# empreintes Drive de la config au moment du chargement.
_TABLES_MOTEUR = None
_EMPREINTES_PRECHAUFFE = {}


def _preparer_run():
    """Connexion Google et chargement de la config (identique pour toutes les
    commandes). Retourne les identifiants Google."""
    os.makedirs(WORK_DIR, exist_ok=True)
    os.makedirs(CACHE_DIR, exist_ok=True)

    # Jalons : chaque ligne du log GitHub porte l'heure exacte (sortie non
    # bufferisee, PYTHONUNBUFFERED dans le workflow) ; ils montrent ou part
    # le temps entre le demarrage et le depot du bon.
    print("[jalon] demarrage auto_prepa")
    global _CREDS
    creds = _CREDS = get_credentials()
    drive_svc = build("drive", "v3", credentials=creds)
    print("[jalon] connexion Google OK")
    _charger_config(drive_svc)
    _charger_gmail_filters(drive_svc)
    print("[jalon] config.json et filtres Gmail charges")
    telecharger_config_drive(drive_svc)
    print("[jalon] config d'adressage et binaire telecharges")
    return creds


def _noms_config_surveilles():
    return CONFIG_FILES + ["prepa_drive_degrade", "config.json", "gmail_filters.json"]


def _prechauffer():
    """Prepare le run avant l'arrivee de la commande (connexion, config,
    tables du moteur en memoire), puis attend une ligne sur l'entree standard
    (signal de depart du relais). Entree fermee sans signal : arret."""
    global _TABLES_MOTEUR, _EMPREINTES_PRECHAUFFE
    creds = _preparer_run()
    if MOTEUR_PREPA == "python" and not config_manquante():
        _TABLES_MOTEUR = prepa_drive_degrade.charger_tables(WORK_DIR)
    _EMPREINTES_PRECHAUFFE = dict(_EMPREINTES_MEMO[1] or {})
    try:
        commandes_annulees(build("drive", "v3", credentials=creds))  # retient l'id du registre
    except Exception:  # noqa: BLE001 - relu en entier au depart
        pass
    print("[jalon] prechargement pret", flush=True)
    if not sys.stdin.readline().strip():
        sys.exit(0)
    print("[jalon] depart", flush=True)
    return creds


def _empreintes_fraiches(drive_svc):
    """Empreintes Drive actuelles de la config surveillee (memo du run remis a
    zero : celles du prechargement ont pu changer)."""
    global _EMPREINTES_MEMO
    _EMPREINTES_MEMO = (None, None)
    return _empreintes_config_drive(drive_svc, _noms_config_surveilles())


def _verifier_config_prechauffee(drive_svc, apres=None):
    """Au depart d'un run prechauffe : une requete Drive suffit a verifier que
    la config n'a pas change depuis le prechargement ; sinon elle est
    rechargee (et le moteur relit ses fichiers). apres : empreintes deja lues
    (en parallele de Gmail, cf. _lectures_paralleles)."""
    global _EMPREINTES_MEMO, _TABLES_MOTEUR
    noms = _noms_config_surveilles()
    if apres is None:
        apres = _empreintes_fraiches(drive_svc)
    else:
        _EMPREINTES_MEMO = (drive_svc, dict(apres))
    if not apres:
        print("  Config prechargee conservee (empreintes Drive indisponibles).")
        return
    avant = {n: m for n, m in _EMPREINTES_PRECHAUFFE.items() if n in noms}
    if apres == avant:
        print("[jalon] config prechargee a jour")
        return
    print("  Config modifiee sur Drive depuis le prechargement : rechargement.")
    _TABLES_MOTEUR = None
    _charger_config(drive_svc)
    _charger_gmail_filters(drive_svc)
    telecharger_config_drive(drive_svc)
    print("[jalon] config rechargee")


def _main(creds=None):
    heure_cron = datetime.now(_TZ).strftime("%Hh%M")

    prechauffe = creds is not None
    if not prechauffe:
        creds = _preparer_run()
    drive_svc = build("drive", "v3", credentials=creds)
    gmail_svc = build("gmail", "v1", credentials=creds)
    sheets_svc = build("sheets", "v4", credentials=creds)
    # chemin_prepa_ramasse.csv n'est plus renvoye sur Drive a chaque run :
    # il vient d'en etre telecharge et n'est modifie qu'a la main (mensuel).

    # Connexion Shopopop differee : uniquement quand une commande LIVRAISON
    # est effectivement rencontree plus bas (5 a 10 fois/jour), ou quand il y
    # a des km en attente de retentative (voir juste ci-dessous) — pas a
    # chaque run.
    shopopop_token, shopopop_drive_id, shopopop_connecte = None, None, False

    # Tout ce qui n'est que lecture (mails de modification, depots manuels,
    # registre des annulations, empreintes de la config prechargee) est lu
    # pendant que Gmail fournit les nouvelles commandes ; les confirmations
    # ne sont libellisees qu'une fois la config verifiee (plus bas).
    a_marquer = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        lectures = pool.submit(_lectures_paralleles, drive_svc, gmail_svc, prechauffe)
        nouveaux = telecharger_bons_email(gmail_svc, CACHE_DIR, a_marquer)
        if os.environ.get("PREPA_CHRONO"):
            print("  chrono mail(s) de commande recupere(s)")
        lu = lectures.result()
    if prechauffe:
        _verifier_config_prechauffee(drive_svc, lu["empreintes"])

    annulees = lu["annulees"]
    if lu["modifications"]:
        shopopop_token, shopopop_drive_id, shopopop_connecte = traiter_modifications_clients(
            drive_svc, gmail_svc, sheets_svc,
            shopopop_token, shopopop_drive_id, shopopop_connecte,
            messages=lu["modifications"])
        annulees = None  # le registre vient peut-etre de changer : relu

    # Sans binaire ni config d'adressage, aucun bon ne peut etre genere. Les
    # emails de confirmation ne sont pas encore libellises : on ne les touche
    # pas, le run suivant les reprendra.
    print("[jalon] modifications clients traitees")
    manquants = config_manquante()
    if manquants:
        print(f"ERREUR : {', '.join(manquants)} indisponible(s) apres "
              f"{CONFIG_TENTATIVES} essais : commandes laissees en attente "
              f"pour le run suivant.")
        _rattrapages_livraison(drive_svc, gmail_svc, sheets_svc,
                               shopopop_token, shopopop_drive_id, shopopop_connecte)
        sys.exit(1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        if a_marquer:
            pool.submit(_marquer_confirmations, gmail_svc, a_marquer)
        try:
            shopopop_token, shopopop_drive_id, shopopop_connecte = _traiter_nouvelles_commandes(
                drive_svc, gmail_svc, sheets_svc, heure_cron,
                shopopop_token, shopopop_drive_id, shopopop_connecte,
                recuperes=(nouveaux, lu["manuels"], annulees))
        finally:
            _rattrapages_livraison(drive_svc, gmail_svc, sheets_svc,
                                   shopopop_token, shopopop_drive_id, shopopop_connecte)


def _service_parallele(nom, version, defaut):
    """Service Google propre au thread appelant (un service googleapiclient
    ne doit pas servir a deux threads)."""
    if _CREDS is None:
        return defaut
    return build(nom, version, credentials=_CREDS, cache_discovery=False)


def _lectures_paralleles(drive_svc, gmail_svc, prechauffe):
    """Lectures faites pendant que Gmail fournit les nouvelles commandes,
    chacune dans son propre thread (≈ 0,5 s par requete Google sur le
    telephone : enchainees, elles depassaient la recuperation du mail)."""
    def modifications():
        return _lister_modifications(_service_parallele("gmail", "v1", gmail_svc))

    def manuels():
        try:
            return telecharger_bons_traitement_manuel(
                _service_parallele("drive", "v3", drive_svc), CACHE_DIR)
        except Exception as e:  # noqa: BLE001
            print(f"  Depots manuels non examines ({type(e).__name__})")
            return {}, {}

    def annulees():
        try:
            return commandes_annulees(_service_parallele("drive", "v3", drive_svc))
        except Exception as e:  # noqa: BLE001
            print(f"  Registre des annulations illisible ({type(e).__name__})")
            return set()

    def empreintes():
        if not prechauffe:
            return None
        try:
            return _empreintes_config_drive(_service_parallele("drive", "v3", drive_svc),
                                            _noms_config_surveilles(), memo=False)
        except Exception as e:  # noqa: BLE001
            print(f"  Empreintes de la config illisibles ({type(e).__name__})")
            return None

    taches = {"modifications": modifications, "manuels": manuels,
              "annulees": annulees, "empreintes": empreintes}
    debut, durees = time.time(), {}

    def chronometrer(nom, f):
        def g():
            try:
                return f()
            finally:
                durees[nom] = time.time() - debut
        return g

    with ThreadPoolExecutor(max_workers=len(taches)) as pool:
        futurs = {nom: pool.submit(chronometrer(nom, f)) for nom, f in taches.items()}
        lu = {nom: f.result() for nom, f in futurs.items()}
    if os.environ.get("PREPA_CHRONO"):
        print("  chrono lectures " + ", ".join(
            f"{nom} {d:.1f} s" for nom, d in sorted(durees.items(), key=lambda x: x[1])))
    return lu


def _marquer_confirmations(gmail_svc, ids):
    """Libellise les emails de confirmation recuperes (hors du chemin du bon)."""
    gmail = _service_parallele("gmail", "v1", gmail_svc)
    label_id = _get_or_create_gmail_label(gmail, GMAIL_LABEL_CONF)
    for msg_id in ids:
        _marquer_email(gmail, msg_id, label_id)


# Identifiants Google du run, pour ouvrir un second service Drive dans un
# thread (un service googleapiclient ne doit pas servir a deux threads).
_CREDS = None


def _verifications_drive_rares(svc):
    """Depots manuels et registre des annulations, lus pendant que Gmail
    recupere les nouvelles commandes (≈ 2 s de Drive retires du chemin du
    bon). Retourne ((nouveaux_manuels, depots_manuels), annulees)."""
    try:
        manuels = telecharger_bons_traitement_manuel(svc, CACHE_DIR)
    except Exception as e:  # noqa: BLE001
        print(f"  Depots manuels non examines ({type(e).__name__})")
        manuels = ({}, {})
    try:
        annulees = commandes_annulees(svc)
    except Exception as e:  # noqa: BLE001
        print(f"  Registre des annulations illisible ({type(e).__name__})")
        annulees = set()
    return manuels, annulees


def _traiter_nouvelles_commandes(drive_svc, gmail_svc, sheets_svc, heure_cron,
                                 shopopop_token, shopopop_drive_id, shopopop_connecte,
                                 recuperes=None):
    """Traite les nouvelles commandes (emails et depots manuels).
    recuperes : (nouveaux, (nouveaux_manuels, depots_manuels), annulees) deja
    lus par _main (annulees None = a relire) ; None = tout lire ici.
    Retourne (shopopop_token, shopopop_drive_id, shopopop_connecte)."""
    if recuperes is None:
        with ThreadPoolExecutor(max_workers=1) as pool:
            verifs = pool.submit(_verifications_drive_rares,
                                 _service_parallele("drive", "v3", drive_svc))
            nouveaux = telecharger_bons_email(gmail_svc, CACHE_DIR)
            (nouveaux_manuels, depots_manuels), annulees = verifs.result()
    else:
        nouveaux, (nouveaux_manuels, depots_manuels), annulees = recuperes

    # Bons deposes a la main sur Drive (commande sans email de confirmation) :
    # meme traitement que ceux recus par email, a partir d'ici.
    nouveaux.update(nouveaux_manuels)

    nouveaux = _ecarter_commandes_annulees(drive_svc, nouveaux, annulees)
    print("[jalon] emails, depots manuels et annulations examines")

    # Un bon depose pour une commande entre-temps annulee/remplacee n'a plus
    # lieu d'etre : sans cela il resterait dans le dossier et serait reexamine
    # a chaque run.
    for pdf in [p for p in depots_manuels if p not in nouveaux]:
        _archiver_depot_manuel(drive_svc, depots_manuels.pop(pdf), pdf,
                               "commande annulee ou remplacee")

    # Une alerte "anticipee et annulee" peut attendre une commande de
    # remplacement qui n'arrivera jamais, et c'est justement les jours sans
    # nouvelle commande qu'elle doit partir. Avec de nouvelles commandes, la
    # purge passe APRES leur traitement (≈ 1 s de Drive de moins avant le bon) :
    # leurs alertes en attente sont alors deja parties, completees.
    numeros_en_cours = {p.removeprefix("BonDeCommande_").removesuffix(".pdf") for p in nouveaux}
    if not nouveaux:
        _purger_alertes_anticipation_en_attente(drive_svc, gmail_svc, numeros_en_cours)
        print("Pas de nouvelle commande.")
        return shopopop_token, shopopop_drive_id, shopopop_connecte

    print(f"{len(nouveaux)} nouvelle(s) commande(s) detectee(s) :")
    for pdf in sorted(nouveaux):
        print(f"  - {pdf}")

    os.makedirs(BDC_DIR, exist_ok=True)

    for pdf, (dossier_jj_mm, dossier_mm_aaaa) in sorted(nouveaux.items()):
        statut, shopopop_token, shopopop_drive_id, shopopop_connecte = traiter_commande_pdf(
            drive_svc, gmail_svc, sheets_svc, pdf, dossier_jj_mm, dossier_mm_aaaa,
            heure_cron, shopopop_token, shopopop_drive_id, shopopop_connecte)
        # Le depot manuel n'est retire qu'une fois la commande reellement
        # traitee : sur "retry" (echec de generation) il reste en place et sera
        # repris au run suivant.
        if statut == "processed" and pdf in depots_manuels:
            _archiver_depot_manuel(drive_svc, depots_manuels[pdf], pdf, "commande traitee")
        if statut == "stop":
            break
    _purger_alertes_anticipation_en_attente(drive_svc, gmail_svc, numeros_en_cours)
    return shopopop_token, shopopop_drive_id, shopopop_connecte

if __name__ == "__main__":
    main()
