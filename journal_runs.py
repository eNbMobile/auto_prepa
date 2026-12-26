"""Journaux sur Drive : tout ce qui tourne sur le téléphone ou sur GitHub.

1. Runs d'aut_prep (Archives/logs_BDC), décrits ci-dessous.
2. Tout le reste (Archives/logs_WF, un dossier par workflow, un fichier par
   jour) : tâches et événements du relais du téléphone (Tampon), et tous les
   runs GitHub Actions (journal_github.py).

Chaque ligne affichée par aut_prep (stdout et stderr) est horodatée et
marquée de l'exécutant (GH = GitHub Actions, Téléphone = relais du
téléphone), puis, en fin de run, ajoutée au journal du jour dans
MobUDrive_Config/Archives/logs_BDC/ (un fichier par jour :
logs_BDC_AAAA-MM-JJ.txt).

Sur GitHub, le dépôt se fait à la toute fin du run, après les bons et les
mails ; sur le téléphone, par le relais, une fois le run terminé. Il ne les
retarde donc jamais, et un échec Drive est sans conséquence sur le run.
"""
import io
import json
import os
import sys
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Europe/Paris")
DOSSIER_ARCHIVES = "Archives"
DOSSIER_LOGS = "logs_BDC"
DOSSIER_LOGS_WF = "logs_WF"
DOSSIER_TAMPONS = os.path.expanduser("~/.auto_prepa/journaux")
EN_COURS = ".en_cours"
TENTATIVES = 3
PAUSE_CONFIRMATION_S = 4   # un dépôt simultané aurait alors écrasé le nôtre
INACTIF_S = 3600           # tampon resté ouvert : sa tâche a été tuée
NOM_BDC = "logs_BDC"       # tampon d'un run aut_prep

_LIGNES = []
_VERROU = threading.Lock()
_ACTIF = False
_TAMPON = None


def executant():
    return "GH" if os.environ.get("GITHUB_ACTIONS") == "true" else "Téléphone"


def _horodatage():
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def ajouter(texte):
    """Ajoute une ligne au journal du run (horodatée, avec l'exécutant)."""
    with _VERROU:
        for t in texte.splitlines():
            ligne = f"{_horodatage()} | {executant()} | {t.rstrip()}"
            if _TAMPON:
                _TAMPON.ecrire_ligne(ligne)
            else:
                _LIGNES.append(ligne)


def debut_run():
    """Sur le téléphone, le journal du run est écrit au fil de l'eau sur disque
    et déposé par le relais : rien n'est perdu si le run est tué ou si Drive ne
    répond pas, et la fin du run (donc le secours GitHub) n'attend pas Drive."""
    global _TAMPON
    if executant() != "Téléphone" or not os.environ.get("ANTICIPATION_LOCALE"):
        return
    with _VERROU:
        _TAMPON = Tampon(NOM_BDC)
        for ligne in _LIGNES:
            _TAMPON.ecrire_ligne(ligne)
        _LIGNES.clear()


def fin_run():
    """Vrai si le journal est confié au relais (rien à déposer ici)."""
    global _TAMPON
    if not _TAMPON:
        return False
    _arreter()
    with _VERROU:
        _TAMPON.fermer()
        _TAMPON = None
    return True


class _Copie(io.TextIOBase):
    """Recopie ce qui est écrit sur le flux d'origine, ligne par ligne,
    dans le journal."""

    def __init__(self, flux):
        self._flux = flux
        self._reste = ""

    def write(self, texte):
        n = self._flux.write(texte)
        with _VERROU:
            self._reste += texte
            *lignes, self._reste = self._reste.split("\n")
        for ligne in lignes:
            # Commandes de masquage GitHub : elles portent en clair les
            # valeurs confidentielles, jamais dans le journal.
            if ligne.strip() and not ligne.lstrip().startswith("::add-mask::"):
                ajouter(ligne)
        return n if n is not None else len(texte)

    def flush(self):
        self._flux.flush()

    def vider(self):
        if self._reste.strip():
            ajouter(self._reste)
        self._reste = ""

    def __getattr__(self, nom):
        return getattr(self._flux, nom)


def demarrer():
    """Commence à recopier stdout et stderr dans le journal."""
    global _ACTIF
    if _ACTIF:
        return
    _ACTIF = True
    sys.stdout = _Copie(sys.stdout)
    sys.stderr = _Copie(sys.stderr)


