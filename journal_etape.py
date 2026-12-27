#!/usr/bin/env python3
"""Journal Drive d'un run GitHub Actions, écrit par le workflow lui-même.

Usage :
  journal_etape.py SCRIPT      shell de chaque étape (defaults.run.shell) :
                               exécute SCRIPT comme GitHub (bash -e) et note
                               chaque ligne affichée, avec l'heure de Paris ;
  journal_etape.py --deposer   dernière étape de chaque job : ajoute le tout à
                               Archives/logs_WF/<workflow>/ sur Drive.

Un problème de journal n'a jamais d'effet sur l'étape. Les valeurs que GitHub
masque (secrets, ::add-mask::) sont masquées ici aussi. aut_prep tient déjà son
propre journal (journal_runs.py, Archives/logs_BDC).
"""
import importlib
import json
import os
import re
import signal
import subprocess
import sys

import confidentiel
import journal_runs

_RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RE_BRUIT = re.compile(r"\s*(Collecting |Downloading |Using cached |Requirement already satisfied)")
_RE_SECRET = re.compile(r"TOKEN|SECRET|JETON|PASSWORD|_PAT$|_KEY$|_ID$|RELAY_URL$")
ESSAIS = 3


def _fichier(nom):
    return os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), nom)


def _valeurs(texte):
    """Une valeur confidentielle et, si c'est du JSON, celles qu'il contient."""
    valeurs = [texte, *texte.splitlines()]
    try:
        contenu = json.loads(texte)
        if isinstance(contenu, dict):
            valeurs += [v for v in contenu.values() if isinstance(v, str)]
    except ValueError:
        pass
    return {v for v in valeurs if len(v) >= confidentiel.LONGUEUR_MIN}


class Journal:
    def __init__(self):
        self.job = os.environ.get("GITHUB_JOB", "")
        self.masques = set()
        for nom, valeur in os.environ.items():
            if nom == "GITHUB_TOKEN" or (
                    _RE_SECRET.search(nom) and not nom.startswith(("GITHUB_", "RUNNER_"))):
                self.masques |= _valeurs(valeur)
        try:
            # Masques demandés par les étapes précédentes du job.
            with open(_fichier("journal_masques.json"), encoding="utf-8") as f:
                self.masques |= set(json.load(f))
        except (OSError, ValueError):
            pass
        try:
            self._garder_masques()      # valables pour toute la suite du job
        except OSError:
            pass

    def _garder_masques(self):
        with open(_fichier("journal_masques.json"), "w", encoding="utf-8") as f:
            json.dump(sorted(self.masques), f)

    def masquer(self, texte):
        for v in sorted(self.masques, key=len, reverse=True):
            texte = texte.replace(v, "***")
        return texte

    def noter(self, texte):
        try:
            texte = _RE_ANSI.sub("", texte).rstrip().split("\r")[-1]
            if texte.lstrip().startswith("::add-mask::"):
                self.masques |= _valeurs(texte.split("::add-mask::", 1)[1].strip())
                self._garder_masques()
                return
            if not texte.strip() or _RE_BRUIT.match(texte):
                return
            texte = self.masquer(texte)
            with open(_fichier("journal.txt"), "a", encoding="utf-8") as f:
                f.write(f"{journal_runs._horodatage()} | GH | [{self.job}] {texte}\n")
        except Exception:
            pass


def executer(script):
    journal = Journal()
    try:
        with open(script, encoding="utf-8") as f:
            titre = next((l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")), "")
        if "::add-mask::" not in titre:
            journal.noter(f"▶ {titre}")
    except OSError:
        pass
    processus = subprocess.Popen(["bash", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for s in (signal.SIGINT, signal.SIGTERM):      # annulation du run
        signal.signal(s, lambda numero, _: processus.send_signal(numero))
    for ligne in processus.stdout:
        sys.stdout.buffer.write(ligne)
        sys.stdout.buffer.flush()
        journal.noter(ligne.decode("utf-8", errors="replace"))
    code = processus.wait()
    if code:
        journal.noter(f"étape en échec (code {code})")
    return code if code >= 0 else 128 - code


def _bibliotheque_google():
    """Absente des jobs qui n'installent pas requirements.txt : installée dans
    un dossier à part, prioritaire sur les paquets du système."""
    try:
        import googleapiclient  # noqa: F401
    except ImportError:
        dossier = _fichier("journal_bibliotheques")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", dossier,
                        "google-api-python-client", "google-auth"], check=True)
        sys.path.insert(0, dossier)
        importlib.invalidate_caches()


def deposer():
    env = os.environ
    workflow = os.path.basename(env["GITHUB_WORKFLOW_REF"].split("@")[0]).rsplit(".", 1)[0]
    try:
        with open(_fichier("journal.txt"), encoding="utf-8") as f:
            lignes = Journal().masquer(f.read())   # valeurs affichées avant leur masquage
    except OSError:
        lignes = ""
    maintenant = journal_runs._horodatage()
    run = f"run {env['GITHUB_RUN_ID']} ({env.get('GITHUB_EVENT_NAME')}, essai {env.get('GITHUB_RUN_ATTEMPT')})"
    job = env.get("GITHUB_JOB", "")
    bloc = (f"{lignes[:19] or maintenant} | GH | [{job}] début du {run}\n{lignes}"
            f"{maintenant} | GH | [{job}] fin du {run} : {env.get('STATUT')}\n")
    _bibliotheque_google()
    for _ in range(ESSAIS):
        try:
            if journal_runs.deposer_wf(journal_runs.service_drive(), env["DRIVE_CONFIG_FOLDER_ID"],
                                       workflow, [bloc]):
                print(f"Journal ajouté à Archives/logs_WF/{workflow}/ ({bloc.count(chr(10))} lignes).")
                return 0
        except Exception as e:
            print(f"Dépôt impossible sur Drive ({type(e).__name__}).")
    print("Journal du run non déposé.")
    return 1


if __name__ == "__main__":
    sys.exit(deposer() if sys.argv[1] == "--deposer" else executer(sys.argv[1]))
