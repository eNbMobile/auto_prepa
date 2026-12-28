"""Redémarrage automatique du relais du téléphone quand son code a changé.

relais_telephone.py reste chargé en mémoire : après un git pull, il faut le
relancer pour appliquer la nouvelle version. L'aut_prep préchauffé (lancé
d'avance par le relais, toujours avec le dernier code) s'en charge pendant
qu'il attend une commande : si la version en service (RELAIS_EMPREINTE, absente
des relais antérieurs) n'est pas celle du dépôt, il arrête le relais, que la
boucle de telephone/lancer.sh relance au bout de 5 s.

Seulement si :
  - le relais est inactif depuis CALME_S : aucun autre processus lancé par lui
    (suivi d'un run, déplacement, anticipation, contrôle, git), aucune demande
    en file ;
  - le relais tourne bien dans sa boucle de relance ;
  - le nouveau code se charge sans erreur.
"""
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import journal_runs

ICI = os.path.dirname(os.path.abspath(__file__))
# Modules gardés en mémoire par le relais.
FICHIERS = [os.path.join(ICI, n) for n in
            ("relais_telephone.py", "journal_runs.py", "jours_fermes.py", "redemarrage_relais.py",
             "alerte_batterie.py")]
DOSSIER_ETAT = os.path.expanduser("~/.auto_prepa")
FILES = ("anticipation", "deplacements", "controles", "taches/routine_soir",
         "taches/ajouter_nomenclature", "taches/calculer_stocks_insuffisants",
         "taches/cumul_ventes_semaine", "taches/manquants",
         "taches/anticipation_commandes", "taches/collecte_ean")
# Plus long que les appels réseau de fin de tâche (secours GitHub : 2 × 15 s),
# invisibles dans la liste des processus.
CALME_S = 45
INTERVALLE_S = 3


def empreinte():
    md5 = hashlib.md5()
    for chemin in FICHIERS:
        with open(chemin, "rb") as f:
            md5.update(f.read())
    return md5.hexdigest()


def etat():
    """Pour le journal des runs : le relais tourne-t-il avec le code du dépôt ?"""
    try:
        return "a jour" if os.environ.get("RELAIS_EMPREINTE") == empreinte() else "ancien code, a redemarrer"
    except OSError:
        return "version inconnue"


def _noter(msg):
    """Dans le journal du relais (Archives/logs_WF/relais_telephone)."""
    tampon = journal_runs.Tampon("relais_telephone")
    tampon.ecrire(msg)
    tampon.fermer()


def _commande(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def _parent(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def _occupe(relais):
    """Vrai si le relais a un autre processus que celui-ci, ou une demande en file."""
    for nom in os.listdir("/proc"):
        if nom.isdigit() and int(nom) != os.getpid() and _parent(nom) == relais:
            return True
    for file in FILES:
        try:
            if any(n.endswith((".json", ".en_cours", ".a_repasser"))
                   for n in os.listdir(os.path.join(DOSSIER_ETAT, file))):
                return True
        except FileNotFoundError:
            pass
    return False


def _sous_boucle(relais):
    boucle = _commande(_parent(relais))
    return ("relais_telephone.py" in _commande(relais)
            and "while true" in boucle and "relais_telephone.py" in boucle)


def _nouveau_code_ok():
    return subprocess.run([sys.executable, "-c", "import relais_telephone"], cwd=ICI, timeout=60,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def _surveiller(relais, depart):
    calme_depuis, verifiee = time.time(), None
    while not depart.wait(INTERVALLE_S):
        if os.getppid() != relais:
            return
        if _occupe(relais):
            calme_depuis = time.time()
            continue
        nouvelle = empreinte()
        if nouvelle == os.environ.get("RELAIS_EMPREINTE") or time.time() - calme_depuis < CALME_S:
            continue
        if nouvelle != verifiee:
            if not _nouveau_code_ok():
                _noter("nouveau code du relais en erreur : l'ancien reste en service")
                return   # le relais en service continue avec l'ancien code
            verifiee = nouvelle
            continue     # état revérifié juste avant l'arrêt
        if depart.is_set():
            return
        _noter("redémarrage du relais : son code a changé")
        os.kill(relais, signal.SIGTERM)
        # Le relais ne nettoiera pas le dossier de cet aut_prep.
        dossier = os.environ.get("WORK_DIR", "")
        if os.path.basename(dossier).startswith("aut_prep_"):
            shutil.rmtree(dossier, ignore_errors=True)
        return


def surveiller():
    """À appeler par l'aut_prep préchauffé avant d'attendre sa commande.
    Renvoie l'événement à activer dès que la commande arrive."""
    depart = threading.Event()
    relais = os.getppid()

    def tache():
        try:
            if _sous_boucle(relais):
                _surveiller(relais, depart)
        except Exception:
            pass  # jamais d'effet sur la commande : au pire, relance à la main

    threading.Thread(target=tache, daemon=True).start()
    return depart