def _arreter():
    global _ACTIF
    for nom in ("stdout", "stderr"):
        flux = getattr(sys, nom)
        if isinstance(flux, _Copie):
            flux.vider()
            setattr(sys, nom, flux._flux)
    _ACTIF = False


def _dossier(svc, parent_id, nom):
    res = svc.files().list(
        q=(f"name='{nom}' and '{parent_id}' in parents "
           f"and mimeType='application/vnd.google-apps.folder' and trashed=false"),
        fields="files(id)",
    ).execute()
    files = res.get("files", [])
    if files:
        return files[0]["id"]
    return svc.files().create(
        body={"name": nom, "parents": [parent_id],
              "mimeType": "application/vnd.google-apps.folder"},
        fields="id",
    ).execute()["id"]


def _lire(svc, file_id):
    from googleapiclient.http import MediaIoBaseDownload
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=file_id))
    fini = False
    while not fini:
        _, fini = dl.next_chunk()
    return buf.getvalue().decode("utf-8", errors="replace")


def _ajouter_blocs(svc, dossier, fichier, blocs, pause_s):
    """Ajoute blocs à la fin de fichier (créé au besoin). Des dépôts peuvent se
    chevaucher : le fichier est relu un peu après, et les blocs écrasés sont
    redéposés. Un bloc déjà présent n'est pas ajouté deux fois. Vrai si le
    dépôt est confirmé."""
    from googleapiclient.http import MediaIoBaseUpload
    for tentative in range(TENTATIVES + 1):
        res = svc.files().list(
            q=f"name='{fichier}' and '{dossier}' in parents and trashed=false",
            fields="files(id)",
        ).execute()
        files = res.get("files", [])
        contenu = _lire(svc, files[0]["id"]) if files else ""
        absents = [b for b in blocs if b not in contenu]
        if not absents:
            return True
        if tentative == TENTATIVES:
            return False
        media = MediaIoBaseUpload(io.BytesIO((contenu + "".join(absents)).encode("utf-8")),
                                  mimetype="text/plain", resumable=False)
        if files:
            svc.files().update(fileId=files[0]["id"], media_body=media).execute()
        else:
            svc.files().create(
                body={"name": fichier, "parents": [dossier]},
                media_body=media, fields="id",
            ).execute()
        time.sleep(pause_s)


def deposer(svc, config_folder_id):
    """Ajoute les lignes du run aut_prep au journal du jour sur Drive (les
    runs du téléphone peuvent se chevaucher : suivi en tâche de fond)."""
    _arreter()
    with _VERROU:
        lignes = list(_LIGNES)
        _LIGNES.clear()
    if not lignes or not svc or not config_folder_id:
        return
    bloc = "\n".join(lignes) + "\n"
    fichier = f"logs_BDC_{datetime.now(_TZ).strftime('%Y-%m-%d')}.txt"
    try:
        dossier = _dossier(svc, _dossier(svc, config_folder_id, DOSSIER_ARCHIVES), DOSSIER_LOGS)
        # Sans pause : la commande suivante attend la fin de ce run.
        if _ajouter_blocs(svc, dossier, fichier, [bloc], 0):
            print(f"Journal du run => Drive Archives/{DOSSIER_LOGS}/{fichier}")
        else:
            print(f"Journal du run : depot Drive non confirme ({fichier})")
    except Exception as e:
        print(f"Journal du run non depose sur Drive : {type(e).__name__}")


# ── Tous les autres workflows et tâches (Archives/logs_WF) ──────────────────

def deposer_wf(svc, config_folder_id, nom, blocs):
    """Ajoute blocs (lignes « AAAA-MM-JJ HH:MM:SS | exécutant | texte », tous du
    même jour) à Archives/logs_WF/<nom>/logs_<nom>_AAAA-MM-JJ.txt, ou à
    Archives/logs_BDC pour un run aut_prep. Vrai si confirmé."""
    dossier = _dossier(svc, config_folder_id, DOSSIER_ARCHIVES)
    if nom == NOM_BDC:
        dossier, fichier = _dossier(svc, dossier, DOSSIER_LOGS), "logs_BDC"
    else:
        dossier, fichier = _dossier(svc, _dossier(svc, dossier, DOSSIER_LOGS_WF), nom), f"logs_{nom}"
    return _ajouter_blocs(svc, dossier, f"{fichier}_{blocs[0][:10]}.txt", blocs,
                          PAUSE_CONFIRMATION_S)


