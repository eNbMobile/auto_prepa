#!/usr/bin/env python3
"""Relais aut_prep sur le téléphone (Note 10+, Termux) : exécutant principal,
GitHub Actions restant le secours.

Le worker Cloudflare « gmailpush » envoie chaque run ici (POST /lancer, en-tête
Authorization: Bearer TELEPHONE_TOKEN, corps = paramètres du
workflow_dispatch) avant de passer par GitHub. Ce service :
  - accepte la demande aussitôt (202) et la traite en tâche de fond, un run à
    la fois (comme le groupe de concurrence du workflow) ;
  - lance auto_prepa.py comme le workflow (bootstrap.py,
    BOOTSTRAP_LOCAL=1, WORK_DIR neuf à chaque run, cache de config gardé) ;
  - signale la fin au worker (/termine + historyId Gmail), pour l'anti-doublon ;
  - en cas d'échec ou de dépassement de 15 min, relance le run sur GitHub
    Actions (qui signalera lui-même la fin au worker) ;
  - envoie un battement au worker chaque minute : sans battement depuis
    3 min, le worker passe directement par GitHub ;
  - exécute aussi l'assemblage et le retrait d'anticipation qu'aut_prep lui
    confie (dossier ANTICIPATION_LOCALE), un à la fois, et les repasse à
    GitHub (repository_dispatch) en cas d'échec ;
  - exécute les demandes de la carte « Déplacer commandes » du tableau de bord
    (POST /deplacer, mêmes paramètres que deplacer_commandes.yml), et repasse
    à ce workflow les seules commandes qui n'ont pas abouti ;
  - exécute les contrôles de stock lancés du tableau de bord (POST /controle,
    mêmes paramètres que controle_stocks.yml), repassés à ce workflow en cas
    d'échec ;
  - exécute les tâches de TACHES (POST /tache/<nom>, paramètres du workflow du
    même nom) : routine du soir, nomenclature, stocks insuffisants, cumul de la
    semaine, manquants, repassées au workflow en cas d'échec ;
  - lance lui-même l'anticipation du matin à l'heure prévue (PLANNING) ;
  - surveille la batterie du téléphone et prévient par mail (alerte_batterie.py) ;
  - dépose sur Drive (Archives/logs_WF) le journal de tout ce qu'il fait.

Configuration (variables d'environnement, chargées depuis ~/.auto_prepa.env
par telephone/lancer.sh) : GOOGLE_TOKEN_JSON, DRIVE_CONFIG_FOLDER_ID, GH_PAT,
GMAIL_PUSH_TOKEN, TELEPHONE_TOKEN ; facultatives : GMAILPUSH_URL, RELAIS_PORT.

Dépôt public : les logs de ce service restent sur le téléphone et sur Drive,
et lui-même n'affiche jamais le contenu d'un run (seulement code de sortie et durée).
"""
import collections
import datetime
import hmac
import io
import json
import os
import queue
import re
import shutil
import signal
import site
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import alerte_batterie
import jours_fermes
import journal_runs
import redemarrage_relais

ICI = os.path.dirname(os.path.abspath(__file__))
# Version en service, comparée à celle du dépôt par l'aut_prep préchauffé, qui
# redémarre le relais quand elle a changé (redemarrage_relais.py).
EMPREINTE = redemarrage_relais.empreinte()
DEPOT = "eNbMobile/auto_prepa"
# Jeton donné à git seulement si GitHub le demande (dépôt privé). Même texte
# dans telephone/installer.sh.
AUTH_GIT = ("!f() { [ \"$1\" = get ] || return 0; [ -n \"$GH_PAT\" ] || . ~/.auto_prepa.env; "
            "echo username=x-access-token; echo \"password=$GH_PAT\"; }; f")
URL_WORKER = os.environ.get("GMAILPUSH_URL", "https://gmailpush.coopu.workers.dev").rstrip("/")
PORT = int(os.environ.get("RELAIS_PORT", "8787"))
DOSSIER_ETAT = os.path.expanduser("~/.auto_prepa")
DOSSIER_CACHE = os.path.join(DOSSIER_ETAT, "config_cache")
DOSSIER_LOGS = os.path.join(DOSSIER_ETAT, "logs")
DOSSIER_ANTICIPATION = os.path.join(DOSSIER_ETAT, "anticipation")
SCRIPTS_ANTICIPATION = {
    "anticipation_assemble": "assembler_anticipation.py",
    "anticipation_retirer": "retirer_anticipation.py",
}
DOSSIER_DEPLACEMENTS = os.path.join(DOSSIER_ETAT, "deplacements")
DUREE_MAX_DEPLACEMENT_S = 10 * 60   # timeout-minutes de deplacer_commandes.yml
DOSSIER_CONTROLES = os.path.join(DOSSIER_ETAT, "controles")
DUREE_MAX_CONTROLE_S = 20 * 60      # timeout-minutes de controle_stocks.yml
AGE_MAX_CONTROLE_A_REPASSER_S = 6 * 3600
INTERVALLE_REPASSER_S = 60
DUREE_MAX_ANTICIPATION_S = 10 * 60  # timeout-minutes des workflows d'anticipation
DUREE_MAX_RUN_S = 15 * 60          # timeout-minutes du job GitHub
INTERVALLE_BATTEMENT_S = 60
INTERVALLE_BATTERIE_S = 15 * 60
INTERVALLE_RELEVE_BATTERIE_S = 3600  # relevé au journal, hors changement
DUREE_MAX_MAIL_BATTERIE_S = 2 * 60
RELEVES_BATTERIE_GARDES = 7 * 24 * 4   # sans réseau : envoyés au retour (7 jours)
LOGS_GARDES = 200                  # derniers logs de run conservés
USER_AGENT = "enbmobile-auto-prepa-telephone"  # le défaut Python est bloqué par Cloudflare


# ── Journaux (Archives/logs_WF sur Drive) ────────────────────────────────────

INTERVALLE_JOURNAUX_S = 5 * 60
DELAI_JOURNAUX_S = 20            # laisse passer la commande suivante
_TAMPON_RELAIS = None            # événements du relais, depuis main() seulement
# Pendant l'envoi d'un bon : aucun dépôt de journal ne doit le ralentir.
_BON_EN_COURS = threading.Event()
# Activé en fin de run ou de tâche : dépôt sans attendre les 5 min.
_JOURNAL_PRET = threading.Event()


def journal(msg):
    print(time.strftime("%d/%m %H:%M:%S"), msg, flush=True)
    tampon = _TAMPON_RELAIS
    if tampon:
        tampon.ecrire(msg)


class LogTache:
    """Log d'une tâche : fichier local (~/.auto_prepa/logs) et journal Drive.
    nom : workflow GitHub équivalent."""

    def __init__(self, suffixe, nom):
        self._fichier = open(fichier_log(suffixe), "w")
        self._tampon = journal_runs.Tampon(nom)

    def write(self, texte):
        self._fichier.write(texte)
        for ligne in texte.splitlines():
            self._tampon.ecrire(ligne)

    def flush(self):
        self._fichier.flush()

    def __enter__(self):
        self.write("début sur le téléphone\n")
        return self

    def __exit__(self, type_erreur, *_):
        self.write(f"fin en erreur ({type_erreur.__name__})\n" if type_erreur else "fin\n")
        self._fichier.close()
        self._tampon.fermer()
        _JOURNAL_PRET.set()


