"""Journal des runs d'aut_prep sur Drive.

Chaque ligne affichée par aut_prep (stdout et stderr) est horodatée et
marquée de l'exécutant (GH = GitHub Actions, Téléphone = relais du
téléphone), puis, en fin de run, ajoutée au journal du jour dans
MobUDrive_Config/Archives/logs_BDC/ (un fichier par jour :
logs_BDC_AAAA-MM-JJ.txt).

Le dépôt se fait à la toute fin du run, après les bons et les mails : il ne
les retarde jamais, et un échec Drive est sans conséquence sur le run.
"""
import io
import os
import sys
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Europe/Paris")
DOSSIER_ARCHIVES = "Archives"
DOSSIER_LOGS = "logs_BDC"
TENTATIVES = 3

_LIGNES = []
_VERROU = threading.Lock()
_ACTIF = False


def executant():
    return "GH" if os.environ.get("GITHUB_ACTIONS") == "true" else "Téléphone"


def _horodatage():
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def ajouter(texte):
    """Ajoute une ligne au journal du run (horodatée, avec l'exécutant)."""
    with _VERROU:
        _LIGNES.append(f"{_horodatage()} | {executant()} | {texte.rstrip()}")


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


def deposer(svc, config_folder_id):
    """Ajoute les lignes du run au journal du jour sur Drive. Les runs du
    téléphone peuvent se chevaucher (suivi en tâche de fond) : après dépôt,
    le journal est relu et le bloc redéposé s'il a été écrasé."""
    _arreter()
    with _VERROU:
        lignes = list(_LIGNES)
        _LIGNES.clear()
    if not lignes or not svc or not config_folder_id:
        return
    from googleapiclient.http import MediaIoBaseUpload
    bloc = "\n".join(lignes) + "\n"
    fichier = f"logs_BDC_{datetime.now(_TZ).strftime('%Y-%m-%d')}.txt"
    try:
        dossier = _dossier(svc, _dossier(svc, config_folder_id, DOSSIER_ARCHIVES), DOSSIER_LOGS)
        for _ in range(TENTATIVES):
            res = svc.files().list(
                q=f"name='{fichier}' and '{dossier}' in parents and trashed=false",
                fields="files(id)",
            ).execute()
            files = res.get("files", [])
            contenu = _lire(svc, files[0]["id"]) if files else ""
            if bloc in contenu:
                return
            media = MediaIoBaseUpload(io.BytesIO((contenu + bloc).encode("utf-8")),
                                      mimetype="text/plain", resumable=False)
            if files:
                file_id = files[0]["id"]
                svc.files().update(fileId=file_id, media_body=media).execute()
            else:
                file_id = svc.files().create(
                    body={"name": fichier, "parents": [dossier]},
                    media_body=media, fields="id",
                ).execute()["id"]
            if bloc in _lire(svc, file_id):
                print(f"Journal du run => Drive Archives/{DOSSIER_LOGS}/{fichier}")
                return
        print(f"Journal du run : depot Drive non confirme ({fichier})")
    except Exception as e:
        print(f"Journal du run non depose sur Drive : {type(e).__name__}")