class Tampon:
    """Journal d'une tâche du téléphone, écrit au fil de l'eau sur disque puis
    déposé sur Drive par le relais (deposer_tampons) : rien n'est perdu sans
    réseau ou si le relais s'arrête. Un échec d'écriture est sans effet sur la
    tâche."""

    def __init__(self, nom):
        self.chemin = None
        self._verrou = threading.Lock()
        try:
            os.makedirs(DOSSIER_TAMPONS, exist_ok=True)
            self.chemin = os.path.join(DOSSIER_TAMPONS, f"{time.time_ns()}~{nom}")
        except OSError:
            pass

    def ecrire(self, texte):
        if texte.strip():
            self.ecrire_ligne(f"{_horodatage()} | Téléphone | {texte.rstrip()}")

    def ecrire_ligne(self, ligne):
        if not self.chemin:
            return
        with self._verrou:
            try:
                with open(self.chemin + EN_COURS, "a", encoding="utf-8") as f:
                    f.write(ligne + "\n")
            except OSError:
                pass

    def fermer(self):
        """Prêt à être déposé."""
        with self._verrou:
            if self.chemin and os.path.exists(self.chemin + EN_COURS):
                os.replace(self.chemin + EN_COURS, self.chemin + ".txt")


def reprendre_tampons(inactif_s=0):
    """Journaux de tâches interrompues, à déposer : tous au démarrage du
    relais, ensuite ceux qui ne sont plus écrits depuis inactif_s."""
    try:
        for nom in os.listdir(DOSSIER_TAMPONS):
            chemin = os.path.join(DOSSIER_TAMPONS, nom)
            if nom.endswith(EN_COURS) and time.time() - os.path.getmtime(chemin) >= inactif_s:
                # Nom neuf : ne pas écraser la première moitié d'un journal
                # dont la tâche écrit encore (visuels).
                debut, tache = nom.removesuffix(EN_COURS).split("~", 1)
                os.replace(chemin, os.path.join(DOSSIER_TAMPONS,
                                                f"{debut}-{time.time_ns()}~{tache}.txt"))
    except OSError:
        pass


def tampons_prets():
    try:
        return sorted(n for n in os.listdir(DOSSIER_TAMPONS) if n.endswith(".txt"))
    except FileNotFoundError:
        return []


def deposer_tampons(svc, config_folder_id):
    """Dépose sur Drive les journaux prêts (un seul envoi par fichier du jour),
    puis les retire du téléphone. Vrai si tout est déposé ; ce qui ne l'est pas
    reste pour le passage suivant."""
    groupes = {}
    for fichier in tampons_prets():
        chemin = os.path.join(DOSSIER_TAMPONS, fichier)
        with open(chemin, encoding="utf-8", errors="replace") as f:
            bloc = f.read()
        if bloc:
            nom = fichier.removesuffix(".txt").split("~", 1)[-1]
            groupes.setdefault((nom, bloc[:10]), []).append((chemin, bloc))
        else:
            os.remove(chemin)
    complet = True
    for (nom, _), tampons in groupes.items():
        try:
            depose = deposer_wf(svc, config_folder_id, nom, [b for _, b in tampons])
        except Exception:
            depose = False
        if depose:
            for chemin, _ in tampons:
                os.remove(chemin)
        complet = complet and depose
    return complet


def service_drive():
    """Service Drive depuis GOOGLE_TOKEN_JSON, sans écrire le jeton sur disque."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    t = json.loads(os.environ["GOOGLE_TOKEN_JSON"])
    creds = Credentials(None, refresh_token=t["refresh_token"], client_id=t["client_id"],
                        client_secret=t["client_secret"],
                        token_uri="https://oauth2.googleapis.com/token")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


if __name__ == "__main__":
    if sys.argv[1:] != ["--deposer"]:
        sys.exit("Usage : journal_runs.py --deposer")
    os.nice(10)   # jamais au détriment d'un bon
    try:
        if not deposer_tampons(service_drive(), os.environ["DRIVE_CONFIG_FOLDER_ID"]):
            sys.exit("journaux déposés en partie")
    except Exception as e:
        sys.exit(f"journaux non déposés ({type(e).__name__})")