def deposer_journaux(delai_s=300):
    global _TAMPON_RELAIS
    ancien, _TAMPON_RELAIS = _TAMPON_RELAIS, journal_runs.Tampon("relais_telephone")
    if ancien:
        ancien.fermer()
    journal_runs.reprendre_tampons(journal_runs.INACTIF_S)
    if not journal_runs.tampons_prets():
        return
    try:
        code = subprocess.run([sys.executable, os.path.join(ICI, "journal_runs.py"), "--deposer"],
                              cwd=ICI, timeout=delai_s, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode
    except Exception as e:
        code = type(e).__name__
    if code != 0:
        journal(f"journaux non déposés sur Drive (code {code}) : nouvel essai plus tard")


def boucle_journaux(arret):
    """Dépose les journaux sur Drive après chaque run ou tâche, et toutes les
    5 min. Sans réseau, ils restent sur le téléphone."""
    while not arret.is_set():
        if _JOURNAL_PRET.wait(INTERVALLE_JOURNAUX_S):
            arret.wait(DELAI_JOURNAUX_S)
            _JOURNAL_PRET.clear()
        while _BON_EN_COURS.is_set() and not arret.is_set():
            time.sleep(1)
        try:
            deposer_journaux()
        except Exception as e:
            journal(f"dépôt des journaux impossible ({type(e).__name__})")


def _post(url, corps, entetes=None, timeout=15):
    req = urllib.request.Request(
        url, data=json.dumps(corps).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **(entetes or {})},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def url_worker(chemin):
    jeton = os.environ.get("GMAIL_PUSH_TOKEN", "")
    return f"{URL_WORKER}{chemin}?" + urllib.parse.urlencode({"token": jeton})


# ── Battement ────────────────────────────────────────────────────────────────

# Relevés de batterie pas encore reçus par le worker (historique de la page wf) :
# [heure en ms, niveau, branché, température].
_RELEVES_BATTERIE = collections.deque(maxlen=RELEVES_BATTERIE_GARDES)


def envoyer_battement():
    releves = list(_RELEVES_BATTERIE)
    _post(url_worker("/battement"), {"batterie": releves} if releves else {}, timeout=10)
    for releve in releves:
        try:
            _RELEVES_BATTERIE.remove(releve)
        except ValueError:
            pass   # déjà sorti de la file, pleine


def boucle_battement(arret):
    while not arret.is_set():
        try:
            envoyer_battement()
        except Exception as e:
            journal(f"battement non envoyé ({type(e).__name__})")
        arret.wait(INTERVALLE_BATTEMENT_S)


# ── Exécution d'un run ───────────────────────────────────────────────────────

def history_id_gmail():
    """historyId Gmail courant, comme la dernière étape du workflow."""
    token = json.loads(os.environ["GOOGLE_TOKEN_JSON"])
    donnees = urllib.parse.urlencode({
        "client_id": token["client_id"],
        "client_secret": token["client_secret"],
        "refresh_token": token["refresh_token"],
        "grant_type": "refresh_token",
    }).encode()
    acces = json.loads(urllib.request.urlopen(
        urllib.request.Request("https://oauth2.googleapis.com/token", data=donnees), timeout=30,
    ).read())["access_token"]
    profil = json.loads(urllib.request.urlopen(
        urllib.request.Request("https://gmail.googleapis.com/gmail/v1/users/me/profile",
                               headers={"Authorization": f"Bearer {acces}"}), timeout=30,
    ).read())
    return int(profil["historyId"])


def signaler_fin():
    try:
        hid = history_id_gmail()
    except Exception as e:
        journal(f"historyId non récupéré ({type(e).__name__})")
        hid = None
    try:
        _post(url_worker("/termine"), {"historyId": hid})
        journal(f"fin signalée au worker (historyId={hid})")
    except Exception as e:
        journal(f"fin non signalée ({type(e).__name__}) : garde-fou du worker (20 min)")


def relancer_sur_github(raison):
    """Secours : le même run sur GitHub Actions, qui signalera la fin au worker.
    D'abord par le worker (son jeton GitHub), sinon directement avec GH_PAT.
    Si les deux échouent, la fin est signalée pour ne pas bloquer le worker :
    le run échoué reste visible dans le journal."""
    try:
        reponse = _post(url_worker("/secours"), {"raison": raison})
        journal(f"secours GitHub demandé au worker ({raison}) : HTTP {reponse.status}")
        return True
    except urllib.error.HTTPError as e:
        journal(f"secours par le worker refusé (HTTP {e.code}) : essai direct")
    except Exception as e:
        journal(f"secours par le worker impossible ({type(e).__name__}) : essai direct")
    try:
        reponse = _post(
            f"https://api.github.com/repos/{DEPOT}/actions/workflows/auto_prepa.yml/dispatches",
            {"ref": "main", "inputs": {"force": "true", "source": "telephone-echec", "trace": raison}},
            {"Authorization": f"Bearer {os.environ.get('GH_PAT', '')}",
             "Accept": "application/vnd.github+json"},
        )
        journal(f"relancé sur GitHub ({raison}) : HTTP {reponse.status}")
        return True
    except urllib.error.HTTPError as e:
        journal(f"relance GitHub impossible (HTTP {e.code}) : signalement de fin quand même")
        signaler_fin()
        return False
    except Exception as e:
        journal(f"relance GitHub impossible ({type(e).__name__}) : signalement de fin quand même")
        signaler_fin()
        return False


def mettre_a_jour_code():
    """Récupère la dernière version du dépôt (comme le checkout du workflow)."""
    # Sans réseau GitHub, on tourne avec la version locale.
    try:
        # Réglage gardé dans le dépôt local : sert aussi au git pull à la main.
        subprocess.run(["git", "-C", ICI, "config", "credential.https://github.com.helper", AUTH_GIT],
                       timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        r = subprocess.run(["git", "-C", ICI, "pull", "--ff-only"], timeout=30,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           errors="replace",
                           env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"})
    except Exception as e:
        return journal(f"code non mis à jour ({type(e).__name__})")
    if r.returncode != 0:
        journal(f"code non mis à jour (git pull, code {r.returncode})")
    elif "up to date" not in r.stdout:
        journal("code mis à jour : " + next((l for l in r.stdout.splitlines() if ".." in l), "").strip())


def fichier_log(suffixe=""):
    os.makedirs(DOSSIER_LOGS, exist_ok=True)
    anciens = sorted(os.listdir(DOSSIER_LOGS))
    for nom in anciens[:max(0, len(anciens) - LOGS_GARDES + 1)]:
        try:
            os.remove(os.path.join(DOSSIER_LOGS, nom))
        except OSError:
            pass
    return os.path.join(DOSSIER_LOGS, time.strftime("%Y%m%d-%H%M%S") + suffixe + ".log")


def lancer_horodate(cmd, log, debut, timeout, sur_ligne=None, doux=False,
                    au_depart=None, **kwargs):
    """Lance cmd en préfixant chaque ligne de sa sortie par le temps écoulé
    depuis debut (secondes), pour voir quelle étape prend du temps.
    sur_ligne(ligne) est appelé pour chaque ligne. Avec start_new_session, le
    délai dépassé arrête aussi les processus lancés par cmd (bootstrap.py).
    doux : priorité basse, pour ne pas ralentir un bon généré en même temps.
    au_depart(pid) est appelé une fois cmd lancée.
    Renvoie le code de sortie, ou "timeout"."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", **kwargs)
    if doux:
        try:
            os.setpriority(os.PRIO_PROCESS, proc.pid, 10)
        except OSError:
            pass

    def arreter():
        if not kwargs.get("start_new_session"):
            return proc.kill()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    minuteur = threading.Timer(timeout, arreter)
    minuteur.start()
    try:
        if au_depart:
            au_depart(proc.pid)
        for ligne in proc.stdout:
            log.write(f"{time.time() - debut:6.1f}s {ligne}")
            log.flush()
            if sur_ligne:
                sur_ligne(ligne)
        code = proc.wait()
    finally:
        minuteur.cancel()
        if proc.poll() is None:   # erreur ici : ne pas laisser cmd continuer seule
            arreter()
    return "timeout" if code < 0 and time.time() - debut >= timeout else code


def env_run(work_dir):
    env = {
        **os.environ,
        "WORK_DIR": work_dir,
        "CONFIG_CACHE_DIR": DOSSIER_CACHE,
        "BOOTSTRAP_LOCAL": "1",
        "MOTEUR_PREPA": os.environ.get("MOTEUR_PREPA", "python"),
        "PYTHONUNBUFFERED": "1",
        "GITHUB_REPOSITORY": DEPOT,
        "ANTICIPATION_LOCALE": DOSSIER_ANTICIPATION,
        "PREPA_CHRONO": "1",
        "RELAIS_EMPREINTE": EMPREINTE,
        "PREPA_VERROU_SUIVI": os.path.join(DOSSIER_ETAT, "suivi.lock"),
    }
    env.pop("GITHUB_OUTPUT", None)
    return env


class Prechauffe:
    """aut_prep lancé d'avance (PREPA_PRECHARGE) : connexion Google, config et
    tables du moteur prêtes, il attend le signal de départ sur son entrée
    standard. Un processus neuf par commande, comme avant : rien ne traîne
    d'un run à l'autre, et le code récupéré par git pull sert au suivant."""

    MARQUE_PRET = "[jalon] prechargement pret"

    def __init__(self):
        os.makedirs(DOSSIER_CACHE, exist_ok=True)
        self.work_dir = tempfile.mkdtemp(prefix="aut_prep_")
        self.debut = time.time()
        self.lignes = queue.Queue()
        self.pret = threading.Event()
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ICI, "auto_prepa.py")],
            cwd=ICI, env={**env_run(self.work_dir), "PREPA_PRECHARGE": "1"},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace")
        threading.Thread(target=self._lire, daemon=True).start()

    def _lire(self):
        for ligne in self.proc.stdout:
            self.lignes.put((time.time(), ligne))
            if ligne.startswith(self.MARQUE_PRET):
                self.pret.set()
        self.lignes.put(None)

    def attendre(self, delai):
        """Vrai si prêt (sinon arrêté : on repart sur un lancement normal)."""
        fin = time.time() + delai
        while time.time() < fin and self.proc.poll() is None:
            if self.pret.wait(0.2):
                return True
        if self.pret.is_set() and self.proc.poll() is None:
            return True
        self.arreter()
        return False

    def lancer(self, log, debut, timeout, sur_ligne=None):
        """Donne le départ et recopie la sortie horodatée (sur_ligne(ligne)
        pour chaque ligne après le départ). Renvoie le code."""
        # Préparation faite avant la commande : temps négatifs = avance prise.
        while True:
            try:
                element = self.lignes.get_nowait()
            except queue.Empty:
                break
            if element is not None:
                t, ligne = element
                log.write(f"{t - debut:6.1f}s {ligne}")
        try:
            self.proc.stdin.write("go\n")
            self.proc.stdin.close()
        except OSError:
            pass  # processus mort entre-temps : son code de sortie le dira
        minuteur = threading.Timer(timeout, self.proc.kill)
        minuteur.start()
        try:
            while True:
                element = self.lignes.get()
                if element is None:
                    break
                t, ligne = element
                log.write(f"{t - debut:6.1f}s {ligne}")
                log.flush()
                if sur_ligne:
                    sur_ligne(ligne)
            code = self.proc.wait()
        finally:
            minuteur.cancel()
        return "timeout" if code < 0 and time.time() - debut >= timeout else code

    def perime(self):
        """Mort, ou lancé depuis trop longtemps (connexion, config) : à
        remplacer pendant un temps creux."""
        return self.proc.poll() is not None or time.time() - self.debut > DUREE_VIE_PRECHAUFFE_S

    def arreter(self):
        try:
            self.proc.kill()
            self.proc.wait(timeout=10)
        except Exception:
            pass
        shutil.rmtree(self.work_dir, ignore_errors=True)


PRECHAUFFE = None
ATTENTE_PRECHAUFFE_S = 30
DUREE_VIE_PRECHAUFFE_S = 20 * 60   # renouvelé au-delà, pendant un temps creux
# aut_prep l'affiche une fois ses bons déposés (cf. MARQUE_LIBERE dans
# auto_prepa.py) : le run suivant peut partir pendant que celui-ci termine
# son suivi, sous verrou (PREPA_VERROU_SUIVI).
MARQUE_LIBERE = "[jalon] suivi en arriere-plan"
_VERROU_GIT = threading.Lock()


def prechauffer():
    """Prépare le run de la prochaine commande."""
    global PRECHAUFFE
    if PRECHAUFFE is None and os.environ.get("RELAIS_PRECHAUFFE", "1") != "0":
        try:
            PRECHAUFFE = Prechauffe()
        except Exception as e:
            journal(f"préchauffage impossible ({type(e).__name__})")


_PROCHAIN_CONTROLE = 0.0
INTERVALLE_CONTROLE_PRECHAUFFE_S = 30


def renouveler_prechauffe():
    """Temps creux : remplace un aut_prep préchauffé mort ou trop ancien
    (Android peut l'arrêter, sa connexion vieillit). Contrôle toutes les 30 s
    au plus : un préchauffage qui échoue en boucle ne tourne pas à vide."""
    global PRECHAUFFE, _PROCHAIN_CONTROLE
    if time.time() < _PROCHAIN_CONTROLE:
        return
    _PROCHAIN_CONTROLE = time.time() + INTERVALLE_CONTROLE_PRECHAUFFE_S
    if PRECHAUFFE is not None and PRECHAUFFE.perime():
        ancien, PRECHAUFFE = PRECHAUFFE, None
        if ancien.proc.poll() is not None:
            journal(f"aut_prep préchauffé arrêté (code {ancien.proc.returncode}) : relancé")
        ancien.arreter()
        mettre_a_jour_code_seul()
    prechauffer()


def mettre_a_jour_code_seul():
    """git pull, un seul à la fois (plusieurs suivis peuvent finir ensemble)."""
    if _VERROU_GIT.acquire(blocking=False):
        try:
            mettre_a_jour_code()
        finally:
            _VERROU_GIT.release()


def executer_run(demande):
    """Lance le run et rend la main dès que ses bons sont déposés (jalon
    MARQUE_LIBERE) : la fin est alors signalée au worker, qui peut envoyer la
    commande suivante, et le suivi du run continue en tâche de fond. Sans ce
    jalon (échec avant les bons), la main est rendue à la fin, comme avant."""
    global PRECHAUFFE
    debut = time.time()
    _BON_EN_COURS.set()
    chemin_log = fichier_log()
    pre, PRECHAUFFE = PRECHAUFFE, None
    if pre is not None and not pre.attendre(ATTENTE_PRECHAUFFE_S):
        journal("aut_prep préchauffé indisponible : lancement normal")
        pre = None
    work_dir = pre.work_dir if pre else tempfile.mkdtemp(prefix="aut_prep_")
    libere = threading.Event()

    def sur_ligne(ligne):
        if ligne.startswith(MARQUE_LIBERE):
            libere.set()

    def derouler():
        code = "erreur"
        try:
            with open(chemin_log, "w") as log:
                log.write(f"source={demande.get('source', '?')} trace={demande.get('trace', '')}\n")
                log.write(f"   0.0s demande reçue par le téléphone "
                          f"{time.strftime('%H:%M:%S', time.gmtime(debut))}.{int(debut % 1 * 1000):03d} UTC"
                          f"{' (aut_prep préchauffé)' if pre else ''}\n")
                if pre:
                    code = pre.lancer(log, debut, DUREE_MAX_RUN_S, sur_ligne)
                else:
                    os.makedirs(DOSSIER_CACHE, exist_ok=True)
                    code = lancer_horodate(
                        [sys.executable, os.path.join(ICI, "bootstrap.py"), "auto_prepa.py"],
                        log, debut, DUREE_MAX_RUN_S, sur_ligne, cwd=ICI, env=env_run(work_dir),
                        start_new_session=True)
                log.write(f"{time.time() - debut:6.1f}s fin (code {code})\n")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            duree = round(time.time() - debut)
            journal(f"run {demande.get('source', '?')} terminé : code {code} en {duree} s")
            if code != 0:
                relancer_sur_github(f"échec sur le téléphone (code {code})")
                journaliser_echec(chemin_log)
            elif not libere.is_set():
                signaler_fin()
            # Après le run et non avant (≈ 0,6 s de gagnées sur chaque
            # commande) : le code récupéré sert au prochain préchauffage.
            mettre_a_jour_code_seul()
            _JOURNAL_PRET.set()

    tache = threading.Thread(target=derouler, daemon=True)
    tache.start()
    while tache.is_alive() and not libere.wait(0.1):
        pass
    if libere.is_set():
        # Bons déposés : le suivant se prépare et le worker peut l'envoyer.
        prechauffer()
        journal(f"run {demande.get('source', '?')} : bons déposés, suivi en tâche de fond")
        signaler_fin()
    else:
        prechauffer()


def journaliser_echec(chemin_log):
    """aut_prep dépose lui-même son journal (Archives/logs_BDC), mais pas s'il
    est tué ou s'arrête trop tôt : son log est alors repris ici."""
    tampon = journal_runs.Tampon("auto_prepa")
    try:
        with open(chemin_log, errors="replace") as f:
            for ligne in f:
                tampon.ecrire(ligne)
    except OSError:
        pass
    tampon.fermer()


def boucle_runs(file_runs, arret):
    prechauffer()
    while not arret.is_set():
        try:
            demande = file_runs.get(timeout=1)
        except queue.Empty:
            renouveler_prechauffe()
            continue
        try:
            executer_run(demande)
        except Exception as e:
            journal(f"erreur inattendue ({type(e).__name__})")
            relancer_sur_github("erreur inattendue du relais")
            prechauffer()
        finally:
            _BON_EN_COURS.clear()


# ── Anticipation (assemblage / retrait) ─────────────────────────────────────

def dispatch_github(demande):
    """Secours : le workflow d'anticipation correspondant sur GitHub."""
    try:
        reponse = _post(
            f"https://api.github.com/repos/{DEPOT}/dispatches", demande,
            {"Authorization": f"Bearer {os.environ.get('GH_PAT', '')}",
             "Accept": "application/vnd.github+json"},
        )
        journal(f"{demande['event_type']} repassé à GitHub : HTTP {reponse.status}")
    except urllib.error.HTTPError as e:
        journal(f"{demande['event_type']} non repassé à GitHub (HTTP {e.code})")
    except Exception as e:
        journal(f"{demande['event_type']} non repassé à GitHub ({type(e).__name__})")


def executer_anticipation(chemin):
    """Exécute une demande déposée par aut_prep, comme le workflow GitHub
    correspondant, puis la retire de la file (même en cas d'échec : elle est
    alors repassée à GitHub, et l'assemblage suivant rattrape de toute façon
    les commandes oubliées)."""
    try:
        with open(chemin, encoding="utf-8") as f:
            demande = json.load(f)
        script = SCRIPTS_ANTICIPATION[demande["event_type"]]
        p = demande["client_payload"]
        args = ["--numero", str(p["numero"]), "--jour", p["dossier_jj_mm"], "--mois", p["dossier_mm_aaaa"]]
        if p.get("regenerer"):
            args.append("--regenerer")
    except Exception as e:
        journal(f"demande d'anticipation illisible ({type(e).__name__}) : ignorée")
        os.remove(chemin)
        return
    work_dir = tempfile.mkdtemp(prefix="aut_prep_antici_")
    env = {**os.environ, "WORK_DIR": work_dir, "PYTHONUNBUFFERED": "1"}
    debut = time.time()
    try:
        with LogTache("-anticipation", demande["event_type"]) as log:
            code = lancer_horodate([sys.executable, os.path.join(ICI, script), *args],
                                   log, debut, DUREE_MAX_ANTICIPATION_S, cwd=ICI, env=env)
            log.write(f"code {code}\n")
    except Exception as e:
        code = type(e).__name__
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    journal(f"{demande['event_type']} terminé : code {code} en {round(time.time() - debut)} s")
    if code != 0:
        dispatch_github(demande)
    os.remove(chemin)


def boucle_anticipation(arret):
    os.makedirs(DOSSIER_ANTICIPATION, exist_ok=True)
    while not arret.is_set():
        try:
            for nom in sorted(os.listdir(DOSSIER_ANTICIPATION)):
                if nom.endswith(".json"):
                    executer_anticipation(os.path.join(DOSSIER_ANTICIPATION, nom))
        except Exception as e:
            journal(f"erreur inattendue (anticipation, {type(e).__name__})")
        arret.wait(2)


# ── Déplacer commandes (carte du tableau de bord) ───────────────────────────

# Ligne affichée par deplacer_commande.py pour chaque commande aboutie.
_RE_COMMANDE_OK = re.compile(r"\s*OK\s+BonDeCommande_(\d+)\.pdf")


def deposer_demande(dossier, demande):
    """Inscrit la demande dans la file sur disque (gardée si le relais
    redémarre avant de l'avoir traitée)."""
    os.makedirs(dossier, exist_ok=True)
    chemin = os.path.join(dossier, f"{time.time_ns()}.json")
    with open(chemin + ".tmp", "w", encoding="utf-8") as f:
        json.dump(demande, f)
    os.replace(chemin + ".tmp", chemin)


def deposer_deplacement(demande):
    deposer_demande(DOSSIER_DEPLACEMENTS, demande)


def workflow_sur_github(nom, chemin_worker, fichier, inputs):
    """Secours : le workflow fichier, par le worker (son jeton GitHub), sinon
    directement avec GH_PAT."""
    essais = (
        ("worker", url_worker(chemin_worker), {"inputs": inputs}, None),
        ("direct", f"https://api.github.com/repos/{DEPOT}/actions/workflows/{fichier}/dispatches",
         {"ref": "main", "inputs": inputs},
         {"Authorization": f"Bearer {os.environ.get('GH_PAT', '')}",
          "Accept": "application/vnd.github+json"}),
    )
    for voie, url, corps, entetes in essais:
        try:
            reponse = _post(url, corps, entetes)
            journal(f"{nom} repassé à GitHub ({voie}) : HTTP {reponse.status}")
            return True
        except urllib.error.HTTPError as e:
            journal(f"{nom} non repassé à GitHub ({voie}, HTTP {e.code})")
        except Exception as e:
            journal(f"{nom} non repassé à GitHub ({voie}, {type(e).__name__})")
    return False


def deplacement_sur_github(inputs):
    return workflow_sur_github("déplacement", "/secours-deplacement", "deplacer_commandes.yml", inputs)


def executer_deplacement(chemin):
    """Exécute une demande comme deplacer_commandes.yml. Elle est retirée de
    la file avant d'être lancée, et seules les commandes non abouties sont
    repassées à GitHub : rejouer un « lendemain de la commande » forcé
    décalerait la commande d'un jour de plus."""
    try:
        with open(chemin, encoding="utf-8") as f:
            inputs = json.load(f)
        numeros = re.findall(r"\d{6,}", inputs["numeros"])
        args = ["--numeros", " ".join(numeros), "--jour", str(inputs.get("jour") or ""),
                "--date", str(inputs.get("date") or "")]
        args += [f"--{option}" for option in ("forcer", "supprimer") if inputs.get(option) == "true"]
    except Exception as e:
        journal(f"demande de déplacement illisible ({type(e).__name__}) : ignorée")
        os.remove(chemin)
        return
    os.remove(chemin)
    aboutis = set()

    def sur_ligne(ligne):
        m = _RE_COMMANDE_OK.match(ligne)
        if m:
            aboutis.add(m.group(1))

    work_dir = tempfile.mkdtemp(prefix="aut_prep_deplacer_")
    env = {**os.environ, "WORK_DIR": work_dir, "PYTHONUNBUFFERED": "1"}
    debut = time.time()
    try:
        with LogTache("-deplacement", "deplacer_commandes") as log:
            code = lancer_horodate(
                [sys.executable, os.path.join(ICI, "deplacer_commande.py"), *args],
                log, debut, DUREE_MAX_DEPLACEMENT_S, sur_ligne, cwd=ICI, env=env)
            log.write(f"code {code}\n")
    except Exception as e:
        code = type(e).__name__
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    journal(f"déplacement terminé : code {code} en {round(time.time() - debut)} s")
    restants = [n for n in numeros if n not in aboutis]
    if code != 0 and restants:
        deplacement_sur_github({**inputs, "numeros": " ".join(restants)})


def boucle_deplacements(arret):
    os.makedirs(DOSSIER_DEPLACEMENTS, exist_ok=True)
    while not arret.is_set():
        try:
            for nom in sorted(os.listdir(DOSSIER_DEPLACEMENTS)):
                if nom.endswith(".json"):
                    executer_deplacement(os.path.join(DOSSIER_DEPLACEMENTS, nom))
        except Exception as e:
            journal(f"erreur inattendue (déplacement, {type(e).__name__})")
        arret.wait(1)


# ── Contrôle de stock (carte du tableau de bord) ────────────────────────────

MODULES_CONTROLE = "import googleapiclient, google.oauth2, openpyxl, reportlab, PIL"
_RE_MAIL_CONTROLE_ENVOYE = re.compile(r"\s*Email envoyé\.")
# Incidents que les scripts signalent sans s'arrêter (code 0) : mail non parti
# ou données incomplètes. Personne ne lit les logs du téléphone → GitHub.
_RE_INCIDENT_CONTROLE = re.compile(
    r"\s*(Email (LGV )?échoué|Gmail inaccessible|Drive inaccessible|PDF ignoré"
    r"|_lire_config_drive\((?!libelles_dict)|telecharger_fichier_archive\("
    r"|Erreur téléchargement Drive BDC|Lecture commandes_annulees\.txt echouee"
    r"|Dossier Drive GITHUB/Annulations introuvable"
    r"|Registre des annulations illisible|Lecture de PROMOS\.xlsx échouée"
    r"|Verification de la date d'import de j\.xlsx echouee)")


def inputs_controle(demande):
    """Paramètres de controle_stocks.yml vérifiés, ou None s'ils sont invalides."""
    if not isinstance(demande, dict):
        return None
    jours, date = str(demande.get("jours") or "1"), str(demande.get("date") or "")
    if not re.fullmatch(r"[1-7]", jours) or not re.fullmatch(r"(\d{2}/\d{2}/\d{4})?", date):
        return None
    return {"jours": jours, "date": date}


def controle_sur_github(inputs):
    return workflow_sur_github("contrôle de stock", "/secours-controle", "controle_stocks.yml", inputs)


def dependances_controle(log):
    """Vrai si pdftotext démarre et si les modules Python du contrôle sont là
    (installés au besoin). Sans pdftotext, les ventes seraient à 0 sans erreur."""
    essai = subprocess.run(["pdftotext", "-v"], capture_output=True, text=True, timeout=30)
    if "pdftotext version" not in essai.stdout + essai.stderr:
        log.write("pdftotext ne démarre pas\n")
        return False

    def executer(cmd, delai):
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace", timeout=delai)
        log.write(r.stdout)
        return r.returncode == 0

    def presents():
        return executer([sys.executable, "-c", MODULES_CONTROLE], 120)
    if presents():
        return True
    executer([sys.executable, "-m", "pip", "install", "-q", "-r",
              os.path.join(ICI, "requirements.txt")], 300)
    return presents()


def env_isole(work_dir):
    """Tout est lu et écrit dans work_dir, comme sur un runner GitHub neuf."""
    env = {**os.environ,
           # Jeton Google à part : aut_prep réécrit ~/.auto_prepa_token.json
           # à chaque run, et la tâche pourrait le lire à moitié écrit.
           "HOME": work_dir, "PYTHONUSERBASE": site.getuserbase(),
           "WORK_DIR": os.path.join(work_dir, "config"),
           "BDC_DIR": os.path.join(work_dir, "BDC"),
           "CACHE_DIR": os.path.join(work_dir, "pdf_cache"),
           # Seule mémoire commune aux tâches : les ventes des bons déjà lus,
           # reconnus à l'empreinte de leur PDF (controle_stocks).
           "VENTES_BONS_DIR": os.path.join(DOSSIER_ETAT, "ventes_bons"),
           "BOOTSTRAP_LOCAL": "1", "PYTHONUNBUFFERED": "1"}
    for jeton in ("GH_PAT", "GMAIL_PUSH_TOKEN", "TELEPHONE_TOKEN", "TUNNEL_TOKEN"):
        env.pop(jeton, None)   # inutiles aux scripts
    return env


def executer_controle(chemin):
    """Exécute une demande comme controle_stocks.yml, dans un dossier neuf :
    stocks et liste des bons de commande sont toujours repris de Drive ; seules
    les ventes d'un bon inchangé viennent de la mémoire (env_isole). La demande reste sur disque (« .en_cours »)
    jusqu'à l'envoi du mail ; en cas d'échec elle devient « .a_repasser »,
    gardée tant que GitHub ne l'a pas prise (cf. repasser_controles)."""
    try:
        with open(chemin, encoding="utf-8") as f:
            inputs = inputs_controle(json.load(f))
    except Exception:
        inputs = None
    if inputs is None:
        journal("demande de contrôle de stock illisible : ignorée")
        os.remove(chemin)
        return
    en_cours = chemin + ".en_cours"
    os.replace(chemin, en_cours)
    mail_envoye, incidents = threading.Event(), []

    def sur_ligne(ligne):
        if _RE_MAIL_CONTROLE_ENVOYE.match(ligne):
            mail_envoye.set()
            if not incidents and os.path.exists(en_cours):
                os.remove(en_cours)
        elif _RE_INCIDENT_CONTROLE.match(ligne):
            incidents.append(ligne)

    args = ["--jours", inputs["jours"]] + (["--date", inputs["date"]] if inputs["date"] else [])
    commandes = (
        [os.path.join(ICI, "bootstrap.py"), "download_stocks.py", *args],
        [os.path.join(ICI, "controle_stocks.py"), "j1.xlsx", "j.xlsx", *args, "--upload"],
    )
    # Toujours le même dossier, vidé avant et après : rien ne reste (jeton
    # Google compris) si le relais est coupé pendant un contrôle.
    work_dir = os.path.join(DOSSIER_CONTROLES, "travail")
    debut = time.time()
    code = "erreur"
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
        os.makedirs(work_dir)
        env = env_isole(work_dir)
        with LogTache("-controle", "controle_stocks") as log:
            if not dependances_controle(log):
                code = "pdftotext ou modules Python manquants"
            else:
                for cmd in commandes:
                    code = lancer_horodate(
                        [sys.executable, *cmd], log, debut,
                        max(1, DUREE_MAX_CONTROLE_S - (time.time() - debut)),
                        sur_ligne, cwd=work_dir, env=env, start_new_session=True)
                    log.write(f"{cmd[0].rsplit('/', 1)[-1]} : code {code}\n")
                    if code != 0:
                        break
    except Exception as e:
        code = type(e).__name__
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    journal(f"contrôle de stock terminé : code {code} en {round(time.time() - debut)} s"
            + (f", {len(incidents)} incident(s)" if incidents else ""))
    if incidents or (code != 0 and not mail_envoye.is_set()):
        os.replace(en_cours, chemin + ".a_repasser")
        repasser_controles()
    elif os.path.exists(en_cours):
        os.remove(en_cours)
    # Après le contrôle et non avant : pas de changement de code sous un run
    # aut_prep pour rien, et la version récupérée sert au suivant.
    mettre_a_jour_code_seul()


def repasser_controles():
    """Repasse à GitHub les contrôles échoués. Sans réseau, la demande est
    gardée pour l'essai suivant (boucle_controles), 6 h au plus."""
    for nom in sorted(os.listdir(DOSSIER_CONTROLES)):
        if not nom.endswith(".a_repasser"):
            continue
        chemin = os.path.join(DOSSIER_CONTROLES, nom)
        try:
            with open(chemin, encoding="utf-8") as f:
                inputs = inputs_controle(json.load(f))
        except Exception:
            inputs = None
        if inputs is None or time.time() - os.path.getmtime(chemin) > AGE_MAX_CONTROLE_A_REPASSER_S:
            journal("contrôle de stock à repasser illisible ou trop ancien : abandonné")
        elif not controle_sur_github(inputs):
            continue
        os.remove(chemin)


def boucle_controles(arret):
    os.makedirs(DOSSIER_CONTROLES, exist_ok=True)
    # Contrôle interrompu avant son mail (relais relancé, Android) : à repasser.
    shutil.rmtree(os.path.join(DOSSIER_CONTROLES, "travail"), ignore_errors=True)
    try:
        for nom in os.listdir(DOSSIER_CONTROLES):
            if nom.endswith(".en_cours"):
                journal("contrôle de stock interrompu")
                chemin = os.path.join(DOSSIER_CONTROLES, nom)
                os.replace(chemin, chemin.removesuffix(".en_cours") + ".a_repasser")
    except Exception as e:
        journal(f"reprise du contrôle impossible ({type(e).__name__})")
    prochain_essai = 0.0
    while not arret.is_set():
        try:
            if time.time() >= prochain_essai:
                prochain_essai = time.time() + INTERVALLE_REPASSER_S
                repasser_controles()
            for nom in sorted(os.listdir(DOSSIER_CONTROLES)):
                if nom.endswith(".json"):
                    executer_controle(os.path.join(DOSSIER_CONTROLES, nom))
        except Exception as e:
            journal(f"erreur inattendue (contrôle de stock, {type(e).__name__})")
        arret.wait(1)


# ── Tâches (routine du soir, nomenclature, stocks insuffisants…) ─────────────

# Nom du workflow GitHub équivalent (sans .yml) → durée maximale (son
# timeout-minutes). Chaque nom a sa file et son exécutant : une à la fois par
# tâche, comme les groupes de concurrence. Files surveillées aussi par
# redemarrage_relais.FILES.
TACHES = {
    "routine_soir": 40 * 60,
    "ajouter_nomenclature": 10 * 60,
    "calculer_stocks_insuffisants": 20 * 60,
    "cumul_ventes_semaine": 20 * 60,
    "manquants": 10 * 60,
    "collecte_ean": 40 * 60,
    "anticipation_commandes": 9 * 60,   # moins que la surveillance du worker (10 min)
}
DOSSIER_TACHES = os.path.join(DOSSIER_ETAT, "taches")
# Au-delà, une demande est abandonnée : les stocks ont changé pour les deux
# premières ; les autres restent utiles plusieurs jours.
AGE_MAX_TACHE_S = {"routine_soir": 12 * 3600, "calculer_stocks_insuffisants": 6 * 3600,
                    "anticipation_commandes": 6 * 3600}
AGE_MAX_AUTRE_TACHE_S = 3 * 86400
# Écart entre deux reprises, pour ne pas en envoyer une rafale à GitHub.
ECART_REPRISES_S = 3 * 60
_DERNIERE_REPRISE = {}
VERIF_LAD = "3"                  # étape sans date : toujours les livraisons du jour
_RE_MAIL_TACHE_ENVOYE = re.compile(r"\s*((Email|Mail) envoyé|Email anticipation envoye)\.")
# En plus des incidents du contrôle de stock.
_RE_INCIDENT_TACHE = re.compile(
    r"\s*(Upload Archives/.* échoué|Recherche du dossier Drive|telecharger_fichier_controle\(|Création dossier Drive"
    r"|Email non envoyé|Gmail indisponible|VMS MobUDrive :|Sheets inaccessible"
    r"|deplacer_\d+\.txt : lecture echouee"
    r"|gencod_adresses\.csv introuvable — vms\.xlsx non mis à jour)")
# Calculer Stocks Insuffisants recalcule lui-même un ventes_JJ_MM.csv illisible.
_RE_SANS_EFFET = {"calculer_stocks_insuffisants":
                  re.compile(r"\s*(telecharger_fichier_archive\(ventes/"
                             r"|Recherche du dossier Drive (ventes|\d\d_))"),
                  # Seul compte le départ du mail (code de retour du script).
                  "anticipation_commandes": re.compile("")}
DOSSIER_VUES = os.path.join(DOSSIER_ETAT, "demandes_vues")
_VERROU_DEPOT = threading.Lock()
_RESTANTES = {}                  # demande à repasser → étapes, si le disque est plein


def fixer_jour(nom, inputs, recue):
    """Complète inputs pour que la tâche porte sur le jour de la demande, même
    exécutée après minuit. Vrai si elle est exécutée un autre jour."""
    jour = datetime.date.fromtimestamp(recue)
    en_retard = jour != datetime.date.today()
    if nom == "cumul_ventes_semaine":
        # Cronjob du dimanche soir : à 22 h UTC, il est déjà lundi à Paris l'été.
        inputs["date"] = inputs["date"] or datetime.date.fromtimestamp(recue - 6 * 3600).strftime("%d/%m/%Y")
    elif en_retard and nom in ("routine_soir", "anticipation_commandes"):
        inputs["date"] = inputs["date"] or jour.strftime("%d/%m/%Y")
    elif en_retard and nom == "calculer_stocks_insuffisants" and not inputs["dates"]:
        # Comme jours_par_defaut() de calculer_stocks_insuffisants.py.
        inputs["dates"] = " ".join((jour + datetime.timedelta(days=i)).strftime("%d/%m/%Y")
                                   for i in range(8))
    return en_retard


def _texte(valeur):
    """Valeur d'un paramètre de workflow (toJSON(inputs) garde les booléens)."""
    if isinstance(valeur, bool):
        return "true" if valeur else "false"
    return "" if valeur is None else str(valeur).strip()


def inputs_tache(nom, demande):
    """Paramètres du workflow nom vérifiés, ou None s'ils sont invalides."""
    if nom not in TACHES or not isinstance(demande, dict):
        return None
    motifs = {
        "routine_soir": {"date": r"(\d{2}/\d{2}/\d{4})?", "tester_alerte_r2": r"(true|false)?",
                         "etapes": r"([1-6](,[1-6])*)?"},
        "ajouter_nomenclature": {"gencod": r"\d+", "code": r"\d{18}"},
        "calculer_stocks_insuffisants": {
            "dates": r"(\d{2}/\d{2}/\d{4}[\s,;]*)*", "j1": r"[^'\\]{0,200}", "seuil": r"\d{0,3}"},
        "cumul_ventes_semaine": {"date": r"(\d{2}/\d{2}/\d{4})?"},
        "manquants": {},
        "collecte_ean": {},
        "anticipation_commandes": {"date": r"(\d{2}/\d{2}/\d{4})?"},
    }[nom]
    inputs = {cle: _texte(demande.get(cle)) for cle in motifs}
    if not all(re.fullmatch(motif, inputs[cle], re.ASCII) for cle, motif in motifs.items()):
        return None
    return inputs


def etapes_tache(nom, inputs):
    """[(n° d'étape, script et arguments)], comme dans le workflow nom."""
    date = ["--date", inputs["date"]] if inputs.get("date") else []
    if nom == "routine_soir":
        tester = ["--tester"] if inputs["tester_alerte_r2"] == "true" else []
        return [
            ("1", ["deplacer_commandes_attente.py"]),
            ("2", ["bootstrap.py", "adresses_inconnues.py", *date]),
            (VERIF_LAD, ["bootstrap.py", "verif_lad.py"]),
            ("4", ["bootstrap.py", "generer_ventes.py", *date]),
            ("5", ["bootstrap.py", "difference_stocks.py", *date]),
            ("6", ["bootstrap.py", "alerte_r2.py", *tester]),
        ]
    if nom == "anticipation_commandes":
        return [("1", ["anticipation_commandes.py", *date])]
    return [("1", ["bootstrap.py", *{
        "ajouter_nomenclature": lambda: ["ajouter_nomenclature.py", inputs["gencod"], inputs["code"]],
        "calculer_stocks_insuffisants": lambda: [
            "calculer_stocks_insuffisants.py", "--dates", inputs["dates"],
            "--j1", inputs["j1"] or "j1.xlsx", "--seuil", inputs["seuil"] or "2"],
        "cumul_ventes_semaine": lambda: ["cumul_ventes_semaine.py", *date],
        "manquants": lambda: ["manquants.py"],
        "collecte_ean": lambda: ["collecte_ean.py"],
    }[nom]()])]


def deposer_tache(nom, inputs, numero):
    """Met la demande en file, une seule fois par numéro (la même demande est
    renvoyée quand la réponse s'est perdue), même si le relais a redémarré."""
    marque = os.path.join(DOSSIER_VUES, numero) if re.fullmatch(r"[\w-]{1,64}", numero, re.ASCII) else None
    with _VERROU_DEPOT:
        if marque:
            os.makedirs(DOSSIER_VUES, exist_ok=True)
            for vue in os.scandir(DOSSIER_VUES):
                if time.time() - vue.stat().st_mtime > 7 * 86400:
                    os.remove(vue.path)
            if os.path.exists(marque):
                return journal(f"{nom} : demande {numero} déjà prise, ignorée")
        deposer_demande(os.path.join(DOSSIER_TACHES, nom), {"inputs": inputs, "recue": time.time(),
                                                           "numero": numero if marque else ""})
        if marque:
            open(marque, "w").close()


def _finir_tache(chemin):
    """Retire la demande de la file : faite, reprise par GitHub ou abandonnée."""
    try:
        with open(chemin, encoding="utf-8") as f:
            numero = json.load(f).get("numero")
        if numero:
            with open(os.path.join(DOSSIER_VUES, numero), "w") as f:
                f.write("finie")
    except (OSError, ValueError, AttributeError):
        pass   # sert seulement à etat_demande
    os.remove(chemin)


def etat_demande(numero):
    """Pour la surveillance du worker : 200 finie, 202 en cours, 404 inconnue."""
    try:
        with open(os.path.join(DOSSIER_VUES, numero)) as f:
            return 200 if f.read() else 202
    except OSError:
        return 404


def expiree(limite):
    """Vrai si l'expéditeur n'attend plus de réponse (X-Expire, en secondes) :
    il a déjà passé la main à GitHub. 2 s de tolérance entre les horloges."""
    try:
        return time.time() > float(limite) + 2
    except (TypeError, ValueError):
        return False


def etapes_demandees(nom, inputs):
    """etapes_tache limitées à l'entrée « etapes » du workflow."""
    etapes = etapes_tache(nom, inputs)
    if inputs.get("etapes"):
        etapes = [e for e in etapes if e[0] in inputs["etapes"].split(",")]
    return etapes


def _ecrire_demande(chemin, demande):
    with open(chemin + ".tmp", "w", encoding="utf-8") as f:
        json.dump(demande, f)
    os.replace(chemin + ".tmp", chemin)


def _lire_tache(nom, chemin):
    """(inputs, heure de réception, étapes restantes ou None), ou None si la
    demande est illisible ou trop ancienne."""
    try:
        with open(chemin, encoding="utf-8") as f:
            demande = json.load(f)
        inputs = inputs_tache(nom, demande["inputs"])
        if inputs is None or (
                time.time() - demande["recue"] > AGE_MAX_TACHE_S.get(nom, AGE_MAX_AUTRE_TACHE_S)):
            return None
        return inputs, demande["recue"], demande.get("restantes")
    except Exception:
        return None


def executer_tache(nom, chemin):
    """Exécute une demande comme le workflow nom, dans un dossier neuf. Chaque
    étape est indépendante ; celles qui échouent (et elles seules) sont
    repassées à GitHub. La demande reste sur disque, avec les étapes restantes,
    jusqu'à la fin : rien n'est perdu si le relais est coupé."""
    lue = _lire_tache(nom, chemin)
    if lue is None:
        journal(f"{nom} : demande illisible ou trop ancienne, abandonnée")
        _finir_tache(chemin)
        return
    inputs, recue, _ = lue
    with open(chemin, encoding="utf-8") as f:
        demande = json.load(f)
    en_cours = chemin + ".en_cours"
    os.replace(chemin, en_cours)
    date_saisie = bool(inputs.get("date"))
    en_retard = fixer_jour(nom, inputs, recue)
    etapes = etapes_demandees(nom, inputs)
    ventes = any(n == "4" for n, _ in etapes)
    if en_retard:
        etapes = [e for e in etapes if (nom, e[0]) != ("routine_soir", VERIF_LAD)]
    a_refaire = []

    def noter(restantes):
        # Les ventes se calculent sur les commandes déjà déplacées.
        if nom == "routine_soir" and "1" in a_refaire and ventes and "4" not in a_refaire + restantes:
            a_refaire.append("4")
        demande["restantes"] = a_refaire + restantes
        try:
            _ecrire_demande(en_cours, demande)
        except OSError:
            pass   # sert seulement à la reprise après une coupure

    def noter_processus(pid):
        demande["pid"] = pid
        noter(demande["restantes"][len(a_refaire):])

    work_dir = os.path.join(DOSSIER_TACHES, f"{nom}.travail")
    debut = time.time()
    fin = debut + TACHES[nom]
    noter([n for n, _ in etapes])
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
        os.makedirs(work_dir)
        env = env_isole(work_dir)
        with LogTache(f"-{nom}", nom) as log:
            if not dependances_controle(log):
                raise RuntimeError("dépendances")
            if nom == "routine_soir" and not date_saisie:
                code = lancer_horodate([sys.executable, os.path.join(ICI, "jours_fermes.py"),
                                        "--est-ferme", time.strftime("%d/%m/%Y", time.localtime(recue))],
                                       log, debut, 60, cwd=work_dir, env=env)
                if code == 0:
                    log.write("Magasin fermé : seule l'alerte R2 est lancée.\n")
                    etapes = [e for e in etapes if e[0] == "6"]
            for i, (numero, (script, *args)) in enumerate(etapes):
                if fixer_jour(nom, inputs, recue):   # minuit passé entre-temps
                    if (nom, numero) == ("routine_soir", VERIF_LAD):
                        log.write("étape 3 sautée : les livraisons du jour demandé sont passées\n")
                        continue
                    script, *args = dict(etapes_tache(nom, inputs))[numero]
                suivantes = [n for n, _ in etapes[i + 1:]]
                noter([numero, *suivantes])
                # Le worker lit la consommation : le jeton Cloudflare reste chez lui.
                env_etape = ({**env, "CONSOMMATION_R2_URL": url_worker("/consommation-r2")}
                             if args and args[0] == "alerte_r2.py" else env)
                if nom == "collecte_ean":   # liste de la carte « Visuels manquants »
                    env_etape = {**env, "URL_LISTE_VISUELS": url_worker("/liste-visuels")}
                mail, incidents = threading.Event(), []

                def sur_ligne(ligne):
                    if _RE_MAIL_TACHE_ENVOYE.match(ligne):
                        mail.set()
                        if not incidents:
                            noter(suivantes)   # coupure après le mail : pas de second mail
                    elif nom in _RE_SANS_EFFET and _RE_SANS_EFFET[nom].match(ligne):
                        pass
                    elif _RE_INCIDENT_CONTROLE.match(ligne) or _RE_INCIDENT_TACHE.match(ligne):
                        incidents.append(ligne)

                log.write(f"étape {numero} : {args[0] if script == 'bootstrap.py' else script}\n")
                code = lancer_horodate([sys.executable, os.path.join(ICI, script), *args], log, debut,
                                       max(1, fin - (time.time() if nom == "anticipation_commandes" else debut)),
                                       sur_ligne, cwd=work_dir, env=env_etape,
                                       start_new_session=True, doux=nom != "anticipation_commandes",
                                       au_depart=noter_processus)
                a_repasser = bool(incidents) or (code != 0 and not mail.is_set())
                log.write(f"étape {numero} : code {code}, {len(incidents)} incident(s)"
                          f"{' → GitHub' if a_repasser else ''}\n")
                if a_repasser:
                    a_refaire.append(numero)
                noter(suivantes)
    except Exception as e:
        journal(f"{nom} : erreur inattendue ({type(e).__name__})")
        a_refaire = list(demande["restantes"])
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    noter([])
    journal(f"{nom} terminé en {round(time.time() - debut)} s"
            + (f", étape(s) {','.join(a_refaire)} à repasser à GitHub" if a_refaire else ""))
    if a_refaire:
        _RESTANTES[chemin + ".a_repasser"] = a_refaire
        os.replace(en_cours, chemin + ".a_repasser")
        repasser_taches(nom)
    else:
        _finir_tache(en_cours)
    mettre_a_jour_code_seul()


def repasser_taches(nom):
    """Repasse à GitHub les demandes échouées. Sans réseau, elles sont gardées
    pour l'essai suivant (boucle_taches)."""
    dossier = os.path.join(DOSSIER_TACHES, nom)
    if time.time() - _DERNIERE_REPRISE.get(nom, 0) < ECART_REPRISES_S:
        return
    for fichier in sorted(os.listdir(dossier)):
        if not fichier.endswith(".a_repasser"):
            continue
        chemin = os.path.join(dossier, fichier)
        lue = _lire_tache(nom, chemin)
        if lue is None:
            journal(f"{nom} à repasser illisible ou trop ancien : abandonné")
            _finir_tache(chemin)
            continue
        inputs, recue, restantes = lue
        restantes = _RESTANTES.get(chemin, restantes)
        if restantes is None:
            restantes = [n for n, _ in etapes_demandees(nom, inputs)]
        date_saisie = bool(inputs.get("date"))
        if fixer_jour(nom, inputs, recue) and nom == "routine_soir":
            ferme = not date_saisie and jours_fermes.est_ferme(datetime.date.fromtimestamp(recue))
            restantes = [n for n in restantes if n != VERIF_LAD and (n == "6" or not ferme)]
        if restantes == []:   # coupure après la dernière étape utile
            _finir_tache(chemin)
            continue
        if nom == "routine_soir":
            inputs["etapes"] = ",".join(sorted(restantes))
            inputs["tester_alerte_r2"] = inputs["tester_alerte_r2"] or "false"
        if workflow_sur_github(nom, f"/secours-tache/{nom}", f"{nom}.yml", {**inputs, "secours": "true"}):
            _finir_tache(chemin)
            _RESTANTES.pop(chemin, None)
            _DERNIERE_REPRISE[nom] = time.time()
            return


def arreter_orpheline(chemin):
    """Une étape survit à l'arrêt du relais : l'arrêter avant de repasser la
    demande à GitHub, sinon elle enverrait le mail en double."""
    try:
        with open(chemin, encoding="utf-8") as f:
            pid = json.load(f)["pid"]
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            commande = f.read().decode(errors="replace")
        if os.path.join(ICI, "") in commande and os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGKILL)
            journal("étape restée active après l'arrêt du relais : arrêtée")
    except (OSError, ValueError, KeyError, TypeError):
        pass   # déjà terminée


def boucle_taches(nom, arret):
    dossier = os.path.join(DOSSIER_TACHES, nom)
    os.makedirs(dossier, exist_ok=True)
    for fichier in os.listdir(dossier):
        if fichier.endswith(".en_cours"):
            arreter_orpheline(os.path.join(dossier, fichier))
    shutil.rmtree(os.path.join(DOSSIER_TACHES, f"{nom}.travail"), ignore_errors=True)
    try:
        for fichier in os.listdir(dossier):
            if fichier.endswith(".en_cours"):
                journal(f"{nom} interrompu")
                chemin = os.path.join(dossier, fichier)
                os.replace(chemin, chemin.removesuffix(".en_cours") + ".a_repasser")
    except Exception as e:
        journal(f"{nom} : reprise impossible ({type(e).__name__})")
    prochain_essai = 0.0
    while not arret.is_set():
        try:
            if time.time() >= prochain_essai:
                prochain_essai = time.time() + INTERVALLE_REPASSER_S
                repasser_taches(nom)
            for fichier in sorted(os.listdir(dossier)):
                if fichier.endswith(".json"):
                    executer_tache(nom, os.path.join(dossier, fichier))
        except Exception as e:
            journal(f"erreur inattendue ({nom}, {type(e).__name__})")
        arret.wait(1)


# ── Planning ─────────────────────────────────────────────────────────────────

# Lancées par le téléphone lui-même, à la seconde près : le cron Cloudflare du
# worker gmailpush arrive jusqu'à 40 s en retard et ne sert plus que de secours.
# Mêmes horaires que son PLANNING : jours (0 = lundi), heure et minute de Paris.
PLANNING = [
    ("anticipation_commandes", (0, 1, 2, 3, 4), 5, 59),
    ("anticipation_commandes", (5,), 4, 59),
]
RETARD_MAX_PLANNING_S = 60       # au-delà (relais arrêté, téléphone gelé), le worker s'en charge
_TZ_PARIS = ZoneInfo("Europe/Paris")


def lancer_planning(maintenant):
    """Met en file les tâches dont l'heure vient de sonner. Même numéro que la
    demande du worker (lancerPlanifiee), qui est donc ignorée ensuite."""
    paris = datetime.datetime.fromtimestamp(maintenant, _TZ_PARIS)
    for nom, jours, heure, minute in PLANNING:
        prevue = paris.replace(hour=heure, minute=minute, second=0, microsecond=0).timestamp()
        if jours_fermes.jour_horaire(paris) not in jours or not 0 <= maintenant - prevue < RETARD_MAX_PLANNING_S:
            continue
        numero = f"cron-{nom}-{int(prevue) * 1000}"
        if os.path.exists(os.path.join(DOSSIER_VUES, numero)):
            continue
        journal(f"{nom} : lancé à l'heure prévue par le téléphone")
        deposer_tache(nom, inputs_tache(nom, {}), numero)


def boucle_planning(arret):
    while not arret.is_set():
        try:
            lancer_planning(time.time())
        except Exception as e:
            journal(f"erreur inattendue (planning, {type(e).__name__})")
        arret.wait(1)


# ── Batterie ─────────────────────────────────────────────────────────────────

def envoyer_mail_batterie(sujet, texte):
    """Vrai si le mail technique est parti."""
    with tempfile.TemporaryDirectory(prefix="batterie_", dir=DOSSIER_ETAT) as work_dir:
        sortie = io.StringIO()
        code = lancer_horodate(
            [sys.executable, os.path.join(ICI, "bootstrap.py"), "alerte_batterie.py"],
            sortie, time.time(), DUREE_MAX_MAIL_BATTERIE_S, cwd=work_dir, doux=True,
            env={**env_isole(work_dir), "SUJET": sujet, "TEXTE": texte}, start_new_session=True)
    if code != 0:
        derniere = (sortie.getvalue().strip().splitlines() or [""])[-1]
        journal(f"mail batterie non envoyé (code {code}) : nouvel essai dans "
                f"{INTERVALLE_BATTERIE_S // 60} min — {derniere[:200]}")
    return code == 0


def verifier_batterie(suivi):
    """Une lecture : mail pour chaque nouvel incident. Renvoie la mesure."""
    mesure = alerte_batterie.lire()
    nouveaux, finis = suivi.analyser(mesure)
    for nom in finis:
        journal(f"batterie : fin d'incident ({alerte_batterie.LIBELLES[nom]})")
    if nouveaux:
        sujet, texte = alerte_batterie.message(nouveaux, mesure)
        journal(f"{sujet} ({alerte_batterie.decrire(mesure)})")
        if envoyer_mail_batterie(sujet, texte):
            suivi.annonces(nouveaux)
            journal("mail batterie envoyé")
    return mesure


def boucle_batterie(arret):
    suivi = alerte_batterie.Suivi(os.path.join(DOSSIER_ETAT, "batterie.json"))
    releve, branche = 0.0, None
    while not arret.is_set():
        while _BON_EN_COURS.is_set() and not arret.is_set():
            time.sleep(1)   # l'envoi d'un bon passe avant
        try:
            mesure = verifier_batterie(suivi)
            if mesure:
                _RELEVES_BATTERIE.append([int(time.time() * 1000), mesure["niveau"],
                                          mesure["branche"], mesure["temperature"]])
            etat = mesure and mesure["branche"]
            if etat != branche or time.time() - releve >= INTERVALLE_RELEVE_BATTERIE_S:
                journal(f"batterie : {alerte_batterie.decrire(mesure)}")
                releve, branche = time.time(), etat
        except Exception as e:
            journal(f"surveillance de la batterie : erreur ({type(e).__name__})")
        arret.wait(INTERVALLE_BATTERIE_S)


# ── Serveur HTTP ─────────────────────────────────────────────────────────────

def jeton_valide(entete, attendu):
    if not attendu or not entete or not entete.startswith("Bearer "):
        return False
    return hmac.compare_digest(entete[len("Bearer "):].encode(), attendu.encode())


def creer_gestionnaire(file_runs):
    class Gestionnaire(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # pas d'URL ni d'IP dans les logs

        def _repondre(self, statut):
            self.send_response(statut)
            self.send_header("Content-Length", "0")
            self.end_headers()
            if self.command == "POST":
                self.wfile.flush()
                journal(f"demande {self.path[:80]} : HTTP {statut}")

        def do_GET(self):
            if self.path == "/sante":
                return self._repondre(200)
            etat = re.fullmatch(r"/etat/([\w-]{1,64})", self.path, re.ASCII)
            if not etat:
                return self._repondre(404)
            if not jeton_valide(self.headers.get("Authorization"), os.environ.get("TELEPHONE_TOKEN", "")):
                return self._repondre(403)
            self._repondre(etat_demande(etat[1]))

        def do_POST(self):
            tache = self.path.removeprefix("/tache/") if self.path.startswith("/tache/") else None
            if self.path not in ("/lancer", "/deplacer", "/controle") and tache not in TACHES:
                return self._repondre(404)
            if not jeton_valide(self.headers.get("Authorization"), os.environ.get("TELEPHONE_TOKEN", "")):
                return self._repondre(403)
            longueur = int(self.headers.get("Content-Length") or 0)
            try:
                demande = json.loads(self.rfile.read(longueur) or b"{}")
            except ValueError:
                return self._repondre(400)
            if self.path == "/deplacer":
                if not isinstance(demande, dict) or not re.search(r"\d{6,}", str(demande.get("numeros") or "")):
                    return self._repondre(400)
                deposer_deplacement(demande)
                return self._repondre(202)
            if self.path == "/controle":
                inputs = inputs_controle(demande)
                if inputs is None:
                    return self._repondre(400)
                deposer_demande(DOSSIER_CONTROLES, inputs)
                return self._repondre(202)
            if tache:
                inputs = inputs_tache(tache, demande)
                if inputs is None:
                    return self._repondre(400)
                if expiree(self.headers.get("X-Expire")):
                    return self._repondre(409)
                deposer_tache(tache, inputs, self.headers.get("X-Demande") or "")
                return self._repondre(202)
            # Un run déjà en file couvrira aussi celui-ci (il relit toute la
            # boîte Gmail) : inutile d'en empiler plusieurs.
            if file_runs.empty():
                file_runs.put(demande if isinstance(demande, dict) else {})
            self._repondre(202)

    return Gestionnaire


def verifier_config():
    manquantes = [v for v in ("GOOGLE_TOKEN_JSON", "DRIVE_CONFIG_FOLDER_ID", "GH_PAT",
                              "GMAIL_PUSH_TOKEN", "TELEPHONE_TOKEN") if not os.environ.get(v)]
    if manquantes:
        journal("variables manquantes dans ~/.auto_prepa.env : " + ", ".join(manquantes))
        sys.exit(1)
    if not shutil.which("pdftotext"):
        journal("pdftotext absent : pkg install poppler")
        deposer_journaux()
        time.sleep(60)  # sans battement, le worker passe sur GitHub
        sys.exit(1)
    # Installé ne suffit pas : une bibliothèque obsolète l'empêche de démarrer.
    essai = subprocess.run(["pdftotext", "-v"], capture_output=True, text=True)
    if "pdftotext version" not in (essai.stdout + essai.stderr):
        journal("pdftotext ne démarre pas (" + (essai.stderr.strip()[:200] or f"code {essai.returncode}")
                + ") : lancer « pkg upgrade -y »")
        deposer_journaux()
        time.sleep(60)  # sans battement, le worker passe sur GitHub
        sys.exit(1)


def main():
    global _TAMPON_RELAIS
    journal_runs.reprendre_tampons()
    _TAMPON_RELAIS = journal_runs.Tampon("relais_telephone")
    verifier_config()
    arret = threading.Event()
    file_runs = queue.Queue()
    threading.Thread(target=boucle_battement, args=(arret,), daemon=True).start()
    threading.Thread(target=boucle_runs, args=(file_runs, arret), daemon=True).start()
    threading.Thread(target=boucle_anticipation, args=(arret,), daemon=True).start()
    threading.Thread(target=boucle_deplacements, args=(arret,), daemon=True).start()
    threading.Thread(target=boucle_controles, args=(arret,), daemon=True).start()
    for nom in TACHES:
        threading.Thread(target=boucle_taches, args=(nom, arret), daemon=True).start()
    threading.Thread(target=boucle_planning, args=(arret,), daemon=True).start()
    threading.Thread(target=boucle_batterie, args=(arret,), daemon=True).start()
    threading.Thread(target=boucle_journaux, args=(arret,), daemon=True).start()
    serveur = ThreadingHTTPServer(("127.0.0.1", PORT), creer_gestionnaire(file_runs))
    journal(f"relais prêt sur le port {PORT}")
    try:
        serveur.serve_forever()
    finally:
        arret.set()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        journal(f"arrêt du relais sur erreur ({type(e).__name__} : {e})")
        deposer_journaux(15)   # relance du relais juste après
        raise
